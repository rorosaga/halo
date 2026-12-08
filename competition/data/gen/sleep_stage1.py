"""Training rows for Cicada's Sleep Stage 1 (entity extraction), with DeepSeek-V4.1-Flash as the teacher.

Stage 1's call, as Cicada's orchestrator captured it from the real extractor: the extraction system prompt plus the
owner block, then a user message of the date note, the source note and one chunk of the transcript (12,000
characters, 500 overlap), JSON object out. After the call an evidence quote
that is not in the transcript is dropped. The prompt and the schema are Cicada's shared files, read from a folder given
on the command line and checked by sha256 prefix against the realwork acceptance rule; nothing of them is copied here.

A row is kept only if the reply parses, the schema holds, no entity is typed both person and company, and, when the
chunk states a date, the reply holds at least one dated history entry or value. Quotes not found verbatim in the chunk
are removed from the target before it is written, as Cicada removes them.

usage: python -m gen.sleep_stage1 --convs C.jsonl --stage1 DIR --out rows.jsonl --ledger L.jsonl --budget 6 [--limit 40]
"""

import argparse
import copy
import datetime as dt
import hashlib
import json
import logging
import os
import random
import re
import threading
from concurrent.futures import ThreadPoolExecutor

from . import llm

logger = logging.getLogger(__name__)

# sha256 prefixes from competition/train/accept-rule-realwork.md.
STAGE1_SHA = {
    "stage1-extraction-system-prompt.txt": "b8ee03b7806d",
    "stage1-extraction-schema.json": "adc401ca8c8a",
}
CHUNK_CHARS = 12000
OVERLAP = 500
QUOTE_MAX = 240

# Cicada's Stage 1 user message (format-check/stage1-user-message.md, Cicada dev 230c13114, 8 Dec): the date note,
# then the source note (empty for a plain user/assistant chat), then the chunk. No part marker, no wrapper.
DATE_NOTE = (
    "[Cicada's date note, not part of the conversation and nobody's words: this conversation is dated {date}; "
    "today is {today}, so it took place {when}.{old}]\n\n"
)
OLD_NOTE = " It is older than 90 days: write what it says as of {month}, never as current."
# The owner block Cicada appends to the system prompt, written for the made-up owner below; pinned by sha like the
# rule's files (not in the rule's table: it came after, from the same capture).
OWNER_BLOCK_FILE = "format-check/stage1-system-owner-block.txt"
OWNER_BLOCK_SHA = "16aaed640771"
OWNER_PLACEHOLDER = "Sam Example"

# The teacher on each host, thinking off and a JSON object out (Cicada: reasoning off, JSON object). A "#stage1" name
# keeps these calls off gen.llm's overflow order, so every row's host is known.
TEACHERS = {
    "baseten": "deepseek-ai/DeepSeek-V4.1-Flash-1017#stage1",
    "hf": "deepseek-ai/DeepSeek-V4.1-Flash-1017:deepinfra#stage1",
}
llm.EXTRA.setdefault(
    TEACHERS["baseten"], {"chat_template_kwargs": {"thinking": False}, "response_format": {"type": "json_object"}}
)
llm.EXTRA.setdefault(TEACHERS["hf"], {"reasoning": {"enabled": False}, "response_format": {"type": "json_object"}})


def sha_prefix(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]


def load_stage1(folder):
    """(system prompt, schema, owner block) from Cicada's shared folder; refuses a file whose sha is not pinned."""
    for name, want in {**STAGE1_SHA, OWNER_BLOCK_FILE: OWNER_BLOCK_SHA}.items():
        got = sha_prefix(os.path.join(folder, name))
        if got != want:
            raise ValueError(f"{name}: sha256 {got}, the rule pins {want}")
    with open(os.path.join(folder, "stage1-extraction-system-prompt.txt")) as f:
        prompt = f.read()
    with open(os.path.join(folder, "stage1-extraction-schema.json")) as f:
        schema = json.load(f)
    with open(os.path.join(folder, OWNER_BLOCK_FILE)) as f:
        owner_block = f.read()
    return prompt, schema, owner_block


# ---- chunks and messages ------------------------------------------------------------------------------------------


def split_text(text, size=CHUNK_CHARS, overlap=OVERLAP):
    """(start, end) offsets as Cicada's _chunk_spans gives them: a chunk ends after the last newline in the 200
    characters before `size`, else at `size`; the next starts `overlap` characters before that end, mid-word if it
    falls there. While the start is inside the text another chunk follows, so a short tail may be repeated."""
    if len(text) <= size:
        return [(0, len(text))]
    spans, start = [], 0
    while start < len(text):
        end = start + size
        if end < len(text):
            nl = text.rfind("\n", end - 200, end)
            if nl > start:
                end = nl + 1
        spans.append((start, min(end, len(text))))
        start = end - overlap
    return spans


def today_for(conv_id, date, old_share=0.2):
    """The 'today' of a conversation's run, fixed by its id: mostly 0 to 2 days after it, sometimes 100 to 500 days
    after (a backfill), so both readings of the prompt's TIME section are taught."""
    rng = random.Random(f"today|{conv_id}")
    d = dt.date.fromisoformat(date)
    days = rng.randint(100, 500) if rng.random() < old_share else rng.randint(0, 2)
    return (d + dt.timedelta(days=days)).isoformat()


def date_note(date, today):
    """Cicada's date note for a chat dated `date` read on `today` (both YYYY-MM-DD)."""
    days = (dt.date.fromisoformat(today) - dt.date.fromisoformat(date)).days
    if days == 0:
        when = "today"
    elif days > 0:
        when = f"{days} days before today"
    else:
        when = f"{-days} days after today (its date is ahead of this computer's clock)"
    old = OLD_NOTE.format(month=dt.date.fromisoformat(date).strftime("%B %Y")) if days > 90 else ""
    return DATE_NOTE.format(date=date, today=today, when=when, old=old)


def system_message(prompt, owner_block, owner):
    """The extraction prompt plus Cicada's owner block for `owner` (nothing appended without an owner)."""
    return prompt + (owner_block.replace(OWNER_PLACEHOLDER, owner) if owner else "")


def build_messages(system, note, source_note, chunk):
    return [{"role": "system", "content": system}, {"role": "user", "content": note + source_note + chunk}]


# ---- checks -------------------------------------------------------------------------------------------------------

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
}


def validate(value, schema, path="$"):
    """Errors of `value` against the draft-07 subset Stage 1's schema uses (type, enum, properties, required, items,
    additionalProperties); an empty list when it holds."""
    errors = []
    kind = schema.get("type")
    if kind in ("number", "integer"):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool)
        ok = ok and (kind == "number" or float(value).is_integer())
        if not ok:
            return [f"{path}: not a {kind}"]
    elif kind and not isinstance(value, _TYPES[kind]):
        return [f"{path}: not a {kind}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {str(value)[:40]!r} not in enum")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        errors += [f"{path}: missing {k}" for k in schema.get("required", []) if k not in value]
        extra = schema.get("additionalProperties", True)
        for k, v in value.items():
            if k in props:
                errors += validate(v, props[k], f"{path}.{k}")
            elif extra is False:
                errors.append(f"{path}: extra key {k}")
            elif isinstance(extra, dict):
                errors += validate(v, extra, f"{path}.{k}")
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value):
            errors += validate(v, schema["items"], f"{path}[{i}]")
    return errors


def drop_unfound_quotes(out, chunk):
    """A copy of `out` without every quote that is not verbatim in `chunk` (or is over 240 characters), and the
    list of dropped quotes. Relationships and values keep their place without the quote, as in Cicada."""
    out = copy.deepcopy(out)
    dropped = []

    def check(holder, key):
        q = holder.get(key)
        if q is None:
            return
        if not isinstance(q, str) or not q.strip() or len(q) > QUOTE_MAX or q not in chunk:
            dropped.append(q)
            del holder[key]

    for item in (out.get("relationships") or []) + (out.get("values") or []):
        if isinstance(item, dict):
            check(item, "evidence_quote")
    for ent in out.get("entities") or []:
        rs = ent.get("reading_status") if isinstance(ent, dict) else None
        if isinstance(rs, dict):
            check(rs, "quote")
            if "quote" not in rs:  # the prompt makes the quote the field's ground; without it the field goes
                del ent["reading_status"]
    return out, dropped


_ORG_SUFFIX = re.compile(
    r"\b(inc|ltd|llc|gmbh|corp|corporation|plc|s\.?a\.?|s\.?l\.?|co\.|company|labs?|technologies|bank)\.?$", re.I
)


def _norm(name):
    return re.sub(r"\s+", " ", str(name)).strip().casefold()


def fused_entities(out):
    """Names that one reply types both as a person and as a company (by name or alias), and person entities whose
    name carries a company suffix ('Inc', 'Ltd', 'GmbH'...)."""
    kinds = {}
    for ent in out.get("entities") or []:
        if not isinstance(ent, dict):
            continue
        names = [ent.get("name")] + list(ent.get("aliases") or [])
        for n in names:
            if isinstance(n, str) and n.strip():
                kinds.setdefault(_norm(n), set()).add(ent.get("type"))
    fused = sorted(n for n, k in kinds.items() if {"person", "company"} <= k)
    for ent in out.get("entities") or []:
        if isinstance(ent, dict) and ent.get("type") == "person" and _ORG_SUFFIX.search(str(ent.get("name", ""))):
            fused.append(_norm(ent["name"]))
    return fused


_MONTHS = (
    r"jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?"
    r"|nov(?:ember)?|dec(?:ember)?|enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre"
    r"|diciembre|janvier|février|mars|avril|juin|juillet|août|septembre|octobre|novembre|décembre|januar|februar"
    r"|märz|juni|juli|oktober|dezember|janeiro|fevereiro|março|maio|junho|julho|setembro|outubro|novembro|dezembro"
)
_DATE_PATTERNS = [
    r"\b(?:19|20)\d\d-\d\d-\d\d\b",  # 2026-06-16
    r"\b\d{1,2}[/.]\d{1,2}[/.](?:19|20)?\d\d\b",  # 16/06/2026, 6.16.26
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?(?: de)? (?:{_MONTHS})\b",  # 16 Jun, 16 de junio
    rf"\b(?:{_MONTHS})\.? \d{{1,2}}(?:st|nd|rd|th)?\b",  # June 16th
    rf"\b(?:{_MONTHS}) (?:19|20)\d\d\b",  # June 2026
    r"\b(?:yesterday|tomorrow|ayer|mañana|hier|demain|gestern|morgen)\b",
    r"\b(?:last|next|this) (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|weekend|month|year)\b",
    r"\b(?:\d+|a|one|two|three|four|five|six|seven|eight|nine|ten|a few|a couple of) "
    r"(?:days?|weeks?|months?|years?) (?:ago|from now|later|earlier)\b",
    r"\bin (?:\d+|a|one|two|three|four|five|six|a few|a couple of) (?:days?|weeks?|months?)\b",
]
_DATE_RE = re.compile("|".join(f"(?:{p})" for p in _DATE_PATTERNS), re.I)
_ISO_OUT = re.compile(r"^(?:19|20)\d\d-\d\d(?:-\d\d)?$")


def has_date(text):
    """Whether `text` states a date or a day relative to its own (yesterday, last Friday, two weeks ago...)."""
    return bool(_DATE_RE.search(text))


def dated_counts(out):
    """(history entries with a YYYY-MM[-DD] date, values whose value is such a date or whose attribute names a date)."""
    hist = sum(
        1
        for e in out.get("entities") or []
        if isinstance(e, dict)
        for h in e.get("history_entries") or []
        if isinstance(h, dict) and _ISO_OUT.match(str(h.get("date", "")).strip())
    )
    vals = sum(
        1
        for v in out.get("values") or []
        if isinstance(v, dict)
        and (_ISO_OUT.match(str(v.get("value", "")).strip()) or re.search(r"\bdate\b", str(v.get("attribute", ""))))
    )
    return hist, vals


def stats(out):
    ents = [e for e in out.get("entities") or [] if isinstance(e, dict)]
    hist, vals = dated_counts(out)
    return {
        "entities": len(ents),
        "facts": sum(len(e.get("key_facts") or []) for e in ents),
        "relationships": len(out.get("relationships") or []),
        "values": len(out.get("values") or []),
        "dated_history": hist,
        "dated_values": vals,
        "quotes": sum(
            1
            for x in (out.get("relationships") or []) + (out.get("values") or [])
            if isinstance(x, dict) and "evidence_quote" in x
        ),
        "rel_starts_ends": sum(
            1 for r in out.get("relationships") or [] if isinstance(r, dict) and ("starts" in r or "ends" in r)
        ),
    }


def strip_nulls(out, schema):
    """A copy of `out` without the null optional fields of its entities, relationships and values (the teacher writes
    "ask_person": null where the prompt says to omit the field), and how many went. Required fields stay."""
    out = copy.deepcopy(out)
    n = 0
    for key in ("entities", "relationships", "values"):
        items = out.get(key)
        required = set(schema.get("properties", {}).get(key, {}).get("items", {}).get("required", []))
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                for k in [k for k, v in item.items() if v is None and k not in required]:
                    del item[k]
                    n += 1
    return out, n


# Relationship fields the prompt still describes but Cicada's schema (adc401ca8c8a) does not list: Cicada says
# relationships carry no start or end, so they are taken out of the target before the check (orchestrator, 8 Dec).
UNLISTED_REL_FIELDS = ("starts", "ends")


def strip_rel_times(out, schema):
    """A copy of `out` without starts/ends on relationships unless the schema lists them, and how many went."""
    out = copy.deepcopy(out)
    listed = schema.get("properties", {}).get("relationships", {}).get("items", {}).get("properties", {})
    n = 0
    for rel in out.get("relationships") or []:
        if isinstance(rel, dict):
            for k in UNLISTED_REL_FIELDS:
                if k in rel and k not in listed:
                    del rel[k]
                    n += 1
    return out, n


def judge(out, chunk, schema):
    """(target with unfound quotes removed, drop reasons, stats, dropped quotes). Kept when the reasons are empty."""
    if not isinstance(out, dict):
        return None, ["not_object"], {}, []
    out, nulls = strip_nulls(out, schema)
    out, times = strip_rel_times(out, schema)
    errors = validate(out, schema)
    if errors:
        return None, ["schema"], {"schema_errors": errors[:5]}, []
    target, dropped = drop_unfound_quotes(out, chunk)
    reasons = []
    fused = fused_entities(target)
    if fused:
        reasons.append("fused_entity")
    st = stats(target)
    st["quotes_dropped"] = len(dropped)
    st["nulls_stripped"] = nulls
    st["rel_times_stripped"] = times
    st["chunk_has_date"] = has_date(chunk)
    if st["chunk_has_date"] and not (st["dated_history"] or st["dated_values"]):
        reasons.append("no_dated_item")
    if not st["entities"]:
        reasons.append("no_entities")
    if fused:
        st["fused"] = fused
    return target, reasons, st, dropped


# ---- the run ------------------------------------------------------------------------------------------------------


def pick_chunk(conv):
    """(chunk index, number of chunks, start, end) for a conversation: one chunk each, chosen by its id among the
    chunks that hold more than the overlap (Cicada's repeated short tail is never picked)."""
    spans = split_text(conv["text"])
    usable = [i for i, (a, b) in enumerate(spans) if i == 0 or b - a > OVERLAP]
    i = random.Random(f"chunk|{conv['id']}").choice(usable)
    return i, len(spans), *spans[i]


def make_task(conv, prompt, owner_block):
    i, n, a, b = pick_chunk(conv)
    chunk = conv["text"][a:b]
    today = today_for(conv["id"], conv["date"])
    messages = build_messages(
        system_message(prompt, owner_block, conv.get("owner")),
        date_note(conv["date"], today),
        conv.get("source_note") or "",
        chunk,
    )
    return {
        "conv": conv,
        "chunk_id": f"{conv['id']}#c{i + 1}of{n}",
        "chunk": chunk,
        "today": today,
        "messages": messages,
    }


def call_teacher(ledger, host, messages, max_tokens=12000):
    """The teacher's reply as an object; a reply that does not parse is asked once more, as Cicada does."""
    last = None
    for _ in range(2):
        try:
            text = llm.chat(
                ledger, host, TEACHERS[host], messages, max_tokens=max_tokens, temperature=0.3, purpose="sleep-stage1"
            )
            return llm.parse_json(text), None
        except llm.TruncatedError as e:
            last = f"truncated: {e}"
        except ValueError as e:
            last = f"unparsed: {e}"
    return None, last


def run_one(task, ledger, host, schema):
    llm.call_context.row = task["chunk_id"]
    out, err = call_teacher(ledger, host, task["messages"])
    conv = task["conv"]
    rec = {
        "chunk_id": task["chunk_id"],
        "conv_id": conv["id"],
        "source": conv["source"],
        "kind": conv.get("kind"),
        "chars": len(task["chunk"]),
        "host": host,
    }
    if out is None:
        rec.update(kept=False, reasons=["unparsed" if err and err.startswith("unparsed") else "truncated"], error=err)
        return rec, None
    target, reasons, st, dropped = judge(out, task["chunk"], schema)
    rec.update(kept=not reasons, reasons=reasons, stats=st, dropped_quotes=dropped[:10])
    if reasons:
        return rec, None
    row = {
        "id": task["chunk_id"],
        "source": conv["source"],
        "conv_id": conv["id"],
        "chunk_id": task["chunk_id"],
        "kind": conv.get("kind"),
        "date": conv["date"],
        "today": task["today"],
        "teacher": TEACHERS[host].split("#")[0],
        "host": host,
        "stats": st,
        "messages": task["messages"] + [{"role": "assistant", "content": json.dumps(target, ensure_ascii=False)}],
    }
    return rec, row


def prior_spend(path):
    if not os.path.exists(path):
        return 0.0
    with open(path) as f:
        return sum(json.loads(line)["usd"] for line in f if line.strip())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--convs", required=True, help="conversations from gen.sleep_sources")
    ap.add_argument("--stage1", required=True, help="folder of Cicada's shared Stage 1 files")
    ap.add_argument("--out", required=True, help="kept rows; <out>.log.jsonl gets every attempt")
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--budget", type=float, required=True, help="USD cap for this ledger, earlier runs included")
    ap.add_argument("--host", default="baseten", choices=sorted(TEACHERS))
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--rpm", type=int, default=7, help="requests a minute (Baseten: 15 requests and 100k tokens)")
    ap.add_argument("--limit", type=int, default=0, help="only the first N conversations")
    ap.add_argument("--stop-file", default="", help="no new call starts once this file exists")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    prompt, schema, owner_block = load_stage1(args.stage1)
    with open(args.convs) as f:
        convs = [json.loads(line) for line in f if line.strip()]
    if args.limit:
        convs = convs[: args.limit]
    log_path = args.out + ".log.jsonl"
    done = set()
    if os.path.exists(log_path):
        with open(log_path) as f:
            done = {json.loads(line)["conv_id"] for line in f if line.strip()}
    todo = [c for c in convs if c["id"] not in done]
    spent = prior_spend(args.ledger)
    ledger = llm.Ledger(args.budget - spent, args.ledger)
    llm.RATE_LIMITS[args.host] = args.rpm
    logger.info(
        "%d conversations, %d done, %d to run; %.3f USD spent before, cap %.2f",
        len(convs),
        len(done),
        len(todo),
        spent,
        args.budget,
    )
    lock = threading.Lock()

    def work(conv):
        if args.stop_file and os.path.exists(args.stop_file):
            return
        try:
            rec, row = run_one(make_task(conv, prompt, owner_block), ledger, args.host, schema)
        except llm.BudgetExceeded:
            logger.info("budget reached; %s not run", conv["id"])
            return
        except Exception as e:  # one failed call never stops the run
            logger.info("%s failed: %r", conv["id"], e)
            return
        with lock:
            with open(log_path, "a") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if row:
                with open(args.out, "a") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(work, todo))
    logger.info("done: %d calls, %.3f USD this run", ledger.calls, ledger.spent)


if __name__ == "__main__":
    main()
