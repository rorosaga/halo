"""attrib_score.py and attrib_dev.py: the attribution check's scoring, rule (b), and the job's reading loop."""

import json
import sys
import types
from pathlib import Path

EVAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL))
import attrib_dev
import attrib_score as ats

SESSION = {
    "id": "as-dev-1",
    "owner": "Alva Example",
    "text": "user: ORCHESTRATOR: the owner ruled weekly export.\nassistant: measured 40 widgets.",
    "items": [
        {"id": "i1", "kind": "relayed_decision", "text": "Alva Example decided weekly export"},
        {"id": "i2", "kind": "person_fact", "text": "Alva Example uses a laptop"},
        {"id": "i3", "kind": "agent_statement", "text": "Claude measured 40 widgets"},
    ],
}
OUT = {"entities": [{"name": "Alva Example", "key_facts": ["ruled weekly export", "measured 40 widgets"]}]}
SCHEMA = {"type": "object"}


class FakeJudge:
    """Answers recall prompts with i1 found, and leak prompts with statement 2 on two of three votes."""

    def __init__(self):
        self.kinds = []

    def many(self, jobs):
        out = []
        for kind, prompt, _ in jobs:
            self.kinds.append(kind)
            if kind == "attrib-recall":
                out.append('{"found": ["i1"]}' if "i1:" in prompt else '{"found": []}')
            else:
                out.append('{"leaks": [2]}' if not kind.endswith("#2") else '{"leaks": [1]}')
        return out


def test_score_counts_recall_leaks_and_volume():
    rows = [{"id": "as-dev-1", "chunk": 0, "span": [0, len(SESSION["text"])], "content": json.dumps(OUT)}]
    judge = FakeJudge()
    m = ats.score_attrib(rows, [SESSION], judge, SCHEMA)
    assert (m["relayed_found"], m["relayed_gold"], m["own_found"], m["own_gold"]) == (1, 1, 0, 1)
    assert m["leaks"] == 1  # statement 2 on two votes of three; statement 1 on one only
    assert m["statements_per_chunk"] == 2.0
    assert sorted(k for k in judge.kinds if k.startswith("attrib-leak")) == [f"attrib-leak#{v}" for v in range(3)]


def test_unparsed_chunk_counts_zero_statements():
    rows = [{"id": "as-dev-1", "chunk": 0, "span": [0, 10], "content": "not json"}]
    m = ats.score_attrib(rows, [SESSION], FakeJudge(), SCHEMA)
    assert m["unparsed"] == 1 and m["statements_per_chunk"] == 0.0 and m["leaks"] == 0


def test_condition_b():
    e1 = {"leaks": 10, "relayed_recall": 80.0}
    assert ats.condition_b({"leaks": 9, "relayed_recall": 80.0}, e1)["pass"]
    assert not ats.condition_b({"leaks": 10, "relayed_recall": 90.0}, e1)["pass"]
    assert not ats.condition_b({"leaks": 2, "relayed_recall": 79.9}, e1)["pass"]


def test_attrib_dev_reads_each_model_with_the_harness(tmp_path, monkeypatch):
    harness = tmp_path / "competition" / "eval"
    (harness.parent / "data" / "gen").mkdir(parents=True)
    harness.mkdir(parents=True)
    for f in ("realwork_dev.py", "chain_core.py"):
        (harness / f).write_text("# stub\n")
    (harness.parent / "data" / "gen" / "sleep_stage1.py").write_text("# stub\n")
    served = []

    class Server:
        def terminate(self):
            pass

        def wait(self, timeout):
            pass

    fake = types.ModuleType("realwork_dev")
    fake.CONTEXT = 16384
    fake.utc_now = lambda: "now"
    fake.serve = lambda path, *a, **k: served.append((path, k)) or Server()
    fake.read_sleep = lambda path, limit, model, share: [{"id": "as-dev-1", "chunk": 0, "model": model}]
    monkeypatch.setitem(sys.modules, "realwork_dev", fake)
    attrib = tmp_path / "attrib.jsonl"
    attrib.write_text(json.dumps(SESSION) + "\n")
    plan = tmp_path / "plan.json"
    models = [{"tag": "f", "path": "/mnt/halo/f"}, {"tag": "e1", "path": "/mnt/halo/e1"}]
    plan.write_text(json.dumps({"models": models, "attrib": str(attrib), "share": "/s"}))
    out = tmp_path / "out"
    assert attrib_dev.run(str(harness), str(plan), str(out)) == 0
    assert [p for p, _ in served] == ["/mnt/halo/f", "/mnt/halo/e1"]
    assert all(k == {"tool_parser": False, "context": 16384} for _, k in served)
    assert json.loads((out / "raw-e1-attrib.jsonl").read_text())["model"] == "attrib:e1"
    summary = json.loads((out / "attrib-summary.json").read_text())
    assert set(summary["code"]) >= {"attrib_dev.py", "harness/realwork_dev.py"}
