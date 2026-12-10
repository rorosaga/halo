"""memeval: score a memory extractor through any OpenAI-compatible endpoint, or a model loaded in-process.

From the repository root, with PYTHONPATH=competition/eval:
  python -m memeval run      --items competition/eval/items/smoke.jsonl --base-url http://localhost:8000/v1 \\
                             --model policy --seeds 0 1 2 --out /tmp/memeval/policy
  python -m memeval run      --items ITEMS --model mistralai/Ministral-3-8B-Instruct-2512-BF16 --local --out OUT
  python -m memeval run      ... --mode chunked     long inputs read in parts of about 10k tokens, merged by code
  python -m memeval score    --items ITEMS --replies OUT/replies_seed0.jsonl
  python -m memeval validate competition/eval/items/smoke.jsonl
  python -m memeval locomo   --data PATH/locomo10.json --base-url URL --model NAME --out OUT [--judge-model M]
  python -m memeval audit    --rows ROWS.jsonl --env-file .env --out OUT   missed content, two outside auditors
  python -m memeval probe-prefill --items ITEMS --model M --prefill-tokens 160000   one GPU, batches over the cap
  python -m memeval generate --split fresh --seed 7 --n 120 --out /tmp/memeval/fresh_seed7.jsonl
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

from memeval.audit import WINDOW_CHARS, format_audit, run_audit
from memeval.generate import write_items
from memeval.items import load_items
from memeval.locomo import run_locomo
from memeval.report import format_comparison, format_report
from memeval.runner import build_judge, load_env_file, probe_prefill, resolve_reply_mode, run, score_replies
from memeval.score import across_seeds, bootstrap_intervals, breakdown
from memeval.short import SHORT_SHA, write_subset


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="memeval", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="query a model, then score it")
    r.add_argument("--items", required=True)
    r.add_argument("--base-url", default=None, help="OpenAI-compatible base, e.g. http://localhost:8000/v1")
    r.add_argument("--local", action="store_true", help="load --model in-process with transformers (one GPU)")
    r.add_argument(
        "--batch-tokens", type=int, default=0, help="--local: padded tokens per batch (0: from free memory)"
    )
    r.add_argument(
        "--prefill-tokens", type=int, default=0, help="--local: padded prompt tokens per batch (0: the measured cap)"
    )
    r.add_argument("--model", required=True)
    r.add_argument("--api-key-env", default=None, help="name of the env var holding the key (never the key itself)")
    r.add_argument("--env-file", default=None, help="KEY=VALUE file to read keys from")
    r.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2])
    r.add_argument("--temperature", type=float, default=0.0)
    r.add_argument("--top-p", type=float, default=1.0)
    r.add_argument("--max-tokens", type=int, default=4096)
    r.add_argument("--json-mode", action="store_true", help="send response_format=json_object")
    r.add_argument(
        "--mode",
        choices=("whole", "chunked", "stored"),
        default="chunked",
        help="chunked: read long inputs in parts; stored: send each exported row's own prompt, chunk rows included",
    )
    r.add_argument("--native", choices=("memreader", "hymemory"), default=None, help="another writer's own prompt")
    r.add_argument(
        "--part-chars",
        type=int,
        default=None,
        help="chunked only: characters per part (default the training cut, 36,000; a source up to 1.25x stays whole)",
    )
    r.add_argument(
        "--exact-quotes", action="store_true", help="score only predictions quoted verbatim (chunked: always)"
    )
    r.add_argument(
        "--few-shot",
        default=None,
        help="rows (whole or training chunk rows) whose input and gold reply go in as earlier turns, before every part when chunked",
    )
    r.add_argument("--label", default=None, help="short display name in reports (default: the model's last path part)")
    r.add_argument("--role", default=None, choices=("base", "base-fewshot", "tuned", "hosted"))
    r.add_argument("--served", default=None, help="how the model ran, e.g. 'own GPU, SGLang 0.5.22, H100'")
    r.add_argument(
        "--judge-model", default=None, help="content judge (pin one model across runs), e.g. openai/gpt-5.4-mini"
    )
    r.add_argument("--judge-base-url", default="https://openrouter.ai/api/v1")
    r.add_argument("--judge-api-key-env", default=None)
    r.add_argument("--extra-body", default=None, help="JSON merged into each request, e.g. provider routing")
    r.add_argument("--concurrency", type=int, default=8)
    r.add_argument("--timeout", type=float, default=600.0)
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--price-in", type=float, default=None, help="USD per 1M prompt tokens, for the spend estimate")
    r.add_argument("--price-out", type=float, default=None, help="USD per 1M completion tokens")
    r.add_argument("--max-usd", type=float, default=None, help="stop sending requests past this estimated spend")
    r.add_argument("--out", required=True)

    s = sub.add_parser("score", help="score saved replies")
    s.add_argument("--items", required=True)
    s.add_argument("--replies", required=True, nargs="+", help="one replies_seed*.jsonl per seed")
    s.add_argument(
        "--judge-model", default=None, help="content judge (pin one model across runs), e.g. openai/gpt-5.4-mini"
    )
    s.add_argument("--judge-base-url", default="https://openrouter.ai/api/v1")
    s.add_argument("--judge-api-key-env", default=None)
    s.add_argument("--env-file", default=None)
    s.add_argument("--timeout", type=float, default=600.0)
    s.add_argument("--concurrency", type=int, default=8)
    s.add_argument("--exact-quotes", action="store_true", help="score only predictions quoted verbatim")
    s.add_argument(
        "--any-mention",
        action="store_true",
        help="second reading: a verbatim quote from any place in the input counts when it supports the gold item",
    )
    s.add_argument(
        "--out", default=None, help="report.json path; each seed's scores_seed<N>.jsonl is written beside it"
    )

    sh = sub.add_parser(
        "short-items", help="write the stamped short reproduce subset of a held-out file (run.sh MEMEVAL_SHORT=1)"
    )
    sh.add_argument("--items", required=True)
    sh.add_argument("--out", required=True)

    v = sub.add_parser("validate", help="check that items are well formed")
    v.add_argument("paths", nargs="+")

    c = sub.add_parser("compare", help="one table across several report.json files")
    c.add_argument("reports", nargs="+")

    lo = sub.add_parser("locomo", help="LoCoMo observations: run a model over a local locomo10.json and score it")
    lo.add_argument("--data", required=True, help="path of locomo10.json (CC BY-NC; keep it out of the repo)")
    lo.add_argument("--base-url", default=None)
    lo.add_argument("--local", action="store_true")
    lo.add_argument("--batch-tokens", type=int, default=0)
    lo.add_argument("--model", required=True)
    lo.add_argument("--api-key-env", default=None)
    lo.add_argument("--env-file", default=None)
    lo.add_argument("--mode", choices=("whole", "chunked"), default="whole")
    lo.add_argument("--seeds", type=int, nargs="+", default=[0])
    lo.add_argument("--temperature", type=float, default=0.0)
    lo.add_argument("--top-p", type=float, default=1.0)
    lo.add_argument("--max-tokens", type=int, default=8192)
    lo.add_argument("--concurrency", type=int, default=8)
    lo.add_argument("--timeout", type=float, default=600.0)
    lo.add_argument("--limit", type=int, default=0, help="the first N conversations")
    lo.add_argument(
        "--judge-model", default=None, help="content judge (pin one model across runs), e.g. openai/gpt-5.4-mini"
    )
    lo.add_argument("--judge-base-url", default="https://openrouter.ai/api/v1")
    lo.add_argument("--judge-api-key-env", default=None)
    lo.add_argument("--price-in", type=float, default=None)
    lo.add_argument("--price-out", type=float, default=None)
    lo.add_argument("--out", required=True)

    a = sub.add_parser("audit", help="missed-content audit of data rows by two outside auditors (Nebius)")
    a.add_argument("--rows", required=True, nargs="+", help="rows jsonl in the data format, gold included")
    a.add_argument("--env-file", default=None)
    a.add_argument("--api-key-env", default="NEBIUS_API_KEY")
    a.add_argument("--window-chars", type=int, default=WINDOW_CHARS)
    a.add_argument("--max-usd", type=float, required=True, help="stop sending calls past this spend")
    a.add_argument("--concurrency", type=int, default=6, help="rows audited at once")
    a.add_argument("--limit", type=int, default=0)
    a.add_argument("--out", required=True)

    pp = sub.add_parser("probe-prefill", help="--local: whether one GPU holds the batches a padded-prompt cap forms")
    pp.add_argument("--items", required=True)
    pp.add_argument("--model", required=True)
    pp.add_argument("--prefill-tokens", type=int, required=True)
    pp.add_argument("--batch-tokens", type=int, default=0)
    pp.add_argument("--max-tokens", type=int, default=8192, help="the run's reply cap, which sizes its batches")
    pp.add_argument("--limit", type=int, default=0)

    g = sub.add_parser("generate", help="write fresh items from the seeded template generator")
    g.add_argument("--split", choices=("eval", "fresh", "train"), default="fresh")
    g.add_argument("--seed", type=int, required=True)
    g.add_argument("--n", type=int, default=120)
    g.add_argument("--buckets", nargs="+", default=(), choices=("xs", "s", "m", "l"), help="keep only these lengths")
    g.add_argument("--out", required=True)
    return p


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    if args.cmd == "run":
        print(format_report(run(args)))
    elif args.cmd == "score":
        seeds = []
        for path in args.replies:
            lines = Path(path).read_text(encoding="utf-8").splitlines()
            seeds.append([json.loads(line) for line in lines if line.strip()])
        mode = resolve_reply_mode([r for replies in seeds for r in replies])
        items = load_items(args.items, chunks=mode == "stored")
        if args.env_file:
            load_env_file(args.env_file)
        judge = build_judge(args)
        per_seed, rows_by_seed = {}, []
        for i, replies in enumerate(seeds):
            rows = score_replies(
                items,
                replies,
                exact_quotes=args.exact_quotes,
                judge=judge,
                concurrency=args.concurrency,
                any_mention=args.any_mention,
            )
            rows_by_seed.append(rows)
            seed = replies[0].get("seed", i) if replies else i
            per_seed[seed] = breakdown(rows)
            if args.out:
                scores = Path(args.out).parent / f"scores_seed{seed}.jsonl"
                scores.write_text("".join(json.dumps(r) + "\n" for r in rows))
        report = {
            "items": args.items,
            "items_sha256": hashlib.sha256(Path(args.items).read_bytes()).hexdigest(),
            "n_items": len(items),
            "mode": mode,
            "reading": "any-mention" if args.any_mention else "strict",
            "exact_quotes": args.exact_quotes or args.any_mention or mode == "chunked",
            "across_seeds": across_seeds(per_seed),
            "bootstrap": bootstrap_intervals(rows_by_seed),
            "per_seed": per_seed,
        }
        if args.out:
            Path(args.out).write_text(json.dumps(report, indent=2))
        print(format_report(report))
    elif args.cmd == "short-items":
        ids = write_subset(args.items, args.out)
        print(f"short subset: {len(ids)} rows, ids sha256 {SHORT_SHA[:12]}, written to {args.out}")
    elif args.cmd == "validate":
        for path in args.paths:
            items = load_items(path)
            print(f"{path}: {len(items)} items OK")
    elif args.cmd == "compare":
        print(format_comparison([json.loads(Path(p).read_text()) for p in args.reports]))
    elif args.cmd == "locomo":
        print(json.dumps(run_locomo(args)["per_seed"], indent=2))
    elif args.cmd == "audit":
        if args.env_file:
            load_env_file(args.env_file)
        report = run_audit(args)
        rows = [json.loads(line) for line in (Path(args.out) / "rows.jsonl").read_text().splitlines()]
        print(format_audit(report, rows))
    elif args.cmd == "probe-prefill":
        print(json.dumps(probe_prefill(args)))
    elif args.cmd == "generate":
        n = write_items(args.out, split=args.split, seed=args.seed, n=args.n, buckets=tuple(args.buckets))
        print(f"wrote {n} items to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
