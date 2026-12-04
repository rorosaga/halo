"""Gold audit of built train rows: a judge call per row gives a verdict per required item and lists the source's
faults; apply_audit applies on one run's word only what cannot remove a true item, and drops an item only when two
runs agree on it and its fault."""

import argparse
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor

from .build import DEEPSEEK, MINIMAX
from .classify import classify
from .export import split_of
from .judge_checks import _to_optional, checks, content_stems, drop_idle_notes, drop_undated_page_notes
from .label import _prefer, is_english
from .llm import Ledger, call_context, chat, parse_json
from .prompt import SYSTEM_PROMPT, build_user_message

logger = logging.getLogger(__name__)

JUDGE = MINIMAX["hf"]
FALLBACK = DEEPSEEK["hf"]
REWRITER = DEEPSEEK["hf"]
VERDICTS = ("keep", "duplicate", "unsupported", "wrong_speaker", "not_alone", "trivial", "not_english")
DROPS = ("trivial", "unsupported")
REWRITES = ("not_alone", "not_english")
SOURCE_FAULTS = (
    "chat_as_emails",
    "impossible_time",
    "contradiction",
    "third_person",
    "repeated_message",
    "template_text",
    "other",
)
# Faults a reader sees at a glance; the row cut ranks by these.
GLANCE_FAULTS = ("chat_as_emails", "impossible_time", "contradiction")
AUDIT_PROMPT = (
    "You check a memory list that was written for the owner of a source, as a strict reviewer would. The list was"
    " written under these rules:\n\n"
    + SYSTEM_PROMPT[SYSTEM_PROMPT.index("Rules:") :]
    + "\n\nAlso: every item's text is written in English, whatever the language of the source.\n\n"
    "Judge each item on its own against the source, and give exactly one verdict per item:\n"
    "- keep: the item is right under the rules.\n"
    "- duplicate: it states the same thing as another item in the list (give that item's id in 'of'; mark only the"
    " weaker or shorter of the two).\n"
    "- unsupported: the text states something its quote does not: an added detail (a place, a purpose, a reason, an"
    " object), a wrong date or day, a wrong person, 'booked' or 'decided' where the source only plans or wishes, or a"
    " misread. Names may come from the rest of the source, and a relative date ('next month', 'Saturday', 'le mois"
    " dernier') must be resolved to an absolute date: that is required, not a fault, unless the date is resolved"
    " wrong. Every other detail of the text must be in its quote.\n"
    "- wrong_speaker: the speaker is not who said or wrote the quote (give the right one in 'speaker', spelled as"
    " the source spells it).\n"
    "- not_alone: the text does not read alone months later: it lacks its subject or object ('Their mother', 'the"
    " row', 'it', 'the form') or is a bare label or record line, not a sentence.\n"
    "- trivial: the rules say skip it: small talk, a joke, a hypothetical or daydream, general knowledge, a passing"
    " mood, a figure of speech taken literally, a one-off request about this chat or its wording (translate this, make"
    " it three sentences), an assistant's suggestion or advice stored as the owner's act or to-do ('X will', 'X needs"
    " to' when only the assistant said it), or a note the source itself resolves.\n"
    "- not_english: the text is not in English.\n"
    "Notes have no speaker; never judge a note's speaker. Read each item's quote in the source before you judge it,"
    " and give a fault only when you can point to it there.\n\n"
    "Then judge the SOURCE itself: list faults a reader would notice that no edit of the list can repair, each with"
    " one type: chat_as_emails (a chat laid out as emails or letters), impossible_time (a timestamp or order that"
    " cannot be), contradiction (two values for one fact), third_person (people naming themselves in the third"
    " person), repeated_message (a message repeated or news told twice as new), template_text (template or"
    " placeholder text left in), other. Severity: none, minor (one small slip), serious (a reader would call the"
    " source broken or machine-made).\n\n"
    'Return one JSON object and nothing else: {"items": [{"id": str, "verdict": one of '
    + ", ".join(VERDICTS)
    + ', "of": str or null, "speaker": str or null, "why": short str}], "source": {"severity": "none"|"minor"|'
    '"serious", "faults": [{"type": one of ' + ", ".join(SOURCE_FAULTS) + ', "evidence": short exact excerpt}]}}'
)
REWRITE_PROMPT = """Each numbered memory below gives its text, its quote (an exact span of the source) and the passage holding the quote. Rewrite each text as one English sentence that reads alone months later: it names its subject and any object by name (never "it", "the form", "their mother"), and it is in English even when the source is not. State only what the text already states: keep every name, place, number and date, writing each date exactly as the text writes it (2025-06-01 stays 2025-06-01), add no detail, and never change the quote.
Return JSON only: {"texts": [{"i": 0, "text": "..."}]}"""
PASSAGE = 600
SPARSE_MOVE = "sparse row: planned items only"
ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


def _items(gold):
    return [(key, it) for key in ("facts", "notes") for it in gold[key]]


def judge_row(ledger, row, model):
    """One judge call. Returns {"items": {id: verdict}, "source": {...}}; an item the call leaves out gets no verdict."""
    call_context.row = row["id"]
    listing = []
    for key, it in _items(row["gold"]):
        line = {"id": it["id"], "kind": key[:-1], "text": it["text"]}
        line |= {"speaker": it.get("speaker")} if key == "facts" else {}
        listing.append(json.dumps(line | {"quote": it["quote"]} | ({"due": it["due"]} if it.get("due") else {})))
    user = build_user_message(row["source_type"], row["date"], row["owner"], row["content"])
    msgs = [
        {"role": "system", "content": AUDIT_PROMPT},
        {"role": "user", "content": user + "\n\n<memory_list>\n" + "\n".join(listing) + "\n</memory_list>"},
    ]
    out = parse_json(
        chat(ledger, *model, msgs, max_tokens=160 * len(listing) + 4000, temperature=0.0, purpose="audit")
    )
    ids = {it["id"] for _, it in _items(row["gold"])}
    items = {
        v["id"]: v
        for v in out.get("items") or []
        if isinstance(v, dict) and v.get("id") in ids and v.get("verdict") in VERDICTS
    }
    return {"items": items, "source": out.get("source") if isinstance(out.get("source"), dict) else {}}


def glance_score(source):
    """Rank key for the row cut: faults a reader sees at a glance, then a serious severity, then all faults."""
    faults = [f for f in source.get("faults") or [] if isinstance(f, dict)]
    return (
        sum(f.get("type") in GLANCE_FAULTS for f in faults),
        source.get("severity") == "serious",
        len(faults),
    )


def cut_rows(judged, share, rule):
    """The ids of the `share` of judged rows (dicts with id, source and tokens) a rule ranks worst. "count" ranks by
    glance_score; "rate" by glance faults per 10,000 source tokens; "smoothed" by glance faults per (tokens + 10,000),
    so one fault on a very short row does not outrank many on a long one."""
    pad = {"count": None, "rate": 0, "smoothed": 10000}[rule]

    def key(v):
        g = glance_score(v["source"])
        return g if pad is None else (g[0] / (v["tokens"] + pad), *g[1:])

    ranked = sorted(judged, key=key, reverse=True)
    return [v["id"] for v in ranked[: round(share * len(judged))]]


def _cast_spelling(name, marks, owner):
    """The cast's own spelling of `name`, or None when no message header names it."""
    for _, s in marks:
        if checks.speaker_matches(name, s, owner):
            return s
    return None


def _fuller(a, b, owner):
    """The item of a duplicate pair to keep: the one with more content words, then label's own preference."""
    na, nb = len(content_stems(a["text"])), len(content_stems(b["text"]))
    return (a if na > nb else b) if na != nb else _prefer(a, b, owner)


def apply_audit(row, first, second):
    """Apply one row's verdicts in place. On the first run's word alone: speaker fixes to a name the source's headers
    hold, and duplicates (the fuller of the pair stays). A trivial or unsupported item moves to gold.optional only
    when `second` gives it the same fault. Returns (counts, ids of items whose text needs a rewrite)."""
    gold = row["gold"]
    counts = dict.fromkeys(("speaker", "duplicate", *DROPS), 0)
    marks = checks.headers(row["content"], row["source_type"], row["owner"])
    v1 = first.get("items") or {}
    v2 = (second or {}).get("items") or {}
    for key, it in _items(gold):
        v = v1.get(it["id"], {})
        if key == "facts" and v.get("verdict") == "wrong_speaker" and isinstance(v.get("speaker"), str):
            name = _cast_spelling(v["speaker"], marks, row["owner"])
            if name and name != it.get("speaker"):
                it["speaker"] = name
                counts["speaker"] += 1
    live = {it["id"]: (key, it) for key, it in _items(gold)}
    for iid, v in v1.items():
        if v.get("verdict") != "duplicate" or v.get("of") not in live or v["of"] == iid or iid not in live:
            continue
        (ka, a), (kb, b) = live[iid], live[v["of"]]
        keep = _fuller(dict(a, type=ka[:-1]), dict(b, type=kb[:-1]), row["owner"])
        key, drop = (kb, b) if keep["id"] == a["id"] else (ka, a)
        other = a if drop is b else b
        gold[key].remove(drop)
        _to_optional(gold, drop, key[:-1], "audit duplicate", same_as=other["id"])
        del live[drop["id"]]
        counts["duplicate"] += 1
    for iid, (key, it) in list(live.items()):
        fault = v1.get(iid, {}).get("verdict")
        if fault in DROPS and v2.get(iid, {}).get("verdict") == fault:
            gold[key].remove(it)
            _to_optional(gold, it, key[:-1], f"audit {fault}")
            del live[iid]
            counts[fault] += 1
    rewrite = [
        iid
        for iid, (_, it) in live.items()
        if v1.get(iid, {}).get("verdict") in REWRITES or not is_english(it["text"])
    ]
    return counts, rewrite


def fill_due(gold, skip=()):
    """Set each note's missing due to the one ISO date its own text states; a note stating two or more dates, or whose
    id is in `skip`, keeps null. Returns how many notes changed."""
    n = 0
    for it in gold["notes"]:
        if it.get("id") in skip:
            continue
        dates = set(ISO_DATE.findall(it["text"]))
        if not it.get("due") and len(dates) == 1:
            it["due"] = dates.pop()
            n += 1
    return n


def _put_back(gold, why):
    """Move every gold.optional entry moved there for `why` back to facts or notes, as it was, with the entry's own
    text, quote and spans: a span repair after the move fixes those and not the copy under "item". Returns the items."""
    back = [x for x in gold.get("optional", []) if x.get("dropped_by") == why]
    items = [x["item"] | {k: x[k] for k in ("text", "quote", "spans")} for x in back]
    for x, it in zip(back, items, strict=True):
        gold["optional"].remove(x)
        gold[x["type"] + "s"].append(it)
    return items


def restore(gold, fault):
    """Put every item the audit moved to gold.optional for `fault` back where it was, as it was. Returns the count."""
    return len(_put_back(gold, f"audit {fault}"))


def promote_row(ledger, row, model=REWRITER):
    """On a sparse source, put back the labellers' items the sparse rule moved to gold.optional, then run the steps
    the build runs after that rule: classify on those items only, the undated page note rule and the idle note rule.
    Returns (promoted, moved back by the two rules)."""
    call_context.row = row["id"]
    gold = row["gold"]
    back = _put_back(gold, SPARSE_MOVE)
    if not back:
        return 0, 0
    promoted = {"facts": [x for x in back if x in gold["facts"]], "notes": [x for x in back if x in gold["notes"]]}
    classify(ledger, row, row["content"], promoted, model)
    return len(back), drop_undated_page_notes(row, gold) + drop_idle_notes(gold)


def mark_dropped(row, verdict):
    """Mark a row the audit's ranking cut, keeping the judge's source faults as its evidence."""
    row["meta"]["dropped_by"] = "audit"
    row["meta"]["audit_source"] = (verdict or {}).get("source")
    return row


def _digits(text):
    return set(re.findall(r"\d+", text))


def rewrite_items(ledger, row, ids, model=REWRITER):
    """One call rewriting the texts of `ids` so each reads alone in English; the quote never changes. A reply that is
    empty, still foreign, or loses a number of the old text leaves the item as it was. Returns how many changed."""
    if not ids:
        return 0
    call_context.row = row["id"]
    items = [it for _, it in _items(row["gold"]) if it["id"] in set(ids)]
    content = row["content"]
    listing = []
    for i, it in enumerate(items):
        a, b = it["spans"][0]
        passage = content[max(0, a - PASSAGE) : b + PASSAGE // 2]
        listing.append(json.dumps({"i": i, "text": it["text"], "quote": it["quote"], "passage": passage}))
    msgs = [{"role": "system", "content": REWRITE_PROMPT}, {"role": "user", "content": "\n".join(listing)}]
    out = parse_json(chat(ledger, *model, msgs, max_tokens=120 * len(items) + 500, temperature=0.0, purpose="rewrite"))
    got = {
        v["i"]: v["text"].strip()
        for v in out.get("texts") or []
        if isinstance(v, dict) and isinstance(v.get("text"), str)
    }
    changed = 0
    for i, it in enumerate(items):
        new = got.get(i, "")
        if new and new != it["text"] and is_english(new) and _digits(it["text"]) <= _digits(new):
            it["text"] = new
            changed += 1
    return changed


def _judge_all(rows, ledger, out_path, workers):
    with ThreadPoolExecutor(workers) as ex, open(out_path, "w") as f:
        futs = {ex.submit(judge_row, ledger, r, JUDGE): r for r in rows}
        for fut, row in futs.items():
            try:
                res = fut.result() | {"judge": "minimax"}
            except Exception as e:  # a row the judge cannot finish goes to the fallback, then is left unjudged
                try:
                    res = judge_row(ledger, row, FALLBACK) | {"judge": "deepseek"}
                except Exception as e2:
                    res = {"error": repr(e)[:200], "fallback_error": repr(e2)[:200]}
            f.write(json.dumps({"id": row["id"]} | res, ensure_ascii=False) + "\n")
            f.flush()


def _read_jsonl(path):
    with open(path) as f:
        return [json.loads(line) for line in f]


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    j = sub.add_parser("judge", help="judge the train rows, or with --flagged-by only the rows a first run flagged")
    j.add_argument("--rows", required=True)
    j.add_argument("--out", required=True)
    j.add_argument(
        "--flagged-by", help="a first run's verdicts: judge only rows holding a trivial or unsupported item"
    )
    j.add_argument("--ledger", required=True)
    j.add_argument("--budget", type=float, required=True)
    j.add_argument("--workers", type=int, default=8)
    a = sub.add_parser("apply", help="apply two runs' verdicts and rewrite, writing new rows")
    a.add_argument("--rows", required=True)
    a.add_argument("--first", required=True)
    a.add_argument("--second", required=True)
    a.add_argument("--drop-rows", help="JSON list of row ids to leave out")
    a.add_argument("--dropped-out", help="write the left-out rows here, marked with the judge's evidence")
    a.add_argument("--fill-due", action="store_true", help="set a note's missing due to the one date its text states")
    a.add_argument("--fill-due-skip", help='JSON list of ["row id", "item id"] pairs whose due stays null')
    a.add_argument("--out", required=True)
    a.add_argument("--ledger", required=True)
    a.add_argument("--budget", type=float, required=True)
    a.add_argument("--workers", type=int, default=8)
    s = sub.add_parser("promote-sparse", help="promote the sparse rule's items on sparse train sources")
    s.add_argument("--rows", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--ledger", required=True)
    s.add_argument("--budget", type=float, required=True)
    s.add_argument("--workers", type=int, default=8)
    b = sub.add_parser("restore", help="put back the items the audit moved for one fault")
    b.add_argument("--rows", required=True)
    b.add_argument("--fault", required=True, choices=DROPS + ("duplicate",))
    b.add_argument("--out", required=True)
    c = sub.add_parser("cut", help="the rows to leave out, ranked over several judged sets together")
    c.add_argument("--verdicts", nargs="+", required=True, help="first-pass verdict files")
    c.add_argument("--rows", nargs="+", required=True, help="the rows they judged, for each row's token count")
    c.add_argument("--rule", choices=("count", "rate", "smoothed"), required=True)
    c.add_argument("--share", type=float, default=0.05)
    c.add_argument("--leave-out", help="JSON list of row ids kept out of the ranking")
    c.add_argument("--out", required=True)
    k = sub.add_parser("rank", help="rank judged rows by the source faults a reader sees at a glance")
    k.add_argument("--verdicts", required=True)
    k.add_argument("--top", type=int, default=40)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.cmd == "restore":
        rows = _read_jsonl(args.rows)
        n = sum(restore(r["gold"], args.fault) for r in rows)
        with open(args.out, "w") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        logger.info("restored %d items moved for %s", n, args.fault)
        return
    if args.cmd == "cut":
        tokens = {r["id"]: r["n_tokens_est"] for path in args.rows for r in _read_jsonl(path)}
        skip = set()
        if args.leave_out:
            with open(args.leave_out) as f:
                skip = set(json.load(f))
        judged = [
            v | {"tokens": tokens[v["id"]]}
            for path in args.verdicts
            for v in _read_jsonl(path)
            if "source" in v and v["id"] in tokens and v["id"] not in skip
        ]
        cut = cut_rows(judged, args.share, args.rule)
        with open(args.out, "w") as f:
            json.dump(sorted(cut), f)
        logger.info("%s rule: %d of %d rows cut", args.rule, len(cut), len(judged))
        return
    if args.cmd == "rank":
        judged = [v for v in _read_jsonl(args.verdicts) if "source" in v]
        judged.sort(key=lambda v: glance_score(v["source"]), reverse=True)
        for n in range(1, 4):
            logger.info(
                "rows with %d or more glance faults: %d", n, sum(glance_score(v["source"])[0] >= n for v in judged)
            )
        for v in judged[: args.top]:
            faults = [f for f in v["source"].get("faults") or [] if isinstance(f, dict)]
            logger.info("%s %s", v["id"], glance_score(v["source"]))
            for f in faults:
                logger.info("    %s: %s", f.get("type"), str(f.get("evidence"))[:160])
        return
    ledger = Ledger(args.budget, args.ledger)
    rows = _read_jsonl(args.rows)
    if args.cmd == "promote-sparse":
        jobs = [r for r in rows if r["meta"].get("sparse") and split_of(r) == "train"]
        with ThreadPoolExecutor(args.workers) as ex:
            done = list(ex.map(lambda r: promote_row(ledger, r), jobs))
        for r, (n, back) in zip(jobs, done, strict=True):
            r["meta"]["sparse_promoted"] = {"promoted": n, "moved_back": back}
        with open(args.out, "w") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        logger.info("rows %d, promoted %d, moved back %d", len(jobs), sum(n for n, _ in done), sum(b for _, b in done))
    elif args.cmd == "judge":
        todo = [r for r in rows if split_of(r) == "train"]
        if args.flagged_by:
            flagged = {
                v["id"]
                for v in _read_jsonl(args.flagged_by)
                if any(x.get("verdict") in DROPS for x in (v.get("items") or {}).values())
            }
            todo = [r for r in todo if r["id"] in flagged]
        logger.info("judging %d rows", len(todo))
        _judge_all(todo, ledger, args.out, args.workers)
    else:
        first = {v["id"]: v for v in _read_jsonl(args.first)}
        second = {v["id"]: v for v in _read_jsonl(args.second)}
        dropped = set()
        if args.drop_rows:
            with open(args.drop_rows) as f:
                dropped = set(json.load(f))
        kept = [r for r in rows if r["id"] not in dropped]
        skip_due = {}
        if args.fill_due_skip:
            with open(args.fill_due_skip) as f:
                for rid, iid in json.load(f):
                    skip_due.setdefault(rid, set()).add(iid)
        totals, jobs = {}, []
        for r in kept:
            if split_of(r) != "train":
                continue
            counts, ids = apply_audit(r, first.get(r["id"]) or {}, second.get(r["id"]))
            if args.fill_due:
                counts["due_filled"] = fill_due(r["gold"], skip_due.get(r["id"], set()))
            r["meta"]["audit"] = counts
            totals = {k: totals.get(k, 0) + n for k, n in counts.items()}
            jobs.append((r, ids))

        def rewrite(job):
            r, ids = job
            try:
                return rewrite_items(ledger, r, ids)
            except Exception as e:  # a failed rewrite leaves the row's texts as they were
                logger.warning("rewrite failed on %s: %r", r["id"], e)
                return 0

        with ThreadPoolExecutor(args.workers) as ex:
            totals["rewritten"] = sum(ex.map(rewrite, jobs))
        totals["rewrite_asked"] = sum(len(ids) for _, ids in jobs)
        with open(args.out, "w") as f:
            for r in kept:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
        if args.dropped_out:
            with open(args.dropped_out, "w") as f:
                for r in rows:
                    if r["id"] in dropped:
                        f.write(json.dumps(mark_dropped(r, first.get(r["id"])), ensure_ascii=False) + "\n")
        logger.info("rows %d, dropped %d, %s", len(kept), len(rows) - len(kept), totals)
    logger.info("spent %.3f on %d calls", ledger.spent, ledger.calls)


if __name__ == "__main__":
    main()
