"""Label sources the generator did not build with its labelling pipeline, and write the result as memeval replies.

The pipeline runs as it does on training rows (two labellers, verifier, gap pass, review, speakers, due dates, fade and
stake), but
with nothing planned, so its score on hand-made items is the ceiling of the labels a tuned model learns from.

usage: python -m gen.teacher --items ITEMS.jsonl --out replies_seed0.jsonl [--budget 2] [--deepseek nebius|openrouter]
"""

import argparse
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .build import CONFIRMER, DEEPSEEK, LABELLERS, VERIFIER, build_target, hosted
from .classify import classify
from .label import apply_due_dates, complete, normalize_speakers, review
from .llm import Ledger

logger = logging.getLogger(__name__)


def label_source(ledger, item, deepseek):
    """The schema-3 target the pipeline writes for one source."""
    sk = {k: item[k] for k in ("source_type", "date", "owner")} | {"others": []}
    gold = {"facts": [], "notes": [], "decoys": [], "injections": []}
    labellers = [hosted(m, deepseek) for m in LABELLERS]
    verifier = hosted(VERIFIER, deepseek)
    complete(ledger, sk, item["content"], gold, labellers, verifier, find_missed=True)
    review(ledger, sk, item["content"], gold, verifier, CONFIRMER)
    normalize_speakers(sk, gold)
    apply_due_dates(sk, item["content"], gold)
    classify(ledger, sk, item["content"], gold, verifier)
    return build_target(gold)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--items", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--budget", type=float, default=2.0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--deepseek", choices=sorted(DEEPSEEK), default="nebius")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(args.budget, args.out + ".ledger.jsonl")
    with open(args.items) as f:
        items = [json.loads(line) for line in f if line.strip()]

    def one(item):
        try:
            return {
                "content": json.dumps(label_source(ledger, item, args.deepseek), ensure_ascii=False),
                "error": None,
            }
        except Exception as e:  # one failed source is scored as an error, never stops the run
            return {"content": None, "error": f"{type(e).__name__}: {e}"[:300]}

    with ThreadPoolExecutor(args.workers) as ex, open(args.out, "w") as f:
        for item, reply in zip(items, ex.map(one, items), strict=True):
            f.write(json.dumps({"id": item["id"], "seed": 0, "model": "halo-data labelling pipeline", **reply}) + "\n")
            logger.info("%s %s", item["id"], reply["error"] or "ok")
    logger.info("spent %.3f dollars on %d calls", ledger.spent, ledger.calls)


if __name__ == "__main__":
    main()
