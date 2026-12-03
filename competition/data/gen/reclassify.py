"""Bring rows already built to schema 3 without rebuilding them: the judge-check repairs (speaker from the quoted
line, no relative time words, near-duplicates folded), then fade and stake, then each row's prompt and target. A
row already grounded (and, if held-out, judged under memeval's current prompt) takes only the checks added after it
was built (the date check; on a planned-empty training row, the both-labellers rule) and its prompt rebuilt.

usage: python -m gen.reclassify --rows IN.jsonl --out OUT.jsonl [--budget 1] [--deepseek openrouter]
"""

import argparse
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .build import DEEPSEEK, LABELLERS, VERIFIER, build_target, hosted
from .classify import classify
from .judge_checks import (
    SUPPORT_KEEP_SHA,
    apply_judge_checks,
    check_dates,
    drop_idle_notes,
    drop_undated_page_notes,
    keep_agreed_on_empty,
    keep_planned_only,
    planned_lost,
    second_judge,
    source_author,
)
from .llm import Ledger, call_context
from .prompt import SCHEMA_VERSION, build_messages
from .render import defuse

logger = logging.getLogger(__name__)


def mask_row_secrets(row):
    """Mask provider-shaped keys and Luhn-valid card numbers in a built row (render.defuse, same length, so every span
    holds) across its content and every string of its gold. Returns whether anything changed."""

    def walk(x):
        if isinstance(x, str):
            return defuse(x)
        if isinstance(x, list):
            return [walk(v) for v in x]
        if isinstance(x, dict):
            return {k: walk(v) for k, v in x.items()}
        return x

    before = json.dumps([row["content"], row["gold"]])
    row["content"], row["gold"] = defuse(row["content"]), walk(row["gold"])
    return json.dumps([row["content"], row["gold"]]) != before


def apply_late_checks(ledger, sk, row, model):
    """Run on a built training row the checks it was built without: the date check, and on a planned-empty row the
    both-labellers rule (None when its items carry no labeller record). Returns whether its gold changed."""
    jc = row["meta"]["judge_checks"]
    before = json.dumps(row["gold"])
    if "dates_flagged" not in jc:
        jc |= check_dates(ledger, sk, row["content"], row["gold"], model)
    if row["meta"]["planned_empty"] and "empty_unagreed_moved" not in jc:
        jc["empty_unagreed_moved"] = keep_agreed_on_empty(row["gold"], len(LABELLERS))
    return json.dumps(row["gold"]) != before


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--budget", type=float, default=1.0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--deepseek", choices=sorted(DEEPSEEK), default="openrouter")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    ledger = Ledger(args.budget, args.out + ".ledger.jsonl")
    with open(args.rows) as f:
        rows = [json.loads(line) for line in f if line.strip()]

    def one(row):
        call_context.row = row["id"]
        masked = mask_row_secrets(row)
        sk = {k: row[k] for k in ("source_type", "date", "owner")}
        model = hosted(VERIFIER, args.deepseek)
        title = row["meta"].get("title") or ""
        row["meta"]["source_author"] = source_author(sk, title)
        earlier = row["meta"].get("judge_checks") or {}
        if "grounded" in earlier and (
            not row["meta"]["held_out"] or earlier.get("second_judge_prompt") == SUPPORT_KEEP_SHA
        ):
            # Built or reclassified with the ground pass and, if held-out, judged under the current prompt: current.
            row["meta"]["judge_checks"]["secrets_masked"] = masked
            if not row["meta"]["held_out"] and apply_late_checks(ledger, sk, row, model):
                row["meta"]["planned_lost"] = planned_lost(row["gold"])
                row["meta"]["empty"] = not (row["gold"]["facts"] or row["gold"]["notes"])
                target = json.dumps(build_target(row["gold"]), ensure_ascii=False)
                row["prompt"] = build_messages(row["source_type"], row["date"], row["owner"], row["content"]) + [
                    {"role": "assistant", "content": target}
                ]
            return row
        row["meta"]["judge_checks"] = apply_judge_checks(ledger, sk, row["content"], row["gold"], model, title)
        moved = keep_planned_only(row["gold"]) if row["meta"].get("sparse") else 0
        row["meta"]["judge_checks"]["sparse_moved"] = moved
        if row["meta"]["held_out"]:
            asked, gone = second_judge(ledger, row["content"], row["gold"], row["date"])
            row["meta"]["judge_checks"] |= {
                "second_judge_asked": asked,
                "second_judge_moved": gone,
                "second_judge_prompt": SUPPORT_KEEP_SHA,
            }
        row["meta"]["classes"] = classify(ledger, sk, row["content"], row["gold"], model)
        row["meta"]["judge_checks"]["idle_notes"] = drop_idle_notes(row["gold"])
        row["meta"]["judge_checks"]["undated_page_notes"] = drop_undated_page_notes(sk, row["gold"])
        row["meta"]["planned_lost"] = planned_lost(row["gold"])
        row["meta"]["schema_version"] = SCHEMA_VERSION
        row["meta"]["judge_checks"]["secrets_masked"] = masked
        target = json.dumps(build_target(row["gold"]), ensure_ascii=False)
        row["prompt"] = build_messages(row["source_type"], row["date"], row["owner"], row["content"]) + [
            {"role": "assistant", "content": target}
        ]
        return row

    with ThreadPoolExecutor(args.workers) as ex, open(args.out, "w") as f:
        for row in ex.map(one, rows):
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            logger.info("%s %s", row["id"], row["meta"].get("classes"))
    logger.info("spent %.3f dollars on %d calls", ledger.spent, ledger.calls)


if __name__ == "__main__":
    main()
