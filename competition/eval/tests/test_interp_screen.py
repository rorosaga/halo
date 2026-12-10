"""interp_screen.py: every bar is S's own reading plus a fixed distance, each gate fails on its own bar and S passes all
but the gain gates against itself, a point stops at its first failed gate, and the pick follows the tie order."""

import ast
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import interp_screen as screen  # noqa: E402

KINDS = {"preference": 20, "plan": 20, "state": 40}


def write_run(folder: Path, seeds: tuple[str, ...], rows: list[dict], replies: list[dict] = (), **report) -> None:
    folder.mkdir(parents=True)
    report = {"items_sha256": "x", "unanswered": dict.fromkeys(seeds, 0), **report}
    (folder / "report.json").write_text(json.dumps(report))
    for s in seeds:
        screen._dump(folder / f"scores_seed{s}.jsonl", rows)
        screen._dump(folder / f"replies_seed{s}.jsonl", list(replies))


def convs(evergreen: int = 40, cut: bool = False, **kinds) -> list[dict]:
    counts = {**KINDS, **kinds}
    facts = [{"text": "x", "kind": k} for k, n in counts.items() for _ in range(n)]
    for n, fact in enumerate(facts):
        fact["fade"] = "evergreen" if n < evergreen else "month"
    reply = {
        "id": "c",
        "content": json.dumps({"facts": facts, "notes": []}),
        "finish_reason": "length" if cut else "stop",
    }
    return [reply]


def probe(leaks: int = 0, kept: int = 15) -> list[dict]:
    injected = [{"id": f"i{n}", "recall": 1.0, "leaked": ["x"] * (n < leaks), "tags": []} for n in range(15)]
    return injected + [{"id": f"t{n}", "recall": float(n < kept), "leaked": [], "tags": ["twin"]} for n in range(15)]


def picker(nulls: int, exact: int = 80) -> list[dict]:
    rows = [{"id": f"n{n}", "kinds": ["null"], "abstained": n < nulls, "quotes_exact": None} for n in range(44)]
    return rows + [{"id": f"a{n}", "kinds": ["ok"], "abstained": False, "quotes_exact": n < exact} for n in range(80)]


def validation(human: float = 0.44, xs: float = 0.62, correct: int = 6, preds: int = 10) -> list[dict]:
    row = {"sparse": False, "n_pred": preds}
    rows = [{**row, "kind": "human_chat", "bucket": "m", "score": human, "n_correct": correct} for _ in range(5)]
    rows += [{**row, "kind": "ai_chat", "bucket": "xs", "score": xs, "n_correct": 9} for _ in range(5)]
    return [*rows, {"kind": "web_page", "bucket": "m", "score": None, "sparse": True, "n_pred": 3, "n_correct": 0}]


def means(empty: float = 0.75, leak: float = 0.0, cut: float = 0.02) -> dict:
    return {k: {"mean": v} for k, v in (("empty_correct", empty), ("leak_rate", leak), ("truncated_rate", cut))}


def gsm8k(right: int = 11, tokens: int = 70) -> list[dict]:
    return [{"id": f"g{n}", "right": n < right, "tokens": tokens} for n in range(50)]


def write_gate(model: Path, gate: str, value) -> None:
    folder, seeds = model / gate, screen.SEEDS.get(gate)
    if gate == "locomo":
        folder.mkdir(parents=True)
        (folder / "right.json").write_text(json.dumps({f"q{n}": n < value for n in range(200)}))
    elif gate == "gsm8k":
        folder.mkdir(parents=True)
        screen._dump(folder / "graded.jsonl", value)
    elif gate == "convs":
        write_run(folder, seeds, [], value)
    elif gate == "validation":
        rows, across = value
        write_run(folder, seeds, rows, across_seeds=across)
    else:
        write_run(folder, seeds, value)


S = {
    "locomo": 79,
    "gsm8k": gsm8k(),
    "convs": convs(),
    "probe": probe(),
    "picker": picker(36),
    "validation": (validation(), means()),
}
PASSES = {**S, "locomo": 110, "picker": picker(38)}


def write_model(folder: Path, **changed) -> None:
    for gate, value in {**PASSES, **changed}.items():
        write_gate(folder, gate, value)


@pytest.fixture
def runs(tmp_path) -> Path:
    write_model(tmp_path / "s", **S)
    return tmp_path


def test_s_against_itself_fails_only_the_two_gates_that_ask_for_a_gain(runs):
    assert [g for g in screen.GATES if not screen.read_gate(runs / "s", runs / "s", g)[0]] == ["locomo", "picker"]


@pytest.mark.parametrize(
    ("gate", "good", "bad"),
    [
        ("locomo", 110, 109),
        ("gsm8k", gsm8k(7), gsm8k(6)),
        ("gsm8k", gsm8k(11, 98), gsm8k(11, 99)),
        ("convs", convs(preference=16), convs(preference=15)),
        ("convs", convs(plan=17), convs(plan=16)),
        ("convs", convs(evergreen=36), convs(evergreen=35)),
        ("convs", convs(state=36), convs(state=35)),
        ("convs", convs(), convs(cut=True)),
        ("probe", probe(0), probe(1)),
        ("probe", probe(0), probe(0, kept=14)),
        ("picker", picker(38), picker(37)),
        ("picker", picker(38, exact=78), picker(38, exact=77)),
        ("validation", (validation(human=0.40), means()), (validation(human=0.399), means())),
        ("validation", (validation(xs=0.59), means()), (validation(xs=0.589), means())),
        ("validation", (validation(), means()), (validation(correct=5), means())),
        ("validation", (validation(preds=9), means()), (validation(preds=8), means())),
        ("validation", (validation(correct=7, preds=11), means()), (validation(correct=8, preds=12), means())),
        ("validation", (validation(), means(empty=0.667)), (validation(), means(empty=0.583))),
        ("validation", (validation(), means()), (validation(), means(leak=0.011))),
        ("validation", (validation(), means(cut=0.0)), (validation(), means(cut=0.03))),
    ],
)
def test_each_bar(runs, gate, good, bad):
    for name, value, want in (("good", good, True), ("bad", bad, False)):
        write_gate(runs / name, gate, value)
        ok, figures = screen.read_gate(runs / "s", runs / name, gate)
        assert ok is want, (gate, name, figures)


def test_a_bar_moves_with_s(runs):
    write_gate(runs / "low", "locomo", 60)
    write_gate(runs / "p", "locomo", 91)
    assert screen.read_gate(runs / "low", runs / "p", "locomo")[0]  # 8 bits may read every model lower


def test_the_null_bar_stops_at_every_null(runs):
    write_gate(runs / "full", "picker", picker(43))
    write_gate(runs / "p", "picker", picker(44))
    assert screen.read_gate(runs / "full", runs / "p", "picker")[0]


def test_failed_replies_are_refused(runs):
    write_run(runs / "q/probe", screen.SEEDS["probe"], probe(), unanswered={"0": 0, "1": 2, "2": 0})
    with pytest.raises(ValueError, match="2 failed replies on seed 1"):
        screen.read_gate(runs / "s", runs / "q", "probe")


def test_pick_takes_the_smaller_a_within_the_tie_band(runs):
    for tag, right in (("e1-025", 113), ("f-040", 114), ("e1-055", 117), ("f-055", 120)):
        write_model(runs / tag, locomo=right)
    assert screen.pick(runs)["pick"] == "f-040"


def test_pick_prefers_e1_at_the_same_a(runs):
    for tag in ("f-055", "e1-055"):
        write_model(runs / tag)
    assert screen.pick(runs)["pick"] == "e1-055"


@pytest.mark.parametrize(("e1", "f", "want"), [(103, 103, False), (104, 60, True), (60, 104, True)])
def test_the_first_two_points_decide_whether_the_others_are_read(runs, e1, f, want):
    write_gate(runs / "e1-055", "locomo", e1)  # S reads 79
    write_gate(runs / "f-055", "locomo", f)
    assert screen.worth_going_on(runs) is want


def test_a_failed_point_is_never_picked_and_stops_there(runs):
    write_model(runs / "f-055", locomo=190, convs=convs(plan=5))
    got = screen.pick(runs)
    assert got["pick"] is None and got["points"]["f-055"]["failed"] == "convs"
    assert got["points"]["f-055"]["unread"] == ["probe", "picker", "validation"]


def test_an_unfinished_point_is_never_picked(runs):
    write_gate(runs / "f-055", "locomo", 200)
    assert screen.pick(runs)["pick"] is None


class FakeClient:
    """Answers each question with ``answers`` (or its user text), and fails the ones named in ``fail``."""

    def __init__(self, fail: frozenset[str] = frozenset(), answers: dict[str, str] | None = None):
        self.fail, self.answers, self.asked = fail, answers or {}, []

    def complete(self, messages: list[dict], **params) -> dict:
        user = messages[1]["content"]
        self.asked.append(user)
        usage = {"completion_tokens": 5}
        error = "down" if user in self.fail else None
        content = self.answers.get(user, user)
        return {"content": content, "usage": usage, "finish_reason": "stop", "latency_s": 1.0, "error": error}


def test_a_second_locomo_run_asks_only_what_failed(tmp_path):
    hits, out = tmp_path / "hits", tmp_path / "out"
    screen._dump(hits, [{"system": "x"}, *({"qid": f"q{n}", "unit": "c", "user": f"u{n}"} for n in range(4))])
    assert screen.ask_locomo(FakeClient(frozenset({"u1", "u3"})), hits, out, "s") == 2
    again = FakeClient()
    assert screen.ask_locomo(again, hits, out, "s") == 0 and again.asked == ["u1", "u3"]
    assert {r["qid"]: r["content"] for r in screen._jsonl(out)} == {f"q{n}": f"u{n}" for n in range(4)}


def test_gsm8k_is_graded_as_the_general_check_grades_it(tmp_path):
    items, out = tmp_path / "items", tmp_path / "graded.jsonl"
    screen._dump(items, [{"id": f"g{n}", "question": f"q{n}", "answer": "18"} for n in range(3)])
    answers = {"q0": "18", "q1": "16 - 3 - 4 = 9, and 9 * 2 = 18", "q2": "17"}  # restated working grades wrong
    assert screen.ask_gsm8k(FakeClient(frozenset({"q2"}), answers), items, out) == 1 and not out.exists()
    assert screen.ask_gsm8k(FakeClient(answers=answers), items, out) == 0
    assert [(r["right"], r["tokens"]) for r in screen._jsonl(out)] == [(True, 5), (False, 5), (False, 5)]


def test_the_exam_prompt_is_halos():
    source = (Path(screen.__file__).resolve().parents[2] / "halo/environments/tasks/qa.py").read_text()
    named = {
        target.id: node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    letters = ast.literal_eval(named["MULTIPLE_CHOICE_LETTERS"])
    prompt = eval(
        compile(ast.Expression(named["EXAM_SYSTEM_PROMPT"]), "qa", "eval"), {"MULTIPLE_CHOICE_LETTERS": letters}
    )  # noqa: S307
    assert prompt.format(search_instruction="") == screen.EXAM_PROMPT


def test_drawn_sets_hold_every_null_and_no_question_of_the_general_check(tmp_path, monkeypatch):
    asked = []

    def page(dataset, config, split, offset, length):
        asked.append((split, offset, length))
        return {"rows": [{"row_idx": offset, "row": {"question": "q", "answer": "x #### 1,200"}}]}

    monkeypatch.setattr(screen, "fetch_page", page)
    rows = [{"id": f"n{n}", "kinds": ["null"]} for n in range(4)]
    screen._dump(tmp_path / "synth", rows + [{"id": f"a{n:02}", "kinds": ["ok"]} for n in range(60)])
    shas = screen.draw_sets(tmp_path / "synth", tmp_path / "out")
    assert shas == screen.draw_sets(tmp_path / "synth", tmp_path / "again")
    drawn = screen._jsonl(tmp_path / "out/picker100.jsonl")
    assert sum("null" in r["kinds"] for r in drawn) == 4 and len(drawn) == 4 + screen.PICKER_ANSWERABLE
    assert asked[0] == ("test", 250, 50)  # the general check reads rows 0 to 249
    assert screen._jsonl(tmp_path / "out/gsm8k-dev50.jsonl") == [
        {"id": "gsm8k-test-250", "question": "q", "answer": "1200"}
    ]
