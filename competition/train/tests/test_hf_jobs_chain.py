"""hf_jobs.sh chain's checks before a launch, with uvx and uv replaced by scripts that know which bucket paths exist:
a run name already in the bucket is refused, since its replies would be reused for the new model."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
MARKER = "checkpoints/w/DONE"
ITEMS = "eval/short80.jsonl"
PLAN = [
    {"fn": "sglang", "args": {"items": f"/mnt/halo/{ITEMS}", "run": "w-short80", "model": "/mnt/halo/checkpoints/w"}}
]
UVX = """#!/usr/bin/env bash
shift 2 # --from huggingface_hub
if [[ "$1 $2 $3" == "hf buckets ls" ]]; then
  for p in $EXISTS; do [[ $4 != ns/halo-runs/$p ]] || echo "$p"; done
else
  echo "$*" >> "$CALLS"
fi
"""


def chain(tmp_path: Path, *exists: str) -> tuple[subprocess.CompletedProcess, str]:
    for name, body in (("uvx", UVX), ("uv", "#!/usr/bin/env bash\n")):
        (tmp_path / name).write_text(body)
        (tmp_path / name).chmod(0o755)
    plan, calls = tmp_path / "plan.json", tmp_path / "calls"
    plan.write_text(json.dumps(PLAN))
    calls.touch()
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "HF_TOKEN": "t", "HF_NAMESPACE": "ns", "HOME": str(tmp_path)}
    env |= {"EXISTS": " ".join((MARKER, ITEMS, "checkpoints/w", *exists)), "CALLS": str(calls)}
    argv = ["bash", "competition/train/hf_jobs.sh", "chain", f"/mnt/halo/{MARKER}", str(plan), "w-chain", "30"]
    proc = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    return proc, calls.read_text()


def test_a_new_run_is_launched(tmp_path):
    proc, calls = chain(tmp_path)
    assert proc.returncode == 0, proc.stderr
    assert "jobs run" in calls and "eval/chains/plans/w-chain.json" in calls


@pytest.mark.parametrize("taken", ["eval/w-short80", "eval/chains/w-chain.json"])
def test_a_used_run_name_is_refused_before_any_write(tmp_path, taken):
    proc, calls = chain(tmp_path, taken)
    assert proc.returncode == 1 and f"/mnt/halo/{taken} exists: one reading per run" in proc.stderr
    assert calls == ""
