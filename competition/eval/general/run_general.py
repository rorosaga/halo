"""Run the IFEval-lite and tool-call checks against one OpenAI-compatible endpoint, resumably, and report.

  python competition/eval/general/run_general.py --base-url http://localhost:8000/v1 --model policy --out /tmp/general/policy
  python competition/eval/general/run_general.py --base-url https://openrouter.ai/api/v1 --model mistralai/ministral-8b-2512 \
      --api-key-env OPENROUTER_API_KEY --env-file .env --out /tmp/general/base --ifeval-limit 25
"""

import argparse
import hashlib
import json
import os
import sys
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import ifeval_lite  # noqa: E402
import mcp_probe  # noqa: E402
import toolcall_check  # noqa: E402

from memeval.client import ChatClient  # noqa: E402
from memeval.runner import load_env_file  # noqa: E402

IFEVAL_URL = "https://huggingface.co/datasets/google/IFEval/resolve/main/ifeval_input_data.jsonl"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--api-key-env", default=None, help="name of the env var holding the key (never the key itself)")
    p.add_argument("--env-file", default=None, help="KEY=VALUE file to read keys from")
    p.add_argument("--out", required=True)
    p.add_argument("--cache-dir", default=None, help="where IFEval is downloaded (default: <out>/cache)")
    p.add_argument("--ifeval-limit", type=int, default=0, help="first N gradable IFEval prompts (0 = all)")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--temperature", type=float, default=0.0)
    p.add_argument("--max-tokens", type=int, default=2048)
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument("--timeout", type=float, default=300.0)
    p.add_argument("--price-in", type=float, default=None, help="USD per 1M prompt tokens, for the spend estimate")
    p.add_argument("--price-out", type=float, default=None, help="USD per 1M completion tokens")
    return p


def fetch_ifeval(cache_dir: Path) -> Path:
    path = cache_dir / "ifeval_input_data.jsonl"
    if not path.exists():
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        with urllib.request.urlopen(IFEVAL_URL, timeout=120) as resp:
            tmp.write_bytes(resp.read())
        tmp.rename(path)
    return path


def _sha(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]


def _read_done(path: Path) -> dict:
    if not path.exists():
        return {}
    rows = (json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip())
    return {row["id"]: row for row in rows if row.get("error") is None}


def collect(jobs: list[tuple], ask, out_path: Path, model: str, concurrency: int) -> dict:
    """Run ``ask(payload)`` for each (id, payload) whose reply is missing, failed or stale; append each reply to
    ``out_path`` and return all replies by id."""
    from memeval.runner import check_one_model  # noqa: PLC0415  memeval sits one folder up (sys.path above)

    check_one_model(out_path, model)
    done = _read_done(out_path)
    todo = [(jid, payload) for jid, payload in jobs if done.get(jid, {}).get("request_sha") != _sha(payload)]
    lock = threading.Lock()

    def one(job):
        jid, payload = job
        row = {"id": jid, "model": model, "request_sha": _sha(payload), **ask(payload)}
        with lock, out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        done[jid] = row

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        list(pool.map(one, todo))
    return done


def usage_summary(replies: list[dict], price_in: float | None, price_out: float | None) -> dict:
    tin = sum((r.get("usage") or {}).get("prompt_tokens", 0) for r in replies)
    tout = sum((r.get("usage") or {}).get("completion_tokens", 0) for r in replies)
    usd = (tin * price_in + tout * price_out) / 1e6 if price_in is not None and price_out is not None else None
    reported = [r["usage"]["cost"] for r in replies if "cost" in (r.get("usage") or {})]
    return {
        "prompt_tokens": tin,
        "completion_tokens": tout,
        "est_usd": usd,
        "reported_usd": sum(reported) if reported else None,
        "errors": sum(r.get("error") is not None for r in replies),
        "truncated": sum(r.get("finish_reason") == "length" for r in replies),
    }


def run_ifeval(args, client, out_dir: Path) -> tuple[dict, list[dict]]:
    rows = ifeval_lite.load_rows(fetch_ifeval(Path(args.cache_dir) if args.cache_dir else out_dir / "cache"))
    gradable = [r for r in rows if ifeval_lite.is_gradable(r)][: args.ifeval_limit or None]
    params = {"temperature": args.temperature, "max_tokens": args.max_tokens, "seed": args.seed}
    jobs = [(r["key"], {"messages": [{"role": "user", "content": r["prompt"]}], **params}) for r in gradable]
    replies = collect(
        jobs, lambda p: client.complete(**p), out_dir / "ifeval_replies.jsonl", args.model, args.concurrency
    )
    graded = [ifeval_lite.grade(r, replies.get(r["key"], {}).get("content")) for r in gradable]
    (out_dir / "ifeval_scores.jsonl").write_text("".join(json.dumps(g) + "\n" for g in graded))
    answered = [replies[r["key"]] for r in gradable if r["key"] in replies]
    summary = {
        **ifeval_lite.aggregate(graded),
        "n_dataset": len(rows),
        "n_excluded": len(rows) - sum(map(ifeval_lite.is_gradable, rows)),
        "excluded_because": sorted(ifeval_lite.SKIPPED),
        "n_missing_reply": len(gradable) - len(answered),
    }
    return summary, answered


def run_toolcall(args, client, out_dir: Path) -> tuple[dict, list[dict]]:
    params = {"temperature": args.temperature, "max_tokens": 512, "seed": args.seed, "tool_choice": "auto"}

    def payload(case):
        messages, tools = toolcall_check.build_request(case)
        return {"messages": messages, "tools": tools, **params}

    jobs = [(case["id"], payload(case)) for case in toolcall_check.CASES]
    replies = collect(
        jobs, lambda p: client.complete(**p), out_dir / "toolcall_replies.jsonl", args.model, args.concurrency
    )
    graded = [
        toolcall_check.grade(case, replies.get(case["id"], {}).get("tool_calls") or [])
        for case in toolcall_check.CASES
    ]
    (out_dir / "toolcall_scores.jsonl").write_text("".join(json.dumps(g) + "\n" for g in graded))
    answered = [replies[c["id"]] for c in toolcall_check.CASES if c["id"] in replies]
    return {**toolcall_check.aggregate(graded), "n_missing_reply": len(toolcall_check.CASES) - len(answered)}, answered


def run_mcp(args, client, out_dir: Path) -> tuple[dict, list[dict]]:
    params = {"temperature": args.temperature, "max_tokens": 1024, "seed": args.seed, "tool_choice": "auto"}

    def payload(case):
        messages, tools = mcp_probe.build_request(case)
        return {"messages": messages, "tools": tools, **params}

    jobs = [(case["id"], payload(case)) for case in mcp_probe.CASES]
    replies = collect(
        jobs, lambda p: client.complete(**p), out_dir / "mcp_replies.jsonl", args.model, args.concurrency
    )
    graded = [mcp_probe.grade(case, replies.get(case["id"], {})) for case in mcp_probe.CASES]
    (out_dir / "mcp_scores.jsonl").write_text("".join(json.dumps(g) + "\n" for g in graded))
    answered = [replies[c["id"]] for c in mcp_probe.CASES if c["id"] in replies]
    return {**mcp_probe.aggregate(graded), "n_missing_reply": len(mcp_probe.CASES) - len(answered)}, answered


def _pct(value) -> str:
    return "  n/a" if value is None else f"{100 * value:5.1f}%"


def format_table(report: dict) -> str:
    ife, tc = report["ifeval"], report["toolcall"]
    lines = [
        f"model {report['model']}",
        f"IFEval  n={ife['n_prompts']:<4} prompt strict {_pct(ife.get('prompt_strict'))}  "
        f"prompt loose {_pct(ife.get('prompt_loose'))}  instr strict {_pct(ife.get('instruction_strict'))}  "
        f"instr loose {_pct(ife.get('instruction_loose'))}  (excluded {ife['n_excluded']}/{ife['n_dataset']})",
        f"tools   n={tc['n_cases']:<4} accuracy {_pct(tc['accuracy'])}  call {_pct(tc['call_accuracy'])}  "
        f"no-call {_pct(tc['no_call_accuracy'])}  parseable {_pct(tc['parseable_rate'])}",
        f"mcp     n={report['mcp']['n_cases']:<4} accuracy {_pct(report['mcp']['accuracy'])}  "
        + "  ".join(f"{k} {_pct(v['accuracy'])}" for k, v in report["mcp"]["by_kind"].items())
        + f"  parseable {_pct(report['mcp']['parseable_rate'])}  cut off {report['mcp']['cut_off']}",
        f"usage   {report['usage']['prompt_tokens']} in / {report['usage']['completion_tokens']} out tokens, "
        f"errors {report['usage']['errors']}, truncated {report['usage']['truncated']}"
        + "".join(
            f", {k} ${report['usage'][k]:.4f}" for k in ("est_usd", "reported_usd") if report["usage"][k] is not None
        ),
    ]
    return "\n".join(lines)


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if args.env_file:
        load_env_file(args.env_file)
    api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    if args.api_key_env and not api_key:
        raise SystemExit(f"{args.api_key_env} is not set: pass --env-file or export it")
    client = ChatClient(args.base_url, args.model, api_key, timeout=args.timeout)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    ifeval, ife_replies = run_ifeval(args, client, out_dir)
    toolcall, tc_replies = run_toolcall(args, client, out_dir)
    mcp, mcp_replies = run_mcp(args, client, out_dir)
    report = {
        "model": args.model,
        "base_url": args.base_url,
        "sampling": {"temperature": args.temperature, "seed": args.seed, "max_tokens": args.max_tokens},
        "ifeval": ifeval,
        "toolcall": toolcall,
        "mcp": mcp,
        "usage": usage_summary(ife_replies + tc_replies + mcp_replies, args.price_in, args.price_out),
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2))
    print(format_table(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
