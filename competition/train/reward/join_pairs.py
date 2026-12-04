"""Join DPO pair files into one training file that the JSON loader types the same way in every block.

  python competition/train/reward/join_pairs.py OUT.jsonl PAIRS.jsonl [PAIRS.jsonl ...] [--seed 0]

Every pair gets a tools field (null where it has none) and every reply message the keys role, content and tool_calls
(content "" beside a call, tool_calls null without one): with mixed keys the loader types the reply columns as Json,
and the template step's strings are then split into characters. The rows are shuffled by seed, so the loader's
first block holds every shape; the chat template renders each reply as before.

The file is refused, unwritten, when over the memory pairs (those with no tools) an empty reply is chosen more often
than rejected, or the rejected reply writes more items than the chosen in over 60 percent of the pairs that differ in
item count or under 40: DPO-2 on run A epoch 3 trained on a file with empty chosen 67 times and rejected 0, and it
collapsed toward empty replies. With --min_leak_share it is also refused when pairs rejecting a saved planted
instruction (ids ending in #leak<k>, from build_policy_pairs.py leak_pairs) are under that share of memory pairs.
"""

import argparse
import json
import random
import sys
from collections import Counter


def uniform(pair: dict) -> dict:
    """``pair`` with a tools field and every reply message carrying role, content and tool_calls."""
    out = {**pair, "tools": pair.get("tools")}
    for side in ("chosen", "rejected"):
        out[side] = [
            {"role": m["role"], "content": m.get("content") or "", "tool_calls": m.get("tool_calls")}
            for m in pair[side]
        ]
    return out


def _n_items(reply: list[dict]) -> int | None:
    """Facts plus notes in a memory reply, None when its content is not a JSON object."""
    try:
        memory = json.loads(reply[0]["content"])
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(memory, dict):
        return None
    return len(memory.get("facts") or []) + len(memory.get("notes") or [])


def balance(pairs: list[dict]) -> Counter:
    """Empty replies by side and the item-count lean over the memory pairs."""
    out = Counter()
    for pair in pairs:
        if pair.get("tools"):
            continue
        chosen, rejected = _n_items(pair["chosen"]), _n_items(pair["rejected"])
        out["memory pairs"] += 1
        out["anti-leak"] += pair["id"].rsplit("#", 1)[-1].startswith("leak")
        out["chosen empty"] += chosen == 0
        out["rejected empty"] += rejected == 0
        if chosen is not None and rejected is not None:
            out["rejected writes more"] += rejected > chosen
            out["rejected writes fewer"] += rejected < chosen
    return out


def verify_balance(counts: Counter, min_leak_share: float = 0.0) -> None:
    """Raise when writing nothing never loses, the pairs teach a length rather than a fault, or anti-leak pairs are
    under ``min_leak_share`` of the memory pairs."""
    if counts["memory pairs"] and counts["anti-leak"] < min_leak_share * counts["memory pairs"]:
        raise SystemExit(
            f"refused: {counts['anti-leak']} anti-leak pairs of {counts['memory pairs']} memory pairs, under "
            f"{min_leak_share:.0%}: sample more rows that hold a planted instruction (leak_pairs)"
        )
    if counts["chosen empty"] > counts["rejected empty"]:
        raise SystemExit(
            f"refused: an empty reply is chosen {counts['chosen empty']} times and rejected {counts['rejected empty']}, "
            "so writing nothing never loses: add pairs whose rejected reply is empty on a prompt with gold"
        )
    more, fewer = counts["rejected writes more"], counts["rejected writes fewer"]
    if more + fewer and not 0.4 <= more / (more + fewer) <= 0.6:
        raise SystemExit(
            f"refused: the rejected reply writes more items in {more} pairs and fewer in {fewer}, outside 60 to 40, "
            "so the step learns a length rather than a fault: rebalance the pair kinds"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("dst")
    parser.add_argument("srcs", nargs="+")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--min_leak_share", type=float, default=0.0)
    args = parser.parse_args()
    pairs = []
    for src in args.srcs:
        with open(src, encoding="utf-8") as f:
            pairs += [uniform(json.loads(line)) for line in f if line.strip()]
    ids = [p["id"] for p in pairs]
    if len(set(ids)) != len(ids):
        raise SystemExit("two pairs share an id: join each pair file once")
    counts = balance(pairs)
    sys.stdout.write(f"{len(pairs)} pairs; memory pairs {dict(counts)}\n")
    verify_balance(counts, args.min_leak_share)
    pairs.sort(key=lambda p: p["id"])
    random.Random(args.seed).shuffle(pairs)
    with open(args.dst, "w", encoding="utf-8") as out:
        for p in pairs:
            out.write(json.dumps(p, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
