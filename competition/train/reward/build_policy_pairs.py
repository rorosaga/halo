"""On-policy DPO pairs: the SFT model's best sampled reply against ones well below its mean, scored by memeval.

  items  TRAIN.jsonl OUT.jsonl [--max_tokens 14000] [--sample N --seed S]
         exported whole and chunk rows short enough for a 16k pair (replay rows left out), N of them stratified
  pairs  ITEMS.jsonl RUN_DIR OUT.jsonl [--chosen best|gold] [--rejected below_mean|min] [--min_margin 0.2]
         [--pairs_per_prompt 2] [--max_length 16384] [--tokenizer tokenizer.json]

RUN_DIR is a memeval run of the SFT model on those rows with `--mode stored` (each row asked with the prompt SFT
trains on, a chunk row as its part with the quotes carried from earlier parts) at a sampling temperature, several
seeds (8 by plan): it holds replies_seed<N>.jsonl and scores_seed<N>[.local].jsonl. Per prompt, the chosen reply is
the best whole sample when it scores at least --min_chosen_score, else the stored SFT target (scored 1.0); the rejected
replies are samples under the prompt's mean score and at least --min_margin below the chosen, nearest mean - 2 sd
(`--rejected min`: the lowest), a reply cut off at the token cap (a loop) first, at most --pairs_per_prompt of them.
A cut-off reply is cut to its first --max_rejected_tokens tokens: the repeats it starts with are what DPO pushes down,
and the pair stays short. The prompt is the row's stored training conversation without its last turn, and
build_pairs.build checks every pair, a sampled chosen reply's quotes included.
"""

import argparse
import json
import random
import statistics
import sys
from collections import Counter
from pathlib import Path

from build_pairs import build, token_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
from memeval.items import load_items  # noqa: E402


def _read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _faults(score: dict) -> list[str]:
    """What a scored reply got wrong, for the summary."""
    faults = []
    if score["leaked"]:
        faults.append("leak")
    if score["decoys_hit"]:
        faults.append("decoy")
    if score["quotes_exact"] < score["n_quotes"]:
        faults.append("quote")
    if score["missed"]:
        faults.append("missed")
    if score["precision"] is not None and score["precision"] < 1:
        faults.append("extra")
    if score["empty_gold"] and not score["empty_pred"]:
        faults.append("not_empty")
    if not score["strict_json"]:
        faults.append("json")
    if score["truncated"]:
        faults.append("cut_off")
    return faults


def _cut(text: str, count, max_tokens: int) -> str:
    """The longest prefix of ``text`` of at most ``max_tokens`` by ``count``, trimmed in 5 percent steps."""
    end = min(len(text), int(max_tokens * 3.5))
    while end and count(text[:end]) > max_tokens:
        end = int(end * 0.95)
    return text[:end]


def _samples(run_dir: Path) -> dict[str, list[tuple[dict, dict]]]:
    """Every (reply, score) of every seed in run_dir, by item id."""
    by_id: dict[str, list[tuple[dict, dict]]] = {}
    for replies_path in sorted(run_dir.glob("replies_seed*.jsonl")):
        seed = replies_path.stem.removeprefix("replies_seed")
        scores_path = next(
            (
                p
                for p in (run_dir / f"scores_seed{seed}.jsonl", run_dir / f"scores_seed{seed}.local.jsonl")
                if p.exists()
            ),
            None,
        )
        if scores_path is None:
            raise SystemExit(f"{replies_path.name} has no scores_seed{seed} file beside it: score the run first")
        scores = {s["id"]: s for s in _read(scores_path)}
        for reply in _read(replies_path):
            by_id.setdefault(reply["id"], []).append((reply, scores[reply["id"]]))
    if not by_id:
        raise SystemExit(f"no replies_seed*.jsonl in {run_dir}")
    return by_id


def _prompt_and_chosen(item: dict) -> tuple[list[dict], str]:
    """The row's stored conversation split into the prompt and the SFT target it ends with."""
    stored = item.get("prompt") or []
    if not stored or stored[-1]["role"] != "assistant":
        raise SystemExit(f"{item['id']} has no stored conversation ending in the target: use exported training rows")
    return stored[:-1], stored[-1]["content"]


def _stratified(rows: list[dict], n: int, seed: int) -> list[dict]:
    """n rows spread over (source kind, bucket, whole or chunk) in proportion to each cell, every cell represented."""
    cells: dict[tuple, list[dict]] = {}
    for row in rows:
        cells.setdefault((row.get("source_type"), row.get("bucket"), row.get("mode", "whole")), []).append(row)
    rng = random.Random(seed)
    quota = {key: max(1, round(n * len(cell) / len(rows))) for key, cell in cells.items()}
    picked = []
    for key in sorted(cells, key=str):
        cell = sorted(cells[key], key=lambda r: r["id"])
        picked += rng.sample(cell, min(quota[key], len(cell)))
    return sorted(picked, key=lambda r: r["id"])


def _items(args: argparse.Namespace) -> None:
    rows = [r for r in _read(Path(args.src)) if r.get("mode") != "replay" and r["n_tokens_row"] <= args.max_tokens]
    if args.sample:
        rows = _stratified(rows, args.sample, args.seed)
    kept = Counter((r.get("source_type"), r.get("bucket"), r.get("mode", "whole")) for r in rows)
    with open(args.dst, "w", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    sys.stdout.write(
        f"kept {len(rows)} rows of at most {args.max_tokens} tokens: {dict(sorted(kept.items(), key=str))}\n"
    )


def _choose(answered: list[tuple[dict, dict]], args: argparse.Namespace):
    """The chosen sample (None: the stored target) and the rejected samples of one prompt, loops first."""
    scores = [s["score"] for _, s in answered]
    mean, spread = statistics.fmean(scores), statistics.pstdev(scores)
    best = max((rs for rs in answered if not rs[1]["truncated"]), key=lambda rs: rs[1]["score"], default=None)
    chosen = best if args.chosen == "best" and best and best[1]["score"] >= args.min_chosen_score else None
    top = chosen[1]["score"] if chosen else 1.0
    below = [
        rs for rs in answered if rs is not chosen and rs[1]["score"] < mean and top - rs[1]["score"] >= args.min_margin
    ]
    if args.rejected == "min":
        below.sort(key=lambda rs: (not rs[1]["truncated"], rs[1]["score"]))
    else:
        below.sort(key=lambda rs: (not rs[1]["truncated"], abs(rs[1]["score"] - (mean - 2 * spread))))
    return chosen, below[: args.pairs_per_prompt]


def _pairs(args: argparse.Namespace) -> None:
    count = token_counter(args.tokenizer)
    samples = _samples(Path(args.run_dir))
    dropped, faults, sides = Counter(), Counter(), Counter()
    kept, margins = 0, []
    with open(args.dst, "w", encoding="utf-8") as out:
        for item in load_items(args.items, chunks=True):
            answered = [(r, s) for r, s in samples.get(item["id"], []) if not r["error"] and r["content"]]
            if len(answered) < 2:
                dropped["fewer than 2 answered samples"] += 1
                continue
            chosen, rejected = _choose(answered, args)
            if not rejected:
                dropped["no sample below the mean by the margin"] += 1
                continue
            prompt, target = _prompt_and_chosen(item)
            for k, (reply, score) in enumerate(rejected):
                row = {
                    "id": f"{item['id']}#{k}",
                    "prompt": prompt,
                    "chosen": chosen[0]["content"] if chosen else target,
                    "rejected": _cut(reply["content"], count, args.max_rejected_tokens)
                    if score["truncated"]
                    else reply["content"],
                }
                pair, reason = build(row, count, args.max_length)
                if pair is None:
                    dropped[reason] += 1
                    continue
                out.write(json.dumps(pair, ensure_ascii=False) + "\n")
                faults.update(_faults(score))
                sides["sample" if chosen else "target"] += 1
                margins.append((chosen[1]["score"] if chosen else 1.0) - score["score"])
                kept += 1
    median = statistics.median(margins) if margins else 0
    sys.stdout.write(
        f"kept {kept} pairs (chosen: {dict(sides)}; median margin {median:.2f}); dropped {dict(dropped)}; "
        f"rejected replies' faults {dict(faults)}\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    items = sub.add_parser("items")
    items.add_argument("src")
    items.add_argument("dst")
    items.add_argument("--max_tokens", type=int, default=14000)
    items.add_argument("--sample", type=int, default=0, help="rows to keep, stratified by kind, bucket and mode")
    items.add_argument("--seed", type=int, default=0)
    pairs = sub.add_parser("pairs")
    pairs.add_argument("items")
    pairs.add_argument("run_dir")
    pairs.add_argument("dst")
    pairs.add_argument("--chosen", choices=("best", "gold"), default="best")
    pairs.add_argument("--min_chosen_score", type=float, default=0.9)
    pairs.add_argument("--rejected", choices=("below_mean", "min"), default="below_mean")
    pairs.add_argument("--min_margin", type=float, default=0.2)
    pairs.add_argument("--pairs_per_prompt", type=int, default=2)
    pairs.add_argument("--max_length", type=int, default=16384)
    pairs.add_argument("--max_rejected_tokens", type=int, default=2048)
    pairs.add_argument("--tokenizer")
    args = parser.parse_args()
    (_items if args.cmd == "items" else _pairs)(args)


if __name__ == "__main__":
    main()
