"""GGUF build of a merged checkpoint for local use, shared by modal_gguf.py (Modal) and hf_jobs.sh's gguf lane (HF Jobs).

llama.cpp at a pinned commit converts the merged folder to bf16, quantizes it (Q4_K_M, optionally Q8_0) and checks the
chat template: each case of a cases file is rendered twice, with the GGUF's own template (llama-server's /apply-template
and /tokenize) and with the merged folder's template through transformers, as our evals serve it, and the report gives
where the token ids first differ. The report (sizes, sha256, template check) is written as report.json beside the files.

  python gguf_build.py setup --llama /opt/llama.cpp            clone LLAMA_COMMIT and build llama-quantize, llama-server
  python gguf_build.py build --merged M --out O --cases C [--work W] [--kinds Q4_K_M ...]
      bf16 is written in W (default O, kept there); only the quantized files and report.json go to O
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

LLAMA_REPO = "https://github.com/ggml-org/llama.cpp"
LLAMA_COMMIT = "34bb65674c44746c9278fa25d79c97b26ca015b0"  # the build of the published record's GGUF (5 Dec)
LLAMA = "/opt/llama.cpp"
TARGETS = ("llama-quantize", "llama-server")
PORT = 8080
LOOPBACK = ".".join(("127", "0", "0", "1"))  # llama-server's default host


def cpus(cpu_max: str = "/sys/fs/cgroup/cpu.max") -> int:
    """CPUs this process may use: the cgroup's quota when one is set (a job's share; os.cpu_count() and the affinity
    mask can both give the whole host), else the affinity mask."""
    try:
        quota, period = Path(cpu_max).read_text().split()[:2]
        if quota != "max":
            return max(1, -(-int(quota) // int(period)))
    except (OSError, ValueError):
        pass
    return len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 8


def setup_commands(llama: str = LLAMA, commit: str = LLAMA_COMMIT, jobs: int = 16) -> list[list[str]]:
    """Shell commands that fetch llama.cpp at ``commit`` (shallow) and build the two tools the build uses."""
    return [
        ["git", "init", "-q", llama],
        ["git", "-C", llama, "fetch", "-q", "--depth", "1", LLAMA_REPO, commit],
        ["git", "-C", llama, "checkout", "-q", "FETCH_HEAD"],
        ["cmake", "-S", llama, "-B", f"{llama}/build", "-DLLAMA_CURL=OFF", "-DGGML_NATIVE=OFF"],
        ["cmake", "--build", f"{llama}/build", "--config", "Release", "-j", str(jobs), "--target", *TARGETS],
    ]


def first_difference(ours: list[int], theirs: list[int]) -> int | None:
    """Index of the first token where the two id lists part, or None when they are equal."""
    first = next((i for i, (a, b) in enumerate(zip(ours, theirs, strict=False)) if a != b), None)
    if first is None and len(ours) != len(theirs):
        first = min(len(ours), len(theirs))
    return first


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 24), b""):
            digest.update(block)
    return digest.hexdigest()


def _sh(*args: str) -> None:
    sys.stdout.write("$ " + " ".join(args) + "\n")
    sys.stdout.flush()
    subprocess.run(args, check=True)


def _post(path: str, body: dict) -> dict:
    request = urllib.request.Request(
        f"http://{LOOPBACK}:{PORT}{path}", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=300) as response:
        return json.loads(response.read())


def template_check(merged: str, gguf: str, cases_path: str, llama: str = LLAMA) -> list[dict]:
    """Per case: equal token ids or the first index where the GGUF's template and ours part, with text around it."""
    from transformers import AutoTokenizer  # noqa: PLC0415 - installed by the converter's requirements

    tokenizer = AutoTokenizer.from_pretrained(merged)
    threads = str(cpus())
    server = subprocess.Popen(
        [f"{llama}/build/bin/llama-server", "-m", gguf, "--jinja", "-c", "32768", "--port", str(PORT), "-t", threads]
    )
    try:
        for _ in range(300):
            try:
                urllib.request.urlopen(f"http://{LOOPBACK}:{PORT}/health", timeout=5)
                break
            except OSError:
                time.sleep(2)
        out = []
        for case in json.loads(Path(cases_path).read_text()):
            ours = tokenizer.apply_chat_template(
                case["messages"], tools=case["tools"], add_generation_prompt=True, tokenize=True
            )
            ours = list(ours["input_ids"] if isinstance(ours, dict) else ours)
            body = {"messages": case["messages"], **({"tools": case["tools"]} if case["tools"] else {})}
            prompt = _post("/apply-template", body)["prompt"]
            theirs = _post("/tokenize", {"content": prompt, "add_special": True, "parse_special": True})["tokens"]
            first = first_difference(ours, theirs)
            row = {"id": case["id"], "ours": len(ours), "gguf": len(theirs), "equal": first is None}
            if first is not None:
                row["first_difference"] = first
                row["ours_text"] = tokenizer.decode(ours[max(0, first - 12) : first + 12])
                row["gguf_text"] = tokenizer.decode(theirs[max(0, first - 12) : first + 12])
            out.append(row)
        return out
    finally:
        server.terminate()


def check_converter(llama: str = LLAMA) -> str:
    """The llama.cpp commit in use; stop when it registers no converter for the merged model's architecture."""
    commit = subprocess.run(["git", "-C", llama, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    found = subprocess.run(
        ["grep", "-rl", "Mistral3ForConditionalGeneration", f"{llama}/convert_hf_to_gguf.py", f"{llama}/conversion"],
        capture_output=True,
        text=True,
    ).stdout
    if not found:
        raise SystemExit(f"llama.cpp {commit} registers no Mistral3ForConditionalGeneration converter")
    return commit


def build(
    merged: str,
    out: str,
    cases: str,
    kinds: tuple[str, ...] = ("Q8_0", "Q4_K_M"),
    work: str | None = None,
    llama: str = LLAMA,
    on_files=None,  # noqa: ANN001 - called after the GGUF files are written (Modal commits its volume there)
) -> dict:
    """Convert ``merged`` to bf16 in ``work`` (default ``out``), quantize ``kinds`` into ``out``, check the template."""
    commit = check_converter(llama)
    work = work or out
    Path(out).mkdir(parents=True, exist_ok=True)
    Path(work).mkdir(parents=True, exist_ok=True)
    bf16 = f"{work}/model-bf16.gguf"
    threads = str(cpus())
    _sh(sys.executable, f"{llama}/convert_hf_to_gguf.py", merged, "--outtype", "bf16", "--outfile", bf16)
    for kind in kinds:
        local = f"{work}/model-{kind}.gguf"
        _sh(f"{llama}/build/bin/llama-quantize", bf16, local, kind, threads)
        if Path(work).resolve() != Path(out).resolve():
            shutil.copyfile(local, f"{out}/model-{kind}.gguf")
    if on_files:
        on_files()
    files = sorted(p for p in Path(work).glob("*.gguf"))
    report = {
        "llama_cpp_commit": commit,
        "merged": merged,
        "sizes_bytes": {p.name: p.stat().st_size for p in files},
        "sha256": {p.name: sha256(p) for p in files},
        "kept_in_out": sorted(p.name for p in Path(out).glob("*.gguf")),
        "template_check": template_check(merged, f"{work}/model-{kinds[-1]}.gguf", cases, llama),
    }
    Path(out, "report.json").write_text(json.dumps(report, indent=1))
    sys.stdout.write(json.dumps(report, indent=1) + "\n")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("setup")
    setup.add_argument("--llama", default=LLAMA)
    setup.add_argument("--jobs", type=int, default=cpus())
    run = sub.add_parser("build")
    run.add_argument("--merged", required=True)
    run.add_argument("--out", required=True)
    run.add_argument("--cases", required=True)
    run.add_argument("--work")
    run.add_argument("--kinds", nargs="+", default=["Q4_K_M"])
    run.add_argument("--llama", default=LLAMA)
    args = parser.parse_args()
    if args.command == "setup":
        for command in setup_commands(args.llama, jobs=args.jobs):
            _sh(*command)
    else:
        build(args.merged, args.out, args.cases, tuple(args.kinds), args.work, args.llama)


if __name__ == "__main__":
    main()
