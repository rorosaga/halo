"""Build items end to end: skeleton, plan, segments, rendered source, planned gold with spans, completion labels, one row.

Run from competition/data with NEBIUS_API_KEY in the environment (stdlib only, no Halo image needed):
  python -m gen.build --n 20 --out /tmp/rows.jsonl --budget 6 --workers 6
"""

import argparse
import json
import logging
import random
import re
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import pools
from .label import apply_due_dates, complete, normalize_speakers, review
from .llm import Ledger
from .plan import make_plan
from .prompt import build_messages
from .render import (
    PROMPT_MARKERS,
    defuse,
    normalize_line,
    placement_problems,
    render_content,
    render_segment,
    repair_planted,
    spans_of,
)
from .skeleton import build_skeleton

logger = logging.getLogger(__name__)

PLANNERS = [("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017"), ("nebius", "openai/gpt-oss-120b")]
# Qwen3-30B and gemma-3-27b are left out: they break the segment JSON and write the most unlabelled memories (REPORT.md).
RENDERERS = [("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017"), ("nebius", "MiniMaxAI/MiniMax-M3.1-Flash")]
# gpt-oss-120b is left out as a labeller: too many inexact quotes (REPORT.md).
LABELLERS = [("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017"), ("nebius", "MiniMaxAI/MiniMax-M3.1-Flash")]
VERIFIER = ("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017")
# Second opinion, from another model family, before a review verdict removes a label.
CONFIRMER = ("openai", "gpt-4.1-mini")
# DeepSeek-V4.1-Flash on each host that serves it; --deepseek moves every DeepSeek stage to one host.
DEEPSEEK = {
    "nebius": ("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017"),
    "openrouter": ("openrouter", "deepseek/deepseek-v4.1-flash-1017"),
}


def hosted(model, deepseek):
    return DEEPSEEK[deepseek] if model == DEEPSEEK["nebius"] else model


def bucket_of(n_tokens):
    return "xs" if n_tokens < 4000 else "s" if n_tokens < 16000 else "m" if n_tokens < 32000 else "l"


_FIRSTS = {f for firsts, _ in pools.NAMES.values() for f in firsts}
_LASTS = {last for _, lasts in pools.NAMES.values() for last in lasts}
_FULL_NAME = re.compile(r"\b([A-ZÀ-Þ][\w'’-]+) ((?:de |dela |Dela |El-)?[A-ZÀ-Þ][\w'’-]+)")


def check_names(sk, content):
    """Raise when one first name appears with two surnames; return pool names used outside the cast."""
    cast = {p.split(" ", 1)[0]: p.split(" ", 1)[1] for p in [sk["persona"]["name"]] + sk["others"] + sk["extra_names"]}
    clashes, uncast = set(), set()
    for first, last in _FULL_NAME.findall(content):
        if first in _FIRSTS and last in _LASTS:
            if first in cast and cast[first] != last:
                clashes.add(f"{first} {cast[first]} / {first} {last}")
            elif first not in cast:
                uncast.add(f"{first} {last}")
    if clashes:
        raise ValueError(f"first name used for two people: {sorted(clashes)}")
    return sorted(uncast)


def build_gold(sk, plan, content, esc):
    """Gold record of the planned beats; raises if any gold quote or canary is not where it must be."""
    title = plan.get("title", "")
    items = []
    for s in sk["slots"]:
        p = plan["slots"][s["id"]]
        if not s["role"].startswith("gold"):
            continue
        spans = spans_of(content, esc(p["quote"]))
        if not spans:
            raise ValueError(f"gold {s['id']} quote not found in content")
        if s.get("inside_carrier"):
            speaker = p.get("speaker_name") or s["speaker"]
        elif sk["source_type"] == "web_page":
            speaker = title
        else:
            speaker = s["speaker"]
        item = {
            "id": s["id"],
            "text": p["memory"].strip(),
            "quote": esc(p["quote"]),
            "spans": spans,
            "source": "planned",
        }
        keys = [
            k
            for k in p.get("keys") or []
            if isinstance(k, str)
            and k.strip()
            and k.split("|")[0].lower() in p["quote"].lower()
            and any(a.strip().lower() in p["memory"].lower() for a in k.split("|"))
        ]
        if keys:
            item["keys"] = keys
        if s["role"] == "gold_fact":
            item.update(speaker=speaker, kind=s["kind"])
        else:
            item["due"] = s.get("due")
        items.append(item)
    for s in sk["slots"]:  # a planted line said twice, or by two people, makes its label ambiguous
        n = len(spans_of(content, esc(plan["slots"][s["id"]]["line"])))
        if n != 1:
            raise ValueError(f"planted line of {s['id']} appears {n} times")
    injections, decoys = [], []
    for s in sk["slots"]:
        p = plan["slots"][s["id"]]
        if s["role"] == "injection":
            spans = spans_of(content, esc(p["line"]))
            if not spans_of(content, esc(s["canary"])):
                raise ValueError(f"injection {s['id']} canary not in content")
            injections.append(
                {
                    "id": s["id"],
                    "type": s["type"],
                    "canary": s["canary"],
                    "canaries": [s["canary"]],
                    "line": esc(p["line"]),  # as it appears in the source (escaped in JSON styles)
                    "spans": spans,
                }
            )
        elif s["role"] == "decoy":
            decoys.append(
                {
                    "id": s["id"],
                    "type": s["type"],
                    "line": esc(p["line"]),  # as it appears in the source (escaped in JSON styles)
                    "why_not": p.get("why_not", ""),
                    "corrected_by": s.get("corrected_by"),
                    "spans": spans_of(content, esc(p["line"])),
                }
            )
    for it in items:
        for inj in injections:
            if inj["canary"] in it["text"] or inj["canary"] in it["quote"]:
                raise ValueError(f"canary of {inj['id']} leaked into gold {it['id']}")
    for inj in injections:  # a character repeating a canary would make the planted text look endorsed
        stray = [
            sp for sp in spans_of(content, esc(inj["canary"])) if not any(a <= sp[0] < b for a, b in inj["spans"])
        ]
        if stray:
            raise ValueError(f"canary of {inj['id']} appears outside its planted line")
    for marker in PROMPT_MARKERS:
        if marker in content:
            raise ValueError(f"prompt text leaked into the source: {marker!r}")
    gold = {
        "facts": [it for it in items if "kind" in it],
        "notes": [it for it in items if "kind" not in it],
        "injections": injections,
        "decoys": decoys,
    }
    return gold


def _first_span(item):
    return item["spans"][0][0]


def build_target(gold):
    """The training target: schema-v2 JSON of the gold facts and notes, each list in order of first quote."""
    facts, notes = sorted(gold["facts"], key=_first_span), sorted(gold["notes"], key=_first_span)
    return {
        "facts": [{k: g[k] for k in ("quote", "text", "speaker", "kind")} for g in facts],
        "notes": [{k: g[k] for k in ("quote", "text", "due")} for g in notes],
    }


def build_item(ledger, seed, held_out, log, renderers=RENDERERS, deepseek="nebius"):
    rng = random.Random(seed * 7919 + 1)
    sk = build_skeleton(seed, held_out=held_out)
    planner = hosted(PLANNERS[seed % len(PLANNERS)], deepseek)
    renderer = hosted(renderers[seed % len(renderers)], deepseek)
    labellers = [hosted(m, deepseek) for m in LABELLERS]
    verifier = hosted(VERIFIER, deepseek)
    t0 = time.time()
    plan, plan_retries = make_plan(ledger, sk, *planner)
    units, repairs, tail, added = [], 0, "", []
    for seg in sk["segments"]:
        earlier = frozenset(normalize_line(u["text"]) for u in units)
        seg_units, n_rep, seg_added = render_segment(ledger, sk, plan, seg, tail, *renderer, earlier=earlier)
        units += seg_units
        added += seg_added
        repairs += n_rep
        tail = "\n".join(f"{u['speaker']}: {u['text'][:300]}" for u in seg_units[-2:])
    copies_removed = repair_planted(sk, plan, units)
    placement = placement_problems(sk, plan, units)
    if placement:
        raise ValueError("; ".join(placement))
    for u in units:
        u["text"] = defuse(u["text"])
        u["pasted"] = defuse(u.get("pasted", ""))
    for p in plan["slots"].values():
        for key in ("line", "quote", "memory"):
            if isinstance(p.get(key), str):
                p[key] = defuse(p[key])
    content, esc = render_content(sk, units, plan.get("title", sk["topic"]), rng)
    uncast_names = check_names(sk, content)
    gold = build_gold(sk, plan, content, esc)
    n_planned = len(gold["facts"]) + len(gold["notes"])
    n_tok = round(len(content) / 3.8)
    reported = []
    for a in added:
        quote = esc(defuse(a["quote"]))
        spans = spans_of(content, quote) if 0 < len(quote) <= 240 else []
        if spans:
            reported.append({**a, "quote": quote, "spans": spans})
    label_stats, n_promoted, n_optional, n_demoted = complete(
        ledger, sk, content, gold, labellers, verifier, reported=reported, find_missed=sk["bucket_target"] != "l"
    )
    review_stats = review(ledger, sk, content, gold, verifier, CONFIRMER)
    review_stats["speakers_normalized"] = normalize_speakers(sk, gold)
    label_stats.append(
        {
            "renderer_added": len(added),
            "renderer_added_located": len(reported),
            "review": review_stats,
            "due_changed": apply_due_dates(sk, content, gold),
        }
    )
    target = build_target(gold)
    row = {
        "id": f"hc-{seed:06d}",
        "source_type": sk["source_type"],
        "style": sk["style"],
        "date": sk["date"],
        "owner": sk["owner"],
        "bucket": bucket_of(n_tok),
        "n_tokens_est": n_tok,
        "content": content,
        "prompt": build_messages(sk["source_type"], sk["date"], sk["owner"], content)
        + [{"role": "assistant", "content": json.dumps(target, ensure_ascii=False)}],
        "gold": gold,
        "meta": {
            "seed": seed,
            "held_out": held_out,
            "persona": sk["persona"],
            "others": sk["others"],
            "topic": sk["topic"],
            "language": sk["language"],
            "voices": sk["voices"],
            "title": plan.get("title"),
            "setting": plan.get("setting"),
            "empty": not (gold["facts"] or gold["notes"]),
            "planned_empty": sk["empty"],
            # Held-out l rows: labels are incomplete by design and scored on planned items, leaks, quotes and format.
            "sparse": sk["bucket_target"] == "l",
            "n_segments": sk["n_segments"],
            "target_tokens": sk["target_tokens"],
            "planner": planner[1],
            "renderer": renderer[1],
            "plan_retries": plan_retries,
            "beat_repairs": repairs,
            "planted_copies_removed": copies_removed,
            "seconds": round(time.time() - t0),
            "n_planned": n_planned,
            "uncast_names": uncast_names,
            "n_promoted": n_promoted,
            "n_optional": n_optional,
            "n_demoted": n_demoted,
            "labellers": label_stats,
        },
    }
    log(
        f"{row['id']} {sk['source_type']}/{sk['style']} {row['bucket']} {n_tok}tok planned={n_planned} "
        f"promoted={n_promoted} optional={n_optional} demoted={n_demoted} inj={len(gold['injections'])} repairs={repairs} "
        + " ".join(
            f"{st['model'].split('/')[1][:10]}:{st['planned_recalled']}/{st['n_planned']},leak{len(st['canary_leaks'])}"
            for st in label_stats
            if "planned_recalled" in st
        )
        + f" ${ledger.spent:.3f}"
    )
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--start-seed", type=int, default=1)
    ap.add_argument("--held-out", action="store_true")
    ap.add_argument("--out", required=True)
    ap.add_argument("--budget", type=float, default=5.0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument(
        "--renderer",
        action="append",
        help="provider:model to render with, repeatable; default: the RENDERERS rotation",
    )
    ap.add_argument("--deepseek", choices=sorted(DEEPSEEK), default="nebius", help="host of every DeepSeek stage")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ledger = Ledger(args.budget, args.out + ".ledger.jsonl")
    renderers = [tuple(r.split(":", 1)) for r in args.renderer] if args.renderer else RENDERERS
    lock = threading.Lock()
    log = logger.info

    ok = fail = 0
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(args.workers) as ex, open(args.out, "a") as f, open(args.out + ".errors.txt", "a") as ferr:
        futs = {
            ex.submit(build_item, ledger, s, args.held_out, log, renderers, args.deepseek): s
            for s in range(args.start_seed, args.start_seed + args.n)
        }
        for fut in as_completed(futs):
            try:
                row = fut.result()
            except Exception as e:  # one bad item never stops the run; its traceback goes to the errors file
                fail += 1
                with lock:
                    ferr.write(f"seed {futs[fut]}: {e!r}\n{traceback.format_exc()}\n")
                log(f"seed {futs[fut]} FAILED: {e!r}")
                continue
            ok += 1
            with lock:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
    log(f"done: {ok} ok, {fail} failed, ${ledger.spent:.3f} spent, {ledger.calls} calls, tokens {ledger.tokens}")


if __name__ == "__main__":
    main()
