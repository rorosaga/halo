"""GGUF build of a merged checkpoint for local use on Modal: gguf_build.py (the same code as hf_jobs.sh's gguf lane).

llama.cpp at gguf_build.LLAMA_COMMIT converts to bf16, Q8_0 and Q4_K_M and checks the template (see gguf_build.py).
Files stay on the halo-runs volume. Run from the repo root:
  modal run --detach competition/train/modal_gguf.py::build --merged /mnt/halo/checkpoints/sft-a-e3-merged \
    --out /mnt/halo/gguf/sft-a-e3 --cases /mnt/halo/data/gguf-template-cases.json
"""

import sys
from pathlib import Path

import modal

sys.path.insert(0, str(Path(__file__).parent))
import gguf_build  # noqa: E402

image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("git", "cmake", "build-essential")
    .run_commands(
        *(" ".join(command) for command in gguf_build.setup_commands()),
        f"pip install -r {gguf_build.LLAMA}/requirements/requirements-convert_hf_to_gguf.txt",
        "pip install jinja2",
    )
    .add_local_file(Path(__file__).parent / "gguf_build.py", "/root/gguf_build.py")
)
volume = modal.Volume.from_name("halo-runs", version=2)
app = modal.App("halo-hc-gguf")


@app.function(image=image, cpu=16, memory=65536, volumes={"/mnt/halo": volume}, timeout=3 * 3600, retries=0)
def build(merged: str, out: str, cases: str) -> dict:
    """Convert ``merged`` to bf16, Q8_0 and Q4_K_M GGUF files in ``out``, check the template; write report.json."""
    report = gguf_build.build(merged, out, cases, kinds=("Q8_0", "Q4_K_M"), on_files=volume.commit)
    volume.commit()
    return report
