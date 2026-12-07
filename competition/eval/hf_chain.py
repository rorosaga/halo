"""The eval chain of modal_eval.py::chain on one Hugging Face Jobs GPU (competition/train/hf_jobs.sh chain).

The same plan format, the same scoring (chain_core, which modal_eval.py runs too), the same SGLang image and settings;
the steps run in turn on one H200 instead of at once on several H100s, and the private bucket mounted at /mnt/halo
stands in for the Modal Volume, so every path in a plan reads the same on both platforms.

  python3 hf_chain.py run PLAN NAME        in the GPU job (SGLang image): every phase, then the summary in
                                           /mnt/halo/eval/chains/NAME.json
  python3 hf_chain.py client               in the CPU job (Halo image) beside it, for plans with a general step:
                                           Halo's eval_env.py against each model the GPU job serves
  python3 hf_chain.py check PLAN           on the Mac: why the plan cannot run (exit 1), else the bucket paths it
                                           reads before it writes them, one per line, and whether it needs the client

A general step serves each model as Modal does but without SGLang's own key, on a port the GPU job exposes through
the jobs proxy behind HF token auth (HF's documented way to serve an OpenAI-compatible API from a job). A CPU job in
the Halo image (CHAIN_GPU_JOB names the GPU job) asks the GPU job's control port, exposed the same way, for its next
request, runs chain_core.halo_client with the HF token as the API key and posts the exit codes back. Modal reaches
the server through a public tunnel behind a random key instead. Tried and dropped on 7 Dec: a network group (no CPU
flavor is placed where an H200 group runs) and a public port behind SGLang's key (the proxy does not pass the key on:
every request got 401).
"""

import json
import os
import queue
import secrets
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from chain_core import (  # noqa: E402
    BASE_MODEL,
    GENERAL,
    GENERAL_PORT,
    HALO_EVALS,
    check_plan,
    gate,
    halo_client,
    run_general_argv,
    run_phases,
    score,
    serve,
    utc_now,
    write_summary,
)

CONTROL_PORT = 30001
CLIENT_POLL_S = 10
CLIENT_GIVE_UP_S = 30 * 60  # the client stops when the GPU job's control port is silent this long
HALO_CLIENT_S = 60 * 60  # modal_eval.general_halo_client's timeout


def sglang_step(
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
    """modal_eval.full_sglang's arguments and defaults; run.sh on the SGLang route."""
    return score(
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


class Control:
    """The GPU job's side of a general step: requests for the Halo client, and the codes it posts back."""

    def __init__(self) -> None:
        self.requests: queue.Queue = queue.Queue()
        self.results: dict[str, dict] = {}
        self.done = threading.Event()
        self.lock = threading.Lock()

    def wait(self, request_id: str, timeout_s: float) -> dict:
        """The client's codes for one request, once it posts them."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with self.lock:
                if request_id in self.results:
                    return self.results.pop(request_id)
            time.sleep(2)
        raise TimeoutError(f"the Halo client did not answer request {request_id} in {timeout_s:.0f} s")

    def handler(self) -> type[BaseHTTPRequestHandler]:
        control = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, body: dict | None = None) -> None:
                data = json.dumps(body or {}).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802  http.server's name
                if self.path != "/next":
                    return self._send(404)
                try:
                    return self._send(200, control.requests.get_nowait())
                except queue.Empty:
                    return self._send(200, {"done": True} if control.done.is_set() else {"wait": True})

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if self.path != "/result" or "id" not in body:
                    return self._send(404)
                with control.lock:
                    control.results[body["id"]] = body.get("codes", {})
                return self._send(200)

            def log_message(self, *args) -> None:  # keep the key-bearing requests out of the job log
                pass

        return Handler


def general_step(models: list[str], run: str, limit: int = 0, control: Control | None = None) -> dict:
    """modal_eval.general_sglang on one GPU: each model in turn served, IFEval-lite and the tool cases here, and
    Halo's sets from the client job, which reaches the server through the jobs proxy."""
    if control is None:
        raise RuntimeError("a general step needs the Halo client job (hf_jobs.sh starts it for such a plan)")
    results = {}
    for i, model in enumerate(models):
        out = f"{GENERAL}/{run}/model{i}"
        Path(out).mkdir(parents=True, exist_ok=True)
        Path(out, "model.txt").write_text(model + "\n")
        local_key = secrets.token_hex(24)  # run_general.py wants a key; SGLang, served without one, ignores it
        start = time.monotonic()
        with open(f"{out}/server.log", "w") as log:
            server = serve(model, "", log)
            try:
                request = {
                    "id": f"{run}/model{i}",
                    "served": "policy",
                    "out": out,
                    "limit": limit,
                }
                control.requests.put(request)  # as Modal spawns general_halo_client before run_general.py
                own = subprocess.run(
                    run_general_argv(out, limit), env={**os.environ, "GENERAL_KEY": local_key}, check=False
                )
                results[model] = {
                    "run_general": own.returncode,
                    "halo": control.wait(request["id"], HALO_CLIENT_S),
                    "wall_s": round(time.monotonic() - start),
                }
            finally:
                server.terminate()
                server.wait(timeout=120)
    return results


def run(plan_path: str, name: str) -> dict:
    """Every phase of the plan in turn; the summary in /mnt/halo/eval/chains/NAME.json and on stdout."""
    plan = json.loads(Path(plan_path).read_text())
    if problem := check_plan(plan):
        raise SystemExit(problem)
    gpu = subprocess.run(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    summary = {"name": name, "platform": "hf-jobs", "gpu": gpu, "plan": plan, "started_utc": utc_now()}
    control = None
    if any(s["fn"] == "general" for s in plan):
        control = Control()
        server = ThreadingHTTPServer(("", CONTROL_PORT), control.handler())
        threading.Thread(target=server.serve_forever, daemon=True).start()

    def run_phase(phase: list[dict]) -> list[dict]:
        done = []
        for step in phase:
            started = time.monotonic()
            try:
                if step["fn"] == "sglang":
                    result = sglang_step(**step["args"])
                else:
                    result = general_step(**step["args"], control=control)
                done.append({**step, "result": result, "wall_s": round(time.monotonic() - started)})
            except Exception as e:  # noqa: BLE001  one failed step is reported; the others still run
                done.append({**step, "error": f"{type(e).__name__}: {e}"})
            print(json.dumps(done[-1]), flush=True)
        return done

    summary |= run_phases(plan, run_phase, gate)
    if control is not None:
        control.done.set()
        time.sleep(3 * CLIENT_POLL_S)  # the client reads "done" and ends its job
    summary["ended_utc"] = utc_now()
    write_summary(summary, name)
    print(json.dumps(summary, indent=1), flush=True)
    return summary


def proxy_url(job: str, port: int) -> str:
    """Where the jobs proxy serves an exposed port of ``job`` (hf jobs run --expose / --expose-public)."""
    return f"https://{job}--{port}.hf.jobs"


def client() -> int:
    """The Halo-image side: ask the GPU job for requests until it says done or stays silent too long."""
    job = os.environ["CHAIN_GPU_JOB"]
    base, server = proxy_url(job, CONTROL_PORT), proxy_url(job, GENERAL_PORT) + "/v1"
    auth = {"Authorization": f"Bearer {os.environ['HF_TOKEN']}"}  # the control port is exposed behind HF auth
    silent_since = time.monotonic()
    while True:
        try:
            next_request = urllib.request.Request(f"{base}/next", headers=auth)
            with urllib.request.urlopen(next_request, timeout=30) as resp:  # noqa: S310
                request = json.loads(resp.read())
            silent_since = time.monotonic()
        except (OSError, urllib.error.URLError):
            if time.monotonic() - silent_since > CLIENT_GIVE_UP_S:
                print("the GPU job's control port stayed silent; stopping", flush=True)
                return 1
            time.sleep(CLIENT_POLL_S)
            continue
        if request.get("done"):
            return 0
        if request.get("wait"):
            time.sleep(CLIENT_POLL_S)
            continue
        codes = halo_client(server, os.environ["HF_TOKEN"], request["served"], request["out"], request["limit"])
        print(json.dumps({"id": request["id"], "codes": codes}), flush=True)
        body = json.dumps({"id": request["id"], "codes": codes}).encode()
        post = urllib.request.Request(
            f"{base}/result", data=body, headers={**auth, "Content-Type": "application/json"}
        )
        urllib.request.urlopen(post, timeout=30)  # noqa: S310


def needs(plan: list[dict]) -> tuple[list[str], bool]:
    """The /mnt/halo paths the plan reads before any of its steps writes them, and whether it has a general step.
    Models given as Hub ids (not under /mnt/halo) are fetched by the job and not listed."""
    written, paths = set(), []
    for step in plan:
        args = step["args"]
        if step["fn"] == "sglang":
            reads = [args["items"], args.get("model", BASE_MODEL)]
            if args.get("few_shot", "").startswith("/"):
                reads.append(args["few_shot"])
        elif step["fn"] == "general":
            reads = [*args["models"], *(a[a.index("--dataset") + 1] for a in HALO_EVALS.values())]
        else:
            reads = [args["ref"], args["new"]]
        for p in reads:
            if p.startswith("/mnt/halo/") and p not in written and p not in paths:
                paths.append(p)
        if step["fn"] == "sglang":
            written.add(f"/mnt/halo/eval/{args['run']}")
    return paths, any(s["fn"] == "general" for s in plan)


def main(argv: list[str]) -> int:
    match argv:
        case ["run", plan_path, name]:
            run(plan_path, name)
            return 0
        case ["client"]:
            return client()
        case ["check", plan_path]:
            plan = json.loads(Path(plan_path).read_text())
            if problem := check_plan(plan):
                print(problem, file=sys.stderr)
                return 1
            paths, general = needs(plan)
            print(*paths, sep="\n")
            print(f"general={int(general)}")
            return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
