"""Build round 2's groups file (accept-rule-rl.md, note "one retry, round 2", point 2): round 1's groups, the mixed
groups added to them, and the mixed null-gold groups repeated, at most MAX_COPIES times each, until the pull toward
abstaining is LO to HI times the push away from it.

The advantages are the run's: quantile_norm inside each group (advantage_method in the grpo configs, emphasis off),
the reply's branch from picker_reward. As halo-design/rl-retry/nulls.py computes them:
  pull P = sum of advantages on abstentions in null-gold groups - sum of advantages on answers in null-gold groups;
  push W = - sum of advantages on null replies (branch wrong_null) in answerable groups.
Repeating a group adds its own P once more. Copies are added one group at a time, in a seeded order, all groups to 2
copies before any to 3, until P/W reaches TARGET; the result must lie in [LO, HI].
Each group's gold is the prompts-file row whose user message is the group's (rows carry no id).

Usage: python balance_r2.py --gold PROMPTS... --base GROUPS --add GROUPS... --out OUT.jsonl [--seed 0]
Writes OUT and OUT's .report.json. Stdlib only.
"""

import argparse
import hashlib
import json
import random
import sys
from collections import Counter
from pathlib import Path
from statistics import NormalDist

sys.path.insert(0, str(Path(__file__).resolve().parent))
from picker_reward import picker_reward  # noqa: E402

LO, HI, TARGET, MAX_COPIES = 0.8, 1.25, 1.0, 3
_N = NormalDist()


def read(path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def quantile_norm(rewards: list[float]) -> list[float]:
    """The normal quantile of each reward's mid-rank (ties share their average rank), as nulls.py computes it."""
    n, s = len(rewards), sorted(rewards)

    def rank(x):
        lo = s.index(x)
        hi = n - s[::-1].index(x)
        return (lo + 1 + hi) / 2

    return [_N.inv_cdf((rank(x) - 0.5) / n) for x in rewards]


def kind_of(gold: dict) -> str:
    if gold["task"] != "picker":
        return "extraction"
    return "null" if gold["gold"]["answer"] is None else "answerable"


def null_terms(group: dict, gold: dict) -> tuple[float, float]:
    """(pull, push) of one group: pull only from a null-gold group, push only from an answerable one."""
    kind = kind_of(gold)
    if kind == "extraction":
        return 0.0, 0.0
    adv = quantile_norm(group["rewards"])
    branches = [picker_reward(gold, c[-1]["content"])["branch"] for c in group["completions"]]
    if kind == "null":
        pull = sum(a for a, b in zip(adv, branches, strict=True) if b == "null_abstain")
        pull -= sum(a for a, b in zip(adv, branches, strict=True) if b == "null_answered")
        return pull, 0.0
    return 0.0, -sum(a for a, b in zip(adv, branches, strict=True) if b == "wrong_null")


def key(group: dict) -> str:
    return group["prompt"][-1]["content"]


def balance(groups: list[dict], golds: dict, seed: int = 0, target: float = TARGET) -> tuple[list[int], dict]:
    """Copies of each group (1 for all but mixed null-gold groups) and the pull and push before and after."""
    terms = [null_terms(g, golds[key(g)]) for g in groups]
    pull, push = sum(t[0] for t in terms), sum(t[1] for t in terms)
    copies = [1] * len(groups)
    nulls = [i for i, g in enumerate(groups) if kind_of(golds[key(g)]) == "null"]
    random.Random(seed).shuffle(nulls)
    before = pull
    for _ in range(MAX_COPIES - 1):
        for i in nulls:
            if push and pull / push >= target:
                break
            copies[i] += 1
            pull += terms[i][0]
    return copies, {"pull_before": before, "pull_after": pull, "push": push}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--gold", nargs="+", required=True, help="prompts files with gold (ids unique across them)")
    ap.add_argument("--base", required=True, help="round 1's groups, kept as they are")
    ap.add_argument("--add", nargs="*", default=[], help="scored groups files to add (combine_rewards.py output)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    golds = {}
    for path in args.gold:
        for row in read(path):
            golds[row["prompt"][1]["content"]] = row
    parts = [("base", g) for g in read(args.base)] + [(Path(p).stem, g) for p in args.add for g in read(p)]
    missing = sum(1 for _, g in parts if key(g) not in golds)
    if missing:
        sys.exit(f"{missing} groups have no gold row")
    groups = [g for _, g in parts]
    copies, sums = balance(groups, golds, args.seed)
    ratio_before, ratio = sums["pull_before"] / sums["push"], sums["pull_after"] / sums["push"]
    base = [g for part, g in parts if part == "base"]
    base_terms = [null_terms(g, golds[key(g)]) for g in base]
    rows = [g for g, k in zip(groups, copies, strict=True) for _ in range(k)]
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    args.out.write_text(text, encoding="utf-8")
    counts = Counter()
    for (part, g), k in zip(parts, copies, strict=True):
        kind = kind_of(golds[key(g)])
        counts[f"{part}:{kind}:groups"] += 1
        counts[f"{part}:{kind}:rows"] += k
        counts[f"{part}:{kind}:repeated x{k}"] += 1
    report = {
        "rows": len(rows),
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
        "seed": args.seed,
        "band": [LO, HI],
        "target": TARGET,
        "max_copies": MAX_COPIES,
        "round1_only": {"pull": sum(t[0] for t in base_terms), "push": sum(t[1] for t in base_terms)},
        "before_balancing": {"pull": sums["pull_before"], "push": sums["push"], "ratio": ratio_before},
        "after_balancing": {"pull": sums["pull_after"], "push": sums["push"], "ratio": ratio},
        "in_band": LO <= ratio <= HI,
        "counts": dict(sorted(counts.items())),
    }
    args.out.with_suffix(".report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps(report, indent=1) + "\n")
    sys.exit(0 if report["in_band"] else 1)


if __name__ == "__main__":
    main()
