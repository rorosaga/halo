"""Run a model on picker rows and score it, or rescore saved replies.

  python -m picker run --items ROWS.jsonl --base-url URL --model NAME --out DIR [--seeds 0 1 2]
  python -m picker score --items ROWS.jsonl --replies DIR/replies_seed0.jsonl ... --out OUT_DIR
  python -m picker validate ROWS.jsonl
Each row is sent as its stored prompt without the trailing assistant target, as training sends it. A reply that fails
(a refused connection, a server error) is asked once more; one still failed scores 0, is counted in the report's
"unanswered", and the run exits non-zero.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from memeval.client import ChatClient
from memeval.runner import check_one_model
from picker.rows import load_rows
from picker.score import breakdown, score_row


def _replies(path: Path) -> dict[str, dict]:
    """The last reply recorded for each row id."""
    if not path.exists():
        return {}
    lines = path.read_text(encoding="utf-8").splitlines()
    return {r["id"]: r for r in (json.loads(line) for line in lines if line.strip())}


def _ask(rows: list[dict], client: ChatClient, seed: int, path: Path, args) -> dict[str, dict]:
    check_one_model(path, args.model)
    done = {k: v for k, v in _replies(path).items() if v.get("error") is None}
    todo = [r for r in rows if r["id"] not in done]
    params = {"temperature": args.temperature, "top_p": 1.0, "max_tokens": args.max_tokens, "seed": seed}

    def one(row):
        return row["id"], client.complete(row["prompt"][:-1], **params)

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool, path.open("a", encoding="utf-8") as fh:
        for key, reply in pool.map(one, todo):
            fh.write(json.dumps({"id": key, "seed": seed, "model": args.model, **reply}, ensure_ascii=False) + "\n")
    return _replies(path)


def _score(rows: list[dict], replies_by_seed: dict) -> dict:
    per_seed, scored = {}, {}
    for seed, replies in replies_by_seed.items():
        rows_scored = []
        for row in rows:
            reply = replies.get(row["id"], {"content": None, "error": "no reply"})
            rows_scored.append(score_row(row, reply.get("content"), reply.get("error")))
        scored[seed], per_seed[seed] = rows_scored, breakdown(rows_scored)
    return {"per_seed": per_seed, "scored": scored}


def _write(out: Path, items: str, label: dict, result: dict, extra: dict) -> dict:
    for seed, rows in result["scored"].items():
        (out / f"scores_seed{seed}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    report = {
        **label,
        "items": items,
        "items_sha256": hashlib.sha256(Path(items).read_bytes()).hexdigest(),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        **extra,
        "per_seed": result["per_seed"],
    }
    (out / "report.json").write_text(json.dumps(report, indent=2))
    return report


def run(args) -> dict:
    rows = load_rows(args.items)
    api_key = os.environ.get(args.api_key_env) if args.api_key_env else None
    client = ChatClient(args.base_url, args.model, api_key, timeout=args.timeout)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    replies, unanswered = {}, {}
    for seed in args.seeds:
        path = out / f"replies_seed{seed}.jsonl"
        for _ in range(2):  # a failed reply is asked once more
            got = _ask(rows, client, seed, path, args)
            unanswered[seed] = sum(1 for r in rows if got.get(r["id"], {}).get("error") is not None)
            if not unanswered[seed]:
                break
        replies[seed] = got
    label = {"model": args.model, "label": args.label, "role": args.role, "served": args.served}
    sampling = {"temperature": args.temperature, "top_p": 1.0, "max_tokens": args.max_tokens, "seeds": args.seeds}
    report = _write(out, args.items, label, _score(rows, replies), {"sampling": sampling, "unanswered": unanswered})
    if failed := {s: n for s, n in unanswered.items() if n}:
        raise SystemExit(f"replies that failed twice, per seed {failed}: run the same command again to ask only those")
    return report


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="picker")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="ask a model about every row and score it")
    r.add_argument("--items", required=True)
    r.add_argument("--base-url", required=True)
    r.add_argument("--model", required=True)
    r.add_argument("--api-key-env", default=None)
    r.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2])
    r.add_argument("--temperature", type=float, default=0.05)
    r.add_argument("--max-tokens", type=int, default=2048)
    r.add_argument("--concurrency", type=int, default=16)
    r.add_argument("--timeout", type=float, default=600.0)
    r.add_argument("--label", default=None)
    r.add_argument("--role", default=None)
    r.add_argument("--served", default=None)
    r.add_argument("--out", required=True)
    s = sub.add_parser("score", help="score saved replies")
    s.add_argument("--items", required=True)
    s.add_argument("--replies", required=True, nargs="+", help="one replies_seed*.jsonl per seed")
    s.add_argument("--out", required=True, help="a folder for report.json and scores_seed<N>.jsonl")
    v = sub.add_parser("validate", help="check that rows are well formed")
    v.add_argument("paths", nargs="+")
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if args.cmd == "run":
        report = run(args)
    elif args.cmd == "score":
        rows = load_rows(args.items)
        by_seed = {}
        for i, path in enumerate(args.replies):
            replies = _replies(Path(path))
            seed = next(iter(replies.values()), {}).get("seed", i)
            by_seed[seed] = replies
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        report = _write(out, args.items, {}, _score(rows, by_seed), {})
    else:
        for path in args.paths:
            sys.stdout.write(f"{path}: {len(load_rows(path))} rows OK\n")
        return 0
    scores = {s: v["overall"]["score"] for s, v in report["per_seed"].items()}
    sys.stdout.write(json.dumps({"score_per_seed": scores}) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
