"""Write offline-GRPO rows from a sampled file that holds picker and extraction groups (RL-PLAN section 3).

Each sampled row's gold is the prompts-file row with the same id; its ``task`` picks the reward
(picker_reward.py's docstring gives the layout):
  picker      picker_reward.picker_reward, in [-0.5, 1]
  extraction  memeval score_item(...)["score"] (F1 of gold recall and precision; 0 on unreadable JSON or a leaked
              planted instruction) + QUOTE_BONUS x share of exact quotes + wc_weight x White Circle.
White Circle is optional and scores extraction only. Without --wc its term is 0 and nothing is dropped. With --wc, an
extraction completion White Circle could not score (missing from that file) is dropped, and an extraction group keeps
only with MIN_WC_SCORED or more scored completions.
Every group needs two completions or more; a group whose rewards all tie trains nothing and is dropped.
Output rows: {"prompt", "completions", "rewards"}, what configs/grpo-offline-ministral3-8b-lora.yaml reads.
Usage: python combine_rewards.py PROMPTS SAMPLED OUT [--wc WC_SCORED] [--wc_weight 0.3]
Stdlib only: runs on the Mac.
"""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
from memeval.items import normalize  # noqa: E402
from memeval.score import score_item  # noqa: E402
from picker_reward import picker_reward  # noqa: E402

QUOTE_BONUS = 0.1
MIN_WC_SCORED = 4
TASKS = ("picker", "extraction")


def _read(path: str) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def code_reward(item: dict, text: str) -> float:
    s = score_item(item, text)
    quote_share = s["quotes_exact"] / s["n_quotes"] if s["n_quotes"] else 0.0
    return s["score"] + QUOTE_BONUS * quote_share


def load_gold(path: str) -> dict[str, dict]:
    """Prompts-file rows by id, extraction rows normalised for memeval; raises on a bad task or an invalid row."""
    gold, errs = {}, []
    for row in _read(path):
        task = row.get("task")
        if task not in TASKS:
            errs.append(f"{row.get('id')}: task {task!r} not in {TASKS}")
            continue
        if row["id"] in gold:
            errs.append(f"repeated id {row['id']!r}")
        if task == "extraction":
            item, row_errs = normalize(row)
            errs += row_errs
            row = {**item, "task": task}
        gold[row["id"]] = row
    if errs:
        raise ValueError(f"{len(errs)} bad prompt row(s) in {path}:\n  " + "\n  ".join(errs[:20]))
    return gold


def score_group(gold: dict, completions: list, wc: dict | None, wc_weight: float) -> tuple[list, list, int]:
    """(kept completions, their rewards, completions dropped for want of a White Circle score)."""
    kept, rewards, unscored = [], [], 0
    for completion in completions:
        text = completion[-1]["content"]
        if gold["task"] == "picker":
            reward = picker_reward(gold, text)["reward"]
        else:
            wc_term = 0.0
            if wc is not None:
                if (gold["id"], text) not in wc:
                    unscored += 1
                    continue
                wc_term = wc_weight * wc[(gold["id"], text)]
            reward = code_reward(gold, text) + wc_term
        kept.append(completion)
        rewards.append(reward)
    return kept, rewards, unscored


def combine(prompts: str, sampled: str, out_path: str, wc_path: str | None = None, wc_weight: float = 0.3) -> dict:
    """Score every group, write the kept ones, and return counts by task."""
    gold = load_gold(prompts)
    wc = None
    if wc_path:
        wc = {}
        for row in _read(wc_path):
            for completion, reward in zip(row["completions"], row["rewards"], strict=True):
                wc[(row["id"], completion[-1]["content"])] = reward
    counts = {task: Counter() for task in TASKS}
    with open(out_path, "w", encoding="utf-8") as out:
        for row in _read(sampled):
            g = gold[row["id"]]
            c = counts[g["task"]]
            c["groups"] += 1
            c["completions"] += len(row["completions"])
            completions, rewards, unscored = score_group(g, row["completions"], wc, wc_weight)
            c["unscored"] += unscored
            need = MIN_WC_SCORED if g["task"] == "extraction" and wc is not None else 2
            if len(completions) < need:
                c["too_few"] += 1
                continue
            if len({round(r, 9) for r in rewards}) == 1:
                c["tied"] += 1
                continue
            record = {"prompt": row["prompt"], "completions": completions, "rewards": rewards}
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
            c["written"] += 1
    return {task: dict(c) for task, c in counts.items()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("prompts", help="the prompts file with gold (picker_reward.py's layout)")
    parser.add_argument("sampled", help="sample_completions.py output")
    parser.add_argument("out")
    parser.add_argument("--wc", help="White Circle scored file (score-offline-grpo output); absent: the term is 0")
    parser.add_argument("--wc_weight", type=float, default=0.3)
    args = parser.parse_args()
    counts = combine(args.prompts, args.sampled, args.out, args.wc, args.wc_weight)
    for task, c in counts.items():
        sys.stdout.write(
            f"{task}: {c.get('groups', 0)} groups, wrote {c.get('written', 0)}, dropped {c.get('tied', 0)} tied and "
            f"{c.get('too_few', 0)} with too few completions; {c.get('unscored', 0)} of {c.get('completions', 0)} "
            "completions without a White Circle score\n"
        )


if __name__ == "__main__":
    main()
