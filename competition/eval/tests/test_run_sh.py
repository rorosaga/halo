"""run.sh: which backend MEMEVAL_BACKEND=auto picks, and a clear refusal of docker where there is no docker CLI.

pick_backend is taken from run.sh as written and run with a stub interpreter (it imports sglang or torch only when
told to) and, when a case has one, a stub docker; PATH holds nothing else, so the machine's own docker is never seen.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

EVAL = Path(__file__).resolve().parents[1]
RUN_SH = EVAL / "run.sh"


def _function(name: str) -> str:
    text = RUN_SH.read_text()
    m = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.S | re.M)
    assert m, f"run.sh has no {name}()"
    return m.group(0)


def _stubs(tmp: Path, *, sglang: bool, torch: bool, docker: str | None) -> dict:
    bin_dir = tmp / "bin"
    bin_dir.mkdir()
    py = bin_dir / "py"
    py.write_text(
        "#!/bin/bash\n"
        f'[[ $2 == "import sglang" ]] && exit {0 if sglang else 1}\n'
        f'[[ $2 == "import torch, transformers" ]] && exit {0 if torch else 1}\n'
        "exit 3\n"
    )
    py.chmod(0o755)
    if docker is not None:  # "works" or "down": a CLI whose daemon answers, or one that does not
        d = bin_dir / "docker"
        d.write_text(f"#!/bin/bash\nexit {0 if docker == 'works' else 1}\n")
        d.chmod(0o755)
    return {"PATH": f"{bin_dir}:/usr/bin:/bin", "PY": str(py), "MODEL": "m"}


def _pick(tmp: Path, url: str = "", **kw) -> tuple[int, str]:
    env = _stubs(tmp, **kw)
    if url:
        env["MEMEVAL_BASE_URL"] = url
    proc = subprocess.run(
        ["/bin/bash", "-c", _function("pick_backend") + "pick_backend"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout.strip()


def test_auto_prefers_the_sglang_routes_our_numbers_come_from(tmp_path):
    cases = [
        ({"url": "http://x/v1", "sglang": True, "torch": True, "docker": "works"}, (0, "url")),
        ({"sglang": True, "torch": True, "docker": "works"}, (0, "sglang")),  # the SGLang image
        ({"sglang": False, "torch": True, "docker": "works"}, (0, "docker")),  # a GPU host with docker and torch
        ({"sglang": False, "torch": True, "docker": None}, (0, "transformers")),  # the Halo training image
        ({"sglang": False, "torch": True, "docker": "down"}, (0, "transformers")),
        ({"sglang": False, "torch": False, "docker": None}, (2, "")),
    ]
    for i, (kw, want) in enumerate(cases):
        case = tmp_path / str(i)
        case.mkdir()
        assert _pick(case, **kw) == want, kw


def test_docker_without_a_docker_cli_is_refused_with_the_way_out(tmp_path):
    items = tmp_path / "items.jsonl"
    items.write_text("{}\n")
    env = {
        **_stubs(tmp_path, sglang=False, torch=False, docker=None),
        "PYTHON": sys.executable,
        "MEMEVAL_BACKEND": "docker",
        "HOME": os.environ.get("HOME", "/tmp"),
    }
    proc = subprocess.run(
        ["/bin/bash", str(RUN_SH), "some/model", str(items), str(tmp_path / "out")],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert "needs a docker CLI" in proc.stderr and "leave MEMEVAL_BACKEND unset" in proc.stderr
