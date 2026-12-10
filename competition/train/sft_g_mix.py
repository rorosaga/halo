"""Mix candidate G's SFT: R2E2 (or S) continued on extraction, Ask-loop, picker and general rows, seeded, so the same
inputs give the same files.

Sources, each drawn to its count in ROWS:
- extraction: schema-v3 rows of the final export (halo-data), up to sft_mix.MAX_WHOLE_TOKENS each, with full labels,
  written by DeepSeek. Drawn by sft_mix.memory_key strata, keeping the export's share of empty targets, with at least
  --human_share of the other rows' tokens in human chats. A row whose target holds a sentence planned by
  openai/gpt-oss-120b (open weights, Apache-2.0) is left out unless --gpt_oss_plans is given.
- short: the short rows that pass the same test; the extraction draw fills what they leave of SHORT_WANTED.
- ask: Ask-loop rows on the synthetic dialog banks, whole traces.
- timeline: the new date and counting Ask rows (gen/ask_timeline.py), whole traces.
  Of both, REFUSALS refusal traces of each length and the answered ones that keep NULL_SHARE there, so the length of a
  trace says nothing about how it ends.
- picker: rows whose answer is built by code or by DeepSeek (sft_realwork_mix.DEFAULT_REPLAY).
- general: the base model's own replies, only those whose assistant text is at most --general_chars characters.

Banned: Sleep rows, LongMemEval and LoCoMo. An Ask file's rows name their bank in `data`; "lme" rows are left out, and
any name this script does not know stops the build. --remove names rows (ids of OUT/train.jsonl) that
competition/eval/overlap_check.py found to touch a benchmark: they leave before the draw, so the counts hold.

Writes OUT/train.jsonl and OUT/eval.jsonl ({id, source, family, prompt, tools}), OUT/mix.json (counts, tokens, null
shares, provenance, sha256 prefixes) and, with --dataset DIR, the save_to_disk folder `hf_jobs.sh data DIR NAME` takes.

usage (from the repository root):
  uv run --no-project --with "transformers~=5.24.0" --with jinja2 --with tokenizers --with datasets==5.0.1 \\
    python competition/train/sft_g_mix.py OUT --export EXPORT_DIR --short SHORT.jsonl --ask ASK_ROWS.jsonl \\
      --timeline TIMELINE_ROWS.jsonl --picker PICKER_TRAIN.jsonl --tokenizer tokenizer.json \\
      [--remove IDS.txt] [--dataset DIR]
"""

import argparse
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sft_mix import MAX_WHOLE_TOKENS, draw_with_share, memory_key, stratified  # noqa: E402
from sft_realwork_mix import (  # noqa: E402
    DEFAULT_REPLAY,
    PROVENANCE,
    ask_row,
    counter,
    dedupe,
    family_of,
    hold_out,
    read,
    replay_pool,
    replay_row,
    sha12,
    write,
)

SHORT_WANTED = 200
ROWS = {"extraction": 1400, "ask": 1500, "timeline": 700, "picker": 900, "general": 600}  # and SHORT_WANTED
NULL_SHARE = 0.20  # of the Ask rows; the pool holds 42%, and a model trained on that refuses too much
REFUSALS = {  # steps of a trace: refusal traces, each with 4 answered ones; the dialog pool has no refusal of 2 steps
    "ask": {3: 14, 4: 22, 5: 22, 6: 10},
    "timeline": {2: 14, 3: 20, 4: 13},
}
HUMAN_SHARE = 0.42  # gives the extraction rows 38% of their tokens in human chats, as in the rows S trained on
DRAW_TRIES = 2000
GPT_OSS = "openai/gpt-oss-120b"
CHUNK_SUFFIX = re.compile(r"-c\d+$")  # a long source's chunk rows travel with it, as in sft_dataset.py
SOURCES = ("extraction", "short", "ask", "timeline", "picker", "general")
EXTRACTION_PROVENANCE = {
    "input": "synthetic sources written by DeepSeek-V4.1-Flash (MIT)",
    "target_items": "found by two labellers, DeepSeek-V4.1-Flash (MIT) and MiniMax-M3.1-Flash (MiniMax Community Licence)",
    "target_text": "gpt-5-mini (OpenAI API, OpenAI Services Agreement) rewrote item texts from their quotes "
    "(gen/judge_checks.py ground()); item_texts_rewritten counts the rows, as submission.yaml discloses for S",
}
PLANNED = {
    False: "no target holds a sentence planned by openai/gpt-oss-120b",
    True: "openai/gpt-oss-120b (open weights, Apache-2.0) planned part of the sources, and its sentences are in targets",
}
PROVENANCE_OF = {
    "ask": "synthetic dialog banks (chat text by gpt-5-mini, OpenAI Services Agreement: input, not target, though a "
    "target may quote it); trajectories by DeepSeek-V4.1-Flash (MIT) or by code",
    "timeline": "banks planned by code, chats written by DeepSeek-V4.1-Flash (MIT), every search and answer by code",
    "picker": {f: PROVENANCE[f] for f in DEFAULT_REPLAY},
    "general": "the base model's own replies (Ministral-3-8B-Instruct, Apache-2.0)",
}


def extraction_fault(meta: dict, gpt_oss_plans: bool = False) -> str | None:
    """Why a row of the export may not train G, or None. A planned gold item starts from the planner's own sentence."""
    m = meta["meta"]
    origins = {item.get("source") for kind in ("facts", "notes") for item in meta["gold"].get(kind, [])}
    if "deepseek" not in m["renderer"].lower():
        return f"written by {m['renderer']}"
    if m.get("sparse"):
        return "sparse labels"
    planner = m["planner"].lower()
    if "planned" in origins and "deepseek" not in planner and not (gpt_oss_plans and planner == GPT_OSS):
        return f"target holds sentences of {m['planner']}"
    if origins - {"planned", "labellers"}:
        return f"target holds items from {sorted(origins - {'planned', 'labellers'})}"
    if meta.get("n_tokens_row", 0) > MAX_WHOLE_TOKENS:
        return f"over {MAX_WHOLE_TOKENS} tokens"
    return None


def memory_row(r: dict, source: str, family: str) -> dict:
    return {
        "id": f"{source}:{r['id']}",
        "source": source,
        "family": family,
        "group": f"{source}:{CHUNK_SUFFIX.sub('', r['id'])}",
        "weight": 1,
        "prompt": r["prompt"],
    }


def empty_target(row: dict) -> bool:
    return not any(json.loads(row["prompt"][-1]["content"]).values())


def draw_extraction(rows, meta, total: int, empty_share: float, human_share: float, seed: int) -> list[dict]:
    """`total` rows by memory_key strata: `empty_share` of them with an empty target, and at least `human_share` of the
    tokens of the rest in human chats."""
    empty, full = [r for r in rows if empty_target(r)], [r for r in rows if not empty_target(r)]
    n_empty = round(empty_share * total)
    return [
        *stratified(empty, lambda r: memory_key(meta[r["id"]]), n_empty, seed),
        *draw_with_share(full, meta, total - n_empty, seed, human_share),
    ]


def require_bank(rows: list[dict], bank: str, left_out: tuple[str, ...] = ()) -> list[dict]:
    """The rows on `bank`; stops on a row whose `data` is neither that nor one of `left_out`."""
    strange = sorted({str(r.get("data")) for r in rows} - {bank, *left_out})
    if strange:
        sys.exit(f"Ask rows on {strange}: only {bank!r} may train G")
    return [r for r in rows if r["data"] == bank and r["task"] == "ask_loop"]


def without_twins(rows: list[dict]) -> list[dict]:
    """The rows without any trace that repeats a step of an earlier one, word for word, by trace id."""
    traces = defaultdict(list)
    for r in rows:
        traces[r["trace_id"]].append(json.dumps(r["messages"], ensure_ascii=False, sort_keys=True))
    seen, kept = set(), set()
    for t in sorted(traces):
        if seen.isdisjoint(traces[t]):
            kept.add(t)
            seen.update(traces[t])
    return [r for r in rows if r["trace_id"] in kept]


def draw_traces(rows: list[dict], total: int, seed: str) -> list[dict]:
    """Whole traces, in a seeded order, that hold exactly `total` rows: a trace without its last step has no answer."""
    traces = defaultdict(list)
    for r in rows:
        traces[r["trace_id"]].append(r)
    rng, order = random.Random(seed), sorted(traces)
    for _ in range(DRAW_TRIES):
        rng.shuffle(order)
        got, n = [], 0
        for t in order:
            if n + len(traces[t]) <= total:
                got.append(t)
                n += len(traces[t])
        if n == total:
            return [r for t in sorted(got) for r in sorted(traces[t], key=lambda r: r["step"])]
    sys.exit(f"no set of whole traces holds exactly {total} of the {len(rows)} rows ({seed})")


def as_rows(rows: list[dict], source: str) -> list[dict]:
    return [
        {**ask_row(r), "id": f"{source}:{r['trace_id']}:s{r['step']}", "source": source, "weight": 1}
        | {"group": f"{source}:{r['bank_id'] if source == 'timeline' else r['question_id']}", "null": bool(r["null"])}
        for r in rows
    ]


def draw_ask(rows: list[dict], source: str, seed: int) -> list[dict]:
    """REFUSALS traces that end in a refusal, and as many answered ones per length as keep NULL_SHARE there."""
    length = Counter(r["trace_id"] for r in rows)
    got = []
    for steps, n in REFUSALS[source].items():
        for null, traces in ((True, n), (False, round(n * (1 - NULL_SHARE) / NULL_SHARE))):
            pool = [r for r in rows if length[r["trace_id"]] == steps and bool(r["null"]) is null]
            got += draw_traces(pool, steps * traces, f"{seed}/{source}/{steps}/{null}")
    return as_rows(got, source)


def null_by_steps(rows: list[dict]) -> dict[int, list[int]]:
    """{steps of a trace: [traces that end in a refusal, all traces]}."""
    traces = defaultdict(list)
    for r in rows:
        traces[r["id"].rsplit(":s", 1)[0]].append(r["null"])
    out = {}
    for nulls in traces.values():
        n = out.setdefault(len(nulls), [0, 0])
        n[0] += nulls[0]
        n[1] += 1
    return dict(sorted(out.items()))


def picker_null(row: dict) -> bool:
    return json.loads(row["prompt"][-1]["content"]).get("answer") is None


def reply_chars(row: dict) -> int:
    return sum(len(m.get("content") or "") for m in row["prompt"] if m["role"] == "assistant")


def general_row(r: dict) -> dict:
    return {
        "id": f"general:{r['id']}",
        "source": "general",
        "family": f"general/{r['family']}",
        "group": f"general:{r['id']}",
        "weight": 1,
        "prompt": r["prompt"],
        "tools": r["tools"],
    }


def describe(rows: list[dict], meta: dict) -> dict:
    """The extraction rows' human-chat share, by tokens and by characters, and their share of empty targets."""
    tokens, chars = Counter(), Counter()
    for r in rows:
        m = meta[r["id"].split(":", 1)[1]]
        tokens[m["source_type"]] += m["n_tokens_row"]
        chars[m["source_type"]] += sum(len(x["content"]) for x in r["prompt"])
    return {
        "human_chat_token_share": round(tokens["human_chat"] / sum(tokens.values()), 4),
        "human_chat_char_share": round(chars["human_chat"] / sum(chars.values()), 4),
        "empty_target_share": round(sum(map(empty_target, rows)) / len(rows), 4),
    }


def provenance(rows: list[dict], source: str, meta: dict, gpt_oss_plans: bool) -> dict:
    """Who wrote what in an extraction source, with the rows whose item texts gpt-5-mini rewrote, of those that have
    items. A chunk row's count is its whole source's: the build kept it per source."""
    got = [r for r in rows if r["source"] == source and not empty_target(r)]
    checks = [meta[r["id"].split(":", 1)[1]]["meta"].get("judge_checks") or {} for r in got]
    rewritten = sum(bool(c.get("texts_changed")) for c in checks)
    return {
        **EXTRACTION_PROVENANCE,
        "item_texts_rewritten": f"{rewritten} of {len(got)} rows with items",
        "planned_items": PLANNED[gpt_oss_plans],
    }


def check(rows: list[dict]) -> None:
    """Stops on a row of a source G does not train on, a wrong count or a null share that moved."""
    have = Counter(r["source"] for r in rows)
    if set(have) != set(SOURCES):
        sys.exit(f"sources {sorted(have)}, not {sorted(SOURCES)}")
    want = {**ROWS, "extraction": ROWS["extraction"] + SHORT_WANTED - have["short"], "short": have["short"]}
    if have["short"] > SHORT_WANTED or have != want:
        sys.exit(f"rows {dict(have)}, not {want}")
    for source in ("ask", "timeline"):
        share = sum(r["null"] for r in rows if r["source"] == source) / have[source]
        if abs(share - NULL_SHARE) > 0.001:
            sys.exit(f"{source}: null share {share:.3f}, not {NULL_SHARE}")
        for steps, (nulls, n) in null_by_steps([r for r in rows if r["source"] == source]).items():
            if abs(nulls / n - NULL_SHARE) > 0.001:
                sys.exit(f"{source}: {nulls} of the {n} traces of {steps} steps end in a refusal, not {NULL_SHARE}")


def build(args) -> dict:
    export = Path(args.export)
    removed = set(Path(args.remove).read_text(encoding="utf-8").split()) if args.remove else set()
    sft = read(export / "train.sft.jsonl")
    meta = {r["id"]: r for r in read(export / "train.jsonl")}
    memory = [r for r in sft if r.get("source") != "replay"]
    fitting = [r for r in memory if meta[r["id"]]["n_tokens_row"] <= MAX_WHOLE_TOKENS]
    empty_share = sum(map(empty_target, fitting)) / len(fitting)

    def fault(m):
        return extraction_fault(m, args.gpt_oss_plans)

    short_in = read(args.short)
    short_ids = {r["id"] for r in short_in}
    short_faults = Counter(fault(r) or "kept" for r in short_in)
    short = [memory_row(r, "short", "extraction/short") for r in short_in if fault(r) is None]
    short = [r for r in short if r["id"] not in removed][:SHORT_WANTED]

    faults = Counter(fault(meta[r["id"]]) or "kept" for r in memory if r["id"] not in short_ids)
    pool = [r for r in memory if r["id"] not in short_ids and fault(meta[r["id"]]) is None]
    pool = [r for r in pool if f"extraction:{r['id']}" not in removed]
    n_extraction = ROWS["extraction"] + SHORT_WANTED - len(short)
    extraction = [
        memory_row(r, "extraction", f"extraction/{meta[r['id']]['source_type']}/{meta[r['id']]['mode']}")
        for r in draw_extraction(pool, meta, n_extraction, empty_share, args.human_share, args.seed)
    ]

    def ask_pool(path, source, bank, left_out=()):
        rows = require_bank(read(path), bank, left_out)
        gone = {r["trace_id"] for r in rows if f"{source}:{r['trace_id']}:s{r['step']}" in removed}
        return without_twins([r for r in rows if r["trace_id"] not in gone])

    ask = draw_ask(ask_pool(args.ask, "ask", "dialog", ("lme",)), "ask", args.seed)
    timeline = draw_ask(ask_pool(args.timeline, "timeline", "timeline"), "timeline", args.seed)

    eligible = [
        r for r in replay_pool(read(args.picker), set(DEFAULT_REPLAY), None) if f"picker:{r['id']}" not in removed
    ]
    picked = stratified(eligible, lambda r: (family_of(r["id"]), picker_null(r)), ROWS["picker"], args.seed)
    picker = [
        {**replay_row(r), "id": f"picker:{r['id']}", "source": "picker", "group": f"picker:{r['id']}"} for r in picked
    ]
    for r in picker:
        r["null"] = picker_null(r)

    replies = [general_row(r) for r in sft if r.get("source") == "replay" and reply_chars(r) <= args.general_chars]
    replies, _ = dedupe([r for r in replies if r["id"] not in removed])  # the base gave some prompts the same reply
    general = stratified(replies, lambda r: r["family"], ROWS["general"], args.seed)

    rows, dupes = dedupe(extraction + short + ask + timeline + picker + general)
    if dupes:
        sys.exit(f"the same conversation twice: {dict(dupes)}")
    if args.tokenizer:
        count, _, _ = counter(args.tokenizer, args.chat_template)
        for r in rows:
            r["n_tokens"], r["n_target"], fault = count(r)
            if fault or r["n_tokens"] > args.max_length:
                sys.exit(f"{r['id']}: {fault or 'too long'}, {r['n_tokens']} tokens; name it in --remove")
    check(rows)

    train, held = hold_out(rows, args.eval_share, args.seed)
    random.Random(args.seed).shuffle(train)
    held = sorted(held, key=lambda r: r["id"])

    def public(r):
        return {k: r.get(k) for k in ("id", "source", "family", "prompt", "tools")}

    def tally(split):
        out = {}
        for source in SOURCES:
            got = [r for r in split if r["source"] == source]
            out[source] = {
                "rows": len(got),
                "tokens": sum(r.get("n_tokens", 0) for r in got),
                "target_tokens": sum(r.get("n_target", 0) for r in got),
            }
            if got and "null" in got[0]:
                out[source]["null_share"] = round(sum(r["null"] for r in got) / len(got), 4)
        return out

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    inputs = {
        "export/train.sft.jsonl": export / "train.sft.jsonl",
        "export/train.jsonl": export / "train.jsonl",
        "short": args.short,
        "ask": args.ask,
        "timeline": args.timeline,
        "picker": args.picker,
    }
    report = {
        "seed": args.seed,
        "inputs_sha256_12": {k: sha12(v) for k, v in inputs.items()},
        "rows": len(rows),
        "tokens": sum(r.get("n_tokens", 0) for r in rows),
        "by_source": tally(rows),
        "ask_null_share": NULL_SHARE,
        "train_rows": len(train),
        "train_tokens": sum(r.get("n_tokens", 0) for r in train),
        "train": tally(train),
        "eval_rows": len(held),
        "eval": tally(held),
        "families": dict(sorted(Counter(r["family"] for r in rows).items())),
        "extraction_pool": dict(sorted(faults.items())),
        "extraction_mix": describe([r for r in rows if r["source"] == "extraction"], meta),
        "null_by_steps": {s: null_by_steps([r for r in rows if r["source"] == s]) for s in REFUSALS},
        "short_pool": dict(sorted(short_faults.items())),
        "general_chars": args.general_chars,
        "removed_for_overlap": sorted(removed),
        "max_length": args.max_length if args.tokenizer else None,
        "gpt_oss_plans": args.gpt_oss_plans,
        "provenance": {
            "extraction": provenance(
                rows, "extraction", {**meta, **{r["id"]: r for r in short_in}}, args.gpt_oss_plans
            ),
            "short": provenance(rows, "short", {**meta, **{r["id"]: r for r in short_in}}, args.gpt_oss_plans),
            **PROVENANCE_OF,
        },
        "banned": "no Sleep rows, no LongMemEval, no LoCoMo (checked by competition/eval/overlap_check.py)",
        "sha256_12": {
            "train.jsonl": write(out / "train.jsonl", [public(r) for r in train]),
            "eval.jsonl": write(out / "eval.jsonl", [public(r) for r in held]),
        },
    }
    if args.dataset:
        from datasets import Dataset, DatasetDict  # noqa: PLC0415

        tr = Dataset.from_list([public(r) for r in train])
        ev = Dataset.from_list([public(r) for r in held], features=tr.features)
        DatasetDict({"train": tr, "test": ev}).save_to_disk(args.dataset)
    (out / "mix.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out")
    ap.add_argument("--export", required=True, help="halo-data's final export folder")
    ap.add_argument("--short", required=True)
    ap.add_argument("--ask", required=True, help="the real-work run's Ask rows (its LongMemEval rows are left out)")
    ap.add_argument("--timeline", required=True, help="gen/ask_timeline.py's timeline_rows.jsonl")
    ap.add_argument("--picker", required=True)
    ap.add_argument("--remove", help="file of row ids to leave out, one a line")
    ap.add_argument(
        "--human_share",
        type=float,
        default=HUMAN_SHARE,
        help="human chats' least share of the tokens of the extraction rows that have items",
    )
    ap.add_argument(
        "--gpt_oss_plans", action="store_true", help="also rows whose target holds gpt-oss-120b's sentences"
    )
    ap.add_argument("--general_chars", type=int, default=1200)
    ap.add_argument("--eval_share", type=float, default=0.02)
    ap.add_argument("--max_length", type=int, default=16384)
    ap.add_argument("--tokenizer", help="tokenizer.json: counts tokens and stops on a row over --max_length")
    ap.add_argument("--chat_template", default="competition/train/configs/ministral3-train.jinja")
    ap.add_argument("--dataset", help="also write the save_to_disk folder here")
    ap.add_argument("--seed", type=int, default=0)
    report = build(ap.parse_args())
    keys = ("rows", "tokens", "by_source", "train_rows", "train_tokens", "eval_rows", "extraction_pool", "short_pool")
    keys += ("extraction_mix", "null_by_steps", "provenance")
    sys.stdout.write(json.dumps({k: report[k] for k in keys}, indent=1) + "\n")


if __name__ == "__main__":
    main()
