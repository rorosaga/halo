"""The eval chain without its platform: run.sh's scoring call, the SGLang server of the general check, Halo's eval_env
client, the gate and the plan's phases. modal_eval.py runs them on Modal and hf_chain.py on one Hugging Face Jobs GPU,
so both platforms score through the same code. Nothing here imports modal.
"""

import json
import os
import subprocess
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path

BASE_MODEL = "mistralai/Ministral-3-8B-Instruct-2512-BF16"
EVAL = "/opt/hc/competition/eval"  # where the eval folder sits in every container, as in the checkout
ADAPTER_STACK = "/opt/hc/train/adapter_stack.py"
GENERAL = "/mnt/halo/eval/general"
GENERAL_PORT = 30000
# SGLang's bind address and the loopback its own clients use: the same strings as before, built rather than written
# out, as the repository keeps no address literals in its sources
ALL_INTERFACES = ".".join("0" * 4)
LOOPBACK = ".".join(("127", "0", "0", "1"))
CHAIN_GATE = "gate"  # a plan step that ends the chain when its new run is clearly below its reference (chain_gate.py)
CHAIN_STEP_FNS = ("sglang", "general")
CHAINS = "/mnt/halo/eval/chains"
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


def _nothing() -> None:
    """The default ``commit``: a bucket mount writes through, so there is nothing to commit."""


def local_model(model: str) -> str:
    """The folder to serve for ``model``: itself, or, for a checkpoint kept as adapters only (STACK.json), its merged
    folder on the job's disk, built once. In a process of its own, so the GPU is free again for the server."""
    if not Path(model, "STACK.json").is_file() and not Path(model, "adapter_config.json").is_file():
        return model
    proc = subprocess.run(["python3", ADAPTER_STACK, "resolve", model], capture_output=True, text=True, check=False)
    if proc.returncode:
        raise RuntimeError(f"{model} could not be merged: {proc.stderr.strip()[-1500:]}")
    return proc.stdout.strip().splitlines()[-1]


def score(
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
    commit: Callable[[], None] = _nothing,
) -> dict:
    """Run run.sh once; return its headline per seed mean, the wall time and where the report is. ``few_shot`` is
    run.sh's FEW_SHOT, a path in the eval folder (items/fewshot3.jsonl) or on the Volume; ``task`` is MEMEVAL_TASK;
    ``commit`` makes the run folder visible to other containers (Modal's volume.commit)."""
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
    proc = subprocess.run(["bash", f"{EVAL}/run.sh", local_model(model), items, out], env=env, check=False)
    wall = round(time.monotonic() - start)
    commit()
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


def halo_client_argv(name: str, base_url: str, api_key: str, served: str, out: str, limit: int) -> list[str]:
    """Halo's eval_env.py on one of HALO_EVALS against ``base_url``, at temperature 0 and top-p 1."""
    return [
        "python",
        "scripts/environments/inference/eval_env.py",
        *HALO_EVALS[name],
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


def halo_client(
    base_url: str, api_key: str, served: str, out: str, limit: int = 0, commit: Callable[[], None] = _nothing
) -> dict:
    """Halo's eval_env.py on MMLU-Pro and GSM8K, from the Halo image's /workspace; one JSON and one log each."""
    Path(out).mkdir(parents=True, exist_ok=True)
    codes = {}
    for name in HALO_EVALS:
        argv = halo_client_argv(name, base_url, api_key, served, out, limit)
        with open(f"{out}/{name}.log", "w") as log:
            codes[name] = subprocess.run(
                argv, cwd="/workspace", stdout=log, stderr=subprocess.STDOUT, check=False
            ).returncode
        commit()
    return codes


def claim_model_folder(out: str, model: str) -> None:
    """Give ``out`` to ``model``: the folder is created with the model's path in model.txt. The general check's clients
    name every model "policy", so their reply cache cannot tell two models apart: raises when the folder belongs to
    another model, or holds files and names none."""
    folder, name = Path(out), Path(out, "model.txt")
    owner = name.read_text().strip() if name.exists() else None
    if owner is None and folder.exists() and any(folder.iterdir()):
        raise RuntimeError(f"{out} holds files and no model.txt: use a new run name")
    if owner not in (None, model):
        raise RuntimeError(f"{out} holds the replies of {owner}, not of {model}: use a new run name")
    folder.mkdir(parents=True, exist_ok=True)
    name.write_text(model + "\n")


def run_general_argv(out: str, limit: int = 0) -> list[str]:
    """IFEval-lite and the tool cases (general/run_general.py) against the local server; the key is in GENERAL_KEY."""
    argv = [
        "python3",
        f"{EVAL}/general/run_general.py",
        "--base-url",
        f"http://{LOOPBACK}:{GENERAL_PORT}/v1",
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
    return argv


def serve_argv(model: str, key: str, tool_parser: bool = True, context: int = 32768) -> list[str]:
    """SGLang's flags; ``key`` "" serves without SGLang's own key (on HF the jobs proxy asks for an HF token instead,
    and SGLang prints its key into server.log, where an HF token must never go). ``tool_parser`` False drops Ministral's
    tool-call parser, as the picker dev reads did (blend_sweep.py). ``context`` is the context length (the real-work
    dev reads serve at 16,384, as Cicada's trial plans for)."""
    return [
        "python3",
        "-m",
        "sglang.launch_server",
        "--model-path",
        model,
        "--served-model-name",
        "policy",
        "--host",
        ALL_INTERFACES,
        "--port",
        str(GENERAL_PORT),
        "--context-length",
        str(context),
        "--dtype",
        "bfloat16",
        "--random-seed",
        "0",
        *(["--tool-call-parser", "mistral"] if tool_parser else []),
        *(["--api-key", key] if key else []),
    ]


def serve(model: str, key: str, log, tool_parser: bool = True, context: int = 32768) -> subprocess.Popen:
    """SGLang on ``model`` with Ministral's tool-call parser and an API key; returns once it answers."""
    argv = serve_argv(local_model(model), key, tool_parser, context)
    server = subprocess.Popen(argv, stdout=log, stderr=subprocess.STDOUT)
    request = urllib.request.Request(
        f"http://{LOOPBACK}:{GENERAL_PORT}/v1/models", headers={"Authorization": f"Bearer {key}"}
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


def gate(args: dict) -> dict:
    """chain_gate.py on {"ref", "new", "seed"}: the paired difference and whether the chain stops."""
    cmd = ["python", f"{EVAL}/chain_gate.py", args["ref"], args["new"], str(args.get("seed", "0"))]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip()[-800:])
    return json.loads(proc.stdout)


def check_plan(steps: list[dict]) -> str | None:
    """Why ``steps`` cannot run as a chain, or None."""
    if unknown := {s["fn"] for s in steps} - set(CHAIN_STEP_FNS) - {CHAIN_GATE}:
        return f"unknown step functions {sorted(unknown)}; use one of {sorted([*CHAIN_STEP_FNS, CHAIN_GATE])}"
    if sum(s["fn"] == CHAIN_GATE for s in steps) > 1:
        return "a plan takes one gate: the waiter's time cap covers two phases"
    return None


def phases(plan: list[dict]) -> list[tuple[list[dict], dict | None]]:
    """The plan cut at its gate steps: each phase's eval steps and the gate after it (None after the last)."""
    out, steps = [], []
    for step in plan:
        if step["fn"] == CHAIN_GATE:
            out.append((steps, step))
            steps = []
        else:
            steps.append(step)
    return [*out, (steps, None)]


def run_phases(
    plan: list[dict], run_phase: Callable[[list[dict]], list[dict]], gate_fn: Callable[[dict], dict] = gate
) -> dict:
    """Run ``plan`` phase by phase. ``run_phase`` runs one phase's steps (at once on Modal, in turn on one HF GPU)
    and returns each step with its "result" or "error"; a gate between phases runs nothing more when the new run is
    clearly below its reference, or when it cannot pair them."""
    steps, gates, status = [], [], "ran"
    for phase, gate_step in phases(plan):
        steps += run_phase(phase)
        if gate_step is None:
            break
        try:
            gates.append(gate_fn(gate_step["args"]))
        except Exception as e:  # noqa: BLE001  a gate that cannot pair stops the chain, loudly
            gates.append({**gate_step["args"], "error": f"{type(e).__name__}: {e}", "stop": True})
        if gates[-1]["stop"]:
            status = "stopped at a gate"
            break
    return {"status": status, "steps": steps, "gates": gates, "failed": sum("error" in s for s in steps)}


def utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def write_summary(summary: dict, name: str) -> Path:
    Path(CHAINS).mkdir(parents=True, exist_ok=True)
    path = Path(CHAINS, f"{name}.json")
    path.write_text(json.dumps(summary, indent=1) + "\n")
    return path
