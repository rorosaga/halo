"""Put back the items a judge moved to gold.optional before the ground pass existed, so the full pass judges them on
their grounded text, and clear the judge checks of each restored row so gen.reclassify runs that full pass on it.
Only rows whose built version lacks "grounded" are touched.

usage: python -m gen.restore --rows FINAL.jsonl --built BUILT.jsonl [BUILT.jsonl ...] --out OUT.jsonl

Each restored field comes from the build's own code:
  id       the id a folded restatement still names, when it overlaps the item (its original id); else, planned: the
           skeleton slot of the same role not held by a required item nor named by another restatement (none left: the
           item stays in optional), inside the segment range its required neighbours allow, the line's author first;
           labeller: p<n> above every p-number the row uses or names, as gen.label.complete numbers them
  speaker  planned: as gen.build.build_gold; labeller: the line's author, the page title on a page; the full pass then
           runs fix_speakers / fix_page_speakers as on every item
  kind     planned: the slot's; labeller: "fact", gen.label.complete's fallback
  due      planned: the slot's, labeller: none; then gen.label.apply_due_dates, as the build
  keys     none: the plan held them and was never stored, so memeval matches the item on anchor words
"""

import argparse
import collections
import json
import logging
import re

from .judge_checks import _document_author, checks
from .label import apply_due_dates
from .skeleton import build_skeleton

logger = logging.getLogger(__name__)

# The judgments made on a text the ground pass had not yet written.
REASONS = (
    "second judge: unsupported or not worth keeping",
    "quote does not state the item",
    "passing detail",
)


def _key(o):
    return o.get("dropped_by"), o["type"], o["source"], json.dumps(o["spans"])


def _overlaps(a, b):
    (a0, a1), (b0, b1) = a["spans"][0], b["spans"][0]
    return (a0 < b1 and b0 < a1) or bool(checks.near_duplicates([a["text"], b["text"]]))


def restore_row(row, built, stats):
    """Move the items `built` (the row as first built) shows a pre-ground judge moved from row's gold.optional back to
    its facts and notes, in place. Returns the restored items as {"id", "was", "source"}."""
    moved = collections.Counter(_key(o) for o in built["gold"].get("optional", []) if o.get("dropped_by") in REASONS)
    if not moved:
        return []
    sk = build_skeleton(int(row["id"][3:]), held_out=row["meta"]["held_out"])
    if (sk["owner"], sk["date"], sk["source_type"], sk["topic"]) != (
        row["owner"],
        row["date"],
        row["source_type"],
        row["meta"]["topic"],
    ):
        raise ValueError(f"{row['id']}: the skeleton rebuilt from its seed is not the one it was built from")
    content, gold, kind = row["content"], row["gold"], row["source_type"]
    marks = checks.headers(content, kind, row["owner"])
    title = row["meta"].get("title") or ""
    slots = {s["id"]: s for s in sk["slots"] if s["role"].startswith("gold")}
    required = [it for k in ("facts", "notes") for it in gold[k]]
    held = {it["id"] for it in required}
    used = {it["id"].split(".")[0] for it in required if it.get("source") == "planned"}
    anchors = sorted(
        (it["spans"][0][0], slots[it["id"].split(".")[0]]["segment"])
        for it in required
        if it.get("source") == "planned" and it["id"].split(".")[0] in slots
    )
    refs = collections.defaultdict(list)
    for o in gold.get("optional", []):
        if o.get("same_as"):
            refs[o["same_as"]].append(o)
    numbers = [int(m[1]) for i in [*held, *refs] if (m := re.match(r"p(\d+)", i))]
    p_next = 1 + max(numbers, default=0)

    def twin_of(o, ids):
        return next((i for i in ids for t in refs.get(i, []) if _overlaps(t, o)), None)

    keep, restored, notes_back = [], [], []
    for o in sorted(gold.get("optional", []), key=lambda o: o["spans"][0][0]):
        if not moved[_key(o)]:
            keep.append(o)
            continue
        moved[_key(o)] -= 1
        stats[f"{o['source']}: {o['dropped_by']}"] += 1
        if o["source"] != "planned" and row["meta"].get("sparse"):
            stats["labeller item on a sparse row, left in optional"] += 1
            keep.append(o)
            continue
        pos = o["spans"][0][0]
        line_author = checks.line_owner(marks, pos)
        it = {"text": o["text"], "quote": o["quote"], "spans": o["spans"], "source": o["source"]}
        slot = None
        if o["source"] == "planned":
            cands = [s for s in slots.values() if s["role"] == "gold_" + o["type"] and s["id"] not in used]
            twin = twin_of(o, [s["id"] for s in cands])
            if twin:
                fits = [slots[twin]]
                stats["planned: original id from a restatement"] += 1
            else:
                fits = [s for s in cands if s["id"] not in refs]
                if not fits:  # every free slot stands for another item's restatement: its id would credit that one
                    stats["planned item whose free slots another restatement names, left in optional"] += 1
                    keep.append(o)
                    continue
                lo = max([seg for s, seg in anchors if s < pos], default=0)
                hi = min([seg for s, seg in anchors if s > pos], default=10**9)
                fits = [s for s in fits if lo <= s["segment"] <= hi] or fits
                if line_author and kind != "web_page":
                    fits = [s for s in fits if checks.speaker_matches(s["speaker"], line_author, row["owner"])] or fits
                stats["planned: one slot fits" if len(fits) == 1 else "planned: slot chosen among several"] += 1
                if o["type"] == "fact" and len({s["kind"] for s in fits}) > 1:
                    stats["planned fact: candidate slots differ in kind"] += 1
            slot = min(fits, key=lambda s: (s["segment"], int(s["id"][1:])))
            used.add(slot["id"])
            it["id"] = slot["id"]
            if o["type"] == "fact":
                if kind == "web_page":
                    speaker = title
                elif slot.get("inside_carrier") and not slot["speaker"].startswith("tool:"):
                    speaker = _document_author(content, marks, pos) or line_author or slot["speaker"]
                else:
                    speaker = slot["speaker"]
                it.update(speaker=speaker, kind=slot["kind"])
        else:
            twin = twin_of(o, [i for i in refs if i.startswith("p") and i not in held and i not in used])
            if twin:
                it["id"] = twin
                used.add(twin)
                stats["labeller: original id from a restatement"] += 1
            else:
                it["id"], p_next = f"p{p_next}", p_next + 1
            if o["type"] == "fact":
                it.update(speaker=title if kind == "web_page" else line_author or row["owner"], kind="fact")
        if any(
            g["quote"] == it["quote"] or checks.near_duplicates([g["text"], it["text"]]) for g in gold[o["type"] + "s"]
        ):
            stats["duplicates a required item, left in optional"] += 1
            keep.append(o)
            continue
        if o["type"] == "note":
            it["due"] = slot.get("due") if slot else None
            notes_back.append(it)
        gold[o["type"] + "s"].append(it)
        restored.append({"id": it["id"], "was": o["dropped_by"], "source": o["source"]})
    apply_due_dates(sk, content, {"notes": notes_back})
    gold["optional"] = keep
    return restored


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", required=True, help="rows after their last pass")
    ap.add_argument("--built", nargs="+", required=True, help="the same rows as first built (first file wins)")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    built = {}
    for path in args.built:
        with open(path) as f:
            for line in f:
                r = json.loads(line)
                built.setdefault(r["id"], r)
    stats = collections.Counter()
    with open(args.rows) as f, open(args.out, "w") as out:
        for line in f:
            row = json.loads(line)
            b = built.get(row["id"])
            if (
                b is not None
                and "grounded" not in b["meta"]["judge_checks"]
                and (restored := restore_row(row, b, stats))
            ):
                row["meta"]["restored"] = restored
                row["meta"]["judge_checks"] = {"restore_pending": len(restored)}
                stats["rows restored"] += 1
                stats["items restored"] += len(restored)
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    for k, v in sorted(stats.items()):
        logger.info("%5d  %s", v, k)


if __name__ == "__main__":
    main()
