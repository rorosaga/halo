"""hf_jobs.sh's job_id: the job id in `hf jobs run`'s output, in the current CLI's "id: X" and the older "id=X"."""

import re
import subprocess
from pathlib import Path

HF_JOBS = Path(__file__).resolve().parents[1] / "hf_jobs.sh"
ID = "6b19738427757469b96ff38e"


def job_id(output: str) -> tuple[int, str]:
    m = re.search(r"^job_id\(\) \{\n.*?^\}\n", HF_JOBS.read_text(), re.S | re.M)
    assert m, "hf_jobs.sh has no job_id()"
    script = "set -euo pipefail\n" + m.group(0) + 'got=$(job_id <<<"$1"); echo "[$got]"\n'
    proc = subprocess.run(["bash", "-c", script, "x", output], capture_output=True, text=True, check=False)
    return proc.returncode, proc.stdout.strip()


def test_the_current_cli_output():
    # as `hf jobs run --detach` printed it on 9 Dec (colour codes included)
    out = (
        "\x1b[32m✓ Job started\x1b[0m\n"
        f"  id: {ID}\n  name: hc-bench\n  url: https://huggingface.co/jobs/someone/{ID}\n"
    )
    assert job_id(out) == (0, f"[{ID}]")


def test_the_older_cli_output():
    assert job_id(f"id={ID} status=RUNNING\n") == (0, f"[{ID}]")


def test_no_id_is_empty_and_does_not_end_a_strict_script():
    # a dry run prints the configuration and no id; the caller then says so itself
    assert job_id("Job configuration:\n  image  some/image\n(dry run) Job not submitted.\n") == (0, "[]")


def test_an_id_inside_a_url_or_a_word_is_not_taken_for_the_job_id():
    assert job_id(f"  url: https://huggingface.co/jobs/someone/{ID}\n  grid={ID}\n") == (0, "[]")
