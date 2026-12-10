"""Build the fresh LongMemEval-400 and LoCoMo fresh-562 test files and their MANIFEST.md records.

python3 competition/eval/build_fresh_sets.py lme400 SPLIT SOURCE DEV60 OUT_DIR
python3 competition/eval/build_fresh_sets.py locomo562 LOCOMO10 HITS200 OUT_DIR
"""

import argparse
import hashlib
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

LOCOMO_CATEGORIES = {1: "multi-hop", 2: "temporal", 3: "open-domain", 4: "single-hop"}
LOCOMO_CONVS_1_TO_5 = ("conv-26", "conv-30", "conv-41", "conv-42", "conv-43")


def file_sha256(path: Path) -> str:
    """Streaming SHA-256 hex digest of a file."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")


def _parse_lme_date(raw: str) -> str:
    return datetime.strptime(raw.split(" (")[0], "%Y/%m/%d").strftime("%Y-%m-%d")


def _parse_locomo_date(raw: str) -> str:
    date_part = raw.split(" on ", 1)[1].strip()
    return datetime.strptime(date_part, "%d %B, %Y").strftime("%Y-%m-%d")


def _last_locomo_session_date(conv: dict) -> str:
    keys = [k for k in conv if k.endswith("_date_time")]
    if not keys:
        raise ValueError("conversation has no session_*_date_time fields")
    keys.sort(key=lambda k: int(k.split("_")[1]))
    return _parse_locomo_date(conv[keys[-1]])


def select_lme400(split: dict, source_rows: list[dict], dev_ids: set[str]) -> list[dict]:
    """Return the 400 split['train'] LongMemEval_S questions, refusing any overlap with dev_ids or heldout."""
    train_ids = sorted(split["train"])
    heldout_ids = set(split["heldout"])
    if len(set(train_ids)) != len(train_ids):
        raise ValueError("duplicate question ids in split['train']")
    if overlap_heldout := set(train_ids) & heldout_ids:
        raise ValueError(f"split train/heldout overlap: {sorted(overlap_heldout)[:5]}")
    prefixed_train = {f"lme:{qid}" for qid in train_ids}
    if overlap_dev := prefixed_train & dev_ids:
        raise ValueError(f"LongMemEval-400 overlaps dev-60: {sorted(overlap_dev)[:5]}")

    by_id = {row["question_id"]: row for row in source_rows}
    if missing := [qid for qid in train_ids if qid not in by_id]:
        raise ValueError(f"missing source questions: {missing[:5]}")

    out: list[dict] = []
    for qid in train_ids:
        row = by_id[qid]
        abst = qid.endswith("_abs")
        out.append(
            {
                "qid": f"lme:{qid}",
                "source": "longmemeval_s",
                "bank": f"lme-{qid}",
                "kind": "unanswerable" if abst else "answerable",
                "category": "abstention" if abst else row["question_type"],
                "question_type": row["question_type"],
                "abstention": abst,
                "question": row["question"],
                "answer": str(row["answer"]),
                "today": _parse_lme_date(row["question_date"]),
                "part": "fresh400",
            }
        )
    return out


def select_locomo_fresh562(
    locomo_convs: list[dict],
    hits200_rows: list[dict],
    conv_ids: tuple[str, ...] = LOCOMO_CONVS_1_TO_5,
) -> tuple[list[dict], dict[str, int]]:
    """Return answerable questions (categories 1-4) in conversations 1 to 5 outside LoCoMo-200."""
    by_unit = {conv["sample_id"]: conv for conv in locomo_convs}
    if missing := [uid for uid in conv_ids if uid not in by_unit]:
        raise ValueError(f"missing conversations: {missing}")

    hits_by_qid: dict[str, dict] = {}
    unit_today: dict[str, str] = {}
    for row in hits200_rows:
        if "qid" not in row:
            continue
        qid = row["qid"]
        if qid in hits_by_qid:
            raise ValueError(f"duplicate qid in LoCoMo-200 hits: {qid}")
        hits_by_qid[qid] = row
        if "unit" in row and "today" in row:
            unit_today[row["unit"]] = row["today"]

    selected: list[dict] = []
    seen_hits: set[str] = set()
    total_answerable = 0
    for uid in conv_ids:
        conv = by_unit[uid]
        today = unit_today.get(uid) or _last_locomo_session_date(conv["conversation"])
        for idx, qa in enumerate(conv["qa"]):
            cat_id = qa.get("category")
            if cat_id not in LOCOMO_CATEGORIES:
                continue
            if "answer" not in qa or qa["answer"] in (None, ""):
                raise ValueError(f"{uid}:q{idx:03d} has category {cat_id} but empty answer")
            qid = f"{uid}:q{idx:03d}"
            total_answerable += 1
            if qid in hits_by_qid:
                if hits_by_qid[qid]["question"] != qa["question"]:
                    raise ValueError(f"question text mismatch for {qid}")
                seen_hits.add(qid)
                continue
            selected.append(
                {
                    "unit": uid,
                    "qid": qid,
                    "category": LOCOMO_CATEGORIES[cat_id],
                    "category_id": cat_id,
                    "abstention": False,
                    "question": qa["question"],
                    "gold": str(qa["answer"]),
                    "evidence": list(qa.get("evidence") or []),
                    "today": today,
                }
            )

    if unmatched := set(hits_by_qid) - seen_hits:
        raise ValueError(f"LoCoMo-200 contains qids outside answerable conv 1-5: {sorted(unmatched)[:5]}")
    stats = {
        "total_answerable_convs_1_to_5": total_answerable,
        "excluded_locomo200": len(seen_hits),
        "fresh_selected": len(selected),
    }
    return selected, stats


def build_lme400(split_path: Path, source_path: Path, dev60_path: Path, out_dir: Path) -> dict[str, object]:
    """Write longmemeval400.jsonl and MANIFEST.md in out_dir."""
    split = json.loads(split_path.read_text(encoding="utf-8"))
    source_sha = file_sha256(source_path)
    if source_sha != split["source_sha256"]:
        raise ValueError(f"{source_path} sha256 {source_sha} != split source_sha256 {split['source_sha256']}")
    dev_rows = _read_jsonl(dev60_path)
    dev_ids = {row["qid"] for row in dev_rows}
    source_rows = json.loads(source_path.read_text(encoding="utf-8"))
    rows = select_lme400(split, source_rows, dev_ids)

    out_file = out_dir / "longmemeval400.jsonl"
    _write_jsonl(out_file, rows)
    out_sha = file_sha256(out_file)
    by_cat = dict(sorted(Counter(r["category"] for r in rows).items()))
    by_type = dict(sorted(Counter(r["question_type"] for r in rows).items()))
    manifest = (
        "# LongMemEval-400 Manifest\n\n"
        "- Selection code: `competition/eval/build_fresh_sets.py` (`select_lme400`)\n"
        "- Rule: all 400 questions in `split['train']` of `lme_split_seed0.json` "
        "(sorted by `question_id`), verified 0 overlap with `ask-dev.lme.jsonl` (dev-60) "
        "and `split['heldout']` (100).\n\n"
        "## Files and SHA-256\n"
        f"- Source (`longmemeval_s_cleaned.json`): `{source_sha}`\n"
        f"- Split (`lme_split_seed0.json`): `{file_sha256(split_path)}`\n"
        f"- Dev-60 (`ask-dev.lme.jsonl`): `{file_sha256(dev60_path)}` (`{len(dev_ids)}` ids, `0` overlap)\n"
        f"- Output (`longmemeval400.jsonl`): `{out_sha}` (`{len(rows)}` rows)\n\n"
        "## Counts\n"
        f"- Total: `{len(rows)}` (`{sum(1 for r in rows if not r['abstention'])}` answerable, "
        f"`{sum(1 for r in rows if r['abstention'])}` abstention)\n"
        f"- By category (abstention apart): `{json.dumps(by_cat)}`\n"
        f"- By `question_type` (abstention inside type): `{json.dumps(by_type)}`\n"
    )
    manifest_file = out_dir / "MANIFEST.md"
    manifest_file.write_text(manifest, encoding="utf-8")
    return {
        "out_file": str(out_file),
        "out_sha256": out_sha,
        "manifest_sha256": file_sha256(manifest_file),
        "n": len(rows),
        "dev60_overlap": 0,
        "by_category": by_cat,
    }


def build_locomo_fresh562(locomo_path: Path, hits200_path: Path, out_dir: Path) -> dict[str, object]:
    """Write locomo_fresh562.jsonl and MANIFEST.md in out_dir."""
    locomo_convs = json.loads(locomo_path.read_text(encoding="utf-8"))
    hits_rows = _read_jsonl(hits200_path)
    rows, stats = select_locomo_fresh562(locomo_convs, hits_rows)

    out_file = out_dir / "locomo_fresh562.jsonl"
    _write_jsonl(out_file, rows)
    out_sha = file_sha256(out_file)
    by_unit = dict(sorted(Counter(r["unit"] for r in rows).items()))
    by_cat = dict(sorted(Counter(r["category"] for r in rows).items()))
    manifest = (
        "# LoCoMo fresh-562 Manifest\n\n"
        "- Selection code: `competition/eval/build_fresh_sets.py` (`select_locomo_fresh562`)\n"
        "- Rule: all answerable questions (categories 1 to 4; category 5 adversarial excluded) in "
        "conversations 1 to 5 (`conv-26`, `conv-30`, `conv-41`, `conv-42`, `conv-43`) whose `qid` "
        "is outside LoCoMo-200 (`hits.jsonl`). Verified 0 overlap with LoCoMo-200.\n\n"
        "## Files and SHA-256\n"
        f"- Source (`locomo10.json`): `{file_sha256(locomo_path)}`\n"
        f"- Excluded (`hits.jsonl`, LoCoMo-200): `{file_sha256(hits200_path)}` "
        f"(`{stats['excluded_locomo200']}` ids, `0` overlap in output)\n"
        f"- Output (`locomo_fresh562.jsonl`): `{out_sha}` (`{len(rows)}` rows)\n\n"
        "## Counts\n"
        f"- Answerable in conversations 1 to 5: `{stats['total_answerable_convs_1_to_5']}`\n"
        f"- Excluded (LoCoMo-200): `{stats['excluded_locomo200']}`\n"
        f"- Fresh selected: `{stats['fresh_selected']}`\n"
        f"- By conversation: `{json.dumps(by_unit)}`\n"
        f"- By category: `{json.dumps(by_cat)}`\n"
    )
    manifest_file = out_dir / "MANIFEST.md"
    manifest_file.write_text(manifest, encoding="utf-8")
    return {
        "out_file": str(out_file),
        "out_sha256": out_sha,
        "manifest_sha256": file_sha256(manifest_file),
        **stats,
        "by_unit": by_unit,
        "by_category": by_cat,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build fresh LongMemEval-400 and LoCoMo fresh-562 test files.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_lme = sub.add_parser("lme400")
    p_lme.add_argument("split", type=Path)
    p_lme.add_argument("source", type=Path)
    p_lme.add_argument("dev60", type=Path)
    p_lme.add_argument("out_dir", type=Path)

    p_loc = sub.add_parser("locomo562")
    p_loc.add_argument("locomo10", type=Path)
    p_loc.add_argument("hits200", type=Path)
    p_loc.add_argument("out_dir", type=Path)

    args = parser.parse_args(argv)
    if args.cmd == "lme400":
        res = build_lme400(args.split, args.source, args.dev60, args.out_dir)
    else:
        res = build_locomo_fresh562(args.locomo10, args.hits200, args.out_dir)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
