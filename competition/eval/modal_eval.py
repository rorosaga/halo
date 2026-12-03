"""Modal jobs that score a model with competition/eval/run.sh, on the public SGLang image or on the Halo image.

Run from the repository root:
  modal run competition/eval/modal_eval.py::smoke              both routes, base model, 14 short and 6 long items,
                                                               greedy and at temperature 0.15
  modal run competition/eval/modal_eval.py::tune                     the reference route on the smoke items, speed + seeds
  modal run competition/eval/modal_eval.py::full --items PATH        the reference route (transformers, Halo image), 3 seeds
  modal run competition/eval/modal_eval.py::crosscheck --items PATH  the same on SGLang; PATH is on the halo-runs Volume
Replies and reports land on the halo-runs Volume under /mnt/halo/eval/<run>/.
"""

import json
import os
import subprocess
import time
from pathlib import Path

import modal

HALO_TAG = "1.3.0"
BASE_MODEL = "mistralai/Ministral-3-8B-Instruct-2512-BF16"
COMPETITION = Path(__file__).resolve().parents[1]
EVAL = "/opt/hc/competition/eval"


def _image(ref: str) -> modal.Image:
    """``ref`` with the eval and the training prompt it loads, laid out as in the checkout."""
    return (
        modal.Image.from_registry(ref)
        .entrypoint([])
        .env({"HF_HOME": "/mnt/halo/hf", "TMPDIR": "/mnt/halo/tmp", "HALO_SCRATCH": "/mnt/halo/eval"})
        .add_local_dir(COMPETITION / "eval", EVAL, ignore=["**/__pycache__", "**/.ruff_cache"])
        .add_local_dir(COMPETITION / "data" / "gen", "/opt/hc/competition/data/gen", ignore=["**/__pycache__"])
    )


sglang_image = _image(f"public.ecr.aws/whitecircle/halo:sglang-0.5.22-{HALO_TAG}")
halo_image = _image(f"public.ecr.aws/whitecircle/halo:hopper-{HALO_TAG}")
volume = modal.Volume.from_name("halo-runs", create_if_missing=True, version=2)
app = modal.App("halo-hc-eval")


def _score(model: str, items: str, run: str, backend: str, seeds: str, temperature: float | None = None) -> dict:
    """Run run.sh once; return its headline per seed mean, the wall time and where the report is."""
    for sub in ("hf", "tmp", "eval"):
        Path("/mnt/halo", sub).mkdir(parents=True, exist_ok=True)
    out = f"/mnt/halo/eval/{run}"
    env = {**os.environ, "MEMEVAL_BACKEND": backend, "SEEDS": seeds}
    if temperature is not None:  # else run.sh's default
        env["TEMPERATURE"] = str(temperature)
    start = time.monotonic()
    proc = subprocess.run(["bash", f"{EVAL}/run.sh", model, items, out], env=env, check=False)
    wall = round(time.monotonic() - start)
    volume.commit()
    if proc.returncode:
        return {"run": run, "backend": backend, "exit": proc.returncode, "wall_s": wall}
    report = json.loads(Path(out, "report.json").read_text())
    spread = {k: {"mean": round(v["mean"], 4), "std": round(v["std"], 4)} for k, v in report["across_seeds"].items()}
    return {
        "run": run,
        "backend": backend,
        "temperature": temperature,
        "wall_s": wall,
        "across_seeds": spread,
        "usage": report["usage"],
    }


def _smoke_items(run: str) -> str:
    """The 14 smoke items plus 6 generated items of 16k tokens or more, in one file of ``run``'s own."""
    Path("/mnt/halo/eval").mkdir(parents=True, exist_ok=True)
    path, long_path = f"/mnt/halo/eval/{run}-items.jsonl", f"/mnt/halo/eval/{run}-long.jsonl"
    env = {**os.environ, "PYTHONPATH": EVAL}
    subprocess.run(
        [
            "python3",
            "-m",
            "memeval",
            "generate",
            "--split",
            "fresh",
            "--seed",
            "202",
            "--n",
            "6",
            "--buckets",
            "m",
            "l",
            "--out",
            long_path,
        ],
        env=env,
        check=True,
    )
    short = Path(f"{EVAL}/items/smoke_plus_fresh.jsonl").read_text()
    Path(path).write_text(short + Path(long_path).read_text())
    return path


# Each smoke route scores greedy and low-temperature sampling, to measure what three seeds change.
SMOKE_TEMPERATURE = 0.15


@app.function(image=sglang_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=60 * 60)
def smoke_sglang(model: str = BASE_MODEL) -> list[dict]:
    items = _smoke_items("smoke-sglang")
    return [
        _score(model, items, "smoke-sglang-t0", "sglang", "0 1 2", 0.0),
        _score(model, items, "smoke-sglang-t015", "sglang", "0 1 2", SMOKE_TEMPERATURE),
    ]


@app.function(image=halo_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=90 * 60)
def smoke_transformers(model: str = BASE_MODEL) -> list[dict]:
    items = _smoke_items("smoke-transformers")
    return [
        _score(model, items, "smoke-transformers-t0", "transformers", "0", 0.0),
        _score(model, items, "smoke-transformers-t015", "transformers", "0", SMOKE_TEMPERATURE),
    ]


# The tune job's wall-clock cap, set from the money left in its GO: each seed is its own run and lands on the Volume
# before the next starts, so the cap loses at most the seed in flight.
TUNE_TIMEOUT_S = 17 * 60


@app.function(image=halo_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=TUNE_TIMEOUT_S)
def tune_transformers(model: str = BASE_MODEL) -> list[dict]:
    """The reference route on the smoke items at run.sh's default sampling, one run per seed (spread and speed)."""
    items = _smoke_items("tune-transformers")
    return [
        _score(model, items, f"tune-transformers-default-seed{seed}", "transformers", str(seed)) for seed in range(3)
    ]


@app.function(image=halo_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=3 * 3600)
def full_transformers(items: str, run: str, model: str = BASE_MODEL, seeds: str = "0 1 2") -> dict:
    return _score(model, items, run, "transformers", seeds)


@app.function(image=sglang_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=3 * 3600)
def full_sglang(items: str, run: str, model: str = BASE_MODEL, seeds: str = "0 1 2") -> dict:
    return _score(model, items, run, "sglang", seeds)


@app.local_entrypoint()
def smoke(model: str = BASE_MODEL) -> None:
    calls = [smoke_sglang.spawn(model), smoke_transformers.spawn(model)]
    for result in (call.get() for call in calls):
        print(json.dumps(result, indent=2))


@app.local_entrypoint()
def tune(model: str = BASE_MODEL) -> None:
    print(json.dumps(tune_transformers.remote(model), indent=2))


@app.local_entrypoint()
def full(items: str, run: str = "base", model: str = BASE_MODEL, seeds: str = "0 1 2") -> None:
    """The reported number: transformers in the stock Halo image, run.sh's default sampling."""
    print(json.dumps(full_transformers.remote(items, run, model, seeds), indent=2))


@app.local_entrypoint()
def crosscheck(items: str, run: str = "base-sglang", model: str = BASE_MODEL, seeds: str = "0 1 2") -> None:
    """The same items on SGLang, to compare with the reference route; never a reported number."""
    print(json.dumps(full_sglang.remote(items, run, model, seeds), indent=2))
