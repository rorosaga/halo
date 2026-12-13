"""bench_public.py: the plan, LongMemEval's judge prompts and reading, the question set, scoring and pairing."""

import hashlib
import json
import os
import subprocess
import sys
import types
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


def _run(right):
    return {"questions": 200, "right": right, "verbatim_share": 0.9, "abstained": 1, "picks": 2, "picks_exact": 2}


def _pair(a, b):
    return {
        "n": 200,
        "a_right": a,
        "b_right": b,
        "only_a": 0,
        "only_b": 0,
        "diff": a - b,
        "low": 0,
        "high": 0,
        "mcnemar_p": 1.0,
    }


def test_page_locomo_pairs_each_new_model_from_its_own_report(tmp_path):
    loc = tmp_path / "cicada-locomo"
    haiku = {"questions": 200, "right_gpt5mini_judge": 112}
    reps = {
        "graded": {"runs": {"base:arm": _run(102), "sftfinale3:arm": _run(80)}},
        "graded-e1": {
            "judge": "openai/gpt-5-mini",
            "haiku": haiku,
            "runs": {"e1:arm": _run(109)},
            "paired_vs_haiku": {"e1:arm": _pair(109, 112)},
            "paired_runs": {"base:arm - e1:arm": _pair(102, 109), "sftfinale3:arm - e1:arm": _pair(80, 109)},
        },
        "graded-f": {
            "haiku": haiku,
            "runs": {"f:arm": _run(100)},
            "paired_vs_haiku": {"f:arm": _pair(100, 112)},
            "paired_runs": {
                "base:arm - f:arm": _pair(102, 100),
                "sftfinale3:arm - f:arm": _pair(80, 100),
                "e1:arm - f:arm": _pair(109, 100),
            },
        },
    }
    for folder, rep in reps.items():
        (loc / folder).mkdir(parents=True)
        (loc / folder / "report.json").write_text(json.dumps(rep))
    d = bp.page_locomo(loc)
    assert {k: v["right"] for k, v in d["models"].items()} == {
        "base": 102,
        "s": 80,
        "e1": 109,
        "f": 100,
        "haiku_stored": 112,
    }
    assert d["paired"]["f-e1"]["diff"] == -9 and d["paired"]["e1-s"]["diff"] == 29 and "e1-f" not in d["paired"]
    assert [(r["number"], r["models"]) for r in d["reads"]] == [(4, ["e1"]), (5, ["f"])]
    (loc / "graded-f" / "report.json").unlink()
    assert "f" not in bp.page_locomo(loc)["models"]


# ---- another question set (LongMemEval-400) and inputs read in the bucket ------------------------------------------


def test_parts_keep_the_heldout_order_and_take_any_other():
    qs = qset()
    assert bp.parts_of(qs) == ["dev", "unread"]
    assert bp.parts_of({"x": {**qs["lme:b"]}}) == ["unread"]
    assert bp.parts_of({k: {**v, "part": "fresh400"} for k, v in qs.items()}) == ["fresh400"]


def test_score_lme_reads_a_set_with_another_part(tmp_path, monkeypatch, capsys):
    class Judge(FakeJudge):
        def __init__(self, out, budget, caches):
            super().__init__(lambda p: "yes")
            self.ledger = types.SimpleNamespace(spent=0.0)

    monkeypatch.setitem(sys.modules, "realwork_score", types.SimpleNamespace(Judge=Judge))
    qs = {k: {**v, "part": "fresh400"} for k, v in qset().items()}
    (tmp_path / "lme400.jsonl").write_text("".join(json.dumps(q) + "\n" for q in qs.values()))
    raw = tmp_path / "raw-g-lme.jsonl"
    raw.write_text("".join(json.dumps({"qid": q, "answer": "x", "status": "answer"}) + "\n" for q in qs))
    assert bp.score_lme(str(tmp_path / "lme400.jsonl"), str(tmp_path / "out"), [str(raw)], 0.1, []) == 0
    rep = json.loads((tmp_path / "out" / "report.json").read_text())
    assert rep["benchmark"] == "LongMemEval_S, lme400.jsonl" and rep["parts"] == {"fresh400": 3}
    assert rep["models"]["g"]["by_part"] == {"fresh400": {"right": 3, "n": 3, "accuracy": 1.0}}
    assert "fresh400 3" in capsys.readouterr().out


def test_score_lme_keeps_the_heldout_label(tmp_path, monkeypatch):
    class Judge(FakeJudge):
        def __init__(self, out, budget, caches):
            super().__init__(lambda p: "no")
            self.ledger = types.SimpleNamespace(spent=0.0)

    monkeypatch.setitem(sys.modules, "realwork_score", types.SimpleNamespace(Judge=Judge))
    (tmp_path / "lme100.jsonl").write_text("".join(json.dumps(q) + "\n" for q in qset().values()))
    raw = tmp_path / "raw-s-lme.jsonl"
    raw.write_text("".join(json.dumps({"qid": q, "answer": "x", "status": "answer"}) + "\n" for q in qset()))
    bp.score_lme(str(tmp_path / "lme100.jsonl"), str(tmp_path / "out"), [str(raw)], 0.1, [])
    rep = json.loads((tmp_path / "out" / "report.json").read_text())
    assert rep["benchmark"] == bp.HELDOUT_100
    assert list(rep["models"]["s"]["by_part"]) == ["dev", "unread"]


def test_run_records_the_sha_of_every_input(tmp_path, monkeypatch):
    inputs = {}
    for k in bp.INPUTS:
        (tmp_path / f"{k}.jsonl").write_text(f"{k}\n")
        inputs[k] = str(tmp_path / f"{k}.jsonl")
    plan = {"models": [{"tag": "base", "path": bp.BASE, "readings": ["lme"]}], "inputs": inputs}
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    server = types.SimpleNamespace(terminate=lambda: None, wait=lambda timeout: 0)
    monkeypatch.setattr(bp, "serve", lambda *a, **k: server)
    monkeypatch.setattr(bp.dev, "code_shas", lambda: {})
    monkeypatch.setattr(bp, "reading", lambda *a: [{"qid": "lme:a"}])
    monkeypatch.setattr(bp, "Path", lambda p: tmp_path / Path(p).name if str(p).startswith("/tmp/") else Path(p))
    assert bp.run(str(tmp_path / "plan.json"), str(tmp_path / "out")) == 0
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert summary["inputs_sha256"] == {k: hashlib.sha256(f"{k}\n".encode()).hexdigest() for k in bp.INPUTS}


def test_bench_job_reads_bucket_inputs_in_place(tmp_path):
    """bench_job.sh with a stand-in uvx: a bucket input is checked in the bucket and left out of the staged folder."""
    repo = EVAL.parents[1]
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "uvx").write_text(
        """#!/usr/bin/env bash
args="$*"
if [[ $args == *"buckets ls"* ]]; then
  for p in $IN_BUCKET; do [[ $args == *"team/halo-runs/$p "* ]] && { echo "$p"; exit 0; }; done; exit 0
fi
if [[ $args == *"jobs run"* ]]; then
  while (( $# )); do [[ $1 == -v && $2 == *:/opt/hc/bench ]] && { echo "STAGED: $(ls "${2%:/opt/hc/bench}" | tr '\\n' ' ')"; cat "${2%:/opt/hc/bench}/plan.json"; }; shift; done
  exit 0
fi
exit 1
"""
    )
    (fake / "uvx").chmod(0o755)
    (tmp_path / "lme.jsonl").write_text("{}\n")
    (tmp_path / "locomo.jsonl").write_text("{}\n")
    plan = {
        "models": [{"tag": "g", "path": "/mnt/halo/checkpoints/g", "readings": ["lme", "locomo"]}],
        "inputs": {
            "lme": str(tmp_path / "lme.jsonl"),
            "banks": "/mnt/halo/eval/banks.jsonl",
            "locomo": str(tmp_path / "locomo.jsonl"),
        },
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    env = {**os.environ, "PATH": f"{fake}:{os.environ['PATH']}", "HF_TOKEN": "x", "HF_NAMESPACE": "team"}
    job = ["bash", "competition/eval/bench_job.sh", str(tmp_path / "plan.json"), "run-x", "30", "--dry-run"]

    env["IN_BUCKET"] = "checkpoints/g/DONE eval/banks.jsonl"
    out = subprocess.run(job, cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert out.returncode == 0, out.stderr
    assert "banks in the bucket, /mnt/halo/eval/banks.jsonl" in out.stdout
    staged = json.loads(out.stdout[out.stdout.index("{") :])["inputs"]
    assert staged == {
        "lme": "/opt/hc/bench/lme.jsonl",
        "banks": "/mnt/halo/eval/banks.jsonl",
        "locomo": "/opt/hc/bench/locomo.jsonl",
    }
    assert "STAGED: lme.jsonl locomo.jsonl plan.json \n" in out.stdout

    env["IN_BUCKET"] = "checkpoints/g/DONE"  # the bucket input is missing: the job is not launched
    out = subprocess.run(job, cwd=repo, env=env, capture_output=True, text=True, check=False)
    assert out.returncode == 1 and "no /mnt/halo/eval/banks.jsonl in the bucket" in out.stderr
