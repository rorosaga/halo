"""run.command of competition/submission.yaml, as written: the short run from our checkout, and on the base commit
(which has no competition/eval) the same run from our eval code fetched at the pinned commit.

The fork is stood in for by a local git repository holding this checkout's eval code, the held-out URL by a local
file, and `python -m memeval` by a stand-in that records its arguments; everything else is the command's own text.
"""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[1]
REPO = EVAL.parents[1]
MANIFEST = REPO / "competition" / "submission.yaml"
FORK = "https://github.com/rorosaga/halo"
ITEMS_URL = "https://huggingface.co/datasets/rorosaga/checkable-memory-data/resolve/main/heldout.jsonl"


def _command() -> str:
    text = MANIFEST.read_text()
    run = text[text.index("\nrun:\n") :]
    m = re.search(r'^  command: "((?:[^"\\]|\\.)*)"', run, re.M)
    assert m, "no run.command"
    return m.group(1)


def _bootstrap() -> bool:
    return "MEMEVAL_SHORT=1" in _command() and FORK in _command()


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


def _fork(tmp: Path) -> str:
    """A git repository with this checkout's competition/eval and competition/data/gen; returns its commit."""
    src = tmp / "fork"
    for part in ("competition/eval", "competition/data/gen"):
        shutil.copytree(REPO / part, src / part, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
    _git("init", "-q", cwd=src)
    _git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=src)
    _git("add", "-A", cwd=src)
    _git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "eval", cwd=src)
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=src, capture_output=True, text=True).stdout.strip()


def _stub_python(tmp: Path) -> tuple[Path, Path]:
    log = tmp / "calls.jsonl"
    py = tmp / "py"
    py.write_text(
        "#!/bin/bash\n"
        "if [[ $1 == -m && $2 == memeval ]]; then\n"
        f"  {sys.executable} -c \"import json,sys; open(sys.argv[1],'a').write(json.dumps(sys.argv[2:])+chr(10))\" "
        f'{log} "$PWD" "${{@:3}}"\n'
        '  if [[ $3 == short-items ]]; then out=""; while (($#)); do [[ $1 == --out ]] && out=$2; shift; done; '
        'echo "{}" > "$out"; fi\n'
        "  exit 0\nfi\n"
        f'exec {sys.executable} "$@"\n'
    )
    py.chmod(0o755)
    return py, log


def _run(tmp: Path, cwd: Path, sha: str) -> tuple[subprocess.CompletedProcess, list]:
    py, log = _stub_python(tmp)
    items = tmp / "heldout.jsonl"
    items.write_text("{}\n")
    cmd = re.sub(r"P=\S+?;", f"P={sha};", _command()).replace(FORK, f"file://{tmp / 'fork'}")
    cmd = cmd.replace(ITEMS_URL, str(items))
    (tmp / "t").mkdir(exist_ok=True)
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "PYTHON": str(py), "TMPDIR": str(tmp / "t"),
           "HOME": str(tmp), "MEMEVAL_BASE_URL": "http://127.0.0.1:9/v1", "MEMEVAL_MODEL": "m"}  # fmt: skip
    proc = subprocess.run(["/bin/sh", "-c", cmd], cwd=cwd, env=env, capture_output=True, text=True, check=False)
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return proc, calls


@pytest.mark.skipif(not _bootstrap(), reason="run.command is not the short run with a pinned fallback")
def test_on_the_base_commit_the_command_runs_our_pinned_eval_code(tmp_path):
    sha = _fork(tmp_path)
    base = tmp_path / "base-checkout"  # Halo at base_commit: no competition/eval
    base.mkdir()
    proc, calls = _run(tmp_path, base, sha)
    assert proc.returncode == 0, proc.stderr
    fetched = tmp_path / "t" / f"halo-eval-{sha}"
    assert (fetched / "competition/eval/run.sh").is_file()
    assert [c[1] for c in calls] == ["short-items", "run"]
    assert all(c[0] == str(base) for c in calls)
    assert "(short run)" in proc.stderr
    again, calls2 = _run(tmp_path, base, sha)  # a second run reuses the fetched code
    assert again.returncode == 0 and len(calls2) == 4


@pytest.mark.skipif(not _bootstrap(), reason="run.command is not the short run with a pinned fallback")
def test_on_our_commit_the_command_runs_the_checkout_and_fetches_nothing(tmp_path):
    _fork(tmp_path)
    proc, calls = _run(tmp_path, REPO, "0" * 40)  # a pin that cannot be fetched: never needed here
    assert proc.returncode == 0, proc.stderr
    assert not list((tmp_path / "t").glob("halo-eval-*"))
    assert [c[1] for c in calls] == ["short-items", "run"]


@pytest.mark.skipif(not _bootstrap(), reason="run.command is not the short run with a pinned fallback")
def test_the_pin_is_a_commit_whose_eval_code_is_this_checkouts():
    pin = re.search(r"P=(\S+?);", _command()).group(1)
    assert re.fullmatch(r"[0-9a-f]{40}", pin), f"run.command's pin is {pin!r}: set it to the commit of the eval code"
    known = subprocess.run(["git", "cat-file", "-e", f"{pin}^{{commit}}"], cwd=REPO, capture_output=True)
    if known.returncode:
        pytest.skip(f"{pin} is not in this clone")
    diff = subprocess.run(
        ["git", "diff", "--quiet", pin, "--", "competition/eval", "competition/data/gen"], cwd=REPO, check=False
    )
    assert diff.returncode == 0, f"competition/eval or data/gen changed since the pin {pin[:12]}: pin the new commit"
