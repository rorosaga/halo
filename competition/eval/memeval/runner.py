"""Query a model over the items (one file of replies per seed, resumable), then score and report."""

import hashlib
import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from memeval.client import ChatClient
from memeval.items import load_items
from memeval.prompt import PROMPT_VERSION, build_few_shot_messages, build_messages
from memeval.score import across_seeds, breakdown, score_item


def load_env_file(path: str) -> None:
    """Set KEY=VALUE pairs from ``path`` that the environment does not already hold. Values are never echoed."""
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def _prompt_sha(messages: list[dict]) -> str:
    return hashlib.sha256(json.dumps(messages, sort_keys=True).encode()).hexdigest()[:16]


def _read_done(path: Path) -> dict[str, dict]:
    done = {}
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                if row.get("error") is None:
                    done[row["id"]] = row
    return done


class Budget:
    def __init__(self, price_in: float | None, price_out: float | None, max_usd: float | None):
        self.price_in, self.price_out, self.max_usd = price_in, price_out, max_usd
        self.usd, self.lock = 0.0, threading.Lock()

    def add(self, usage: dict) -> None:
        if self.price_in is None:
            return
        cost = (
            usage.get("prompt_tokens", 0) * self.price_in + usage.get("completion_tokens", 0) * self.price_out
        ) / 1e6
        with self.lock:
            self.usd += cost

    @property
    def exhausted(self) -> bool:
        return self.max_usd is not None and self.usd >= self.max_usd


def generate_replies(
    items,
    client: ChatClient,
    seed: int,
    out_path: Path,
    *,
    temperature,
    top_p,
    max_tokens,
    json_mode,
    concurrency,
    budget: Budget,
    extra_body: dict | None = None,
    few_shot: list[dict] | None = None,
) -> list[dict]:
    """Ask the model about every item not yet answered without error; append each reply to ``out_path``."""

    def messages(item):
        return build_few_shot_messages(item, few_shot) if few_shot else build_messages(item)

    done = _read_done(out_path)
    todo = [
        it for it in items if it["id"] not in done or done[it["id"]].get("prompt_sha") != _prompt_sha(messages(it))
    ]
    lock = threading.Lock()

    def record(item, msgs, reply):
        budget.add(reply["usage"])
        row = {
            "id": item["id"],
            "seed": seed,
            "model": client.model,
            "prompt_version": PROMPT_VERSION,
            "prompt_sha": _prompt_sha(msgs),
            **reply,
        }
        with lock, out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        done[item["id"]] = row

    if hasattr(client, "complete_many"):  # an in-process model batches the items itself
        by_id = {it["id"]: it for it in todo}
        jobs = [(it["id"], messages(it)) for it in todo]
        sampling = {"temperature": temperature, "top_p": top_p, "max_tokens": max_tokens, "seed": seed}
        for key, reply in client.complete_many(jobs, **sampling):
            record(by_id[key], messages(by_id[key]), reply)
        return [done[it["id"]] for it in items if it["id"] in done]

    def one(item):
        if budget.exhausted:
            return
        params = {"temperature": temperature, "top_p": top_p, "max_tokens": max_tokens, "seed": seed}
        if json_mode:
            params["response_format"] = {"type": "json_object"}
        params.update(extra_body or {})
        msgs = messages(item)
        record(item, msgs, client.complete(msgs, **params))

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        list(pool.map(one, todo))
    return [done[it["id"]] for it in items if it["id"] in done]


def score_replies(items: list[dict], replies: list[dict]) -> list[dict]:
    by_id = {r["id"]: r for r in replies}
    rows = []
    for item in items:
        reply = by_id.get(item["id"], {"content": None, "error": "no reply"})
        rows.append(score_item(item, reply.get("content"), reply.get("error")))
    return rows


def usage_summary(replies: list[dict], budget: Budget) -> dict:
    tin = sum(r.get("usage", {}).get("prompt_tokens", 0) for r in replies)
    tout = sum(r.get("usage", {}).get("completion_tokens", 0) for r in replies)
    lat = sorted(r["latency_s"] for r in replies if r.get("latency_s") is not None)
    return {
        "prompt_tokens": tin,
        "completion_tokens": tout,
        "completion_tokens_per_item": tout / len(replies) if replies else None,
        "latency_p50_s": lat[len(lat) // 2] if lat else None,
        "est_usd": round(budget.usd, 4) if budget.price_in is not None else None,
        "truncated": sum(r.get("finish_reason") == "length" for r in replies),
    }


def _git_commit() -> str | None:
    """The commit of the checkout holding this code, or None outside a git checkout."""
    proc = subprocess.run(
        ["git", "-C", str(Path(__file__).resolve().parent), "rev-parse", "HEAD"], capture_output=True, text=True
    )
    return proc.stdout.strip() if proc.returncode == 0 else None


def run(args) -> dict:
    if args.env_file:
        load_env_file(args.env_file)
    items = load_items(args.items)[: args.limit or None]
    api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    if args.api_key_env and not api_key:
        raise SystemExit(f"{args.api_key_env} is not set: pass --env-file or export it")
    if args.local:
        if args.base_url or args.json_mode or args.extra_body:
            raise SystemExit("--local loads the model in-process: it takes no --base-url, --json-mode or --extra-body")
        from memeval.local import LocalModel  # noqa: PLC0415  (torch and transformers exist only in the GPU image)

        client = LocalModel(args.model, args.batch_tokens)
    elif args.base_url:
        client = ChatClient(args.base_url, args.model, api_key, timeout=args.timeout)
    else:
        raise SystemExit("give --base-url of an OpenAI-compatible server, or --local to load the model in-process")
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    budget = Budget(args.price_in, args.price_out, args.max_usd)
    extra = json.loads(args.extra_body) if args.extra_body else None
    few_shot = load_items(args.few_shot) if args.few_shot else None
    if few_shot and {e["id"] for e in few_shot} & {it["id"] for it in items}:
        raise SystemExit("--few-shot examples overlap the scored items")

    per_seed, usage = {}, {}
    for seed in args.seeds:
        replies = generate_replies(
            items,
            client,
            seed,
            out_dir / f"replies_seed{seed}.jsonl",
            temperature=args.temperature,
            top_p=args.top_p,
            max_tokens=args.max_tokens,
            json_mode=args.json_mode,
            concurrency=args.concurrency,
            budget=budget,
            extra_body=extra,
            few_shot=few_shot,
        )
        rows = score_replies(items, replies)
        (out_dir / f"scores_seed{seed}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        per_seed[seed] = breakdown(rows)
        usage[seed] = usage_summary(replies, budget)
    report = {
        "model": args.model,
        "label": args.label or Path(args.model.rstrip("/")).name,
        "role": args.role,
        "served": args.served or ("in-process transformers" if args.local else args.base_url),
        "git_commit": _git_commit(),
        "items_sha256": hashlib.sha256(Path(args.items).read_bytes()).hexdigest(),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "base_url": args.base_url or "local:transformers",
        "items": str(args.items),
        "n_items": len(items),
        "prompt_version": PROMPT_VERSION,
        "sampling": {
            "temperature": args.temperature,
            "top_p": args.top_p,
            "max_tokens": args.max_tokens,
            "json_mode": args.json_mode,
            "seeds": args.seeds,
            "few_shot": args.few_shot,
        },
        "across_seeds": across_seeds(per_seed),
        "per_seed": per_seed,
        "usage": usage,
        "budget_exhausted": budget.exhausted,
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2))
    return report
