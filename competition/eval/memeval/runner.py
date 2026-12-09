"""Query a model over the items (one file of replies per seed, resumable), then score and report."""

import hashlib
import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from memeval.chunked import MemoryReader, ask_chunked, part_bounds
from memeval.client import ChatClient
from memeval.items import load_items
from memeval.judge import JUDGE_PROMPT_SHA, answer_texts, judge_match, judge_supported, with_due
from memeval.match import locate
from memeval.native import native_reader
from memeval.prompt import PROMPT_VERSION, build_few_shot_messages, build_messages
from memeval.schema import parse_output
from memeval.score import across_seeds, bootstrap_intervals, breakdown, score_item


def load_env_file(path: str) -> None:
    """Set KEY=VALUE pairs from ``path`` that the environment does not already hold. Values are never echoed."""
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, val = line.split("=", 1)
            os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


def _prompt_sha(messages: list[dict]) -> str:
    return hashlib.sha256(json.dumps(messages, sort_keys=True).encode()).hexdigest()[:16]


def check_one_model(path: Path, model: str) -> None:
    """Refuse a replies file that holds another model's replies. A reply is reused by item id and prompt only, so a
    second model run into the same folder would be scored on the first model's replies without asking it at all."""
    if not path.exists():
        return
    others = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and (got := json.loads(line).get("model")) is not None and got != model:
            others.add(got)
    if others:
        raise SystemExit(
            f"{path} holds replies of {', '.join(sorted(others))}, not of {model}. Replies are reused by item id and "
            "prompt, not by model, so this run would score the other model's replies. Give each model its own "
            "output folder (run.sh's default, <HALO_SCRATCH or TMPDIR>/memeval/<model name>, does), or remove this "
            "file."
        )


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


def _ask(client, jobs, *, params: dict, concurrency: int, budget: Budget):
    """Yield (key, reply) per (key, messages) job: batched by an in-process model, else concurrent requests."""
    if hasattr(client, "complete_many"):
        sampling = {k: params[k] for k in ("temperature", "top_p", "max_tokens", "seed")}
        yield from client.complete_many(jobs, **sampling)
        return

    def one(job):
        return None if budget.exhausted else (job[0], client.complete(job[1], **params))

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        for future in as_completed([pool.submit(one, job) for job in jobs]):
            if (result := future.result()) is not None:
                yield result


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
    chunked: bool = False,
    reader=None,
    stored: bool = False,
    part_chars: int | None = None,
) -> list[dict]:
    """Ask the model about every item not yet answered without error; append each reply to ``out_path``.

    ``chunked`` reads each input in parts and records the merged answer (``memeval.chunked``); ``reader`` replaces
    our prompt and merge with another model's own (``memeval.native``), always in parts, with its own sampling.
    ``stored`` sends each item's stored ``prompt`` without its trailing assistant target, so a training chunk row is
    asked exactly as SFT trains it. ``part_chars`` sets the part size of a chunked reading (default: the training cut).
    """
    chunked = chunked or reader is not None
    if stored and (chunked or few_shot):
        raise ValueError("--mode stored sends each row's own prompt: no chunked reading, --native or --few-shot")

    def messages(item):
        if stored:
            if not item.get("prompt"):
                raise ValueError(f"{item['id']} has no stored prompt: --mode stored takes exported training rows")
            prompt = item["prompt"][:-1] if item["prompt"][-1]["role"] == "assistant" else item["prompt"]
            if prompt[-1]["role"] != "user":
                raise ValueError(
                    f"{item['id']}: its stored prompt ends with a {prompt[-1]['role']} turn, not the user's"
                )
            return prompt
        return build_few_shot_messages(item, few_shot) if few_shot else build_messages(item)

    def sha(item):
        key = (
            {"mode": "chunked", "bounds": part_bounds(item, part_chars), "messages": messages(item)}
            if chunked
            else messages(item)
        )
        return _prompt_sha(key)

    check_one_model(out_path, client.model)
    done = _read_done(out_path)
    todo = [it for it in items if it["id"] not in done or done[it["id"]].get("prompt_sha") != sha(it)]
    by_id = {it["id"]: it for it in todo}
    params = {"temperature": temperature, "top_p": top_p, "max_tokens": max_tokens, "seed": seed}
    if json_mode:
        params["response_format"] = {"type": "json_object"}
    params.update(extra_body or {})
    params.update(getattr(reader, "params", {}))

    def ask(jobs):
        for key, reply in _ask(client, jobs, params=params, concurrency=concurrency, budget=budget):
            budget.add(reply["usage"])
            yield key, reply

    def record(key, reply):
        row = {
            "id": key,
            "seed": seed,
            "model": client.model,
            "prompt_version": PROMPT_VERSION,
            "prompt_sha": sha(by_id[key]),
            **({"mode": "stored"} if stored else {}),
            **reply,
        }
        with out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        done[key] = row

    if chunked:
        for key, reply in ask_chunked(todo, ask, reader or MemoryReader(few_shot), part_chars).items():
            record(key, reply)
    else:
        for key, reply in ask([(it["id"], messages(it)) for it in todo]):
            record(key, reply)
    return [done[it["id"]] for it in items if it["id"] in done]


def resolve_reply_mode(replies: list[dict]) -> str:
    """Return chunked when every reply was read in parts (it keeps them), stored when every one was asked with its
    row's stored prompt, whole when neither; raise on a mix."""
    modes = {"chunked" if "parts" in r else r.get("mode", "whole") for r in replies}
    if len(modes) > 1:
        raise ValueError(f"the replies mix readings {sorted(modes)}: score each mode's replies on their own")
    return modes.pop() if modes else "whole"


def score_replies(
    items: list[dict],
    replies: list[dict],
    *,
    exact_quotes: bool = False,
    judge=None,
    concurrency: int = 8,
    any_mention: bool = False,
) -> list[dict]:
    """Score each item's reply; with ``judge`` (a client), add the content judge's counts to every row."""
    by_id = {r["id"]: r for r in replies}
    rows = []
    for item in items:
        reply = by_id.get(item["id"], {"content": None, "error": "no reply"})
        content, error = reply.get("content"), reply.get("error")
        rows.append(
            score_item(
                item,
                content,
                error,
                exact_quotes=exact_quotes,
                finish_reason=reply.get("finish_reason"),
                any_mention=any_mention,
            )
        )
    if judge is not None:

        def judged(pair):
            item, row = pair
            content = by_id.get(item["id"], {}).get("content")
            if item.get("sparse"):
                preds = [{**p, "spans": locate(item["input"], p["quote"])} for p in parse_output(content).items]
                kept, sampled, _ = judge_supported(judge, item["id"], item["input"], preds)
                row.update(judge_supported=kept, judge_sampled=sampled)
                return
            gold = item["gold"]
            required = [with_due(g) for g in gold["facts"] + gold["notes"]]
            references = required + [with_due(g) for g in gold["optional"]]
            texts = answer_texts(parse_output(content).answer)
            covered, matched, _ = judge_match(judge, references, texts)
            row.update(
                judge_covered=sum(i < len(required) for i in covered),
                judge_n_required=len(required),
                judge_matched=len(matched),
                judge_n_texts=len(texts),
            )

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(judged, zip(items, rows, strict=True)))
    return rows


def build_judge(args):
    """The content judge's client from ``--judge-model``, or None."""
    if not getattr(args, "judge_model", None):
        return None
    key = os.environ.get(args.judge_api_key_env) if args.judge_api_key_env else None
    if args.judge_api_key_env and not key:
        raise SystemExit(f"{args.judge_api_key_env} is not set: pass --env-file or export it")
    return ChatClient(args.judge_base_url, args.judge_model, key, timeout=args.timeout)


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


def build_client(args):
    """The model to ask: a server at ``--base-url``, or ``--model`` loaded in-process with ``--local``."""
    if args.env_file:
        load_env_file(args.env_file)
    api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    if args.api_key_env and not api_key:
        raise SystemExit(f"{args.api_key_env} is not set: pass --env-file or export it")
    if args.local:
        if args.base_url or getattr(args, "json_mode", False) or getattr(args, "extra_body", None):
            raise SystemExit("--local loads the model in-process: it takes no --base-url, --json-mode or --extra-body")
        from memeval.local import LocalModel  # noqa: PLC0415  (torch and transformers exist only in the GPU image)

        return LocalModel(args.model, args.batch_tokens, getattr(args, "prefill_tokens", 0))
    if args.base_url:
        return ChatClient(args.base_url, args.model, api_key, timeout=args.timeout)
    raise SystemExit("give --base-url of an OpenAI-compatible server, or --local to load the model in-process")


def probe_prefill(args) -> dict:
    """``--model`` loaded in-process, and whether its GPU holds the batches the items form at ``--prefill-tokens``
    (``LocalModel.probe_prefill``)."""
    from memeval.local import LocalModel  # noqa: PLC0415  (torch and transformers exist only in the GPU image)

    client = LocalModel(args.model, args.batch_tokens, args.prefill_tokens)
    items = load_items(args.items)[: args.limit or None]
    return client.probe_prefill([(it["id"], build_messages(it)) for it in items], args.max_tokens)


def run(args) -> dict:
    if args.part_chars and args.mode != "chunked":
        raise SystemExit("--part-chars sets the part size of a chunked reading: use it with --mode chunked")
    client = build_client(args)
    judge = build_judge(args)
    reader = None
    if args.native:
        if args.local or args.few_shot:
            raise SystemExit("--native runs through a server with its own prompt: no --local, no --few-shot")
        reader = native_reader(args.native)
    items = load_items(args.items, chunks=args.mode == "stored")[: args.limit or None]
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    budget = Budget(args.price_in, args.price_out, args.max_usd)
    extra = json.loads(args.extra_body) if args.extra_body else None
    few_shot = load_items(args.few_shot, chunks=True) if args.few_shot else None
    if few_shot and {e["id"] for e in few_shot} & {it["id"] for it in items}:
        raise SystemExit("--few-shot examples overlap the scored items")

    per_seed, usage, rows_by_seed, unanswered = {}, {}, [], {}
    for seed in args.seeds:
        # a reply that failed (a refused connection, a server error) is asked once more; one still failed scores 0
        # and is counted in the report, and the run then exits non-zero
        for _ in range(2):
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
                chunked=args.mode == "chunked",
                reader=reader,
                stored=args.mode == "stored",
                part_chars=args.part_chars,
            )
            unanswered[seed] = sum(1 for r in replies if r.get("error"))
            if not unanswered[seed]:
                break
        rows = score_replies(items, replies, exact_quotes=args.exact_quotes, judge=judge, concurrency=args.concurrency)
        (out_dir / f"scores_seed{seed}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        rows_by_seed.append(rows)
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
        "attention": getattr(client, "attention", None),
        "batch_tokens": getattr(client, "batch_tokens", None),
        "prefill_tokens": getattr(client, "prefill_tokens", None),
        "items": str(args.items),
        "n_items": len(items),
        "prompt_version": PROMPT_VERSION,
        "mode": "native" if args.native else args.mode,
        "part_chars": args.part_chars if args.mode == "chunked" else None,
        "native": args.native,
        "judge_model": args.judge_model,
        "judge_prompt_sha": JUDGE_PROMPT_SHA if args.judge_model else None,
        "exact_quotes": args.exact_quotes or args.mode == "chunked",
        "sampling": {
            "temperature": args.temperature,
            "top_p": args.top_p,
            "max_tokens": args.max_tokens,
            "json_mode": args.json_mode,
            "seeds": args.seeds,
            "few_shot": args.few_shot,
        },
        "across_seeds": across_seeds(per_seed),
        "bootstrap": bootstrap_intervals(rows_by_seed),
        "per_seed": per_seed,
        "usage": usage,
        "unanswered": unanswered,
        "budget_exhausted": budget.exhausted,
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=2))
    if failed := {seed: n for seed, n in unanswered.items() if n}:
        raise SystemExit(
            f"replies that failed twice, per seed {failed}, score 0 in this report: run the same command again to "
            "ask only those"
        )
    return report
