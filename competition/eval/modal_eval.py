"""Modal jobs that score a model with competition/eval/run.sh, on the public SGLang image or on the Halo image.

Run from the repository root:
  modal run competition/eval/modal_eval.py::smoke              both routes, base model, 14 short and 6 long items,
                                                               greedy and at temperature 0.15
  modal run competition/eval/modal_eval.py::sglang --items PATH      the held-out numbers we report: SGLang image, one H100,
                                                                     3 seeds in turn; PATH is on the halo-runs Volume
  modal run competition/eval/modal_eval.py::tune                     transformers on the smoke items, speed + seeds
  modal run competition/eval/modal_eval.py::full --items PATH        transformers in the Halo image (the training reference),
                                                                     3 seeds, one H100 per seed in parallel, then one report
  modal run competition/eval/modal_eval.py::merge --items PATH --run RUN  one report over seeds from separate full calls
Put an items file on the Volume first: modal volume put halo-runs ITEMS.jsonl eval/NAME.jsonl (PATH /mnt/halo/eval/NAME.jsonl).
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


def _score(
    model: str,
    items: str,
    run: str,
    backend: str,
    seeds: str,
    temperature: float | None = None,
    prefill: int = 0,
    mode: str = "whole",
    role: str = "",
) -> dict:
    """Run run.sh once; return its headline per seed mean, the wall time and where the report is."""
    for sub in ("hf", "tmp", "eval"):
        Path("/mnt/halo", sub).mkdir(parents=True, exist_ok=True)
    out = f"/mnt/halo/eval/{run}"
    env = {**os.environ, "MEMEVAL_BACKEND": backend, "SEEDS": seeds, "MEMEVAL_MODE": mode, "MEMEVAL_ROLE": role}
    if temperature is not None:  # else run.sh's default
        env["TEMPERATURE"] = str(temperature)
    if prefill:  # else memeval.local.PREFILL_TOKENS
        env["PREFILL_TOKENS"] = str(prefill)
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
    """transformers on the smoke items at run.sh's default sampling, one run per seed (spread and speed)."""
    items = _smoke_items("tune-transformers")
    return [
        _score(model, items, f"tune-transformers-default-seed{seed}", "transformers", str(seed)) for seed in range(3)
    ]


# One seed's wall-clock cap on the transformers route, which bounds a GO's cost at 3 seeds x this many H100 hours.
FULL_SEED_TIMEOUT_S = 2 * 3600


@app.function(image=halo_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=FULL_SEED_TIMEOUT_S)
def full_transformers(items: str, run: str, model: str, seed: str, probe_prefill: int = 0) -> dict:
    """One seed on transformers, in its own container, under ``<run>/seed<n>``. With ``probe_prefill`` the
    items' batches at that padded-prompt cap are probed first, and the seed runs at it only if they all fit."""
    probe = None
    if probe_prefill:
        cmd = ["python", "-m", "memeval", "probe-prefill", "--items", items, "--model", model]
        cmd += ["--prefill-tokens", str(probe_prefill)]
        proc = subprocess.run(cmd, cwd=EVAL, env={**os.environ, "PYTHONPATH": EVAL}, capture_output=True, text=True)
        lines = proc.stdout.strip().splitlines()
        probe = json.loads(lines[-1]) if proc.returncode == 0 and lines else {"error": proc.stderr[-2000:]}
        Path(f"/mnt/halo/eval/{run}").mkdir(parents=True, exist_ok=True)
        Path(f"/mnt/halo/eval/{run}/probe_prefill.json").write_text(json.dumps(probe, indent=2))
    prefill = probe_prefill if probe and probe.get("fits") else 0
    return {"probe": probe, **_score(model, items, f"{run}/seed{seed}", "transformers", seed, prefill=prefill)}


@app.function(image=halo_image, volumes={"/mnt/halo": volume}, timeout=30 * 60)
def merge_seeds(items: str, run: str, seeds: list[str]) -> dict:
    """Score the seeds' replies together into ``<run>/report.json`` (mean and spread across seeds)."""
    volume.reload()
    replies = [f"/mnt/halo/eval/{run}/seed{s}/replies_seed{s}.jsonl" for s in seeds]
    out = f"/mnt/halo/eval/{run}/report.json"
    cmd = ["python", "-m", "memeval", "score", "--items", items, "--replies", *replies, "--out", out]
    subprocess.run(cmd, cwd=EVAL, env={**os.environ, "PYTHONPATH": EVAL}, check=True)
    volume.commit()
    report = json.loads(Path(out).read_text())
    return {k: {"mean": round(v["mean"], 4), "std": round(v["std"], 4)} for k, v in report["across_seeds"].items()}


@app.function(image=sglang_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=3 * 3600)
def full_sglang(
    items: str, run: str, model: str = BASE_MODEL, seeds: str = "0 1 2", mode: str = "whole", role: str = ""
) -> dict:
    return _score(model, items, run, "sglang", seeds, mode=mode, role=role)


@app.local_entrypoint()
def smoke(model: str = BASE_MODEL) -> None:
    calls = [smoke_sglang.spawn(model), smoke_transformers.spawn(model)]
    for result in (call.get() for call in calls):
        print(json.dumps(result, indent=2))


@app.local_entrypoint()
def tune(model: str = BASE_MODEL) -> None:
    print(json.dumps(tune_transformers.remote(model), indent=2))


@app.local_entrypoint()
def full(items: str, run: str = "base", model: str = BASE_MODEL, seeds: str = "0 1 2", probe_prefill: int = 0) -> None:
    """transformers in the stock Halo image, run.sh's default sampling, one container per seed: the route agreement
    check beside ``sglang``, practical for a model whose replies end (a looping reply holds its whole batch); the report covers the seeds that finished, and says which. ``probe_prefill`` (one seed only) probes a larger
    padded-prompt cap first and runs at it if it fits."""
    if probe_prefill and len(seeds.split()) != 1:
        raise SystemExit("--probe-prefill runs with one seed: every seed of a run must batch alike")
    calls = {seed: full_transformers.spawn(items, run, model, seed, probe_prefill) for seed in seeds.split()}
    done = []
    for seed, call in calls.items():
        try:
            result = call.get()
        except Exception as e:  # noqa: BLE001  a seed past its timeout is reported, the others still merge
            result = {"run": f"{run}/seed{seed}", "error": f"{type(e).__name__}: {e}"}
        print(json.dumps(result, indent=2))
        if "across_seeds" in result:
            done.append(seed)
    if done:
        print(json.dumps({"seeds": done, "across_seeds": merge_seeds.remote(items, run, done)}, indent=2))


@app.local_entrypoint()
def merge(items: str, run: str = "base", seeds: str = "0 1 2") -> None:
    """One report over seeds run by separate ``full`` calls (seed 0 first, the others after its measured cost)."""
    print(json.dumps(merge_seeds.remote(items, run, seeds.split()), indent=2))


@app.local_entrypoint()
def sglang(
    items: str,
    run: str = "base-sglang",
    model: str = BASE_MODEL,
    seeds: str = "0 1 2",
    mode: str = "whole",
    role: str = "",
) -> None:
    """The held-out numbers we report: SGLang 0.5.22 in its public image, run.sh's default sampling, the seeds in turn
    in one container (continuous batching, so a reply that loops to max_tokens holds only itself). ``mode`` and
    ``role`` are run.sh's MEMEVAL_MODE (whole | chunked) and MEMEVAL_ROLE (base | base-fewshot | tuned | hosted)."""
    print(json.dumps(full_sglang.remote(items, run, model, seeds, mode, role), indent=2))
