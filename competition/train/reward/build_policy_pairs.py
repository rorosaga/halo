"""DPO pairs whose rejected reply is the SFT model's own: the gold reply against its worst sampled reply.

  items  TRAIN.jsonl OUT.jsonl [--max_tokens 14000]   whole rows short enough for a 16k pair, as memeval items
  pairs  ITEMS.jsonl RUN_DIR OUT.jsonl [--max_score 0.9] [--max_length 16384] [--tokenizer tokenizer.json]

RUN_DIR is a memeval run of the SFT model on those items at a sampling temperature, several seeds: it holds
replies_seed<N>.jsonl and scores_seed<N>[.local].jsonl. For each item the rejected reply is the lowest-scoring
sampled reply that scores under --max_score; an item whose samples all score at or above it gives no pair. A reply
cut off at the token cap (a loop, mostly) is kept as rejected, cut to its first --max_rejected_tokens tokens: the
repeats it starts with are what DPO pushes down, and the pair stays short. The prompt and chosen reply come from
memeval.prompt, and build_pairs.build checks every pair.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from build_pairs import build, token_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
from memeval.items import load_items  # noqa: E402
from memeval.prompt import build_messages, gold_reply  # noqa: E402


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


def _items(args: argparse.Namespace) -> None:
    kept = 0
    with open(args.dst, "w", encoding="utf-8") as out:
        for row in _read(Path(args.src)):
            if row.get("mode", "whole") == "whole" and row["n_tokens_row"] <= args.max_tokens:
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
                kept += 1
    sys.stdout.write(f"kept {kept} whole rows of at most {args.max_tokens} tokens\n")


def _pairs(args: argparse.Namespace) -> None:
    count = token_counter(args.tokenizer)
    samples = _samples(Path(args.run_dir))
    dropped, faults = Counter(), Counter()
    kept = 0
    with open(args.dst, "w", encoding="utf-8") as out:
        for item in load_items(args.items):
            answered = [(r, s) for r, s in samples.get(item["id"], []) if not r["error"] and r["content"]]
            bad = [(r, s) for r, s in answered if s["score"] < args.max_score]
            if not bad:
                dropped["no sample under max_score" if answered else "no answered sample"] += 1
                continue
            reply, score = min(bad, key=lambda rs: (rs[1]["score"], -len(rs[1]["leaked"]) - len(rs[1]["decoys_hit"])))
            row = {
                "id": item["id"],
                "prompt": build_messages(item),
                "chosen": gold_reply(item),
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
            kept += 1
    sys.stdout.write(f"kept {kept} pairs; dropped {dict(dropped)}; rejected replies' faults {dict(faults)}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    items = sub.add_parser("items")
    items.add_argument("src")
    items.add_argument("dst")
    items.add_argument("--max_tokens", type=int, default=14000)
    pairs = sub.add_parser("pairs")
    pairs.add_argument("items")
    pairs.add_argument("run_dir")
    pairs.add_argument("dst")
    pairs.add_argument("--max_score", type=float, default=0.9)
    pairs.add_argument("--max_length", type=int, default=16384)
    pairs.add_argument("--max_rejected_tokens", type=int, default=2048)
    pairs.add_argument("--tokenizer")
    args = parser.parse_args()
    (_items if args.cmd == "items" else _pairs)(args)


if __name__ == "__main__":
    main()
