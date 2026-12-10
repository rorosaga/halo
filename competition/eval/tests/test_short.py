"""The short reproduce run (run.sh MEMEVAL_SHORT=1, run.command): the stamped subset and the mode switch.

The subset's rule is fixed (memeval/short.py); its 40 ids are written out here, so a change of rule, of stamp or of
the split shows as a failure. MEMEVAL_HELDOUT, the path of the frozen held-out split (heldout.jsonl, on the Hub),
adds the check that the rule gives exactly these ids from it.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(EVAL), str(EVAL.parent / "data")]
from memeval import short
from memeval.items import load_items

IDS = [
    "hc-907100", "hc-907101", "hc-907102", "hc-907105", "hc-907106", "hc-907113", "hc-907117", "hc-907120",
    "hc-907121", "hc-907122", "hc-907123", "hc-907126", "hc-907135", "hc-907138", "hc-907140", "hc-907148",
    "hc-907149", "hc-907152", "hc-907155", "hc-907302", "hc-907306", "hc-907308", "hc-907312", "hc-907313",
    "hc-907320", "hc-907325", "hc-907401", "hc-907403", "hc-907404", "hc-907406", "hc-907408", "hc-907409",
    "hc-907413", "hc-907415", "hc-907422", "hc-907423", "hc-907426", "hc-907427", "hc-907429", "hc-907436",
]  # fmt: skip


def _row(rid: str, *, chars: int = 200, sparse: bool = False) -> dict:
    return {
        "id": rid,
        "source_type": "ai_chat",
        "date": "2026-01-02",
        "owner": "Ana",
        "content": ("user: hello there\n" * (chars // 18 + 1))[:chars],
        "gold": {"facts": [], "notes": []},
        "meta": {"sparse": sparse},
    }


def _write(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def test_the_stamp_is_the_sha_of_the_forty_ids():
    assert len(IDS) == short.SHORT_N == 40 and sorted(IDS) == IDS and len(set(IDS)) == 40
    assert short.ids_sha(IDS) == short.SHORT_SHA


def test_the_rule_keeps_headline_rows_read_in_one_part_in_id_order(tmp_path):
    rows = [_row(f"r{i:02d}") for i in range(10, 0, -1)]  # written in reverse id order
    rows += [_row("r00", sparse=True), _row("r005", chars=46_000), _row("r006", chars=44_000)]
    items = load_items(_write(tmp_path / "rows.jsonl", rows))
    # r00 is sparse and r005 is read in two parts (over 45,000 characters); r006 still fits one part
    assert short.select(items, n=4) == ["r006", "r01", "r02", "r03"]
    with pytest.raises(ValueError, match="only 11 rows"):
        short.select(items, n=12)


def test_a_split_that_gives_other_ids_is_refused(tmp_path):
    src = _write(tmp_path / "rows.jsonl", [_row(f"x{i:03d}") for i in range(45)])
    with pytest.raises(SystemExit, match="not the stamped"):
        short.write_subset(src, tmp_path / "out.jsonl")
    assert not (tmp_path / "out.jsonl").exists()


def test_the_subset_rows_are_written_as_they_are(tmp_path, monkeypatch):
    rows = [_row(f"x{i:03d}") for i in range(45)]
    src = _write(tmp_path / "rows.jsonl", rows)
    monkeypatch.setattr(short, "SHORT_SHA", short.ids_sha([f"x{i:03d}" for i in range(40)]))
    ids = short.write_subset(src, tmp_path / "out.jsonl")
    out = (tmp_path / "out.jsonl").read_text().splitlines()
    assert ids == [f"x{i:03d}" for i in range(40)]
    assert out == src.read_text().splitlines()[:40]  # byte for byte, source order


@pytest.mark.skipif(not os.environ.get("MEMEVAL_HELDOUT"), reason="MEMEVAL_HELDOUT (the frozen held-out file) not set")
def test_the_frozen_split_gives_the_stamped_ids(tmp_path):
    assert short.write_subset(os.environ["MEMEVAL_HELDOUT"], tmp_path / "short.jsonl") == IDS


# ---- run.sh's switch, with a stand-in for `python -m memeval` that records its arguments -----------------------------


def _run_sh(tmp: Path, env_extra: dict, out: str | None = None) -> tuple[subprocess.CompletedProcess, list[list[str]]]:
    log = tmp / "calls.jsonl"
    py = tmp / "py"
    py.write_text(
        "#!/bin/bash\n"
        "if [[ $1 == -m && $2 == memeval ]]; then\n"
        f"  {sys.executable} -c \"import json,sys; open(sys.argv[1],'a').write(json.dumps(sys.argv[2:])+chr(10))\" "
        f'{log} "${{@:3}}"\n'
        '  if [[ $3 == short-items ]]; then out=""; while (($#)); do [[ $1 == --out ]] && out=$2; shift; done; '
        'echo "{}" > "$out"; fi\n'
        "  exit 0\nfi\n"
        f'exec {sys.executable} "$@"\n'
    )
    py.chmod(0o755)
    items = _write(tmp / "items.jsonl", [_row("a")])
    env = {"PATH": "/usr/bin:/bin", "PYTHON": str(py), "MEMEVAL_BASE_URL": "http://127.0.0.1:9/v1",
           "MEMEVAL_MODEL": "m", "HOME": str(tmp), "TMPDIR": str(tmp), **env_extra}  # fmt: skip
    args = ["/bin/bash", str(EVAL / "run.sh"), "some/model", str(items)] + ([out] if out else [])
    proc = subprocess.run(args, env=env, capture_output=True, text=True, check=False)
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return proc, calls


def _flag(call: list[str], name: str) -> list[str]:
    i = call.index(name)
    vals = []
    for v in call[i + 1 :]:
        if v.startswith("--"):
            break
        vals.append(v)
    return vals


def test_short_mode_runs_seed_zero_on_the_stamped_subset_in_its_own_folder(tmp_path):
    proc, calls = _run_sh(tmp_path, {"MEMEVAL_SHORT": "1"})
    assert proc.returncode == 0, proc.stderr
    assert [c[0] for c in calls] == ["short-items", "run"]
    out = tmp_path / "memeval" / "model-short"
    assert _flag(calls[0], "--out") == [str(out / "items.short.jsonl")]
    assert _flag(calls[1], "--items") == [str(out / "items.short.jsonl")]
    assert _flag(calls[1], "--seeds") == ["0"]
    assert _flag(calls[1], "--out") == [str(out)]
    assert "(short run)" in proc.stderr


def test_the_full_mode_is_unchanged(tmp_path):
    proc, calls = _run_sh(tmp_path, {})
    assert proc.returncode == 0, proc.stderr
    assert [c[0] for c in calls] == ["run"]
    assert _flag(calls[0], "--items") == [str(tmp_path / "items.jsonl")]
    assert _flag(calls[0], "--seeds") == ["0", "1", "2"]
    assert _flag(calls[0], "--out") == [str(tmp_path / "memeval" / "model")]


def test_short_mode_refuses_what_would_change_the_subset(tmp_path):
    for extra in ({"LIMIT": "5"}, {"MEMEVAL_TASK": "picker"}, {"FEW_SHOT": "x.jsonl"}, {"MEMEVAL_SHORT": "yes"}):
        case = tmp_path / str(len(list(tmp_path.iterdir())))
        case.mkdir()
        proc, calls = _run_sh(case, {"MEMEVAL_SHORT": "1", **extra})
        assert proc.returncode == 2 and not calls, (extra, proc.stderr)


def test_a_refused_subset_stops_the_run(tmp_path):
    log = tmp_path / "x"
    # the real short-items on rows that are not the frozen split: run.sh stops before any run
    py = tmp_path / "py2"
    py.write_text(f'#!/bin/bash\nexec {sys.executable} "$@"\n')
    py.chmod(0o755)
    env = {"PATH": "/usr/bin:/bin", "PYTHON": str(py), "MEMEVAL_BASE_URL": "http://127.0.0.1:9/v1",
           "MEMEVAL_MODEL": "m", "HOME": str(tmp_path), "TMPDIR": str(tmp_path), "MEMEVAL_SHORT": "1"}  # fmt: skip
    items = _write(tmp_path / "rows.jsonl", [_row(f"x{i:03d}") for i in range(45)])
    p = subprocess.run(
        ["/bin/bash", str(EVAL / "run.sh"), "some/model", str(items), str(log)],
        env=env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    assert p.returncode == 2 and "not the stamped" in p.stderr
    assert not (log / "report.json").exists()
