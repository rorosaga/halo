"""GGUF build of a merged checkpoint for local use: llama.cpp's converter, Q8_0 and Q4_K_M, and a template check.

The check renders each case of a cases file twice, with the GGUF's own chat template (llama-server's /apply-template
and /tokenize) and with the merged folder's template through transformers, as our evals serve it, and reports where
the token ids first differ. Files stay on the halo-runs volume. Run from the repo root:
  modal run --detach competition/train/modal_gguf.py::build --merged /mnt/halo/checkpoints/sft-a-e3-merged \
    --out /mnt/halo/gguf/sft-a-e3 --cases /mnt/halo/data/gguf-template-cases.json
"""

import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import modal

LLAMA = "/opt/llama.cpp"
image = (
    modal.Image.debian_slim(python_version="3.12")
    .apt_install("git", "cmake", "build-essential")
    .run_commands(
        f"git clone --depth 1 https://github.com/ggml-org/llama.cpp {LLAMA}",
        f"cmake -S {LLAMA} -B {LLAMA}/build -DLLAMA_CURL=OFF -DGGML_NATIVE=OFF",
        f"cmake --build {LLAMA}/build --config Release -j 16 --target llama-quantize llama-server",
        f"pip install -r {LLAMA}/requirements/requirements-convert_hf_to_gguf.txt",
        "pip install jinja2",
    )
)
volume = modal.Volume.from_name("halo-runs", version=2)
app = modal.App("halo-hc-gguf")


def _sh(*args: str) -> None:
    sys.stdout.write("$ " + " ".join(args) + "\n")
    subprocess.run(args, check=True)


def _post(path: str, body: dict) -> dict:
    request = urllib.request.Request(
        f"http://127.0.0.1:8080{path}", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=300) as response:
        return json.loads(response.read())


def _template_check(merged: str, gguf: str, cases_path: str) -> list[dict]:
    """Per case: equal token ids or the first index where the GGUF's template and ours part, with text around it."""
    from transformers import AutoTokenizer  # noqa: PLC0415 - installed by the converter's requirements

    tokenizer = AutoTokenizer.from_pretrained(merged)
    server = subprocess.Popen(
        [f"{LLAMA}/build/bin/llama-server", "-m", gguf, "--jinja", "-c", "32768", "--port", "8080", "-t", "16"]
    )
    try:
        for _ in range(300):
            try:
                urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=5)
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
            first = next((i for i, (a, b) in enumerate(zip(ours, theirs, strict=False)) if a != b), None)
            if first is None and len(ours) != len(theirs):
                first = min(len(ours), len(theirs))
            row = {"id": case["id"], "ours": len(ours), "gguf": len(theirs), "equal": first is None}
            if first is not None:
                row["first_difference"] = first
                row["ours_text"] = tokenizer.decode(ours[max(0, first - 12) : first + 12])
                row["gguf_text"] = tokenizer.decode(theirs[max(0, first - 12) : first + 12])
            out.append(row)
        return out
    finally:
        server.terminate()


@app.function(image=image, cpu=16, memory=65536, volumes={"/mnt/halo": volume}, timeout=3 * 3600, retries=0)
def build(merged: str, out: str, cases: str) -> dict:
    """Convert ``merged`` to bf16, Q8_0 and Q4_K_M GGUF files in ``out``, check the template; write report.json."""
    commit = subprocess.run(["git", "-C", LLAMA, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    found = subprocess.run(
        ["grep", "-rl", "Mistral3ForConditionalGeneration", f"{LLAMA}/convert_hf_to_gguf.py", f"{LLAMA}/conversion"],
        capture_output=True,
        text=True,
    ).stdout
    if not found:
        raise SystemExit(f"llama.cpp {commit} registers no Mistral3ForConditionalGeneration converter")
    Path(out).mkdir(parents=True, exist_ok=True)
    bf16 = f"{out}/model-bf16.gguf"
    _sh(sys.executable, f"{LLAMA}/convert_hf_to_gguf.py", merged, "--outtype", "bf16", "--outfile", bf16)
    for kind in ("Q8_0", "Q4_K_M"):
        _sh(f"{LLAMA}/build/bin/llama-quantize", bf16, f"{out}/model-{kind}.gguf", kind, "16")
    volume.commit()
    report = {
        "llama_cpp_commit": commit,
        "merged": merged,
        "sizes_bytes": {p.name: p.stat().st_size for p in sorted(Path(out).glob("*.gguf"))},
        "template_check": _template_check(merged, f"{out}/model-Q4_K_M.gguf", cases),
    }
    Path(out, "report.json").write_text(json.dumps(report, indent=1))
    volume.commit()
    sys.stdout.write(json.dumps(report, indent=1) + "\n")
    return report
