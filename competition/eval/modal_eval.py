"""Modal jobs that score a model with competition/eval/run.sh, on the public SGLang image or on the Halo image.

Run from the repository root:
  modal run competition/eval/modal_eval.py::smoke              both routes, base model, 14 short and 6 long items,
                                                               greedy and at temperature 0.15
  modal run --detach competition/eval/modal_eval.py::sglang --items PATH   the held-out numbers we report: SGLang image, one H100,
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
import secrets
import subprocess
import time
import urllib.request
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
    mode: str = "chunked",
    role: str = "",
    few_shot: str = "",
    part_chars: int = 0,
    task: str = "memory",
) -> dict:
    """Run run.sh once; return its headline per seed mean, the wall time and where the report is. ``few_shot`` is
    run.sh's FEW_SHOT, a path in the eval folder (items/fewshot3.jsonl) or on the Volume; ``task`` is MEMEVAL_TASK."""
    for sub in ("hf", "tmp", "eval"):
        Path("/mnt/halo", sub).mkdir(parents=True, exist_ok=True)
    out = f"/mnt/halo/eval/{run}"
    env = {**os.environ, "MEMEVAL_BACKEND": backend, "SEEDS": seeds, "MEMEVAL_MODE": mode, "MEMEVAL_ROLE": role}
    env["MEMEVAL_TASK"] = task
    if temperature is not None:  # else run.sh's default
        env["TEMPERATURE"] = str(temperature)
    if prefill:  # else memeval.local.PREFILL_TOKENS
        env["PREFILL_TOKENS"] = str(prefill)
    if part_chars:  # else the training cut
        env["PART_CHARS"] = str(part_chars)
    if few_shot:
        env["FEW_SHOT"] = few_shot if few_shot.startswith("/") else f"{EVAL}/{few_shot}"
    start = time.monotonic()
    proc = subprocess.run(["bash", f"{EVAL}/run.sh", model, items, out], env=env, check=False)
    wall = round(time.monotonic() - start)
    volume.commit()
    if proc.returncode:
        return {"run": run, "backend": backend, "exit": proc.returncode, "wall_s": wall}
    report = json.loads(Path(out, "report.json").read_text())
    if task == "picker":
        scores = {seed: r["overall"]["score"] for seed, r in report["per_seed"].items()}
        return {"run": run, "backend": backend, "wall_s": wall, "score_per_seed": scores}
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


# The general check: the model on SGLang with Ministral's tool-call parser; IFEval-lite and the tool cases run beside
# it, and Halo's eval_env.py (absent from the SGLang image) reaches it from the Halo image through a Modal tunnel.
GENERAL = "/mnt/halo/eval/general"
GENERAL_PORT = 30000
HALO_EVALS = {  # name -> eval_env.py arguments; the sets are general/prep_halo_sets.py's output on the Volume
    "mmlu_pro": [
        "--env_type",
        "exam_qa",
        "--dataset",
        f"{GENERAL}/mmlu_pro_test300_seed0.jsonl",
        "--context_fields",
        "choices",
        "--group_by",
        "category",
    ],
    "gsm8k": ["--env_type", "exam_qa", "--dataset", f"{GENERAL}/gsm8k_test250.jsonl"],
    "gsm8k_tools": ["--env_type", "native_math", "--dataset", f"{GENERAL}/gsm8k_test250.jsonl"],
}


@app.function(image=halo_image, cpu=4, memory=8192, volumes={"/mnt/halo": volume}, timeout=60 * 60, retries=0)
def general_halo_client(base_url: str, api_key: str, served: str, out: str, limit: int = 0) -> dict:
    """Halo's eval_env.py on MMLU-Pro and GSM8K against ``base_url``, at temperature 0 and top-p 1; one JSON each."""
    Path(out).mkdir(parents=True, exist_ok=True)
    codes = {}
    for name, args in HALO_EVALS.items():
        argv = [
            "python",
            "scripts/environments/inference/eval_env.py",
            *args,
            "--prompt_field",
            "question",
            "--answer_field",
            "answer",
            "--base_url",
            base_url,
            "--api_key",
            api_key,
            "--model",
            served,
            "--num_examples",
            str(limit),
            "--temperature",
            "0",
            "--top_p",
            "1",
            "--max_tokens",
            "2048",
            "--max_workers",
            "16",
            "--output_path",
            f"{out}/{name}.json",
        ]
        with open(f"{out}/{name}.log", "w") as log:
            codes[name] = subprocess.run(
                argv, cwd="/workspace", stdout=log, stderr=subprocess.STDOUT, check=False
            ).returncode
        volume.commit()
    return codes


def _serve(model: str, key: str, log) -> subprocess.Popen:
    """SGLang on ``model`` with Ministral's tool-call parser and an API key; returns once it answers."""
    args = [
        "python3",
        "-m",
        "sglang.launch_server",
        "--model-path",
        model,
        "--served-model-name",
        "policy",
        "--host",
        "0.0.0.0",
        "--port",
        str(GENERAL_PORT),
        "--context-length",
        "32768",
        "--dtype",
        "bfloat16",
        "--random-seed",
        "0",
        "--tool-call-parser",
        "mistral",
        "--api-key",
        key,
    ]
    server = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT)
    request = urllib.request.Request(
        f"http://127.0.0.1:{GENERAL_PORT}/v1/models", headers={"Authorization": f"Bearer {key}"}
    )
    for _ in range(180):
        if server.poll() is not None:
            raise RuntimeError(f"SGLang exited with {server.returncode}; see {log.name}")
        try:
            urllib.request.urlopen(request, timeout=5)
            return server
        except OSError:
            time.sleep(5)
    server.terminate()
    raise RuntimeError(f"SGLang did not answer in 15 minutes; see {log.name}")


@app.function(image=sglang_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=90 * 60, retries=0)
def general_sglang(models: list[str], run: str, limit: int = 0) -> dict:
    """Each model in turn: served, then IFEval-lite and the tool cases here and Halo's sets from the Halo image."""
    results = {}
    for i, model in enumerate(models):
        out = f"{GENERAL}/{run}/model{i}"
        Path(out).mkdir(parents=True, exist_ok=True)
        Path(out, "model.txt").write_text(model + "\n")
        # the tunnel is public; only this run's two clients hold the key. Hex, since a urlsafe key can start with '-',
        # which SGLang's argument parser reads as a flag
        key = secrets.token_hex(24)
        start = time.monotonic()
        with open(f"{out}/server.log", "w") as log:
            server = _serve(model, key, log)
            try:
                with modal.forward(GENERAL_PORT) as tunnel:
                    halo = general_halo_client.spawn(f"{tunnel.url}/v1", key, "policy", out, limit)
                    argv = [
                        "python3",
                        f"{EVAL}/general/run_general.py",
                        "--base-url",
                        f"http://127.0.0.1:{GENERAL_PORT}/v1",
                        "--model",
                        "policy",
                        "--api-key-env",
                        "GENERAL_KEY",
                        "--out",
                        out,
                        "--cache-dir",
                        f"{GENERAL}/cache",  # one IFEval copy on the Volume, fetched once
                        "--concurrency",
                        "16",
                    ]
                    if limit:
                        argv += ["--ifeval-limit", str(limit)]
                    own = subprocess.run(argv, env={**os.environ, "GENERAL_KEY": key}, check=False).returncode
                    results[model] = {
                        "run_general": own,
                        "halo": halo.get(),
                        "wall_s": round(time.monotonic() - start),
                    }
            finally:
                server.terminate()
                server.wait(timeout=120)
                volume.commit()
    return results


@app.function(image=sglang_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=3 * 3600)
def full_sglang(
    items: str,
    run: str,
    model: str = BASE_MODEL,
    seeds: str = "0 1 2",
    mode: str = "chunked",
    role: str = "",
    temperature: float | None = None,
    few_shot: str = "",
    part_chars: int = 0,
    task: str = "memory",
) -> dict:
    return _score(
        model,
        items,
        run,
        "sglang",
        seeds,
        temperature=temperature,
        mode=mode,
        role=role,
        few_shot=few_shot,
        part_chars=part_chars,
        task=task,
    )


LLAMA_CPP = "/opt/llama.cpp"
LLAMA_CPP_COMMIT = "34bb65674c44"  # the build halo-train's GGUF files and template check came from
llamacpp_image = (
    modal.Image.from_registry("nvidia/cuda:12.8.1-devel-ubuntu24.04", add_python="3.12")
    .entrypoint([])
    .apt_install("git", "cmake", "build-essential")
    .run_commands(
        f"git clone https://github.com/ggml-org/llama.cpp {LLAMA_CPP} && git -C {LLAMA_CPP} checkout {LLAMA_CPP_COMMIT}",
        f"cmake -S {LLAMA_CPP} -B {LLAMA_CPP}/build -DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES=90 -DLLAMA_CURL=OFF"
        " -DCMAKE_EXE_LINKER_FLAGS=-Wl,--allow-shlib-undefined",
        f"cmake --build {LLAMA_CPP}/build --config Release -j 16 --target llama-server",
    )
    .env({"TMPDIR": "/mnt/halo/tmp"})
    .add_local_dir(COMPETITION / "eval", EVAL, ignore=["**/__pycache__", "**/.ruff_cache"])
    .add_local_dir(COMPETITION / "data" / "gen", "/opt/hc/competition/data/gen", ignore=["**/__pycache__"])
)


@app.function(image=llamacpp_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=3 * 3600)
def full_llamacpp(
    gguf: str, items: str, run: str, seeds: str = "0", slots: int = 12, slot_context: int = 32768
) -> dict:
    """One GGUF file served by llama-server (its own chat template, every layer on the GPU, ``slots`` requests in
    parallel with ``slot_context`` tokens each), scored by run.sh through its url backend as the SGLang runs are."""
    server = subprocess.Popen(
        [f"{LLAMA_CPP}/build/bin/llama-server", "-m", gguf, "--jinja", "-ngl", "99", "-c", str(slots * slot_context)]
        + ["-np", str(slots), "--host", "127.0.0.1", "--port", "8000", "--alias", "gguf"]
    )
    try:
        for _ in range(600):
            try:
                urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=5)
                break
            except OSError:
                time.sleep(2)
        else:
            raise RuntimeError("llama-server did not answer /health within 20 minutes")
        os.environ |= {
            "MEMEVAL_BASE_URL": "http://127.0.0.1:8000/v1",
            "MEMEVAL_MODEL": "gguf",
            "CONCURRENCY": str(slots),
        }
        return {"gguf": gguf, "slots": slots, "slot_context": slot_context, **_score(gguf, items, run, "url", seeds)}
    finally:
        server.terminate()
        server.wait(timeout=120)
        volume.commit()


CHAIN_STEPS = {"sglang": full_sglang, "general": general_sglang}
CHAIN_GATE = "gate"  # a plan step that ends the chain when its new run is clearly below its reference (chain_gate.py)
CHAIN_POLL_S = 60
CHAIN_WAIT_S = 8 * 3600
CHAIN_EVAL_S = 3 * 3600 + 15 * 60  # the longest step, full_sglang's cap, after the wait
CHAINS = "/mnt/halo/eval/chains"


def _gate(args: dict) -> dict:
    volume.reload()
    cmd = ["python", f"{EVAL}/chain_gate.py", args["ref"], args["new"], str(args.get("seed", "0"))]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip()[-800:])
    return json.loads(proc.stdout)


def _phases(plan: list[dict]) -> list[tuple[list[dict], dict | None]]:
    """The plan cut at its gate steps: each phase's eval steps and the gate after it (None after the last)."""
    phases, steps = [], []
    for step in plan:
        if step["fn"] == CHAIN_GATE:
            phases.append((steps, step))
            steps = []
        else:
            steps.append(step)
    return [*phases, (steps, None)]


@app.function(
    image=modal.Image.debian_slim(python_version="3.12").add_local_dir(
        COMPETITION / "eval", EVAL, ignore=["**/__pycache__", "**/.ruff_cache"]
    ),
    volumes={"/mnt/halo": volume},
    timeout=CHAIN_WAIT_S + 2 * CHAIN_EVAL_S,  # two phases at most: ::chain refuses a second gate
    retries=0,
)
def wait_then_eval(marker: str, plan: list[dict], name: str, wait_s: int = CHAIN_WAIT_S) -> dict:
    """CPU only: wait up to ``wait_s`` for ``marker`` on the Volume (a FAILED file beside it ends the wait), then
    run ``plan`` phase by phase, each phase's steps at once on their GPU functions. Each step is
    {"fn": "sglang" | "general", "args": {...}}; a {"fn": "gate", "args": {"ref", "new", "seed"}} step between phases
    pairs two run folders (chain_gate.py) and runs nothing more when the new one is clearly below. The summary,
    errors and gate verdicts included, lands in /mnt/halo/eval/chains/<name>.json."""
    start = time.monotonic()
    summary = {
        "name": name,
        "marker": marker,
        "plan": plan,
        "started_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    while True:
        volume.reload()
        if Path(marker).exists():
            break
        if Path(marker).with_name("FAILED").exists():  # the training side's merge leaves FAILED instead of DONE
            summary |= {"status": "FAILED marker beside it", "waited_s": round(time.monotonic() - start)}
            break
        if time.monotonic() - start > wait_s:
            summary |= {"status": "marker never appeared", "waited_s": round(time.monotonic() - start)}
            break
        time.sleep(CHAIN_POLL_S)
    if "status" not in summary:
        summary["waited_s"] = round(time.monotonic() - start)
        steps, gates, status = [], [], "ran"
        for phase, gate in _phases(plan):
            calls = [(step, CHAIN_STEPS[step["fn"]].spawn(**step["args"])) for step in phase]
            for step, call in calls:
                try:
                    steps.append({**step, "call": call.object_id, "result": call.get()})
                except Exception as e:  # noqa: BLE001  one failed step is reported; the others still finish
                    steps.append({**step, "call": call.object_id, "error": f"{type(e).__name__}: {e}"})
            if gate is None:
                break
            try:
                gates.append(_gate(gate["args"]))
            except Exception as e:  # noqa: BLE001  a gate that cannot pair stops the chain, loudly
                gates.append({**gate["args"], "error": f"{type(e).__name__}: {e}", "stop": True})
            if gates[-1]["stop"]:
                status = "stopped at a gate"
                break
        summary |= {"status": status, "steps": steps, "gates": gates, "failed": sum("error" in s for s in steps)}
    summary["ended_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    Path(CHAINS).mkdir(parents=True, exist_ok=True)
    Path(CHAINS, f"{name}.json").write_text(json.dumps(summary, indent=1) + "\n")
    volume.commit()
    return summary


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
    mode: str = "chunked",
    role: str = "",
    temperature: float = -1.0,
    few_shot: str = "",
    part_chars: int = 0,
    task: str = "memory",
) -> None:
    """The held-out numbers we report: SGLang 0.5.22 in its public image, run.sh's default sampling, the seeds in turn
    in one container (continuous batching, so a reply that loops to max_tokens holds only itself). ``mode`` and
    ``role`` are run.sh's MEMEVAL_MODE (chunked, the default | whole | stored) and MEMEVAL_ROLE (base | base-fewshot |
    tuned | hosted); ``temperature`` overrides run.sh's TEMPERATURE when 0 or above (sampling for preference pairs);
    ``few_shot`` is run.sh's FEW_SHOT, a path in the eval folder such as items/fewshot3.jsonl; ``part_chars`` is
    run.sh's PART_CHARS, the chunked part size (0: the training cut); ``task`` is run.sh's MEMEVAL_TASK (memory |
    picker, the evidence picker's rows)."""
    # spawn, not remote: under `modal run --detach` a spawned call outlives a client that disconnects or sleeps.
    temp = temperature if temperature >= 0 else None
    call = full_sglang.spawn(items, run, model, seeds, mode, role, temp, few_shot, part_chars, task)
    print(f"function call {call.object_id}; results land in /mnt/halo/eval/{run}/", flush=True)
    print(json.dumps(call.get(), indent=2))


@app.local_entrypoint()
def llamacpp(gguf: str, items: str, run: str, seeds: str = "0", slots: int = 12, slot_context: int = 32768) -> None:
    """A GGUF build on llama.cpp (commit ``LLAMA_CPP_COMMIT``, CUDA, one H100), scored with run.sh's defaults.
    Run with --detach; results land in /mnt/halo/eval/<run>/."""
    call = full_llamacpp.spawn(gguf, items, run, seeds, slots, slot_context)
    print(f"function call {call.object_id}; results land in /mnt/halo/eval/{run}/", flush=True)
    print(json.dumps(call.get(), indent=2))


@app.local_entrypoint()
def general(models: str = BASE_MODEL, run: str = "general", limit: int = 0) -> None:
    """The general check on one or more models (comma-separated), one container; ``limit`` caps every set for a smoke.
    Run with --detach; results land in /mnt/halo/eval/general/<run>/model<N>/."""
    call = general_sglang.spawn(models.split(","), run, limit)
    print(f"function call {call.object_id}; results land in {GENERAL}/{run}/", flush=True)
    print(json.dumps(call.get(), indent=2))


@app.local_entrypoint()
def chain(marker: str, plan: str, name: str, wait_s: int = CHAIN_WAIT_S) -> None:
    """Evals that start when a checkpoint is done, with no local step: ``plan`` is a JSON list of
    {"fn": "sglang" | "general", "args": {...}} (the keyword arguments of full_sglang or general_sglang), with
    {"fn": "gate", "args": {"ref": RUN_DIR, "new": RUN_DIR, "seed": "0"}} steps between phases. A CPU container polls
    for ``marker`` every minute for up to ``wait_s``, then runs the phases on their GPUs.
    Run with --detach; the summary lands in /mnt/halo/eval/chains/<name>.json."""
    steps = json.loads(plan)
    if unknown := {s["fn"] for s in steps} - CHAIN_STEPS.keys() - {CHAIN_GATE}:
        raise SystemExit(f"unknown step functions {sorted(unknown)}; use one of {sorted([*CHAIN_STEPS, CHAIN_GATE])}")
    if sum(s["fn"] == CHAIN_GATE for s in steps) > 1:
        raise SystemExit("a plan takes one gate: the waiter's time cap covers two phases")
    call = wait_then_eval.spawn(marker, steps, name, wait_s)
    print(f"function call {call.object_id}; waits for {marker}; summary in {CHAINS}/{name}.json", flush=True)
    print(json.dumps(call.get(), indent=2))
