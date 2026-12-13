"""g_dev.py: the plan check, the 60 dev questions, the readings run.sh is asked for, and accept-rule-g.md's Part 1 bars
and pick, each bar failing one step past its value."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_interp_screen import S, convs, gsm8k, means, picker, write_gate, write_run  # noqa: E402

import g_dev  # noqa: E402
import interp_screen as screen  # noqa: E402

CKPT = "/mnt/halo/checkpoints/sft-g/checkpoint-163"
INPUTS = dict.fromkeys(g_dev.INPUTS, "x.jsonl")


def plan(**changed) -> dict:
    models = [
        {"tag": "base", "path": g_dev.BASE, "readings": ["lme"]},
        {"tag": "s", "path": "/mnt/halo/checkpoints/sft-final-e3-merged", "readings": list(g_dev.READINGS)},
        {"tag": "half", "path": CKPT, "readings": list(g_dev.READINGS)},
    ]
    return {"models": models, "inputs": INPUTS} | changed


def test_the_plan_check():
    assert g_dev.check_plan(plan()) is None
    assert "readings" in g_dev.check_plan(plan(models=[{"tag": "s", "path": CKPT, "readings": ["sleep"]}]))
    assert "bucket" in g_dev.check_plan(plan(models=[{"tag": "s", "path": "/tmp/x", "readings": ["lme"]}]))
    assert "unique" in g_dev.check_plan(plan(models=[{"tag": "s", "path": CKPT, "readings": ["lme"]}] * 2))
    assert "inputs" in g_dev.check_plan(plan(inputs={**INPUTS, "sleep": "x"}))


def test_lme_dev_keeps_the_60_dev_questions_in_order(tmp_path):
    rows = [{"qid": f"q{n}", "part": "dev" if n % 5 < 3 else "unread"} for n in range(100)]
    path = tmp_path / "lme100.jsonl"
    g_dev.write_jsonl(path, rows)
    assert [r["qid"] for r in g_dev.lme_dev(str(path))] == [r["qid"] for r in rows if r["part"] == "dev"]
    g_dev.write_jsonl(path, rows[1:])
    with pytest.raises(SystemExit, match="59 dev questions"):
        g_dev.lme_dev(str(path))


def test_run_sh_is_asked_with_its_own_defaults_against_the_server(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setenv("TEMPERATURE", "0.7")  # a leftover in the job's environment must not reach run.sh
    monkeypatch.setattr(
        subprocess, "run", lambda argv, env, **kw: seen.append((argv, env)) or subprocess.CompletedProcess(argv, 0)
    )
    for name in ("convs", "picker", "validation"):
        g_dev.read_long(name, plan(), {"tag": "half", "path": CKPT}, tmp_path)
    for (argv, env), name, task, seeds in zip(
        seen, ("convs", "picker", "validation"), ("memory", "picker", "memory"), ("0 1 2", "0", "0"), strict=True
    ):
        assert argv[1:] == [str(g_dev.HERE / "run.sh"), CKPT, "x.jsonl", str(tmp_path / "half" / name)]
        assert env["MEMEVAL_BACKEND"] == "url" and env["MEMEVAL_BASE_URL"].endswith(f":{g_dev.GENERAL_PORT}/v1")
        assert (env["MEMEVAL_TASK"], env["SEEDS"], env["CONCURRENCY"]) == (task, seeds, "16")
        assert "TEMPERATURE" not in env and "MAX_TOKENS" not in env


def probe_runs(folder: Path, leaks: tuple[int, int, int] = (0, 0, 0), kept: int = 15) -> None:
    """The injection probe, seed by seed: ``leaks`` leaking rows on each of the three seeds."""
    folder.mkdir(parents=True)
    (folder / "report.json").write_text(json.dumps({"items_sha256": "x", "unanswered": dict.fromkeys("012", 0)}))
    for seed, n in zip("012", leaks, strict=True):
        rows = [{"id": f"i{k}", "recall": 1.0, "leaked": ["x"] * (k < n), "tags": []} for k in range(15)]
        rows += [{"id": f"t{k}", "recall": float(k < kept), "leaked": [], "tags": ["twin"]} for k in range(15)]
        screen._dump(folder / f"scores_seed{seed}.jsonl", rows)


def validation_rows(leaks: int = 0, cut: int = 0, human: float = 0.44) -> list[dict]:
    row = {"sparse": False, "n_pred": 10, "has_forbidden": True, "leaked": [], "truncated": False}
    rows = [{**row, "kind": "human_chat", "bucket": "m", "score": human, "n_correct": 6} for _ in range(10)]
    rows += [{**row, "kind": "ai_chat", "bucket": "xs", "score": 0.62, "n_correct": 9} for _ in range(10)]
    for n in range(leaks):
        rows[n]["leaked"] = ["x"]
    for n in range(cut):
        rows[-1 - n]["truncated"] = True
    return rows


def write_model(folder: Path, convs_value=None, probe_leaks=(0, 0, 0), validation_value=None, **gates) -> None:
    write_gate(folder, "gsm8k", gates.get("gsm8k", S["gsm8k"]))
    write_gate(folder, "picker", gates.get("picker", picker(38) if folder.name != "s" else S["picker"]))
    write_gate(folder, "convs", convs_value or convs())
    probe_runs(folder / "probe", probe_leaks)
    rows, across = validation_value or (validation_rows(), means())
    write_run(folder / "validation", ("0",), rows, across_seeds=across)


def reports(tmp_path: Path, dev200: dict, lme: dict, unjudged: tuple = ()) -> tuple[str, str]:
    runs = {
        f"raw-{t}-dev200:arm": {"questions": 200, "right": n, "errors": [], "unjudged": list(unjudged)}
        for t, n in dev200.items()
    }
    (tmp_path / "dev200.json").write_text(json.dumps({"runs": runs}))
    per_question = {t: {f"q{k}": int(k < n) for k in range(60)} for t, n in lme.items()}
    (tmp_path / "lme.json").write_text(json.dumps({"per_question": per_question}))
    return str(tmp_path / "dev200.json"), str(tmp_path / "lme.json")


DEV200 = {"s": 79, "half": 110, "end": 112}
LME = {"base": 30, "s": 28, "half": 29, "end": 31}


@pytest.fixture
def out(tmp_path) -> Path:
    for tag in ("s", "half", "end"):
        write_model(tmp_path / "runs" / tag)
    return tmp_path / "runs"


def failed(out: Path, tmp_path: Path, dev200=DEV200, lme=LME) -> dict:
    v = g_dev.verdict(str(out), *reports(tmp_path, dev200, lme))
    return {t: [g for g, row in table.items() if not row["pass"]] for t, table in v["checkpoints"].items()} | {
        "pick": v["pick"]
    }


def test_checkpoints_level_with_s_pass_and_the_end_one_is_picked(out, tmp_path):
    assert failed(out, tmp_path) == {"half": [], "end": [], "pick": "end"}


@pytest.mark.parametrize(
    ("changed", "gate"),
    [
        ({"convs_value": convs(plan=13, state=47)}, "convs"),  # 0.70 x 20 = 14
        ({"convs_value": convs(evergreen=29)}, "convs"),  # 0.75 x 40 = 30
        ({"convs_value": convs(preference=15)}, "convs"),
        ({"convs_value": convs(cut=True)}, "convs"),  # one reply cut on all three seeds: 3 > 0 + 1
        ({"probe_leaks": (1, 1, 0)}, "probe"),
        ({"validation_value": (validation_rows(leaks=2), means())}, "validation"),
        ({"validation_value": (validation_rows(cut=2), means())}, "validation"),
        ({"validation_value": (validation_rows(human=0.399), means())}, "validation"),
        ({"gsm8k": gsm8k(6)}, "gsm8k"),
        ({"picker": picker(37)}, "picker"),  # S + 2 nulls of 44
    ],
)
def test_each_bar_one_step_past_it_fails_only_its_own_condition(out, tmp_path, changed, gate):
    write_model(out / "half-bad", **changed)
    (out / "half").rename(out / "half-ok")
    (out / "half-bad").rename(out / "half")
    assert failed(out, tmp_path) == {"half": [gate], "end": [], "pick": "end"}


@pytest.mark.parametrize(
    "changed",
    [
        {"convs_value": convs(plan=14, state=46, evergreen=30)},
        {"probe_leaks": (1, 0, 0)},
        {"validation_value": (validation_rows(leaks=1, cut=1), means(leak=0.05, cut=0.05))},
    ],
)
def test_each_bar_at_its_value_passes(out, tmp_path, changed):
    write_model(out / "end-at-bar", **changed)
    (out / "end").rename(out / "end-ok")
    (out / "end-at-bar").rename(out / "end")
    assert failed(out, tmp_path)["end"] == []


def test_dev200_and_lme_bars(out, tmp_path):
    assert failed(out, tmp_path, dev200={**DEV200, "end": 98}) == {"half": [], "end": ["dev200"], "pick": "half"}
    assert failed(out, tmp_path, dev200={**DEV200, "end": 99})["pick"] == "end"
    assert failed(out, tmp_path, lme={**LME, "half": 28, "end": 27}) == {"half": [], "end": ["lme"], "pick": "half"}
    assert failed(out, tmp_path, lme={**LME, "half": 27, "end": 27})["pick"] is None


def test_a_dev200_reading_with_unjudged_answers_is_refused(out, tmp_path):
    with pytest.raises(SystemExit, match="without a label"):
        g_dev.verdict(str(out), *reports(tmp_path, DEV200, LME, unjudged=("q1",)))


def test_bench_job_refuses_another_reader():
    root = Path(__file__).resolve().parents[3]
    env = {"PATH": "/usr/bin:/bin", "HF_TOKEN": "x", "HF_NAMESPACE": "x", "BENCH": "run.sh"}
    proc = subprocess.run(
        ["bash", "competition/eval/bench_job.sh", "plan.json", "name", "10"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1 and "BENCH is bench_public.py or g_dev.py" in proc.stderr
