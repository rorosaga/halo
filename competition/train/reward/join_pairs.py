"""Join DPO pair files into one training file that the JSON loader types the same way in every block.

  python competition/train/reward/join_pairs.py OUT.jsonl PAIRS.jsonl [PAIRS.jsonl ...] [--seed 0]

Every pair gets a tools field (null where it has none) and every reply message the keys role, content and tool_calls
(content "" beside a call, tool_calls null without one): with mixed keys the loader types the reply columns as Json,
and the template step's strings are then split into characters. The rows are shuffled by seed, so the loader's
first block holds every shape; the chat template renders each reply as before.
"""

import argparse
import json
import random


def uniform(pair: dict) -> dict:
    """``pair`` with a tools field and every reply message carrying role, content and tool_calls."""
    out = {**pair, "tools": pair.get("tools")}
    for side in ("chosen", "rejected"):
        out[side] = [
            {"role": m["role"], "content": m.get("content") or "", "tool_calls": m.get("tool_calls")}
            for m in pair[side]
        ]
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("dst")
    parser.add_argument("srcs", nargs="+")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args()
    pairs = []
    for src in args.srcs:
        with open(src, encoding="utf-8") as f:
            pairs += [uniform(json.loads(line)) for line in f if line.strip()]
    ids = [p["id"] for p in pairs]
    if len(set(ids)) != len(ids):
        raise SystemExit("two pairs share an id: join each pair file once")
    pairs.sort(key=lambda p: p["id"])
    random.Random(args.seed).shuffle(pairs)
    with open(args.dst, "w", encoding="utf-8") as out:
        for p in pairs:
            out.write(json.dumps(p, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
