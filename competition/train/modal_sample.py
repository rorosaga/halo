"""Sample N completions per RL prompt from the merged SFT model in Halo's vLLM image (no weight sync needed).

Its own app, because Modal could not detect the Python of `halo:vllm-0.32.0-1.3.0` (image build failed on
2026-12-03): the SFT jobs in modal_app.py must not depend on this image. Unverified until that is fixed.
Run from the repo root: `modal run competition/train/modal_sample.py::sample --model-dir ... --prompts ... --out ...`
"""

import subprocess
from pathlib import Path

import modal

HALO_TAG = "1.3.0"
HERE = Path(__file__).resolve().parent

vllm_image = (
    modal.Image.from_registry(f"public.ecr.aws/whitecircle/halo:vllm-0.32.0-{HALO_TAG}")
    .entrypoint([])
    .env({"HF_HOME": "/mnt/halo/hf"})
    .add_local_dir(HERE / "reward", "/opt/hc/reward")
)
volume = modal.Volume.from_name("halo-runs", create_if_missing=True, version=2)
app = modal.App("halo-hc-ministral3-sample")


@app.function(image=vllm_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=4 * 3600)
def sample(model_dir: str, prompts: str, out: str, n: int = 8) -> int:
    rc = subprocess.run(
        ["python3", "/opt/hc/reward/sample_completions.py", model_dir, prompts, out, "--n", str(n)], check=False
    ).returncode
    volume.commit()
    return rc
