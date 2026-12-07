"""Modal jobs for the Halo competition entry: SFT smoke, real SFT, offline-GRPO scoring and training.

Every job runs the stock Halo 1.3.0 image. Our own files reach the container through `add_local_dir` (configs,
reward code) and the `halo-runs` Volume (datasets, checkpoints, logs); nothing in `halo/` is changed, so the image's
own Halo is the code that trains. Run from the repo root: `modal run competition/train/modal_app.py::sft_smoke`.
See RUNBOOK.md next to this file.
"""

import hashlib
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import modal
from export_check import BASE_TOKENIZER_FILES

HALO_TAG = "1.3.0"
HERE = Path(__file__).resolve().parent
WORK = HERE  # competition/train: configs/ and reward/ ride along with every job
REPO = HERE.parent.parent  # the repo root locally; in the container this module sits at /root, so never index parents
EVAL_REPO = "/opt/hc/repo"  # memeval and the training prompt it imports, at their repo paths (run.sh checks them)
EVAL_ITEMS = f"{EVAL_REPO}/competition/eval/items/smoke_plus_fresh.jsonl"
BASE_MODEL = "mistralai/Ministral-3-8B-Instruct-2512-BF16"
BASE_TOKENIZER_DIR = "/mnt/halo/hf/base-tokenizer"
DPO_LOSS_TYPES = {"sigmoid": "sigmoid", "sft": "[sigmoid, sft]"}

ENV = {
    "PYTHONPATH": "/workspace",
    "CUDA_DEVICE_MAX_CONNECTIONS": "1",
    "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
    "HF_HOME": "/mnt/halo/hf",
    "HF_DATASETS_CACHE": "/mnt/halo/hf/datasets",
    "TMPDIR": "/mnt/halo/tmp",
    "HALO_DATA_ROOT": "/mnt/halo",
    "HALO_IN_CONTAINER": "1",
}


def halo_image(arch: str) -> modal.Image:
    return (
        modal.Image.from_registry(f"public.ecr.aws/whitecircle/halo:{arch}-{HALO_TAG}")
        .entrypoint([])
        .env(ENV)
        .add_local_dir(WORK / "configs", "/opt/hc/configs")
        .add_local_dir(WORK / "reward", "/opt/hc/reward")
        .add_local_python_source("export_check", "interp")
    )


hopper = halo_image("hopper")
blackwell = halo_image("blackwell")
eval_image = hopper.add_local_dir(
    REPO / "competition/eval", f"{EVAL_REPO}/competition/eval", ignore=["**/__pycache__"]
).add_local_dir(REPO / "competition/data/gen", f"{EVAL_REPO}/competition/data/gen", ignore=["**/__pycache__"])
volume = modal.Volume.from_name("halo-runs", create_if_missing=True, version=2)
app = modal.App("halo-hc-ministral3")
# The model and image are public, so training needs no token. The White Circle key rides along only when the
# launching shell has it, so the SFT jobs never need it.
# The key, and the account's environment and policy ids that reward/wc_paced.py reads (they are not in the YAML).
WC_VARIABLES = [
    v for v in ("WHITECIRCLE_API_KEY", "WHITECIRCLE_ENVIRONMENT_ID", "WHITECIRCLE_POLICY_IDS") if v in os.environ
]
WC_SECRETS = [modal.Secret.from_local_environ(WC_VARIABLES)] if "WHITECIRCLE_API_KEY" in os.environ else []


def _prepare() -> None:
    for sub in ("hf/datasets", "tmp", "checkpoints", "data", "logs"):
        (Path("/mnt/halo") / sub).mkdir(parents=True, exist_ok=True)


def _sample_gpu_memory(peak: list[int], stop: threading.Event) -> None:
    """Record the highest device memory nvidia-smi reports (MiB, allocator cache and CUDA context included)."""
    if shutil.which("nvidia-smi") is None:  # CPU containers (the merge) have no GPU to sample
        return
    while not stop.wait(2.0):
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.split()
        if out:
            peak[0] = max(peak[0], max(int(x) for x in out))


def _run(argv: list[str], log_name: str) -> int:
    """Run one command from /workspace, teeing its output to the Volume so a dead job still leaves a log."""
    _prepare()
    log = Path("/mnt/halo/logs") / f"{log_name}.log"
    peak, stop = [0], threading.Event()
    sampler = threading.Thread(target=_sample_gpu_memory, args=(peak, stop), daemon=True)
    sampler.start()
    start = time.monotonic()
    with log.open("w") as fh:
        proc = subprocess.Popen(argv, cwd="/workspace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        assert proc.stdout is not None
        for line in proc.stdout:
            sys.stdout.write(line)
            fh.write(line)
        rc = proc.wait()
        stop.set()
        summary = f"[hc] rc={rc} wall_s={time.monotonic() - start:.0f} nvidia_smi_peak_mib={peak[0]}\n"
        sys.stdout.write(summary)
        fh.write(summary)
    volume.commit()
    return rc


def _sft(config: str, log_name: str, extra: list[str]) -> int:
    return _run(["halo", "launch", "sft", f"/opt/hc/configs/{config}", "-n", "1", *extra], log_name)


# (a) Smoke: about 10 minutes of GPU on one H100, LoRA, 20 steps on the tiny dataset.
# Modal may run an H100 request on an H200 at the H100 price.
@app.function(image=hopper, gpu="H100", volumes={"/mnt/halo": volume}, timeout=40 * 60)
def sft_smoke() -> int:
    return _sft("sft-smoke-ministral3-8b-lora.yaml", "sft-smoke", [])


# (b) Pilot: 30 single-row steps at max_length 65536, to measure peak memory and tokens/s on the longest rows.
@app.function(image=blackwell, gpu="B200", volumes={"/mnt/halo": volume}, timeout=45 * 60)
def sft_pilot() -> int:
    return _sft("sft-pilot-ministral3-8b-lora.yaml", "sft-pilot", [])


# (b) Real SFT: LoRA on one B200 (rows up to 36k need ~82 GB, measured line; FA4 on Blackwell). A named run writes
# its checkpoints and log under that name, so a pilot leaves the plan of record's directory untouched. The 5-hour cap
# holds run A (3 epochs, 70.1M tokens, 2.2 to 3.7 hours estimated) under its 45-dollar cap at 7.49 an hour.
def _sft_named(max_steps: int, run: str, save_strategy: str, config: str) -> int:
    extra = [f"--max_steps={max_steps}"] if max_steps > 0 else []
    if run:
        extra.append(f"--output_dir=/mnt/halo/checkpoints/{run}")
    if save_strategy:
        extra.append(f"--save_strategy={save_strategy}")
    return _sft(config, run or "sft-lora", extra)


@app.function(image=blackwell, gpu="B200", volumes={"/mnt/halo": volume}, timeout=5 * 3600)
def sft_lora(
    max_steps: int = -1, run: str = "", save_strategy: str = "", config: str = "sft-ministral3-8b-lora.yaml"
) -> int:
    return _sft_named(max_steps, run, save_strategy, config)


# The final run's cap held in the cloud: 3.2 hours at 7.49 is 24 dollars. A timeout stops the container; background
# volume commits keep every epoch checkpoint saved before it.
@app.function(image=blackwell, gpu="B200", volumes={"/mnt/halo": volume}, timeout=int(3.2 * 3600))
def sft_lora_capped(
    max_steps: int = -1, run: str = "", save_strategy: str = "", config: str = "sft-ministral3-8b-lora.yaml"
) -> int:
    return _sft_named(max_steps, run, save_strategy, config)


# The LoCoMo-fix run's pre-launch smoke: the same job under a 8-minute timeout, which at 7.49 an hour holds it to 1 dollar.
@app.function(image=blackwell, gpu="B200", volumes={"/mnt/halo": volume}, timeout=8 * 60)
def sft_lora_smoke(
    max_steps: int = 20, run: str = "", save_strategy: str = "", config: str = "sft-locomo-ministral3-8b-lora.yaml"
) -> int:
    return _sft_named(max_steps, run, save_strategy, config)


# The LoCoMo-fix run's cap held in the cloud: 2.5 hours at 7.49 is 18.7 dollars, so epoch 2 lands at a slower rate.
@app.function(image=blackwell, gpu="B200", volumes={"/mnt/halo": volume}, timeout=int(2.5 * 3600))
def sft_lora_locomo(
    max_steps: int = -1, run: str = "", save_strategy: str = "", config: str = "sft-locomo-ministral3-8b-lora.yaml"
) -> int:
    return _sft_named(max_steps, run, save_strategy, config)


# LoCoMo-fix run 2: 1.6 hours at 7.49 is 11.98 dollars (the brief's 12 dollar cap); the epoch checkpoints saved before a
# timeout stay on the volume.
@app.function(image=blackwell, gpu="B200", volumes={"/mnt/halo": volume}, timeout=int(1.6 * 3600))
def sft_lora_locomo2(
    max_steps: int = -1, run: str = "", save_strategy: str = "", config: str = "sft-locomo2-ministral3-8b-lora.yaml"
) -> int:
    return _sft_named(max_steps, run, save_strategy, config)


# Stage 2: DPO against planted instructions, LoRA on the merged SFT model, one B200. The default config is the plan
# of record (pairs up to 16k per sequence, one epoch); dpo-long-ministral3-8b-lora.yaml takes pairs up to 36k.
@app.function(image=blackwell, gpu="B200", volumes={"/mnt/halo": volume}, timeout=8 * 3600)
def dpo_lora(max_steps: int = -1, config: str = "dpo-ministral3-8b-lora.yaml") -> int:
    extra = [f"--max_steps={max_steps}"] if max_steps > 0 else []
    return _run(["halo", "launch", "dpo", f"/opt/hc/configs/{config}", "-n", "1", *extra], Path(config).stem)


# DPO smoke on one B200: pilot pairs, one pair per step, from the merged SFT smoke checkpoint.
@app.function(image=blackwell, gpu="B200", volumes={"/mnt/halo": volume}, timeout=45 * 60)
def dpo_smoke(max_length: int = -1, log_name: str = "dpo-smoke", probe: bool = False) -> int:
    extra = [f"--max_length={max_length}"] if max_length > 0 else []
    if probe:  # memory probe on the longest pairs: own output folder, no save, so the smoke adapter stays intact
        extra += ["--output_dir=/mnt/halo/checkpoints/dpo-probe", "--save_strategy=no"]
    return _run(
        ["halo", "launch", "dpo", "/opt/hc/configs/dpo-smoke-ministral3-8b-lora.yaml", "-n", "1", *extra], log_name
    )


# DPO loss test (RUNBOOK b2): one arm per call, `sigmoid` or `sft` ([sigmoid, sft]); everything else is shared.
@app.function(image=blackwell, gpu="B200", volumes={"/mnt/halo": volume}, timeout=9 * 60)
def dpo_losstest(arm: str) -> int:
    _prepare()
    text = Path("/opt/hc/configs/dpo-losstest-ministral3-8b-lora.yaml").read_text()
    config = Path(f"/mnt/halo/tmp/dpo-losstest-{arm}.yaml")
    config.write_text(text.replace("loss_type: sigmoid\n", f"loss_type: {DPO_LOSS_TYPES[arm]}\n", 1))
    out = f"--output_dir=/mnt/halo/checkpoints/dpo-losstest-{arm}"
    return _run(["halo", "launch", "dpo", str(config), "-n", "1", out], f"dpo-losstest-{arm}")


# memeval on merged checkpoints or Hub ids (comma-separated), one seed, greedy, on the stock image's transformers
# route: the gate from SFT to DPO scores the SFT model and the base on the short items in one container.
@app.function(image=eval_image, gpu="H100", volumes={"/mnt/halo": volume}, timeout=25 * 60)
def memeval_models(models: str, run: str, items: str = EVAL_ITEMS) -> int:
    rc = 0
    for model in models.split(","):
        name = Path(model).name
        argv = ["env", "SEEDS=0", "TEMPERATURE=0", "bash", f"{EVAL_REPO}/competition/eval/run.sh", model, items]
        rc = max(rc, _run([*argv, f"/mnt/halo/evals/{run}/{name}"], f"memeval-{run}-{name}"))
    return rc


# Halo's own dataset loader on a dataset folder, as the SFT config names it (a one-entry list), on CPU: prints the
# train and test row counts the run would see, so a folder that does not load fails here and not on a B200.
LOAD_CHECK = """
import sys
from halo.data.sources.loading import load_datasets
ds = load_datasets([sys.argv[1]], None, None, conversation_field="prompt")
print("[hc] train", len(ds["train"]), "test", len(ds["test"]), "columns", ds["train"].column_names)
"""


@app.function(image=hopper, cpu=2, memory=8192, volumes={"/mnt/halo": volume}, timeout=5 * 60, retries=0)
def dataset_check(path: str) -> int:
    return subprocess.run(["python", "-c", LOAD_CHECK, path], check=False).returncode


# Merge the LoRA adapter into the composite (base read from adapter_config.json), for sampling, evals and export.
# CPU only: the 8.9B model in bf16 needs about 18 GB, so 64 GiB of RAM leaves room. The merge re-saves the tokenizer
# without the base's tekken.json or its special-token marks, so a server reads no tool calls and adds the template's
# default system prompt; training never changes the tokenizer, so the base repo's own files go over the merged ones.
@app.function(image=hopper, cpu=8, memory=65536, volumes={"/mnt/halo": volume}, timeout=60 * 60)
def merge_adapter(adapter_dir: str, output_dir: str) -> int:
    rc = _run(
        ["halo", "run", "merge-peft-adapters", "--adapter_dir", adapter_dir, "--output_dir", output_dir],
        "merge-adapter",
    )
    if rc:
        return rc
    rc = _run(
        ["hf", "download", BASE_MODEL, *BASE_TOKENIZER_FILES, "--local-dir", BASE_TOKENIZER_DIR], "base-tokenizer"
    )
    if rc:
        return rc
    for name in BASE_TOKENIZER_FILES:
        shutil.copy(Path(BASE_TOKENIZER_DIR) / name, Path(output_dir) / name)
    volume.commit()
    return _run(["python", "-m", "export_check", output_dir, BASE_TOKENIZER_DIR], "export-check")


def _same_files(output_dir: Path, base_dir: Path) -> list[str]:
    """Every non-weight file of base_dir (config, tokenizer, template, index), read back from output_dir: names that
    are missing or differ by sha256."""
    bad = []
    for src in sorted(base_dir.iterdir()):
        if src.is_file() and src.suffix != ".safetensors" and src.name not in ("DONE", "FAILED"):
            dst = output_dir / src.name
            if (
                not dst.is_file()
                or hashlib.sha256(dst.read_bytes()).digest() != hashlib.sha256(src.read_bytes()).digest()
            ):
                bad.append(src.name)
    return bad


def _write_point(base_dir: str, output_dir: str, label: str, build) -> int:
    """Run build() (an interp.py writer that returns its tensor count), print the shas, check the folder against the
    base's files and with export_check (against the base folder and the Mistral tokenizer), then leave DONE or FAILED."""
    volume.reload()
    out = Path(output_dir)
    try:
        n = build()
        sys.stdout.write(f"[hc] {label}: {n} tensors -> {output_dir}\n")
        for index in sorted(out.glob("*.index.json")):
            sys.stdout.write(f"[hc] sha256 {index.name} {hashlib.sha256(index.read_bytes()).hexdigest()}\n")
        for shard in sorted(out.glob("*.safetensors")):
            sys.stdout.write(f"[hc] sha256 {shard.name} {hashlib.sha256(shard.read_bytes()).hexdigest()}\n")
        volume.commit()
        bad = _same_files(out, Path(base_dir))
        sys.stdout.write(f"[hc] files equal to the base's: {'yes' if not bad else 'NO, ' + ', '.join(bad)}\n")
        rc = 1 if bad else 0
        rc = rc or _run(
            ["hf", "download", BASE_MODEL, *BASE_TOKENIZER_FILES, "--local-dir", BASE_TOKENIZER_DIR], "base-tokenizer"
        )
        rc = rc or _run(["python", "-m", "export_check", output_dir, base_dir], "export-check-base")
        rc = rc or _run(["python", "-m", "export_check", output_dir, BASE_TOKENIZER_DIR], "export-check")
    except Exception as err:  # noqa: BLE001 (any failure leaves a FAILED marker)
        sys.stdout.write(f"[hc] {label} failed: {err}\n")
        out.mkdir(parents=True, exist_ok=True)
        rc = 1
    (out / ("DONE" if rc == 0 else "FAILED")).write_text(f"{label} rc={rc}\n")
    volume.commit()
    return rc


# W(a) = REC + a * (CAND - REC), tensor by tensor in float32 and cast to bf16, written beside the two merged folders
# with REC's config and tokenizer (interp.py). CPU only; one output shard in memory at a time. Keys, shapes and dtypes
# must match or nothing is written. Leaves DONE (or FAILED) in the output folder, after the checks in _write_point.
@app.function(image=hopper, cpu=4, memory=32768, volumes={"/mnt/halo": volume}, timeout=30 * 60, retries=0)
def interpolate(rec_dir: str, cand_dir: str, output_dir: str, a: float) -> int:
    from interp import interpolate as lerp_folders  # noqa: PLC0415 (torch is in the image, not on the launcher)

    label = f"interpolate {rec_dir} + {a} * ({cand_dir} - {rec_dir})"
    return _write_point(rec_dir, output_dir, label, lambda: lerp_folders(rec_dir, cand_dir, output_dir, a))


# W(a, b) = S + a * (R1 - S) + b * (R2 - S), the RL blend points (accept-rule-rl.md, third attempt). The same maths,
# memory and checks as interpolate, with two deltas; b > 1 carries R2's change past R2.
@app.function(image=hopper, cpu=4, memory=32768, volumes={"/mnt/halo": volume}, timeout=30 * 60, retries=0)
def combine(s_dir: str, r1_dir: str, r2_dir: str, output_dir: str, a: float, b: float) -> int:
    from interp import combine_folders  # noqa: PLC0415 (torch is in the image, not on the launcher)

    label = f"combine {s_dir} + {a} * ({r1_dir} - S) + {b} * ({r2_dir} - S)"
    return _write_point(s_dir, output_dir, label, lambda: combine_folders(s_dir, r1_dir, r2_dir, output_dir, a, b))


# Merges with no local watcher: waits on the volume for each adapter's trainer_state.json (the trainer writes it after
# the weights), merges it through merge_adapter, and leaves DONE or FAILED in the merged folder.
@app.function(image=hopper, cpu=0.25, memory=1024, volumes={"/mnt/halo": volume}, timeout=12 * 3600, retries=0)
def merge_when_ready(pairs: str, poll_s: int = 60) -> int:
    """Merge ``pairs``, ``adapter_dir=output_dir`` items joined by commas, in order as each adapter lands; return how
    many failed."""
    failed = 0
    for item in pairs.split(","):
        adapter_dir, output_dir = item.split("=")
        while True:
            volume.reload()
            if all(Path(adapter_dir, name).exists() for name in ("adapter_model.safetensors", "trainer_state.json")):
                break
            time.sleep(poll_s)
        time.sleep(poll_s)  # the checkpoint's last files reach the volume
        rc = merge_adapter.remote(adapter_dir, output_dir)
        volume.reload()
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        Path(output_dir, "DONE" if rc == 0 else "FAILED").write_text(f"{adapter_dir} rc={rc}\n")
        volume.commit()
        sys.stdout.write(f"{adapter_dir} -> {output_dir}: rc={rc}\n")
        failed += rc != 0
    return failed


# A merged folder from the Hugging Face Jobs lane (hf_jobs.sh writes it to the private bucket) onto this volume, so the
# evals serve it from /mnt/halo; export_check runs on the copy. CPU only; the token reaches the container as a secret.
@app.function(
    image=hopper,
    cpu=4,
    memory=16384,
    volumes={"/mnt/halo": volume},
    timeout=60 * 60,
    secrets=[modal.Secret.from_local_environ(["HF_TOKEN"])] if "HF_TOKEN" in os.environ else [],
)
def copy_from_bucket(bucket_path: str, output_dir: str) -> int:
    rc = _run(["hf", "buckets", "sync", bucket_path, output_dir], "copy-from-bucket")
    if rc:
        return rc
    rc = _run(
        ["hf", "download", BASE_MODEL, *BASE_TOKENIZER_FILES, "--local-dir", BASE_TOKENIZER_DIR], "base-tokenizer"
    )
    if rc:
        return rc
    volume.commit()
    return _run(["python", "-m", "export_check", output_dir, BASE_TOKENIZER_DIR], "export-check")


# The mirror of copy_from_bucket: a folder on this volume (a merged checkpoint) to the private bucket, so a Hugging Face
# Jobs run can start from it (the bucket is mounted at /mnt/halo there). CPU only; the token reaches the container as a secret.
@app.function(
    image=hopper,
    cpu=4,
    memory=16384,
    volumes={"/mnt/halo": volume},
    timeout=30 * 60,
    secrets=[modal.Secret.from_local_environ(["HF_TOKEN"])] if "HF_TOKEN" in os.environ else [],
)
def copy_to_bucket(source_dir: str, bucket_path: str) -> int:
    volume.reload()
    return _run(["hf", "buckets", "sync", source_dir, bucket_path], "copy-to-bucket")


# Create the White Circle policies once and print the rewards block to paste into configs/whitecircle-rewards.yaml.
@app.function(image=hopper, volumes={"/mnt/halo": volume}, secrets=WC_SECRETS)
def create_policies(environment_id: str, dry_run: bool = True) -> int:
    argv = [
        "halo",
        "run",
        "create-whitecircle-policies",
        "--environment-id",
        environment_id,
        "--policies",
        "/opt/hc/configs/whitecircle-policies.json",
    ]
    return _run(argv + (["--dry-run"] if dry_run else []), "create-policies")


# (c1) Score sampled completions with the White Circle term (CPU only; needs WHITECIRCLE_API_KEY).
# reward/wc_paced.py is score-offline-grpo's one whitecircle term with a request rate limit and a retry on it.
@app.function(
    image=hopper,
    volumes={"/mnt/halo": volume},
    secrets=WC_SECRETS,
    timeout=4 * 3600,
)
def score_whitecircle(input_path: str, output_path: str) -> int:
    return _run(
        [
            "python",
            "/opt/hc/reward/wc_paced.py",
            "/opt/hc/configs/whitecircle-rewards.yaml",
            "--input",
            input_path,
            "--output",
            output_path,
        ],
        "score-whitecircle",
    )


# (c2) Offline GRPO on the combined rewards, LoRA on top of the merged SFT model, one B200.
@app.function(image=blackwell, gpu="B200", volumes={"/mnt/halo": volume}, timeout=10 * 3600)
def grpo_offline(max_steps: int = -1) -> int:
    extra = [f"--max_steps={max_steps}"] if max_steps > 0 else []
    return _run(
        ["halo", "launch", "grpo/offline", "/opt/hc/configs/grpo-offline-ministral3-8b-lora.yaml", "-n", "1", *extra],
        "grpo-offline",
    )


@app.local_entrypoint()
def main(job: str = "sft_smoke") -> None:
    # Spawned, so the call survives a detached client's disconnect; a .remote() call here would be cancelled.
    rc = (
        {
            "sft_smoke": sft_smoke,
            "sft_pilot": sft_pilot,
            "sft_lora": sft_lora,
            "dpo_lora": dpo_lora,
            "grpo_offline": grpo_offline,
        }[job]
        .spawn()
        .get()
    )
    if rc != 0:
        raise SystemExit(rc)
