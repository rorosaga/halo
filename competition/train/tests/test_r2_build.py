"""Round 2's groups: balance_r2.py (null pull and push, the repeats and their cap) and build_r2_prompts.py's filters."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "train" / "reward"))
sys.path.insert(0, str(ROOT / "train" / "tests"))
import balance_r2  # noqa: E402
import build_r2_prompts  # noqa: E402
from build_rl_prompts import Excluded  # noqa: E402
from test_picker_reward import NULL_GOLD, row  # noqa: E402

ABSTAIN = json.dumps({"answer": None, "evidence": []})
ANSWER = json.dumps({"answer": "The reunion is in Lisbon on 12 March.", "evidence": []})


def group(user: str, replies: list[str], rewards: list[float]) -> dict:
    prompt = [{"role": "system", "content": "s"}, {"role": "user", "content": user}]
    return {
        "prompt": prompt,
        "completions": [[{"role": "assistant", "content": x}] for x in replies],
        "rewards": rewards,
    }


def golds() -> dict:
    null = row(("null",), **NULL_GOLD)
    return {"null": null | {"prompt": null["prompt"][:1] + [{"role": "user", "content": "null"}]}, "ans": row()}


def test_quantile_norm_ties_share_and_sum_to_zero():
    adv = balance_r2.quantile_norm([1.0, 1.0, -0.5, -0.5])
    assert adv[0] == adv[1] > 0 > adv[2] == adv[3]
    assert abs(sum(adv)) < 1e-9


def test_pull_and_push():
    g = golds()
    null = group("null", [ABSTAIN, ANSWER], [1.0, -0.5])
    pull, push = balance_r2.null_terms(null, g["null"])
    assert pull > 0 and push == 0
    ans = group("ans", [ABSTAIN, ANSWER], [-0.5, 0.9])
    pull, push = balance_r2.null_terms(ans, g["ans"])
    assert pull == 0 and push > 0


def test_balance_repeats_only_null_groups_at_most_three_times():
    g = golds()
    by_user = {"null": g["null"], "ans": g["ans"]}
    nulls = [group("null", [ABSTAIN, ANSWER], [1.0, -0.5]) for _ in range(2)]
    answerable = [group("ans", [ABSTAIN, ANSWER], [-0.5, 0.9]) for _ in range(5)]
    copies, sums = balance_r2.balance(nulls + answerable, by_user)
    assert copies[2:] == [1] * 5
    assert all(1 <= k <= balance_r2.MAX_COPIES for k in copies[:2])
    assert sums["pull_after"] == sums["pull_before"] * sum(copies[:2]) / 2
    # one null group against one push of the same size: parity without a repeat
    copies, sums = balance_r2.balance(nulls[:1] + answerable[:1], by_user)
    assert copies == [1, 1] and sums["pull_after"] / sums["push"] >= 1.0


def test_twins_and_long_rows_pass_the_pools_rule():
    excluded = Excluded()
    excluded.add("REALTALK", ["rt-1"], ["one two three four five six seven eight nine"])
    ok = {"id": "a", "question": "q", "content": "plain words only here"}
    shared = {"id": "b", "question": "q", "content": "one two three four five six seven eight"}
    dropped = build_r2_prompts.Counter()
    assert build_r2_prompts.excluding(excluded, [ok, shared], dropped) == [ok]
    assert dropped["rows"] == 1 and dropped["REALTALK (source)"] == 1
