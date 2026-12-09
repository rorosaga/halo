"""bench_public.py: the plan, LongMemEval's judge prompts and reading, the question set, scoring and pairing."""

import json
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL))
import bench_public as bp

INPUTS = {k: f"/x/{k}" for k in bp.INPUTS}
PLAN = {
    "models": [
        {"tag": "base", "path": bp.BASE, "readings": ["lme"]},
        {"tag": "e1", "path": "/mnt/halo/checkpoints/e1", "readings": ["lme", "locomo"]},
    ],
    "inputs": INPUTS,
}


def test_check_plan():
    assert bp.check_plan(PLAN) is None
    bad = [
        {**PLAN, "models": []},
        {**PLAN, "models": [{"tag": "E 1", "path": "/mnt/halo/x", "readings": ["lme"]}]},
        {**PLAN, "models": [{"tag": "a", "path": "/local/x", "readings": ["lme"]}]},
        {**PLAN, "models": [{"tag": "a", "path": "other/model", "readings": ["lme"]}]},
        {**PLAN, "models": [{"tag": "a", "path": "/mnt/halo/x", "readings": ["sleep"]}]},
        {**PLAN, "models": [{"tag": "a", "path": "/mnt/halo/x", "readings": []}]},
        {**PLAN, "inputs": {"lme": "/x"}},
    ]
    for plan in bad:
        assert bp.check_plan(plan)


def test_the_judge_prompts_are_longmemevals():
    # sha256 prefixes of the templates as copied from evaluate_qa.py (commit 9e0b455f) and checked against it
    assert bp.prompt_shas() == {
        "plain": "fba020ba3d57",
        "temporal": "8d33a5fdd83a",
        "update": "183a9b3a6197",
        "preference": "741ee3bcbea7",
        "abstention": "5c0b365a1e1d",
    }
    assert bp.anscheck_prompt("multi-session", "q", "a", "r") == bp._PLAIN.format("q", "a", "r")
    assert bp.anscheck_prompt("single-session-user", "q", "a", "r") == bp._PLAIN.format("q", "a", "r")
    assert "off-by-one" in bp.anscheck_prompt("temporal-reasoning", "q", "a", "r")
    assert "updated answer" in bp.anscheck_prompt("knowledge-update", "q", "a", "r")
    assert "Rubric: a" in bp.anscheck_prompt("single-session-preference", "q", "a", "r")
    assert "unanswerable" in bp.anscheck_prompt("temporal-reasoning", "q", "a", "r", abstention=True)


def test_label_reads_yes_anywhere_as_longmemeval_does():
    assert bp.label("Yes")
    assert bp.label("yes.")
    assert not bp.label("No")
    assert bp.label("Answer: YES")


def test_lme_rows_mark_parts_and_abstention():
    data = [
        {
            "question_id": i,
            "question_type": t,
            "question": f"q{i}",
            "answer": a,
            "question_date": "2023/05/30 (Tue) 10:00",
        }
        for i, t, a in (("b1", "multi-session", 3), ("a2_abs", "temporal-reasoning", "not said"), ("c3", "x", "y"))
    ]
    rows = bp.lme_rows({"heldout": ["b1", "a2_abs"]}, data, {"lme:b1"})
    assert [r["qid"] for r in rows] == ["lme:a2_abs", "lme:b1"]
    a, b = rows
    assert a["abstention"] and a["kind"] == "unanswerable" and a["category"] == "abstention"
    assert a["question_type"] == "temporal-reasoning" and a["part"] == "unread"
    assert b["answer"] == "3" and b["part"] == "dev" and b["today"] == "2023-05-30" and b["bank"] == "lme-b1"


class FakeJudge:
    def __init__(self, reply):
        self.reply, self.prompts = reply, []

    def many(self, jobs):
        self.prompts += [p for _, p, _ in jobs]
        return [self.reply(p) for _, p, _ in jobs]


def qset():
    rows = [
        ("lme:a", "multi-session", False, "dev"),
        ("lme:b", "temporal-reasoning", False, "unread"),
        ("lme:c_abs", "knowledge-update", True, "dev"),
    ]
    return {
        q: {"qid": q, "question_type": t, "abstention": ab, "part": p, "question": q, "answer": "gold"}
        for q, t, ab, p in rows
    }


def test_empty_answers_are_wrong_without_a_call():
    qs = qset()
    rows = [
        {"qid": "lme:a", "answer": "it was 3", "status": "answer"},
        {"qid": "lme:b", "answer": None, "status": "no_answer"},
        {"qid": "lme:c_abs", "answer": "  ", "status": "answer"},
    ]
    j = FakeJudge(lambda p: "yes")
    labels = bp.judge_rows(rows, qs, j)
    assert len(j.prompts) == 1 and "it was 3" in j.prompts[0]
    assert labels["lme:a"]["right"] and not labels["lme:b"]["right"] and labels["lme:b"]["empty"]
    m = bp.score_model(rows, qs, labels)
    assert m["overall"] == {"right": 1, "n": 3, "accuracy": 0.3333}
    assert m["abstention"]["n"] == 1 and m["answerable"]["right"] == 1
    assert m["by_part"]["dev"] == {"right": 1, "n": 2, "accuracy": 0.5}
    assert m["by_type"]["knowledge-update"]["n"] == 1  # an abstention question stays in its own type, as there
    assert m["empty_answers"] == 2 and m["loop_status"] == {"answer": 2, "no_answer": 1}


def test_abstention_questions_get_the_abstention_prompt():
    qs = qset()
    j = FakeJudge(lambda p: "no")
    bp.judge_rows([{"qid": "lme:c_abs", "answer": "I don't know"}], qs, j)
    assert j.prompts[0] == bp._ABSTENTION.format("lme:c_abs", "gold", "I don't know")


def test_paired_and_mcnemar():
    a = {str(i): {"right": i < 6} for i in range(10)}
    b = {str(i): {"right": i < 2} for i in range(10)}
    p = bp.paired(a, b)
    assert (p["n"], p["diff"], p["only_a"], p["only_b"]) == (10, 4, 4, 0)
    assert p["lo"] <= 4 <= p["hi"]
    assert p["mcnemar_p"] == 0.125
    assert bp.mcnemar(0, 0) == 1.0


def test_reading_dispatch(monkeypatch):
    seen = []
    monkeypatch.setattr(bp.dev, "read_ask", lambda *a: seen.append(("ask", a)) or [])
    monkeypatch.setattr(bp.blend_sweep, "read", lambda *a: seen.append(("picker", a)) or [])
    plan = json.loads(json.dumps(PLAN))
    bp.reading("lme", plan, plan["models"][1])
    bp.reading("locomo", plan, plan["models"][1])
    assert seen == [
        ("ask", ("/x/lme", "/x/banks", 0, "bench:e1")),
        ("picker", ("dev200", "/x/locomo", "/mnt/halo/checkpoints/e1")),
    ]


def test_flip_turns_a_pair_around():
    p = {"n": 200, "a_right": 102, "b_right": 80, "only_a": 40, "only_b": 18, "diff": 22, "low": 7, "high": 37}
    f = bp._flip({**p, "mcnemar_p": 0.005})
    assert (f["a_right"], f["b_right"], f["only_a"], f["only_b"], f["diff"], f["low"], f["high"]) == (
        80,
        102,
        18,
        40,
        -22,
        -37,
        -7,
    )
