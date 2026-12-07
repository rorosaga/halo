"""Stage 1 of the RL blend (accept-rule-rl.md, notes of 7 Dec 16:26 and 16:34) on one Hugging Face Jobs GPU.

For each model of the plan, in order: build it from S and the two RL adapters (S + a * D1 + b * D2, interp.py's
lora_blend_folders, float32 cast once) on the job's own disk, serve it with SGLang, take the three picker dev readings
of the round 1 and 2 dev reads (halo-design dev-run-r2/modal_run_r2.py: the same sets, prompts, sampling, seed and
server flags), write them to the bucket and delete the folder. A model with every coefficient 0 is S itself.

  python3 blend_sweep.py run PLAN OUT       in the job (SGLang image), from competition/train/hf_jobs.sh blend
  python3 blend_sweep.py build S OUT A1 C1 [A2 C2 ...]   one point (a child process, so the GPU is free for SGLang)
  python3 blend_sweep.py check PLAN         on the Mac: why the plan cannot run (exit 1), else the bucket paths it reads

PLAN: {"s": dir, "adapters": [dir, dir], "models": [{"tag": "rec", "coefs": [0, 0]}, ...],
       "inputs": {"dev200": file, "synth": file, "val": file}}
OUT gets raw-<tag>-<reading>.jsonl per reading (the Modal runner's rows), build-<tag>.json (tensor count, seconds and
the sha256 of every shard, so a later job can prove it rebuilt the same point) and summary.json after every model.
"""

import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chain_core import GENERAL_PORT, LOOPBACK, serve, utc_now  # noqa: E402

TRAIN = "/opt/hc/train"  # competition/train in the job: interp.py
LOCAL = Path("/tmp/blend")  # the job's own disk (3 TB on an H200): S's copy and one point at a time
READINGS = ("dev200", "synth", "val")
TAG = re.compile(r"^[a-z0-9][a-z0-9-]{0,15}$")
SERVED = "policy"


def chat(messages: list[dict], samp: dict, json_mode: bool = False) -> dict:
    """One request, as the Modal runner sends it."""
    body = {"model": SERVED, "messages": messages, **samp}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(
        f"http://{LOOPBACK}:{GENERAL_PORT}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            o = json.loads(r.read().decode())
        return {
            "content": o["choices"][0]["message"]["content"] or "",
            "usage": o.get("usage") or {},
            "finish": o["choices"][0].get("finish_reason"),
            "seconds": round(time.perf_counter() - t, 3),
        }
    except urllib.error.HTTPError as e:
        return {"content": "", "error": f"HTTP {e.code}", "seconds": None}


def read(reading: str, path: str, model: str) -> list[dict]:
    """dev200: one question at a time (GPU latency), temperature 0, JSON mode. synth and val: 16 at once, temperature
    0.05, top_p 1.0, seed 0, the row's prompt without its last (gold) turn. max_tokens 2048 everywhere."""
    lines = Path(path).read_text().splitlines()
    if reading == "dev200":
        system, rows = json.loads(lines[0])["system"], [json.loads(x) for x in lines[1:]]
        out = []
        for r in rows:
            msgs = [{"role": "system", "content": system}, {"role": "user", "content": r["user"]}]
            rep = chat(msgs, {"temperature": 0, "max_tokens": 2048}, True)
            out.append(
                {"qid": r["qid"], "unit": r["unit"], "reading": "arm", "model": model, "json_mode": True, **rep}
            )
        return out
    rows = [json.loads(x) for x in lines if x.strip()]
    samp = {"temperature": 0.05, "top_p": 1.0, "max_tokens": 2048, "seed": 0}

    def one(r: dict) -> dict:
        return {"id": r["id"], "seed": 0, "model": model, **chat(r["prompt"][:-1], samp)}

    with ThreadPoolExecutor(16) as pool:
        return list(pool.map(one, rows))


def sha_files(folder: Path) -> dict[str, str]:
    out = {}
    for f in sorted(folder.iterdir()):
        if f.suffix == ".safetensors" or f.name.endswith(".index.json"):
            h = hashlib.sha256()
            with f.open("rb") as fh:
                while chunk := fh.read(1 << 24):  # file_digest is 3.11+; the image's Python is not pinned here
                    h.update(chunk)
            out[f.name] = h.hexdigest()
    return out


def build(s_dir: str, out: str, pairs: list[str]) -> int:
    sys.path.insert(0, TRAIN)
    import torch  # noqa: PLC0415  in the image, not on the Mac
    from interp import lora_blend_folders  # noqa: PLC0415

    adapters = [(pairs[i], float(pairs[i + 1])) for i in range(0, len(pairs), 2)]
    started = time.monotonic()
    n = lora_blend_folders(s_dir, adapters, out, device="cuda" if torch.cuda.is_available() else "cpu")
    info = {
        "tensors": n,
        "build_s": round(time.monotonic() - started),
        "adapters": adapters,
        "sha256": sha_files(Path(out)),
    }
    Path(out, "BUILD.json").write_text(json.dumps(info, indent=1))
    return 0


def check_plan(plan: dict) -> str | None:
    if not isinstance(plan.get("adapters"), list) or not plan["adapters"]:
        return "plan: adapters must be a non-empty list"
    tags = [m.get("tag", "") for m in plan.get("models", [])]
    if not tags or len(set(tags)) != len(tags) or not all(TAG.match(t) for t in tags):
        return "plan: models need unique tags of lowercase letters, digits and dashes"
    for m in plan["models"]:
        c = m.get("coefs")
        if not isinstance(c, list) or len(c) != len(plan["adapters"]) or not all(math.isfinite(float(x)) for x in c):
            return f"plan: {m['tag']} needs one finite coefficient per adapter"
    if set(plan.get("inputs", {})) != set(READINGS):
        return f"plan: inputs must name exactly {READINGS}"
    return None


def run(plan_path: str, out_dir: str) -> int:
    plan = json.loads(Path(plan_path).read_text())
    if problem := check_plan(plan):
        raise SystemExit(problem)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = {"plan": plan, "started_utc": utc_now(), "models": {}}
    LOCAL.mkdir(parents=True, exist_ok=True)
    s_local = LOCAL / "s"
    t = time.monotonic()
    shutil.copytree(plan["s"], s_local, ignore=shutil.ignore_patterns("DONE", "FAILED", "original_adapter_config"))
    summary["copy_s_s"] = round(time.monotonic() - t)
    for m in plan["models"]:
        tag, coefs = m["tag"], [float(c) for c in m["coefs"]]
        terms = " + ".join(f"{c} * D{i + 1}" for i, c in enumerate(coefs) if c)
        label = f"blend:{tag} S{' + ' + terms if terms else ''}"
        rec = {"label": label, "started_utc": utc_now()}
        summary["models"][tag] = rec
        point = s_local if not any(coefs) else LOCAL / f"point-{tag}"
        try:
            if point != s_local:
                t = time.monotonic()
                argv = [sys.executable, __file__, "build", str(s_local), str(point)]
                for d, c in zip(plan["adapters"], coefs, strict=True):
                    argv += [d, repr(c)]
                proc = subprocess.run(argv, capture_output=True, text=True, check=False)
                if proc.returncode:
                    raise RuntimeError(f"build exited {proc.returncode}: {proc.stderr[-1500:]}")
                rec["build_s"] = round(time.monotonic() - t)
                shutil.copy(point / "BUILD.json", out / f"build-{tag}.json")
            log_path = LOCAL / f"server-{tag}.log"
            with log_path.open("w") as log:
                t = time.monotonic()
                server = serve(str(point), "", log, tool_parser=False)
                rec["serve_s"] = round(time.monotonic() - t)
                try:
                    for rd in READINGS:
                        t = time.monotonic()
                        rows = read(rd, plan["inputs"][rd], label)
                        text = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
                        (out / f"raw-{tag}-{rd}.jsonl").write_text(text)
                        rec[rd] = {
                            "rows": len(rows),
                            "errors": sum(bool(x.get("error")) for x in rows),
                            "empty": sum(not x.get("content") for x in rows),
                            "s": round(time.monotonic() - t),
                        }
                        print(tag, rd, rec[rd], flush=True)
                finally:
                    server.terminate()
                    server.wait(timeout=120)
            rec["status"] = "read"
        except Exception as e:  # noqa: BLE001  one failed model is reported; the next still runs
            rec["status"] = "failed"
            rec["error"] = f"{type(e).__name__}: {e}"[:2000]
            if (LOCAL / f"server-{tag}.log").exists():
                shutil.copy(LOCAL / f"server-{tag}.log", out / f"server-{tag}.log")
            print(tag, "failed:", rec["error"], flush=True)
        finally:
            if point != s_local:
                shutil.rmtree(point, ignore_errors=True)
        rec["ended_utc"] = utc_now()
        (out / "summary.json").write_text(json.dumps(summary, indent=1))
    summary["ended_utc"] = utc_now()
    (out / "summary.json").write_text(json.dumps(summary, indent=1))
    return 0 if all(r["status"] == "read" for r in summary["models"].values()) else 1


def main(argv: list[str]) -> int:
    match argv:
        case ["run", plan_path, out_dir]:
            return run(plan_path, out_dir)
        case ["build", s_dir, out, *pairs] if pairs and len(pairs) % 2 == 0:
            return build(s_dir, out, pairs)
        case ["check", plan_path]:
            plan = json.loads(Path(plan_path).read_text())
            if problem := check_plan(plan):
                print(problem, file=sys.stderr)
                return 1
            print(plan["s"], *plan["adapters"], sep="\n")
            return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
