"""Freeze a split: count every row with the Ministral 3 tokenizer (n_tokens, and bucket as SPEC section 7 says), check
it by code, write it sorted by id and print the figures its freeze line reports. Writes nothing when a check fails.
A row whose plan gave it at least 3 slots and that holds no required item is dropped: its design was rejected.

usage: uv run --no-project --with tokenizers python -m gen.freeze --rows IN.jsonl --out OUT.jsonl --tokenizer TOKENIZER.json
       [--before BEFORE.jsonl]
"""

import argparse
import collections
import hashlib
import json
import logging
import re
import sys

from tokenizers import Tokenizer

from .build import bucket_of, build_target
from .judge_checks import SUPPORT_KEEP_SHA, checks
from .prompt import SCHEMA_VERSION, SYSTEM_PROMPT
from .render import CARD_NUMBER, PROVIDER_KEY, luhn_ok

# isort: off
# memeval is importable once gen.judge_checks has put halo-eval's package on the path.
from memeval.items import normalize  # noqa: E402
from memeval.score import score_item  # noqa: E402
# isort: on

logger = logging.getLogger(__name__)

MIN_PLANNED_TO_DROP = 3


def _required(row):
    return row["gold"]["facts"] + row["gold"]["notes"]


def row_faults(row):
    """The counts of every fault code finds in one row; all zero for a row fit to freeze."""
    faults = collections.Counter()
    c, jc, items = row["content"], row["meta"]["judge_checks"], _required(row)
    faults["not schema 3"] += row["meta"]["schema_version"] != SCHEMA_VERSION
    faults["not grounded"] += "grounded" not in jc
    faults["held-out row not judged under the current GLM prompt"] += row["meta"]["held_out"] and (
        jc.get("second_judge_prompt") != SUPPORT_KEEP_SHA
    )
    faults["secret-shaped text"] += bool(
        PROVIDER_KEY.search(c) or any(luhn_ok(re.sub(r"\D", "", m[0])) for m in CARD_NUMBER.finditer(c))
    )
    for it in items:
        faults["quote not at its span"] += any(c[a:b] != it["quote"] for a, b in it["spans"])
        faults["quote over 240"] += len(it["quote"]) > 240
    preds = [dict(it, _type="fact") for it in row["gold"]["facts"]] + [
        dict(it, _type="note") for it in row["gold"]["notes"]
    ]
    agree, checked = checks.speaker_line({"input": c, "kind": row["source_type"], "owner": row["owner"]}, preds)
    faults["speaker differs from the line's author"] += checked - agree
    texts = [it["text"] for it in sorted(preds, key=lambda p: p["spans"][0][0])]
    faults["relative-time texts"] += checks.relative_time(texts)
    faults["near-duplicates"] += checks.near_duplicates(texts)
    item, errs = normalize(row)
    faults["memeval refuses the row"] += bool(errs)
    sc = score_item(item, json.dumps(build_target(row["gold"]), ensure_ascii=False))
    faults["gold reply scores under 100"] += sc["score"] != 1.0 or bool(sc["leaked"])
    faults["gold reply misses a speaker, due, fade or stake"] += any(
        sc[f + "_ok"] != sc[f + "_n"] for f in ("speaker", "due", "fade", "stake")
    )
    for x in row["meta"].get("restored", []):
        it = next((g for g in items if g["id"] == x["id"]), None)
        faults["restored item duplicates a required one"] += bool(it) and any(
            g is not it and (g["quote"] == it["quote"] or checks.near_duplicates([g["text"], it["text"]]))
            for g in items
        )
    return faults


def _planned_in_optional(rows, label):
    lost = collections.Counter(x["dropped_by"] for r in rows for x in r["meta"].get("planned_lost", []))
    kept = sum(it.get("source") == "planned" for r in rows for it in _required(r))
    logger.info("  %s: %d of %d %s", label, sum(lost.values()), sum(lost.values()) + kept, dict(lost.most_common()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--tokenizer", required=True, help="the Ministral 3 tokenizer.json")
    ap.add_argument("--before", help="the same rows before a restore, to report planned items lost before and after")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    tok = Tokenizer.from_file(args.tokenizer)
    with open(args.rows) as f:
        rows = [json.loads(line) for line in f]

    hollow = [r for r in rows if not _required(r) and not r["meta"].get("planned_empty")]
    dropped = {r["id"] for r in hollow if r["meta"]["n_planned"] >= MIN_PLANNED_TO_DROP}
    logger.info(
        "rows with planned slots and no required item (id, slots): %s; dropped: %s",
        [(r["id"], r["meta"]["n_planned"]) for r in hollow],
        sorted(dropped),
    )
    rows = [r for r in rows if r["id"] not in dropped]

    faults = collections.Counter()
    faults["repeated ids"] = sum(n - 1 for n in collections.Counter(r["id"] for r in rows).values())
    for r in rows:
        r["n_tokens"] = len(tok.encode(r["content"], add_special_tokens=False).ids)
        r["bucket"] = bucket_of(r["n_tokens"])
        faults += row_faults(r)
    failed = {k: v for k, v in faults.items() if v}
    logger.info("checks: %s", failed or "all pass")

    by = collections.Counter((r["bucket"], r["source_type"]) for r in rows)
    types = ("ai_chat", "human_chat", "web_page")
    logger.info("rows %d, tokens %d", len(rows), sum(r["n_tokens"] for r in rows))
    for b in ("xs", "s", "m", "l"):
        in_b = [r for r in rows if r["bucket"] == b]
        if not in_b:
            continue
        n = [len(_required(r)) for r in in_b]
        full = [k for r, k in zip(in_b, n, strict=True) if not r["meta"].get("planned_empty")]
        logger.info(
            "  %-3s %s total %d; required per row mean %.1f, fewest with planned slots %d",
            b,
            {t: by[(b, t)] for t in types},
            len(in_b),
            sum(n) / len(n),
            min(full),
        )
    logger.info("languages %s", dict(collections.Counter(r["meta"]["language"] for r in rows)))
    logger.info("planned items in optional")
    if args.before:
        with open(args.before) as f:
            before = [json.loads(line) for line in f]
        ids = {r["id"] for r in rows if r["meta"].get("restored")}
        _planned_in_optional([r for r in before if r["id"] in ids], f"before, the {len(ids)} restored rows")
        _planned_in_optional([r for r in rows if r["id"] in ids], f"after, the {len(ids)} restored rows")
        _planned_in_optional(before, "before, whole split")
    _planned_in_optional(rows, "after, whole split")
    back = collections.Counter((x["source"], x["was"]) for r in rows for x in r["meta"].get("restored", []))
    still = collections.Counter(
        (x["source"], x["was"])
        for r in rows
        for x in r["meta"].get("restored", [])
        if x["id"] in {g["id"] for g in _required(r)}
    )
    for k, n in sorted(back.items()):
        logger.info("  restored %s: %d, required after the pass %d", k, n, still[k])
    logger.info(
        "sparse rows %d, empty rows %d; system prompt sha256 %s, GLM prompt %s",
        sum(bool(r["meta"].get("sparse")) for r in rows),
        sum(not _required(r) for r in rows),
        hashlib.sha256(SYSTEM_PROMPT.encode()).hexdigest()[:12],
        SUPPORT_KEEP_SHA,
    )
    if failed:
        sys.exit("not written: a check failed")
    with open(args.out, "w") as f:
        for r in sorted(rows, key=lambda r: r["id"]):
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with open(args.out, "rb") as f:
        logger.info("sha256 %s %s", hashlib.sha256(f.read()).hexdigest(), args.out)


if __name__ == "__main__":
    main()
