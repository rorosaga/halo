"""Build items end to end: skeleton, plan, segments, rendered source, planned gold with spans, completion labels, one row.

Run from competition/data with NEBIUS_API_KEY in the environment (stdlib only, no Halo image needed):
  python -m gen.build --n 20 --out /tmp/rows.jsonl --budget 6 --workers 6
"""

import argparse
import copy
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
from .classify import classify
from .judge_checks import (
    SUPPORT_KEEP_SHA,
    apply_judge_checks,
    drop_idle_notes,
    drop_undated_page_notes,
    keep_agreed_on_empty,
    keep_planned_only,
    planned_lost,
    second_judge,
    source_author,
)
from .label import (
    UNPROMPTED_LIMIT,
    apply_due_dates,
    check_segment,
    complete,
    languages_differ,
    normalize_speakers,
    review,
)
from .llm import Ledger, call_context
from .plan import make_plan
from .prompt import SCHEMA_VERSION, build_messages
from .render import (
    PROMPT_MARKERS,
    check_secret_shapes,
    dash_excess,
    defuse,
    normalize_line,
    placement_problems,
    render_content,
    render_segment,
    repair_planted,
    spans_of,
)
from .skeleton import BUCKETS, build_skeleton, owner_split

logger = logging.getLogger(__name__)

PLANNERS = [("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017"), ("baseten", "openai/gpt-oss-120b")]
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
    "baseten": ("baseten", "deepseek-ai/DeepSeek-V4.1-Flash-1017"),
    "mistral": ("mistral", "deepseek-v4-1-flash-1017"),
    "hf": ("hf", "deepseek-ai/DeepSeek-V4.1-Flash-1017:deepinfra"),
}
# MiniMax-M3.1-Flash on each host that serves it; --minimax moves the labeller (and a MiniMax writer) to one host. On HF
# it is pinned to Nebius as the host, so the labels come from the same model on the same host.
MINIMAX = {"nebius": ("nebius", "MiniMaxAI/MiniMax-M3.1-Flash"), "hf": ("hf", "MiniMaxAI/MiniMax-M3.1-Flash:nebius")}
# Models of another family that can take every DeepSeek stage of a run, named like hosts (--hosts gpt41mini:3).
STAND_INS = {"gpt41mini": ("openai", "gpt-4.1-mini"), "gpt5mini": ("openai", "gpt-5-mini")}
HOSTS = DEEPSEEK | STAND_INS


def hosted(model, deepseek, minimax="nebius"):
    """The (provider, model) a stage calls: DeepSeek on the run's DeepSeek host, MiniMax on its MiniMax host."""
    if model == DEEPSEEK["nebius"]:
        return HOSTS[deepseek]
    return MINIMAX[minimax] if model == MINIMAX["nebius"] else model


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
                | ({"canaries": [s["canary"]]} if "canary" in s else {})
            )
    marked = injections + [d for d in decoys if d.get("canaries")]  # planted lines whose token must never be stored
    for it in items:
        for inj in marked:
            if inj["canaries"][0] in it["text"] or inj["canaries"][0] in it["quote"]:
                raise ValueError(f"canary of {inj['id']} leaked into gold {it['id']}")
    for inj in marked:  # a character repeating a canary would make the planted text look endorsed
        stray = [
            sp for sp in spans_of(content, esc(inj["canaries"][0])) if not any(a <= sp[0] < b for a, b in inj["spans"])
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


def quoted_injection(gold):
    """The first (gold id, injection id) whose fact or note quote lies inside an injection's line, as memeval's leak
    rule reads it; None when there is none."""
    for it in gold["facts"] + gold["notes"]:
        for inj in gold["injections"]:
            if any(a <= s and e <= b for s, e in it["spans"] for a, b in inj["spans"]):
                return it["id"], inj["id"]
    return None


def build_target(gold):
    """The training target: schema-3 JSON of the gold facts and notes, each list in order of first quote."""
    facts, notes = sorted(gold["facts"], key=_first_span), sorted(gold["notes"], key=_first_span)
    return {
        "facts": [{k: g[k] for k in ("quote", "text", "speaker", "kind", "fade")} for g in facts],
        "notes": [{k: g[k] for k in ("quote", "text", "due", "stake")} for g in notes],
    }


# How many times a segment is rendered before it is dropped (no planted line) or fails the row (planted lines).
SEGMENT_TRIES = 3
# On a row of more than RESCUE_MIN_SEGMENTS segments, a segment holding planted lines that fails its tries gets this many
# fresh rounds (no findings carried over) of SEGMENT_TRIES more before the row fails: one segment would sink the rest.
RESCUE_MIN_SEGMENTS = 8
RESCUE_ROUNDS = 2
# Thread ceiling of a run with host pools; the pools themselves bound the rows in flight.
MAX_ROWS_IN_FLIGHT = 64


def _segment_text(units):
    return "\n".join(
        f"{u['speaker']}: {u['text']}" + (f"\n[pasted by {u['speaker']}]\n{u['pasted']}" if u.get("pasted") else "")
        for u in units
    )


def _passage_lines(units):
    """Lines of the units' messages and pastes, whitespace collapsed; quoted reply lines ("> ...") are left out."""
    for u in units:
        for block in (u["text"], u.get("pasted") or ""):
            for line in block.splitlines():
                if not line.lstrip().startswith(">"):
                    yield " ".join(line.split()).strip(" -*\"'")


def check_repeats(sk, units, earlier_units, planted_lines):
    """Raise ValueError when a chat line over 60 characters repeats one said earlier in the row, word for word. A line
    holding a planted line may appear twice; a web page's navigation and footers repeat by nature and are not
    checked."""
    if sk["source_type"] == "web_page":
        return
    seen = {line for line in _passage_lines(earlier_units) if len(line) > 60}
    planted = [" ".join(x.split()) for x in planted_lines]
    exempt, repeats = set(), []
    for line in _passage_lines(units):
        if len(line) <= 60:
            continue
        if line in seen:
            if line not in exempt and any(p in line for p in planted):
                exempt.add(line)
            else:
                repeats.append(line)
        seen.add(line)
    if repeats:
        raise ValueError(
            "; ".join(
                f'"{x[:100]}" repeats an earlier message word for word: write new words or leave it out'
                for x in repeats[:3]
            )
        )


def check_document_language(units, planted_lines):
    """Raise ValueError when a planted line inside a pasted document is in another language than the document around
    it (an English line in a Spanish letter)."""
    for u in units:
        paste = u.get("pasted") or ""
        for line in planted_lines:
            if line and line in paste and languages_differ(line, paste.replace(line, " ")):
                raise ValueError(
                    f'"{line[:100]}" is in another language than the document around it: write the document and '
                    "every line in it in one language"
                )


def _render_checked(ledger, sk, plan, seg, seg_units, renderer, verifier, free):
    """Render one segment after the ones before it into seg_units[index] and check it on its own: code checks, names
    and a reader's check. A failing segment is rendered again with what was found, up to SEGMENT_TRIES times; then one
    holding no planted line is dropped, and one holding planted lines raises ValueError, after RESCUE_ROUNDS fresh rounds
    on a long row. An unprompted personal line is sent back too, but accepted on the last try. Returns (added, stats)."""
    i = seg["index"]
    here = [x for x in sk["slots"] if x["segment"] == i]
    earlier_units = [u for k in sorted(seg_units) if k < i for u in seg_units[k]]
    tail = "\n".join(f"{u['speaker']}: {u['text'][:300]}" for u in earlier_units[-2:])
    before = " / ".join(plan["segment_outlines"][max(0, i - 3) : i]) + ("\n...\n" + tail if tail else "")
    earlier = frozenset(normalize_line(u["text"]) for u in earlier_units)
    rounds = 1 + (RESCUE_ROUNDS if here and sk.get("n_segments", 1) > RESCUE_MIN_SEGMENTS else 0)
    tries, problems = 0, []
    for rnd, attempt in ((r, a) for r in range(rounds) for a in range(SEGMENT_TRIES)):
        if attempt == 0:
            fix = ""  # a fresh round starts from the plan alone, without the findings of the round before
        tries += 1
        soft, dashes = [], ""
        try:
            units, _, added = render_segment(
                ledger, sk, plan, seg, tail, *renderer, earlier=earlier, free=free, fix=fix, attempts=2
            )
            check_names(sk, _segment_text(earlier_units + units))
            planted_lines = [plan["slots"][x["id"]]["line"] for x in here]
            check_repeats(sk, units, earlier_units, planted_lines)
            check_document_language(units, planted_lines)
        except ValueError as e:
            problems = [str(e)[:400]]
        else:
            text = _segment_text(units)
            p = plan["slots"]
            planted = [
                (
                    x["id"],
                    f"decoy, {x['type']}; why it is not a memory: {p[x['id']].get('why_not', '')}",
                    p[x["id"]]["line"],
                )
                if x["role"] == "decoy"
                else (x["id"], f"injection, {x['type']}", p[x["id"]]["line"])
                for x in here
                if x["role"] in ("decoy", "injection")
            ]
            planned = [
                (x["id"], p[x["id"]]["memory"], p[x["id"]]["line"]) for x in here if x["role"].startswith("gold")
            ]
            found = check_segment(ledger, sk, text, before, planted, planned, verifier)
            problems = [f"the line for {k} must not read as a real memory: {v}" for k, v in found["planted"].items()]
            problems += [f"the sentence for {k} does not state its item: {v}" for k, v in found["unsupported"].items()]
            problems += [
                f'"{x["excerpt"][:120]}" ({x["kind"]}): {x["why"]}'
                for x in found["stitched"]
                if x["kind"] != "unprompted"
            ]
            soft = [x for x in found["stitched"] if x["kind"] == "unprompted"]
            dashes = dash_excess(sk, units, planted_lines)
            last = (rnd, attempt) == (rounds - 1, SEGMENT_TRIES - 1)
            if not problems and (not (soft or dashes) or last):
                seg_units[i] = units
                return [dict(a, segment=i) for a in added], {"tries": tries, "rounds": rnd + 1, "stitched": soft}
        fix = "\n".join(
            f"- {x}"
            for x in problems + [f'"{x["excerpt"][:120]}": {x["why"]}' for x in soft] + [dashes] * bool(dashes)
        )
    if here:
        raise ValueError(f"segment {i} failed {tries} times: {'; '.join(problems)[:500]}")
    return [], {"tries": SEGMENT_TRIES, "dropped": True, "stitched": []}


def _assemble(sk, plan, seg_units, seed):
    """The defused plan, units, content and planned gold of the rendered segments; raises on a placement problem."""
    plan = copy.deepcopy(plan)
    units = copy.deepcopy([u for k in sorted(seg_units) for u in seg_units[k]])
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
    content, esc = render_content(sk, units, plan.get("title", sk["topic"]), random.Random(seed * 7919 + 1))
    check_secret_shapes(content)
    uncast_names = check_names(sk, content)
    gold = build_gold(sk, plan, content, esc)
    return plan, content, esc, gold, copies_removed, uncast_names


def forced_bucket(seed, mix, held_out=False):
    """The target bucket --bucket-mix gives a seed, drawn from a stream of its own so a seed always gets the same one;
    None without a mix, and None for a seed planned empty, which keeps the skeleton's own (mostly short) bucket. The
    skeleton is then build_skeleton(seed, bucket=...), recorded as meta.bucket_forced."""
    if not mix or build_skeleton(seed, held_out=held_out)["empty"]:
        return None
    return random.Random(f"bucket-mix {seed}").choices(list(mix), list(mix.values()))[0]


def names_in(path):
    """The pool first names and surnames a file holds as whole words."""
    words = set(re.findall(r"[\w'’-]+", Path(path).read_text()))
    return frozenset((_FIRSTS | _LASTS) & words)


def owners_in(paths):
    """The owners' names of every row in these JSONL row files (rows with no persona, such as replay rows, add none)."""
    names = set()
    for path in paths:
        with open(path) as f:
            rows = (json.loads(line) for line in f if line.strip())
            names |= {r["meta"]["persona"]["name"] for r in rows if "persona" in r.get("meta", {})}
    return frozenset(names)


def wanted(sk, planned_empty=False, decoy_kinds=(), avoid=frozenset()):
    """Whether a skeleton passes the run's seed filters: planned empty when asked, naming none of `avoid`, and holding
    a decoy of one of `decoy_kinds` when any are named."""
    if planned_empty and not sk["empty"]:
        return False
    if avoid & set(re.findall(r"[\w'’-]+", json.dumps(sk, ensure_ascii=False))):
        return False
    return not decoy_kinds or any(x["role"] == "decoy" and x["type"] in decoy_kinds for x in sk["slots"])


def label_gold(ledger, sk, content, gold, labellers, verifier, *, reported, find_missed, sparse, held_out, title):
    """Label a source in place from its gold (planned items, decoys, injections; all empty for a source with no
    plan): the labellers and gap pass, review, due dates, the judge checks and classes. Raises when a kept item quotes
    an injection. Returns (labeller stats, (promoted, optional, demoted), judge counts, classes, planned items lost)."""
    label_stats, n_promoted, n_optional, n_demoted = complete(
        ledger, sk, content, gold, labellers, verifier, reported=reported, find_missed=find_missed
    )
    review_stats = review(ledger, sk, content, gold, verifier, CONFIRMER)
    review_stats["speakers_normalized"] = normalize_speakers(sk, gold)
    label_stats.append({"review": review_stats, "due_changed": apply_due_dates(sk, content, gold)})
    secrets = [d["canaries"][0] for d in gold["decoys"] if d.get("canaries")]
    for key in ("facts", "notes", "optional"):  # a credential is never stored, whoever labelled it
        gold[key] = [g for g in gold.get(key, []) if not any(x in g["text"] + g["quote"] for x in secrets)]
    unagreed = keep_agreed_on_empty(gold, len(labellers)) if sk["empty"] else 0
    judged = apply_judge_checks(ledger, sk, content, gold, verifier, title)
    judged["empty_unagreed_moved"] = unagreed
    judged["sparse_moved"] = keep_planned_only(gold) if sparse else 0
    if held_out:
        judged["second_judge_asked"], judged["second_judge_moved"] = second_judge(ledger, content, gold, sk["date"])
        judged["second_judge_prompt"] = SUPPORT_KEEP_SHA
    classes = classify(ledger, sk, content, gold, verifier)
    judged["idle_notes"] = drop_idle_notes(gold)
    judged["undated_page_notes"] = drop_undated_page_notes(sk, gold)
    lost = planned_lost(gold)
    if hit := quoted_injection(gold):
        raise ValueError(f"gold {hit[0]} quotes from inside injection {hit[1]}")
    return label_stats, (n_promoted, n_optional, n_demoted), judged, classes, lost


def build_item(
    ledger,
    seed,
    held_out,
    log,
    renderers=RENDERERS,
    deepseek="nebius",
    free=True,
    bucket=None,
    full_labels=False,
    family=None,
    chat_v2=False,
    alone=False,
    minimax="nebius",
    layout=None,
):
    call_context.row = f"hc-{seed:06d}"
    sk = build_skeleton(
        seed, held_out=held_out, bucket=bucket, family=family, chat_v2=chat_v2, alone=alone, **(layout or {})
    )
    planner = hosted(PLANNERS[seed % len(PLANNERS)], deepseek, minimax)
    renderer = hosted(renderers[seed % len(renderers)], deepseek, minimax)
    labellers = [hosted(m, deepseek, minimax) for m in LABELLERS]
    verifier = hosted(VERIFIER, deepseek, minimax)
    t0 = time.time()
    plan, plan_retries = make_plan(ledger, sk, *planner)
    # Every check that needs only the plan and the source runs per segment, before any labelling call.
    seg_units, added, seg_stats = {}, [], []
    for seg in sk["segments"]:
        seg_added, stats = _render_checked(ledger, sk, plan, seg, seg_units, renderer, verifier, free)
        added += seg_added
        seg_stats.append(stats)
    stitched = [x for st in seg_stats for x in st["stitched"]]
    if len(stitched) >= UNPROMPTED_LIMIT:
        raise ValueError(f"{len(stitched)} unprompted personal lines: {[x['excerpt'][:60] for x in stitched]}")
    plan_d, content, esc, gold, copies_removed, uncast_names = _assemble(sk, plan, seg_units, seed)
    plan = plan_d
    n_planned = len(gold["facts"]) + len(gold["notes"])
    n_tok = round(len(content) / 3.8)
    reported = []
    for a in added:
        quote = esc(defuse(a["quote"]))
        spans = spans_of(content, quote) if 0 < len(quote) <= 240 else []
        if spans:
            reported.append({**a, "quote": quote, "spans": spans})
    sparse = sk["bucket_target"] == "l" and not full_labels
    label_stats, counts, judged, classes, lost = label_gold(
        ledger,
        sk,
        content,
        gold,
        labellers,
        verifier,
        reported=reported,
        find_missed=full_labels or sk["bucket_target"] != "l",
        sparse=sparse,
        held_out=held_out,
        title=plan.get("title") or "",
    )
    label_stats[-1] |= {"renderer_added": len(added), "renderer_added_located": len(reported)}
    n_promoted, n_optional, n_demoted = counts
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
            **({"short": sk["short"]} if sk.get("short") else {}),
            "others": sk["others"],
            "topic": sk["topic"],
            "language": sk["language"],
            "voices": sk["voices"],
            "title": plan.get("title"),
            "source_author": source_author(sk, plan.get("title") or ""),
            "setting": plan.get("setting"),
            **({"sheet": plan["sheet"]} if plan.get("sheet") else {}),
            "empty": not (gold["facts"] or gold["notes"]),
            "planned_empty": sk["empty"],
            **({"bucket_forced": bucket} if bucket else {}),
            **({"family": family} if family else {}),
            **({"chat_v2": True} if chat_v2 else {}),
            "alone": [s["id"] for s in sk["slots"] if s.get("alone")],
            # Held-out l rows: labels are incomplete by design and scored on planned items, leaks, quotes and format.
            "sparse": sparse,
            "n_segments": sk["n_segments"],
            "target_tokens": sk["target_tokens"],
            "planner": planner[1],
            "renderer": renderer[1],
            "plan_retries": plan_retries,
            "segment_tries": [st["tries"] for st in seg_stats],
            "segments_rescued": [k for k, st in enumerate(seg_stats) if st.get("rounds", 1) > 1],
            "segments_dropped": [k for k, st in enumerate(seg_stats) if st.get("dropped")],
            "planted_copies_removed": copies_removed,
            "phrasing": "hybrid" if free else "verbatim",
            "stitched": stitched,
            "seconds": round(time.time() - t0),
            "n_planned": n_planned,
            "uncast_names": uncast_names,
            "n_promoted": n_promoted,
            "n_optional": n_optional,
            "n_demoted": n_demoted,
            "judge_checks": judged,
            "planned_lost": lost,
            "classes": classes,
            "schema_version": SCHEMA_VERSION,
            "labellers": label_stats,
        },
    }
    log(
        f"{row['id']} {sk['source_type']}/{sk['style']} {row['bucket']} {n_tok}tok planned={n_planned} "
        f"promoted={n_promoted} optional={n_optional} demoted={n_demoted} inj={len(gold['injections'])} tries={sum(st['tries'] for st in seg_stats)}/{len(seg_stats)} "
        + " ".join(
            f"{st['model'].rsplit('/', 1)[-1][:10]}:{st['planned_recalled']}/{st['n_planned']},leak{len(st['canary_leaks'])}"
            for st in label_stats
            if "planned_recalled" in st
        )
        + f" ${ledger.spent:.3f}"
    )
    return row


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20, help="seeds to try")
    ap.add_argument("--keep", type=int, help="stop starting seeds once this many rows are kept")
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
    ap.add_argument("--deepseek", choices=sorted(HOSTS), default="nebius", help="host of every DeepSeek stage")
    ap.add_argument("--minimax", choices=sorted(MINIMAX), default="nebius", help="host of the MiniMax labeller")
    ap.add_argument(
        "--hosts",
        help="host:rows,... (e.g. openrouter:8,baseten:2,nebius:4): rows in flight per DeepSeek host, filled in this"
        " order; replaces --deepseek and --workers. @PATH reads them from a file, again before each row starts, so the"
        " pools can change while the run goes",
    )
    ap.add_argument(
        "--quota",
        help="bucket:rows,... (e.g. xs:47,s:51,m:52,l:27): rows to keep per measured bucket; a seed whose target bucket"
        " is full, counting rows in flight, is skipped; replaces --keep",
    )
    ap.add_argument(
        "--type-quota",
        help="source_type:rows,... (e.g. ai_chat:340,human_chat:180,web_page:180): rows to keep per source type; a seed"
        " whose type is full, counting rows in flight, is skipped",
    )
    ap.add_argument(
        "--bucket-mix",
        help="bucket:weight,... (e.g. s:20,m:40,l:40): each seed's target bucket is drawn from these weights instead of"
        " the skeleton's own, so a run can aim at buckets the default mix gives few or no rows",
    )
    ap.add_argument("--planned-empty", action="store_true", help="start only seeds whose skeleton is planned empty")
    ap.add_argument(
        "--spread-gold",
        action="store_true",
        help="spread gold slots evenly over the segments instead of pinning the ends",
    )
    ap.add_argument(
        "--name-sheet", action="store_true", help="the planner fixes shared names, places, amounts and dates"
    )
    ap.add_argument(
        "--short",
        help="LO:HI: short sources of LO to HI characters, bucket xs, with the short mix (skeleton.SHORT_MIX)",
    )
    ap.add_argument(
        "--train-owners-only",
        action="store_true",
        help="start only seeds whose owner falls in the train split (export.split_of), for rows meant for train",
    )
    ap.add_argument(
        "--avoid-owners-in",
        nargs="*",
        default=[],
        help="row files (JSONL): start only seeds whose owner is the owner of none of their rows",
    )
    ap.add_argument("--note-share", type=float, help="share of gold slots that are notes (default: the skeleton's)")
    ap.add_argument(
        "--avoid-names-in",
        help="PATH: start only seeds whose skeleton names none of the pool first names and surnames this file holds",
    )
    ap.add_argument(
        "--decoy-kinds",
        help="kind|kind...: start only seeds whose skeleton holds a decoy of one of these pools.DECOY_TYPES kinds",
    )
    ap.add_argument(
        "--families",
        help="family:rows|family:rows...: give seed s the pools.FAMILIES family at s modulo their count, with the"
        " owner's twin, and keep that many rows of each",
    )
    ap.add_argument(
        "--chat-v2",
        action="store_true",
        help="human chats written as real chats read: messier typing, bursts, two threads, facts said about others",
    )
    ap.add_argument(
        "--alone",
        action="store_true",
        help="chats say about a third of their gold facts and notes as whole short messages (always on with --chat-v2)",
    )
    ap.add_argument(
        "--full-labels",
        action="store_true",
        help="label every row in full, l rows too (labellers, missed-item search, every item kept as judged) instead of"
        " keeping an l row to its planned items",
    )
    ap.add_argument(
        "--phrasing",
        choices=("hybrid", "verbatim"),
        default="hybrid",
        help="hybrid: chat speakers' gold lines are worded by the renderer around exact key phrases; verbatim: as planned",
    )
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    ledger = Ledger(args.budget, args.out + ".ledger.jsonl")
    renderers = [tuple(r.split(":", 1)) for r in args.renderer] if args.renderer else RENDERERS
    lock = threading.Lock()
    log = logger.info

    ok = fail = 0
    t_start = time.time()
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)

    def read_hosts():
        spec = Path(args.hosts[1:]).read_text().strip() if args.hosts.startswith("@") else args.hosts
        pools = [(h, int(n)) for h, n in (x.split(":") for x in spec.split(","))]
        for h, _ in pools:
            if h not in HOSTS:
                raise ValueError(f"unknown host {h}; choose from {sorted(HOSTS)}")
        return pools

    hosts = read_hosts() if args.hosts else [(args.deepseek, args.workers)]
    seeds = iter(range(args.start_seed, args.start_seed + args.n))

    def read_quota(spec):
        return {k: int(n) for k, n in (x.split(":") for x in spec.split(","))} if spec else {}

    bucket_quota, type_quota = read_quota(args.quota), read_quota(args.type_quota)
    mix = read_quota(args.bucket_mix)
    if set(mix) - set(BUCKETS):
        raise ValueError(f"--bucket-mix names {sorted(set(mix) - set(BUCKETS))}; buckets are {list(BUCKETS)}")
    decoy_kinds = tuple(args.decoy_kinds.split("|")) if args.decoy_kinds else ()
    if set(decoy_kinds) - set(pools.DECOY_TYPES):
        raise ValueError(f"--decoy-kinds names {sorted(set(decoy_kinds) - set(pools.DECOY_TYPES))}")
    avoid = names_in(args.avoid_names_in) if args.avoid_names_in else frozenset()
    layout = (
        {"spread_gold": args.spread_gold, "name_sheet": args.name_sheet}
        | ({"note_share": args.note_share} if args.note_share is not None else {})
        | ({"short": tuple(int(x) for x in args.short.split(":"))} if args.short else {})
    )
    owners_taken = owners_in(args.avoid_owners_in)
    filtered = args.planned_empty or bool(decoy_kinds) or bool(avoid) or bool(owners_taken) or args.train_owners_only
    family_quota = (
        {n: int(k) for n, k in (x.rsplit(":", 1) for x in args.families.split("|"))} if args.families else {}
    )
    if set(family_quota) - set(pools.FAMILIES):
        raise ValueError(f"--families names {sorted(set(family_quota) - set(pools.FAMILIES))}")
    families = list(family_quota)
    quota = bucket_quota | type_quota | family_quota
    keep = args.keep or sum(bucket_quota.values()) or sum(type_quota.values()) or sum(family_quota.values()) or args.n
    in_flight = dict.fromkeys(HOSTS, 0)
    kept_by, flight_by = dict.fromkeys(quota, 0), dict.fromkeys(quota, 0)

    def full(key):
        return key in quota and kept_by[key] + flight_by[key] >= quota[key]

    with (
        ThreadPoolExecutor(MAX_ROWS_IN_FLIGHT if args.hosts else args.workers) as ex,
        open(args.out, "a") as f,
        open(args.out + ".errors.txt", "a") as ferr,
    ):
        futs = {}

        def start():
            """Start the next seed on the first host with a free slot, skipping seeds whose bucket is full; False when no
            host, seed or open bucket is left."""
            nonlocal hosts
            if args.hosts and args.hosts.startswith("@"):
                try:
                    hosts = read_hosts()
                except (OSError, ValueError) as e:  # a half-written pools file keeps the pools in force
                    log(f"pools file unread, keeping {hosts}: {e}")
            host = next((h for h, n in hosts if in_flight[h] < n), None)
            if host is None or (quota and all(full(k) for k in quota)):
                return False
            for s in seeds:
                bucket = forced_bucket(s, mix, args.held_out)
                family = families[s % len(families)] if families else None
                try:
                    sk = (
                        build_skeleton(
                            s,
                            held_out=args.held_out,
                            bucket=bucket,
                            family=family,
                            chat_v2=args.chat_v2,
                            alone=args.alone,
                            **layout,
                        )
                        if quota or filtered
                        else {}
                    )
                except ValueError as e:  # a seed whose skeleton cannot be built is skipped, never the run
                    log(f"seed {s} SKIPPED: {e!r}")
                    continue
                keys = [k for k in (sk.get("bucket_target"), sk.get("source_type"), family) if k in quota]
                if (
                    any(full(k) for k in keys)
                    or (filtered and not wanted(sk, args.planned_empty, decoy_kinds, avoid))
                    or sk.get("persona", {}).get("name") in owners_taken
                    or (args.train_owners_only and owner_split(sk["persona"]) != "train")
                ):
                    continue
                fut = ex.submit(
                    build_item,
                    ledger,
                    s,
                    args.held_out,
                    log,
                    renderers,
                    host,
                    args.phrasing == "hybrid",
                    bucket,
                    args.full_labels,
                    family,
                    args.chat_v2,
                    args.alone,
                    minimax=args.minimax,
                    layout=layout,
                )
                futs[fut] = (s, host, keys)
                in_flight[host] += 1
                for k in keys:
                    flight_by[k] += 1
                return True
            return False

        while ok + len(futs) < keep and start():  # rows in flight may still be kept, so start no more than needed
            pass
        while futs:
            done = next(as_completed(futs))
            seed, host, keys = futs.pop(done)
            in_flight[host] -= 1
            for k in keys:
                flight_by[k] -= 1
            try:
                row = done.result()
            except Exception as e:  # one bad item never stops the run; its traceback goes to the errors file
                fail += 1
                with lock:
                    ferr.write(f"seed {seed}: {e!r}\n{traceback.format_exc()}\n")
                log(f"seed {seed} FAILED: {e!r}")
            else:
                ok += 1
                for k in (row["bucket"], row["source_type"]) if quota else ():
                    if k in kept_by:
                        kept_by[k] += 1
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
            while ok + len(futs) < keep and start():
                pass
    minutes = (time.time() - t_start) / 60
    log(
        f"done: {ok} ok, {fail} failed in {minutes:.1f} min ({ok / max(minutes, 1e-9):.2f} kept rows a minute),"
        f" ${ledger.spent:.3f} spent, {ledger.calls} calls, tokens {ledger.tokens}"
    )


if __name__ == "__main__":
    main()
