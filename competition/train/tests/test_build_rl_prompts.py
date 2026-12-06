import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "reward"))

from build_rl_prompts import RL_LIMITS, RL_MAX_RUN, Excluded, draw, out_row

EVAL = "one two three four five six seven eight nine ten"


def excluded() -> Excluded:
    out = Excluded()
    out.add("dev", ["d-1"], [EVAL])
    return out


def bad(row: dict, max_run: int = 8) -> list[str]:
    return [sort for _, sort, _, _, excludes in excluded().hits(row, max_run) if excludes]


def test_ids_and_spans_exclude():
    assert bad({"id": "d-1"}) == ["id"]
    assert bad({"id": "t", "source_ids": ["d-1"]}) == ["id"]
    assert bad({"id": "t", "question": "One, two three four five six seven EIGHT?"}) == ["question"]
    assert bad({"id": "t", "hits": [{"text": EVAL}]}) == ["source"]
    assert bad({"id": "t", "content": "one two three four five six seven"}) == []


def test_max_run_loosens_sources_only():
    assert bad({"id": "t", "content": EVAL}, max_run=11) == []
    assert bad({"id": "t", "content": EVAL}, max_run=10) == ["source"]
    assert bad({"id": "t", "question": EVAL}, max_run=11) == ["question"]
    assert [h[3] for h in excluded().hits({"id": "t", "content": EVAL}, 11)] == [10]


def test_draw_is_seeded_and_proportional():
    rows = [{"id": f"r{i:02}", "k": i < 6} for i in range(20)]
    got = draw(rows, 10, 0, lambda r: r["k"])
    assert got == draw(rows[::-1], 10, 0, lambda r: r["k"])
    assert sum(r["k"] for r in got) == 3
    assert len(draw(rows, 99, 0)) == 20


def test_out_row_keeps_the_row_and_drops_the_target():
    prompt = [{"role": r, "content": r} for r in ("system", "user", "assistant")]
    row = out_row({"id": "a", "prompt": prompt, "gold": {"keys": ["x"]}}, "picker_gate", "picker", 5)
    assert row["prompt"] == prompt[:2]
    assert row["gold"] == {"keys": ["x"]}
    assert row["task"] == "picker"


def test_rl_rule_limits_depend_on_the_set():
    text = [f"w{i}" for i in range(30)]

    def dropped_at(name: str, n: int) -> bool:
        out = Excluded()
        out.add("synthetic dev", [], [" ".join(text[:n])])  # added first: it must not hide the other set
        out.add(name, [], [" ".join(text[:n])])
        row = {"id": "t", "content": " ".join(text[:n])}
        return any(h[4] for h in out.hits(row, RL_MAX_RUN, RL_LIMITS))

    assert dropped_at("REALTALK", 8)
    assert not dropped_at("held-out", 15)
    assert dropped_at("held-out", 16)
    assert not dropped_at("picker 198", 24)
    assert dropped_at("picker 198", 25)


def test_a_run_across_sets_counts_toward_the_limit_for_every_set():
    text = [f"w{i}" for i in range(25)]
    out = Excluded()
    out.add("synthetic dev", [], [" ".join(text[:16])])
    out.add("picker 198", [], [" ".join(text[9:])])
    found = out.hits({"id": "t", "content": " ".join(text)}, RL_MAX_RUN, RL_LIMITS)
    assert [(h[0], h[3]) for h in found if h[4]] == [("several sets", 25)]
