"""Round-2 RL prompts (accept-rule-rl.md, note "one retry, round 2"): null twins and long-input extraction.

  twins  The rows `gen.picker_dialog twins` wrote, in the pool's layout (pool "picker_dialog_twin"), kept when they
         pass the pool's exclusion rule (build_rl_prompts.py --rl_rule) and fit in PICKER_MAX tokens.
  long   Extraction rows of the record's training export (replay rows and rows already in the pool left out) whose
         source holds MIN_SOURCE to MAX_SOURCE tokens and whose prompt fits in max_prompt_length, kept when they pass
         the same exclusion rule and memeval reads their gold; then up to N of them, drawn proportionally over
         (source type, mode), seeded (pool "mem_long"). Fewer than LEAST passing: none is written (the note fixes it).

Each command repeats build_rl_prompts.py's exclusion check on the file it wrote (hits listed in OUT's .hits.tsv) and
writes its counts to OUT's .report.json.

Usage: python build_r2_prompts.py twins TEAM_DIR TWINS_RAW --tokenizer tokenizer.json --out OUT
       python build_r2_prompts.py long TEAM_DIR --tokenizer tokenizer.json --out OUT [--n 200] [--seed 0]
TEAM_DIR holds halo-data/, halo-eval/, halo-train/ and halo-design/. Stdlib plus tokenizers.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
from build_rl_prompts import (  # noqa: E402
    EXPORT,
    PICKER_MAX,
    RL_LIMITS,
    RL_MAX_RUN,
    TEMPLATE_SLACK,
    check,
    draw,
    load_excluded,
    out_row,
    read,
    write,
)

POOL = "halo-train/rl/prompts.final.jsonl"  # round 1's pool
MIN_SOURCE, MAX_SOURCE = 3000, 7000
PROMPT_MAX = 8192  # the grpo configs' max_prompt_length
N_LONG, LEAST = 200, 100


def prompt_tokens(row: dict, count) -> int:
    return sum(count(m["content"]) for m in row["prompt"][:2]) + TEMPLATE_SLACK


def excluding(excluded, rows: list[dict], dropped: Counter) -> list[dict]:
    """The rows the pool's rule (accept-rule-rl.md, note of 6 Dec 22:35) keeps; the others counted by set."""
    keep = []
    for r in rows:
        found = [h for h in excluded.hits(r, RL_MAX_RUN, RL_LIMITS) if h[4]]
        if found:
            dropped["rows"] += 1
            dropped.update(f"{name} ({sort})" for name, sort, *_ in found)
        else:
            keep.append(r)
    return keep


def twins(team: Path, raw: Path, count, excluded=None) -> tuple[list[dict], dict]:
    excluded = excluded or load_excluded(team)
    pool_ids = {r["id"] for r in read(team / POOL)}
    dropped, rows = Counter(), []
    for r in read(raw):
        if r["id"] in pool_ids or r["gold"]["answer"] is not None:
            sys.exit(f"{r['id']}: in the pool already, or not a null row")
        n = prompt_tokens(r, count)
        if n > PICKER_MAX:
            dropped["too long"] += 1
            continue
        rows.append(out_row(r, "picker_dialog_twin", "picker", n))
    return excluding(excluded, rows, dropped), dict(dropped)


def long_inputs(team: Path, count, n: int = N_LONG, seed: int = 0, excluded=None) -> tuple[list[dict], dict, int]:
    """(rows drawn, why the others were left out, how many passed before the draw)."""
    from memeval.items import normalize  # noqa: PLC0415

    excluded = excluded or load_excluded(team)
    pool_ids = {r["id"] for r in read(team / POOL)}
    sft = {r["id"]: r for r in read(team / EXPORT / "train.sft.jsonl") if r.get("source") != "replay"}
    dropped, rows = Counter(), []
    for r in read(team / EXPORT / "train.jsonl"):
        if r["id"] not in sft or r["id"] in pool_ids:
            continue
        source = count(r["content"])
        if not MIN_SOURCE <= source <= MAX_SOURCE:
            continue
        row = {**r, "prompt": sft[r["id"]]["prompt"]}
        tokens = prompt_tokens(row, count)
        if tokens > PROMPT_MAX:
            dropped["prompt over max_prompt_length"] += 1
            continue
        if normalize(row)[1]:
            dropped["gold memeval cannot read"] += 1
            continue
        rows.append(out_row(row, "mem_long", "extraction", tokens) | {"n_tokens_source": source})
    rows = excluding(excluded, rows, dropped)
    passed = len(rows)
    if passed < LEAST:
        return [], dict(dropped), passed
    return draw(rows, n, seed, lambda r: (r["source_type"], r["mode"])), dict(dropped), passed


def report(team: Path, out: Path, rows: list[dict], extra: dict) -> dict:
    tokens = sorted(r["n_tokens"] for r in rows)
    rep = {
        "rows": len(rows),
        "sha256": write(out, rows),
        "by_kind": dict(Counter(r.get("source_type") or (r.get("meta") or {}).get("null_of") for r in rows)),
        "prompt_tokens": {"min": tokens[0], "p50": tokens[len(tokens) // 2], "max": tokens[-1]} if rows else {},
        **extra,
    }
    found, bad = check(team, out, RL_MAX_RUN, RL_LIMITS)
    rep["exclusion_check"] = {"shared_listed": len(found), "bad": bad}
    out.with_suffix(".report.json").write_text(json.dumps(rep, indent=1) + "\n", encoding="utf-8")
    return rep


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("twins", "long"))
    ap.add_argument("team", type=Path)
    ap.add_argument("raw", type=Path, nargs="?", help="twins: the rows gen.picker_dialog twins wrote")
    ap.add_argument("--tokenizer", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--n", type=int, default=N_LONG)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    from tokenizers import Tokenizer  # noqa: PLC0415

    tok = Tokenizer.from_file(args.tokenizer)

    def count(text):
        return len(tok.encode(text).ids)

    if args.command == "twins":
        if not args.raw:
            ap.error("twins needs TWINS_RAW")
        rows, dropped = twins(args.team, args.raw, count)
        rep = report(args.team, args.out, rows, {"source": str(args.raw.name), "left_out": dropped})
    else:
        rows, dropped, passed = long_inputs(args.team, count, args.n, args.seed)
        rep = report(args.team, args.out, rows, {"passed_before_draw": passed, "least": LEAST, "left_out": dropped})
    sys.stdout.write(json.dumps(rep, indent=1) + "\n")
    sys.exit(1 if rep["exclusion_check"]["bad"] else 0)


if __name__ == "__main__":
    main()
