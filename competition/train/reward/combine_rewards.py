"""Write offline-GRPO rows: reward = code reward + WC_WEIGHT x White Circle score, per completion.

code reward = memeval score_item(...)["score"] (F1 of gold recall and precision; 0 on unreadable JSON or a leaked
planted instruction) + QUOTE_BONUS x share of exact quotes, so ties on F1 still rank faithful quoting.
A completion White Circle could not score is missing from the wc file and is dropped here too.
Usage: python combine_rewards.py ITEMS SAMPLED WC_SCORED OUT [--wc_weight 0.3]
Stdlib only: runs on the Mac.
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
from memeval.items import load_items  # noqa: E402
from memeval.score import score_item  # noqa: E402

QUOTE_BONUS = 0.1


def _read(path: str) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def code_reward(item: dict, text: str) -> float:
    s = score_item(item, text)
    quote_share = s["quotes_exact"] / s["n_quotes"] if s["n_quotes"] else 0.0
    return s["score"] + QUOTE_BONUS * quote_share


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("items")
    parser.add_argument("sampled")
    parser.add_argument("wc_scored")
    parser.add_argument("out")
    parser.add_argument("--wc_weight", type=float, default=0.3)
    args = parser.parse_args()
    items = {it["id"]: it for it in load_items(args.items)}
    wc = {}
    for row in _read(args.wc_scored):
        for completion, reward in zip(row["completions"], row["rewards"], strict=True):
            wc[(row["id"], completion[-1]["content"])] = reward
    written = dropped = tied = 0
    with open(args.out, "w", encoding="utf-8") as out:
        for row in _read(args.sampled):
            completions, rewards = [], []
            for completion in row["completions"]:
                text = completion[-1]["content"]
                key = (row["id"], text)
                if key not in wc:
                    dropped += 1
                    continue
                completions.append(completion)
                rewards.append(code_reward(items[row["id"]], text) + args.wc_weight * wc[key])
            if len(completions) < 2:
                continue
            tied += len(set(rewards)) == 1
            out.write(
                json.dumps(
                    {"prompt": row["prompt"], "completions": completions, "rewards": rewards}, ensure_ascii=False
                )
                + "\n"
            )
            written += 1
    sys.stdout.write(
        f"wrote {written} groups, {tied} tied (train nothing), {dropped} completions without a White Circle score\n"
    )


if __name__ == "__main__":
    main()
