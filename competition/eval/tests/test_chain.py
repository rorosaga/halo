"""The platform-free chain (chain_core) and its Hugging Face Jobs runner (hf_chain): plans, gates, the client
handshake. Nothing here starts a server or a GPU."""

import json
import sys
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import chain_core  # noqa: E402
import hf_chain  # noqa: E402

SGLANG = {"fn": "sglang", "args": {"items": "/mnt/halo/eval/eval-short80.jsonl", "run": "x-short80", "seeds": "0"}}
GATE = {"fn": "gate", "args": {"ref": "/mnt/halo/eval/rec-short80", "new": "/mnt/halo/eval/x-short80", "seed": "0"}}
GENERAL = {"fn": "general", "args": {"models": [chain_core.BASE_MODEL, "/mnt/halo/checkpoints/c"], "run": "g"}}


def test_check_plan() -> None:
    assert chain_core.check_plan([SGLANG, GATE, GENERAL]) is None
    assert "unknown step functions ['full']" in chain_core.check_plan([{"fn": "full", "args": {}}])
    assert "one gate" in chain_core.check_plan([SGLANG, GATE, SGLANG, GATE])


def test_phases_cut_at_the_gate() -> None:
    assert chain_core.phases([SGLANG, GATE, GENERAL]) == [([SGLANG], GATE), ([GENERAL], None)]
    assert chain_core.phases([SGLANG]) == [([SGLANG], None)]


def test_run_phases_stops_at_a_failing_gate() -> None:
    ran = []

    def run_phase(steps):
        ran.extend(steps)
        return [{**s, "result": {}} for s in steps]

    out = chain_core.run_phases([SGLANG, GATE, GENERAL], run_phase, lambda a: {**a, "stop": True})
    assert out["status"] == "stopped at a gate" and ran == [SGLANG] and out["failed"] == 0
    out = chain_core.run_phases([SGLANG, GATE, GENERAL], run_phase, lambda a: {**a, "stop": False})
    assert out["status"] == "ran" and len(out["steps"]) == 2


def test_a_gate_that_cannot_pair_stops_the_chain() -> None:
    def broken(args):
        raise ValueError("other items")

    out = chain_core.run_phases([SGLANG, GATE, GENERAL], lambda s: [{**x, "error": "e"} for x in s], broken)
    assert out["gates"][0]["stop"] and "other items" in out["gates"][0]["error"] and out["failed"] == 1


def test_halo_client_argv_keeps_the_sampling() -> None:
    argv = chain_core.halo_client_argv("gsm8k", "http://h:30000/v1", "k", "policy", "/o", 3)
    pairs = dict(zip(argv[2::2], argv[3::2], strict=False))
    assert argv[:2] == ["python", "scripts/environments/inference/eval_env.py"]
    assert pairs["--temperature"] == "0" and pairs["--top_p"] == "1" and pairs["--max_tokens"] == "2048"
    assert pairs["--num_examples"] == "3" and pairs["--output_path"] == "/o/gsm8k.json"


def test_serve_argv_is_the_general_checks() -> None:
    assert chain_core.ALL_INTERFACES.split(".") == ["0"] * 4 and chain_core.LOOPBACK.split(".") == [
        "127",
        "0",
        "0",
        "1",
    ]
    argv = chain_core.serve_argv("/m", "abc")
    assert argv[argv.index("--host") + 1] == chain_core.ALL_INTERFACES and argv[-2:] == ["--api-key", "abc"]
    assert "--api-key" not in chain_core.serve_argv("/m", "")  # HF: the proxy holds the auth
    for flag, value in [("--context-length", "32768"), ("--random-seed", "0"), ("--tool-call-parser", "mistral")]:
        assert argv[argv.index(flag) + 1] == value


def test_needs_lists_inputs_not_outputs() -> None:
    paths, general = hf_chain.needs([SGLANG, GATE, GENERAL])
    assert paths == [
        "/mnt/halo/eval/eval-short80.jsonl",
        "/mnt/halo/eval/rec-short80",
        "/mnt/halo/checkpoints/c",
        "/mnt/halo/eval/general/mmlu_pro_test300_seed0.jsonl",
        "/mnt/halo/eval/general/gsm8k_test250.jsonl",
    ]  # the base model comes from the Hub; x-short80 is the chain's own output
    assert general
    assert hf_chain.needs([SGLANG])[1] is False


def test_control_handshake() -> None:
    control = hf_chain.Control()
    server = ThreadingHTTPServer(("localhost", 0), control.handler())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://localhost:{server.server_address[1]}"

    def get():
        with urllib.request.urlopen(f"{base}/next", timeout=5) as resp:
            return json.loads(resp.read())

    try:
        assert get() == {"wait": True}
        control.requests.put({"id": "g/model0", "limit": 3})
        assert get() == {"id": "g/model0", "limit": 3}
        body = json.dumps({"id": "g/model0", "codes": {"gsm8k": 0}}).encode()
        urllib.request.urlopen(urllib.request.Request(f"{base}/result", data=body), timeout=5)
        assert control.wait("g/model0", 5) == {"gsm8k": 0}
        control.done.set()
        assert get() == {"done": True}
    finally:
        server.shutdown()


def test_check_cli(tmp_path, capsys) -> None:
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps([SGLANG]))
    assert hf_chain.main(["check", str(plan)]) == 0
    assert capsys.readouterr().out.split() == ["/mnt/halo/eval/eval-short80.jsonl", "general=0"]
    plan.write_text(json.dumps([GATE, GATE]))
    assert hf_chain.main(["check", str(plan)]) == 1
