"""Label sources that come with no plan (real chats, pasted text) the way built rows are labelled: both labellers
and the gap pass, review, due dates, ground, the date check, support, classes; every item is a labeller item and
every row is labelled in full. Writes rows in the stored schema, ready for gen.export or memeval.

usage: python -m gen.label_content --rows IN.jsonl --out OUT.jsonl [--budget 4] [--second-judge]
       [--deepseek nebius] [--workers 6]
A row carries id, source_type, date (YYYY-MM-DD, the last message's day), owner, content, and optionally style,
language, others (the other speakers' names) and title (a web page's title).
"""

import argparse
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .build import DEEPSEEK, LABELLERS, VERIFIER, bucket_of, build_target, hosted, label_gold
from .judge_checks import source_author
from .llm import Ledger, call_context
from .prompt import SCHEMA_VERSION, build_messages

logger = logging.getLogger(__name__)


def label_row(ledger, row, deepseek, second):
    """Label one source with no plan; returns the stored row."""
    call_context.row = row["id"]
    sk = {
        "source_type": row["source_type"],
        "date": row["date"],
        "owner": row["owner"],
        "others": row.get("others", []),
        "empty": False,
        "bucket_target": "unplanned",
    }
    content, title = row["content"], row.get("title") or ""
    gold = {"facts": [], "notes": [], "decoys": [], "injections": [], "optional": []}
    label_stats, counts, judged, classes, _ = label_gold(
        ledger,
        sk,
        content,
        gold,
        [hosted(m, deepseek) for m in LABELLERS],
        hosted(VERIFIER, deepseek),
        reported=[],
        find_missed=True,
        sparse=False,
        held_out=second,
        title=title,
    )
    n_tok = round(len(content) / 3.8)
    target = build_target(gold)
    return {
        "id": row["id"],
        "source_type": row["source_type"],
        "style": row.get("style", ""),
        "date": row["date"],
        "owner": row["owner"],
        "bucket": bucket_of(n_tok),
        "n_tokens_est": n_tok,
        "content": content,
        "prompt": build_messages(row["source_type"], row["date"], row["owner"], content)
        + [{"role": "assistant", "content": json.dumps(target, ensure_ascii=False)}],
        "gold": gold,
        "meta": {
            "held_out": False,
            "unplanned": True,
            "language": row.get("language", "English"),
            "others": sk["others"],
            "title": title or None,
            "source_author": source_author(sk, title),
            "empty": not (gold["facts"] or gold["notes"]),
            "planned_empty": False,
            "sparse": False,
            "n_promoted": counts[0],
            "n_optional": counts[1],
            "n_demoted": counts[2],
            "judge_checks": judged,
            "classes": classes,
            "labellers": label_stats,
            "schema_version": SCHEMA_VERSION,
        },
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--budget", type=float, default=4.0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--deepseek", choices=sorted(DEEPSEEK), default="nebius")
    ap.add_argument("--second-judge", action="store_true", help="also run the held-out split's second judge")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(args.budget, args.out + ".ledger.jsonl")
    with open(args.rows) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    with ThreadPoolExecutor(args.workers) as ex, open(args.out, "w") as f:
        futs = {ex.submit(label_row, ledger, r, args.deepseek, args.second_judge): r["id"] for r in rows}
        for fut, rid in futs.items():
            try:
                row = fut.result()
            except Exception as e:  # one row's failure never stops the pass; it is reported
                logger.info("%s FAILED: %r", rid, e)
                continue
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            logger.info("%s %d facts, %d notes", rid, len(row["gold"]["facts"]), len(row["gold"]["notes"]))
    logger.info("spent %.3f dollars on %d calls", ledger.spent, ledger.calls)


if __name__ == "__main__":
    main()
