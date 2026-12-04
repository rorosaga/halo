"""Make gold pass halo-eval's gold-free checks (memeval.checks): each fact's speaker is the author of the line holding
its quote, no text uses a relative time word, and no two items say the same thing."""

import datetime as dt
import re
import sys
from pathlib import Path

from .dates import anchor_date, resolve
from .label import _prefer
from .llm import chat, parse_json
from .plan import REMEMBER_REQUEST

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))  # memeval: halo-eval's package, stdlib only
from memeval import (  # noqa: E402
    checks,
    judge,
    match,  # noqa: E402
)
from memeval.match import content_stems, fold  # noqa: E402

REWRITE_PROMPT = """Each numbered memory below comes with the date of the message it was taken from. Rewrite each so that:
- it uses no relative time word ("currently", "now", "soon", "recently", "today", "tonight", "tomorrow", "next week", "last month", "in two weeks", "three days ago" and the like): give the absolute date, or month and year, it means counted from that message date, or drop the word when it adds nothing ("currently works at" becomes "works at");
- it states what the person asked to be remembered, never the asking: "Bayu Hidayat asked the assistant to remember that he is shipping his books with Oceanic Cargo" becomes "Bayu Hidayat is shipping his books with Oceanic Cargo". For such a memory also give "kind": fact (a stable attribute), preference (a like, dislike or habit), decision (a choice made), plan (an intention) or event (something that happened).
Change nothing else: keep every name, place, number and date.
Return JSON only: {"texts": [{"i": 0, "text": "...", "kind": "..."}]}"""
KINDS = ("fact", "preference", "decision", "plan", "event")

SUPPORT_PROMPT = """You check memories extracted from the source below. Each item gives its id, its quote (an exact span of the source), who it is credited to, and its text. Judge each item on its own and answer:
- "supported": true when the quote, read in its place, states what the text says. These may come from outside the quote: the name of the person speaking or spoken to, a pronoun resolved from the conversation, a relative date resolved to a date, a year added to a date. False when the quote is a greeting, a lead-in ("just got this from the venue"), a bare heading or field ("Date: 24 January"), or when the text adds a fact the quote does not give.
- "passing": true when the item is a passing detail the owner would not ask about months later (a step of the day's logistics, a remark, a maybe), or when it tells someone else's act, or words forwarded or quoted to the owner, as the owner's own act or decision; false otherwise.
- "author": when the quote sits inside a document that a participant pastes, forwards or shows (a letter, quotation, receipt, email, notice, listing), the person or organisation that wrote the document, as the source names it; otherwise null.
Return JSON only: {"items": [{"id": "p7", "supported": true, "passing": false, "author": null}]}, one entry per item."""
GROUND_PROMPT = """You rewrite memories so that each states only what its quote states. Each item gives its id, its type, who said the quote, the date of the message, the quote, the message or paragraph holding the quote, and the current text. For every item return:
- "text": one sentence stating only what the quote states: the subject named in full (from the speaker or the message when the quote says "I" or "she" or leaves the subject out), a relative day ("tomorrow", "tonight", "next Friday", "in two weeks") replaced by its date counted from the message date (YYYY-MM-DD, never the word and the date together), a relative month or year kept at that level ("next month" is "in June 2027", "next year" is "in 2028", never a made-up day), and no date the quote does not give: the message date is not the date of what the quote tells, and a date worked out from elsewhere in the source is left out. Nothing else from elsewhere in the source either. The text reads alone: name what a pronoun or a clipped subject or object refers to, taken from the message ("will sign the venue contract", not "will sign it"; "will chase the caterers after the 2027-03-01 menu deadline", not "will do the chasing after the deadline"). Write the memory itself, never that someone said it: "Amirul Ismail will confirm the deposit date in the chat", not "Amirul Ismail said he will confirm the deposit date". A request to be reminded or to remember stores what is to be done or remembered, not the asking: "Achieng Njoroge will email the vendor about holding the ThinkPad on 2027-05-28", not "Achieng Njoroge needs a reminder to email the vendor". A proposal stays a proposal ("suggested locking the menu", not "locked the menu"); an act is credited only to whoever the quote says did it; a detail the quote lacks is cut ("would rather sand a door than pick up a brush", not "has turned down paint-only jobs"). A change names the old value only when the quote names it. A note keeps its open loop: what is still to be done, and by whom.
- "quote": the quote unchanged, or a wider exact substring of the same message, at most 240 characters, holding the old quote: the whole sentence when the quote lacks the subject or the object of the text, or one sentence more when it carries a detail worth keeping. Copy it character for character.
- "keep": false for a side character of a page or chat who is neither the owner nor close to the owner (on a web page, the people and organisations the page presents are not side characters), for another person's chore or a reminder addressed to someone else, and for a passing working detail (a step of the day's logistics, a remark); true otherwise.
- "said_by": on a web page only, the full name of the person whose own words the quote gives when the page quotes a named person; null for the page's own statements and in chats.
Return JSON only: {"items": [{"id": "p7", "text": "...", "quote": "...", "keep": true, "said_by": null}]}, one entry per item."""
GROUND_MODEL = ("openai", "gpt-5-mini")
DATE_PROMPT = """Each numbered memory below states a date. You see its text, the quote it comes from, the message holding the quote, and that message's date. Decide whether the quote gives that date: written out, as a day of the month, or as a relative day ("yesterday", "tomorrow", "tmrw", "on Saturday", "el sábado", "this weekend", "the end of the week", "two weeks from today", "at the end of this year") counted from the message's date or from a date the message itself states, such as an email's Date line.
If it does, answer given true and nothing else: the text is kept as it is.
If it does not (a duration such as "for about ten days", "for now", the message date put on something the quote does not date, a date taken from elsewhere in the source), answer given false and the text rewritten with the date removed: no date, weekday, day of the month or relative day in any form, only what the quote states.
Return JSON only: {"texts": [{"i": 0, "given": true}, {"i": 1, "given": false, "text": "..."}]}"""
GROUND_GROUP = 15
# A text whose object is left unnamed: "will sign it", "after the deadline".
DANGLING = re.compile(
    r"(?<=\w )\b(?:it|this|them)\b(?=\s*(?:$|[.,;!?)]|(?:on|by|before|after|at|in|to|for|with|from|until|so|and|or)\b))"
    r"|(?<=\w )\bthat\b(?=\s*(?:$|[.,;!?)]))"
    r"|\bthe (?:deadline|form|list)\b(?!\s+(?:for|of|to|on|from)\b)",
    re.I,
)
# A quote shorter than this is widened to its sentence.
CLIPPED_QUOTE = 25
# A change's old value: "moved from Valencia to Porto" names Valencia.
CHANGE_FROM = re.compile(r" from (?P<old>[^,.;]{1,60}?) to ")
MESSAGE_CHARS = 2400
SUPPORT_KEEP_SHA = judge.SUPPORT_KEEP_SHA
# Held-out rows: halo-eval's keep-and-support judge, from a family other than DeepSeek, on labeller items.
SECOND_JUDGE = ("nebius", "zai-org/GLM-5.4")
SECOND_JUDGE_GROUP = 15
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
DATE_IN_TEXT = (
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), lambda m: (int(m[1]), int(m[2]), int(m[3]))),
    (
        re.compile(rf"\b(\d{{1,2}}) ({MONTHS}),? (\d{{4}})\b"),
        lambda m: (int(m[3]), MONTHS.split("|").index(m[2]) + 1, int(m[1])),
    ),
    (
        re.compile(rf"\b({MONTHS}) (\d{{1,2}}),? (\d{{4}})\b"),
        lambda m: (int(m[3]), MONTHS.split("|").index(m[1]) + 1, int(m[2])),
    ),
)
MONTH_WORDS = frozenset(m.lower() for m in MONTHS.split("|"))
# Month names in the five source languages (English, French, Spanish, Italian, German), by month number, as stems.
MONTH_STEMS = {
    1: ("jan", "janv", "ene", "gen"),
    2: ("feb", "févr", "fevr", "febr"),
    3: ("mar", "märz", "marz"),
    4: ("apr", "avr", "abr"),
    5: ("may", "mai", "mayo", "mag"),
    6: ("jun", "juin", "giu"),
    7: ("jul", "juil", "lug"),
    8: ("aug", "août", "aout", "ago"),
    9: ("sep", "set"),
    10: ("oct", "okt", "ott"),
    11: ("nov",),
    12: ("dec", "déc", "dic", "dez"),
}
WEEKDAY_OR_ORDINAL = re.compile(
    r"\b(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekend|end of the (?:week|month|year))\b"
    r"|\b\d{1,2}(?:st|nd|rd|th)\b|\b(?:first|second|third|fourth|fifth|[a-z]+teenth|[a-z]+tieth) of\b",
    re.I,
)
# Two notes due the same day that share at least this share of the smaller one's content words say the same thing.
NOTE_OVERLAP = 0.5

SENTENCE = re.compile(r"[^.!?\n]+[.!?]?")
# A message's opening label ("User: ", "05/06/2027, 21:19 - Ana Ruiz: "), which is not the speaker's words.
HEADER = re.compile(r"^(?:\d{2}/\d{2}/\d{4}, \d{2}:\d{2} - )?[^:\n]{1,40}:\s+")
# The sender line of an email or letter pasted, forwarded or shown inside a message; its name is the text's author.
# A JSON-export style writes line breaks inside a message as the two characters backslash and n.
SENDER = re.compile(r"(?:^|\\n)[ \t]*From:[ \t]*(?P<s>[^<\n\\]{2,60}?)[ \t]*(?:<[^>\n]*>)?[ \t]*(?=\\n|$)", re.M)


def _document_author(content, marks, pos):
    """The sender named in a pasted or shown email between the start of the message holding `pos` and `pos`."""
    start = max((p for p, _ in marks if p <= pos), default=0)
    found = list(SENDER.finditer(content, start, pos))
    return found[-1]["s"].strip() if found else None


def _to_optional(gold, it, kind, why, same_as=None):
    """Move `it` to gold.optional. The whole item rides along under "item" (id, speaker, kind, due, keys), so a later
    pass can put it back as it was; memeval reads only the top-level fields, which stay as they were."""
    gold.setdefault("optional", []).append(
        {k: it[k] for k in ("text", "quote", "spans")}
        | {"type": kind, "source": it.get("source", "labellers"), "dropped_by": why, "item": dict(it)}
        | ({"same_as": same_as} if same_as else {})
    )


def _owner_line(content, marks, owner, text):
    """The sentence of one of the owner's own messages that shares the most content words with `text` (at least
    half of them), as (quote, span); None when there is none."""
    want = content_stems(text)
    best, best_score = None, 0.5
    bounds = [p for p, _ in marks] + [len(content)]
    for (start, who), end in zip(marks, bounds[1:], strict=True):
        if who != owner:
            continue
        for m in SENTENCE.finditer(content, start, end):
            quote = HEADER.sub("", m[0]).strip() if m.start() == start else m[0].strip()
            got = content_stems(quote)
            score = len(want & got) / max(1, len(want))
            if want and score >= best_score and 0 < len(quote) <= 240:
                begin = content.index(quote, m.start())
                best, best_score = (quote, [begin, begin + len(quote)]), score
    return best


def source_author(sk, title):
    """Who wrote the source as a whole: a web page's title (its site; the generator never makes the owner a page's
    author, a web page row has no owner), None for a chat, whose messages carry their own authors."""
    return title if sk["source_type"] == "web_page" else None


def fix_page_speakers(gold, author):
    """Credit every fact of a web page to the page, as SPEC section 2 says. Returns how many changed."""
    changed = 0
    for it in gold["facts"]:
        if it.get("speaker") != author:
            it["speaker"] = author
            changed += 1
    return changed


def strip_speaker_prefix(sk, content, gold):
    """Cut a message's speaker label ("Nur Abdullah: ", "02/03/2026, 21:10 - Ana: ") from the start of a quote and move
    its span past it. Returns how many quotes changed."""
    marks = checks.headers(content, sk["source_type"], sk["owner"])
    cast = {fold(s) for _, s in marks} | {"user", "assistant"}
    cut = 0
    for key in ("facts", "notes"):
        for it in gold[key]:
            m = HEADER.match(it["quote"])
            label = m and fold(m[0].split(" - ")[-1].rsplit(":", 1)[0])
            if m and (label in cast or label.split()[:1] == fold(sk["owner"]).split()[:1]) and it["quote"][m.end() :]:
                q = it["quote"] = it["quote"][m.end() :]
                it["spans"] = [[b - len(q), b] if content[a:b].endswith(q) else [a, b] for a, b in it["spans"]]
                cut += 1
    return cut


def fix_speakers(sk, content, gold):
    """Set each fact's speaker to the author of the message holding its quote; a fact credited to someone else but
    quoted from an assistant line moves to the owner's own line that says it, or to gold.optional. A speaker outside
    the chat's cast (the author of a pasted email, a page) is kept, and a quote inside a pasted or shown email is
    credited to its sender, never to whoever pasted it. Returns (relabelled, moved, dropped)."""
    owner = sk["owner"]
    marks = checks.headers(content, sk["source_type"], owner)
    if not marks:
        return 0, 0, 0
    cast = {s for _, s in marks}
    relabelled = moved = dropped = 0
    kept = []
    for it in gold["facts"]:
        line = checks.line_owner(marks, it["spans"][0][0])
        credited = it.get("speaker", "")
        in_cast = credited.startswith("tool:") or any(checks.speaker_matches(credited, s, owner) for s in cast)
        author = _document_author(content, marks, it["spans"][0][0])
        if (
            author and in_cast
        ):  # a chat participant or tool credited with a pasted email's words: its sender wrote them
            if not checks.speaker_matches(credited, author, owner):
                it["speaker"] = author
                relabelled += 1
            kept.append(it)
            continue
        if line is None or checks.speaker_matches(credited, line, owner) or not in_cast:
            kept.append(it)
        elif line != "assistant":
            it["speaker"] = line
            relabelled += 1
            kept.append(it)
        elif found := _owner_line(content, marks, owner, it["text"]):
            it["quote"], span = found
            it["spans"], it["speaker"] = [span], owner
            moved += 1
            kept.append(it)
        else:
            _to_optional(gold, it, "fact", "assistant line credited to someone else")
            dropped += 1
    gold["facts"] = kept
    return relabelled, moved, dropped


def _needs_rewrite(it):
    return bool(checks.relative_time([it["text"]]) or REMEMBER_REQUEST.search(it["text"]))


def rewrite_texts(ledger, sk, content, gold, model):
    """Rewrite every fact and note text holding a relative time word, counted from the date of the message holding its
    quote, or stating a request to remember instead of its content, in one call. A rewritten undated note that was
    such a request becomes a fact of the kind the call names. An item still failing goes to gold.optional. Returns
    (rewritten, dropped, notes made facts)."""
    bad = [(key, it) for key in ("facts", "notes") for it in gold[key] if _needs_rewrite(it)]
    if not bad:
        return 0, 0, 0
    source_date = dt.date.fromisoformat(sk["date"])
    listing = "\n".join(
        f"{i}. (message date {anchor_date(content, it['spans'][0][0], source_date)}) {it['text']}"
        for i, (_, it) in enumerate(bad)
    )
    msgs = [{"role": "system", "content": REWRITE_PROMPT}, {"role": "user", "content": listing}]
    out = parse_json(chat(ledger, *model, msgs, max_tokens=2000, temperature=0.0, purpose="rewrite_texts"))
    got = {v["i"]: v for v in out.get("texts") or [] if isinstance(v, dict) and isinstance(v.get("text"), str)}
    marks = checks.headers(content, sk["source_type"], sk["owner"])
    rewritten = dropped = converted = 0
    for i, (key, it) in enumerate(bad):
        reply = got.get(i, {})
        new = reply.get("text", "").strip()
        was_request = bool(REMEMBER_REQUEST.search(it["text"]))
        if not new or _needs_rewrite({"text": new}):
            gold[key].remove(it)
            _to_optional(gold, it, key[:-1], "relative time word or remember request")
            dropped += 1
            continue
        it["text"] = new
        rewritten += 1
        if key == "notes" and was_request and not it.get("due") and reply.get("kind") in KINDS:
            gold["notes"].remove(it)
            speaker = checks.line_owner(marks, it["spans"][0][0]) or sk["owner"]
            fact = {k: v for k, v in it.items() if k not in ("due", "stake")}
            gold["facts"].append(fact | {"speaker": speaker, "kind": reply["kind"]})
            converted += 1
    return rewritten, dropped, converted


def drop_repeated_quotes(gold):
    """Move to gold.optional every fact or note whose quote, compared without case or punctuation, an earlier item of
    the same list already has, so no target repeats a quote. Returns how many moved."""
    moved = 0
    for key in ("facts", "notes"):
        seen, kept = set(), []
        for it in sorted(gold[key], key=lambda g: g["spans"][0][0]):
            q = re.sub(r"\W+", " ", it["quote"].lower()).strip()
            if q in seen:
                _to_optional(gold, it, key[:-1], "same quote as an earlier item")
                moved += 1
            else:
                seen.add(q)
                kept.append(it)
        gold[key] = kept
    return moved


def keep_planned_only(gold):
    """On a sparse row, move every fact and note the labellers added to gold.optional, so required gold is the planned
    items only. Returns how many moved."""
    moved = 0
    for key in ("facts", "notes"):
        added = [it for it in gold[key] if it.get("source") != "planned"]
        for it in added:
            gold[key].remove(it)
            _to_optional(gold, it, key[:-1], "sparse row: planned items only")
        moved += len(added)
    return moved


def _dates_in(text):
    found = []
    for pattern, make in DATE_IN_TEXT:
        for m in pattern.finditer(text):
            try:
                found.append((m.start(), dt.date(*make(m))))
            except ValueError:
                continue
    return [d for _, d in sorted(found)]


def _overlap(a, b):
    """Shared content words over the smaller set, leaving out the subject (the first two words) and date words, which
    two notes about the same person on the same day share whatever they say."""

    def words(text):
        subject = content_stems(" ".join(text.split()[:2]))
        return {w for w in content_stems(text) - subject if not w.isdigit() and w not in MONTH_WORDS}

    wa, wb = words(a), words(b)
    return len(wa & wb) / max(1, min(len(wa), len(wb)))


def dated_plans_to_notes(sk, content, gold):
    """A required fact of kind plan or event whose text names a date after its message date is a dated future event,
    so a note due that date; one a required note due that day already says (NOTE_OVERLAP) folds into it with same_as.
    Returns (made notes, folded)."""
    source_date = dt.date.fromisoformat(sk["date"])
    made = folded = 0
    for it in [f for f in gold["facts"] if f.get("kind") in ("plan", "event")]:
        anchor = anchor_date(content, it["spans"][0][0], source_date)
        future = [d for d in _dates_in(it["text"]) if d > anchor]
        if not future:
            continue
        due = future[0].isoformat()
        gold["facts"].remove(it)
        twin = next(
            (n for n in gold["notes"] if n.get("due") == due and _overlap(n["text"], it["text"]) >= NOTE_OVERLAP), None
        )
        if twin:
            _to_optional(gold, it, "fact", "dated event already a note", same_as=twin["id"])
            folded += 1
        else:
            keep = ("id", "quote", "text", "spans", "source", "keys")
            gold["notes"].append({k: it[k] for k in keep if k in it} | {"due": due})
            made += 1
    return made, folded


def _message(content, marks, pos):
    """(start, end) of the message holding `pos`; a message longer than MESSAGE_CHARS (a page, a long paste) narrows
    to the lines within half that on either side."""
    start = max((p for p, _ in marks if p <= pos), default=0)
    end = min((p for p, _ in marks if p > pos), default=len(content))
    if end - start > MESSAGE_CHARS:
        half = MESSAGE_CHARS // 2
        lo, hi = max(start, pos - half), min(end, pos + half)
        lo = content.rfind("\n", start, lo) + 1 or start
        cut = content.find("\n", hi, end)
        start, end = max(lo, start), cut if cut >= 0 else end
    return start, end


def _names_a_day(text):
    """Whether a text names a day in any form: a date, a relative time word, a weekday, a day of the month."""
    return bool(
        _dates_in(text)
        or _needs_rewrite({"text": text})
        or WEEKDAY_OR_ORDINAL.search(text)
        or re.search(rf"\b(?:{MONTHS})\b", text)  # capitalized, so the verb "may" is no month
    )


def date_unexplained(content, it, row_date):
    """Whether a text states a date its quote does not show by code: the build's resolver does not give it from the
    quote, and the quote does not hold its day number beside its month (a name in one of the five languages, or a
    number). It errs towards flagging: a right reading of a relative day the resolver lacks is confirmed by a call."""
    quote = it["quote"].lower()
    anchor = anchor_date(content, it["spans"][0][0], row_date)
    for d in _dates_in(it["text"]):
        if resolve(it["quote"], anchor) == d:
            continue
        has_day = re.search(rf"(?<!\d)0?{d.day}(?!\d)", quote)
        has_month = any(re.search(rf"\b{m}", quote) for m in MONTH_STEMS[d.month]) or re.search(
            rf"(?<!\d)0?{d.day}[/.]0?{d.month}(?!\d)|(?<!\d)0?{d.month}[/.]0?{d.day}(?!\d)", quote
        )
        if not (has_day and has_month):
            return True
    return False


def check_dates(ledger, sk, content, gold, model):
    """Send every fact and note text whose date its quote does not show (date_unexplained) to one call, which answers
    whether the quote gives it. A given date stays as written; otherwise the text is the call's rewrite without it,
    and an item with no answer, or whose rewrite is empty or still names a day in any form, goes to gold.optional.
    Returns {"dates_flagged", "dates_kept", "dates_rewritten", "dates_dropped"}."""
    row_date = dt.date.fromisoformat(sk["date"])
    bad = [(key, it) for key in ("facts", "notes") for it in gold[key] if date_unexplained(content, it, row_date)]
    counts = {"dates_flagged": len(bad), "dates_kept": 0, "dates_rewritten": 0, "dates_dropped": 0}
    if not bad:
        return counts
    marks = checks.headers(content, sk["source_type"], sk["owner"])
    listing = []
    for i, (_, it) in enumerate(bad):
        a, b = _message(content, marks, it["spans"][0][0])
        when = anchor_date(content, it["spans"][0][0], row_date)
        listing.append(
            f"{i}. text: {it['text']}\nquote: {it['quote']}\nmessage date: {when}\nmessage:\n{content[a:b]}"
        )
    msgs = [{"role": "system", "content": DATE_PROMPT}, {"role": "user", "content": "\n\n".join(listing)}]
    out = parse_json(chat(ledger, *model, msgs, max_tokens=4000, temperature=0.0, purpose="date_check"))
    got = {v["i"]: v for v in out.get("texts") or [] if isinstance(v, dict) and isinstance(v.get("given"), bool)}
    for i, (key, it) in enumerate(bad):
        reply = got.get(i, {})
        if reply.get("given") is True:
            counts["dates_kept"] += 1
            continue
        new = reply.get("text").strip() if isinstance(reply.get("text"), str) else ""
        if not new or _names_a_day(new):
            gold[key].remove(it)
            _to_optional(gold, it, key[:-1], "date the quote does not give")
            counts["dates_dropped"] += 1
        else:
            it["text"] = new
            counts["dates_rewritten"] += 1
    return counts


def keep_agreed_on_empty(gold, n_labellers):
    """On a row planned empty, move to gold.optional every labelled fact or note fewer than `n_labellers` labellers
    named (found_by), so an item stands there only when they agree; support has judged every item still required.
    Returns how many moved, or None when its labelled items carry no found_by (built before the record existed)."""
    labelled = [(key, it) for key in ("facts", "notes") for it in gold[key] if it.get("source") == "labellers"]
    if any("found_by" not in it for _, it in labelled):
        return None
    moved = 0
    for key, it in labelled:
        if len(set(it["found_by"]) - {"renderer", "gap"}) < n_labellers:
            gold[key].remove(it)
            _to_optional(gold, it, key[:-1], "planned empty: not named by every labeller")
            moved += 1
    return moved


def _clipped(it):
    """Whether a quote is too short, or shares no lowercase content word with its text, to carry the text alone."""
    common = content_stems(" ".join(w for w in it["text"].split() if w[:1].islower()))
    return len(it["quote"]) < CLIPPED_QUOTE or not common & content_stems(it["quote"])


def _sentence_around(content, lo, hi, span):
    """The sentences of content[lo:hi] that the span touches, as (quote, span), or None past 240 characters."""
    hits = [m for m in SENTENCE.finditer(content, lo, hi) if m.start() < span[1] and m.end() > span[0]]
    if not hits:
        return None
    start, end = hits[0].start(), hits[-1].end()
    if start == lo and (head := HEADER.match(content[start:end])):
        start += head.end()
    while start < end and content[start].isspace():
        start += 1
    while end > start and content[end - 1].isspace():
        end -= 1
    return (content[start:end], [start, end]) if end - start <= 240 and start <= span[0] and span[1] <= end else None


def _ground_group(ledger, sk, content, marks, items, model, hints):
    listing = "\n\n".join(
        f"[{it['id']}] type: {it.get('kind') or 'note'}"
        + (f" (due {it['due']})" if it.get("due") else "")
        + f"\nsaid by: {it.get('speaker') or sk['owner'] or 'the page'}"
        + f"\nmessage date: {anchor_date(content, it['spans'][0][0], dt.date.fromisoformat(sk['date']))}"
        + f"\nquote: {it['quote']}\nmessage:\n{content[slice(*_message(content, marks, it['spans'][0][0]))]}"
        + f"\ncurrent text: {it['text']}"
        + (f"\nfix: {hints[it['id']]}" if it["id"] in hints else "")
        for it in items
    )
    owner = f"The owner is {sk['owner']}." if sk["owner"] else "This is a web page; it has no owner."
    msgs = [
        {"role": "system", "content": GROUND_PROMPT},
        {
            "role": "user",
            "content": f"A {sk['source_type'].replace('_', ' ')} dated {sk['date']}. {owner}\n\n{listing}",
        },
    ]
    out = parse_json(chat(ledger, *model, msgs, max_tokens=6000, temperature=0.0, purpose="ground"))
    return {str(v.get("id", "")).strip("[]"): v for v in out.get("items") or [] if isinstance(v, dict)}


def _apply_ground(sk, content, marks, it, v, counts):
    """Apply one ground answer to `it` in place; code checks the quote, a change's old value, the keys and a page
    speaker. Returns False when the answer says not to keep the item."""
    if v.get("keep") is False:
        return False
    lo, hi = _message(content, marks, it["spans"][0][0])
    quote = v.get("quote").strip() if isinstance(v.get("quote"), str) else ""
    if quote != it["quote"] and it["quote"] in quote and len(quote) <= 240:
        at = content.find(quote, lo, hi)
        if at >= 0 and at <= it["spans"][0][0] < at + len(quote):
            it["quote"], it["spans"] = quote, [[at, at + len(quote)]]
            counts["quotes_widened"] += 1
    text = v.get("text").strip() if isinstance(v.get("text"), str) else ""
    if text:
        if (old := CHANGE_FROM.search(text)) and not content_stems(old["old"]) <= content_stems(it["quote"]):
            text = text[: old.start()] + " to " + text[old.end() :]
        if text != it["text"]:
            it["text"] = text
            counts["texts_changed"] += 1
        if it.get("keys"):
            it["keys"] = [g for g in it["keys"] if match.keys_present(text, [g])]
    if _clipped(it) and (whole := _sentence_around(content, lo, hi, it["spans"][0])) and whole[0] != it["quote"]:
        it["quote"], it["spans"] = whole[0], [whole[1]]
        counts["quotes_widened_by_code"] += 1
    said = v["said_by"].strip() if isinstance(v.get("said_by"), str) else ""
    page_quote = sk["source_type"] == "web_page" and "kind" in it and said and said in content
    if page_quote and said != it.get("speaker"):
        it["speaker"] = said
        counts["speaker_named"] += 1
    return True


def ground(ledger, sk, content, gold, marks, model=GROUND_MODEL):
    """Write every required item's text from its quote alone, in groups of GROUND_GROUP, one call each; a clipped quote
    is asked to widen to its sentence, and code widens it if the call does not. Code keeps a returned quote only when it
    is an exact substring of the item's message, at most 240 characters, holding the old quote; cuts a change's old value
    the quote does not name; drops keys the new text no longer carries; credits a page quote to the named person it
    gives. A text that still leaves its object unnamed ("sign it") goes back once, then to gold.optional, as does an item
    the call does not keep. An item the call leaves out stands. Returns the counts."""
    counts = dict.fromkeys(
        (
            "grounded",
            "texts_changed",
            "quotes_sent_to_widen",
            "quotes_widened",
            "quotes_widened_by_code",
            "ground_dropped",
            "speaker_named",
            "dangling_retried",
            "dangling_dropped",
        ),
        0,
    )

    def run(pairs, hints, why):
        for k in range(0, len(pairs), GROUND_GROUP):
            group = pairs[k : k + GROUND_GROUP]
            got = _ground_group(ledger, sk, content, marks, [it for _, it in group], model, hints)
            for key, it in group:
                v = got.get(it["id"])
                if not v:
                    continue
                counts["grounded"] += why == "first"
                if not _apply_ground(sk, content, marks, it, v, counts):
                    gold[key].remove(it)
                    _to_optional(gold, it, key[:-1], "ground: not worth keeping")
                    counts["ground_dropped"] += 1

    items = [(key, it) for key in ("facts", "notes") for it in gold[key]]
    widen = {
        it["id"]: "the quote is too short or lacks the text's subject or object: return the whole sentence holding it"
        for _, it in items
        if _clipped(it)
    }
    counts["quotes_sent_to_widen"] = len(widen)
    run(items, widen, "first")
    dangling = [(key, it) for key in ("facts", "notes") for it in gold[key] if DANGLING.search(it["text"])]
    counts["dangling_retried"] = len(dangling)
    if dangling:
        hint = "the text leaves what it acts on unnamed; name it from the message"
        run(dangling, {it["id"]: hint for _, it in dangling}, "dangling")
        for key, it in dangling:
            if it in gold[key] and DANGLING.search(it["text"]):
                gold[key].remove(it)
                _to_optional(gold, it, key[:-1], "ground: text does not read alone")
                counts["dangling_dropped"] += 1
    return counts


def _judge_support(ledger, sk, content, items, model):
    listing = "\n".join(
        f"[{it['id']}] credited to {it.get('speaker', sk['owner'] or 'the page')} | quote: {it['quote']} | text: {it['text']}"
        for it in items
    )
    msgs = [
        {"role": "system", "content": SUPPORT_PROMPT},
        {
            "role": "user",
            "content": f'<source type="{sk["source_type"]}" date="{sk["date"]}" owner="{sk["owner"]}">\n'
            f"{content}\n</source>\n\n{listing}",
        },
    ]
    out = parse_json(chat(ledger, *model, msgs, max_tokens=4000, temperature=0.0, purpose="support"))
    return {str(v["id"]).strip("[]"): v for v in out.get("items") or [] if isinstance(v, dict) and v.get("id")}


def check_support(ledger, sk, content, gold, model):
    """Ask one judge call whether each required item's quote states its text, whether a labeller item is a passing
    detail, and who wrote a quote inside a shown document. A fact a chat participant is credited with in such a document
    goes to its author; an unsupported item, and a passing labeller item, goes to gold.optional. An item the judge
    leaves out stands. Returns the counts."""
    items = [(key, it) for key in ("facts", "notes") for it in gold[key]]
    if not items:
        return {"unsupported": 0, "passing": 0, "document_author": 0}
    got = _judge_support(ledger, sk, content, [it for _, it in items], model)
    marks = checks.headers(content, sk["source_type"], sk["owner"])
    cast = {s for _, s in marks}
    authored = 0
    for key, it in items:
        author = got.get(it["id"], {}).get("author")
        if (
            key == "facts"
            and isinstance(author, str)
            and author.strip()
            and any(checks.speaker_matches(it.get("speaker"), s, sk["owner"]) for s in cast)
            and not checks.speaker_matches(it.get("speaker"), author, sk["owner"])
        ):
            it["speaker"] = author.strip()
            authored += 1
    failing = [(key, it) for key, it in items if got.get(it["id"], {}).get("supported") is False]
    passing = [
        (key, it)
        for key, it in items
        if it.get("source") != "planned"
        and got.get(it["id"], {}).get("supported") is not False
        and got.get(it["id"], {}).get("passing") is True
    ]
    for key, it in passing:
        gold[key].remove(it)
        _to_optional(gold, it, key[:-1], "passing detail")
    for key, it in failing:
        gold[key].remove(it)
        _to_optional(gold, it, key[:-1], "quote does not state the item")
    return {"unsupported": len(failing), "passing": len(passing), "document_author": authored}


class _LedgerClient:
    """memeval's client interface over gen.llm.chat, so the second judge's calls land in the run's ledger."""

    def __init__(self, ledger, provider, model):
        self.ledger, self.provider, self.model = ledger, provider, model

    def complete(self, messages, **params):
        text = chat(
            self.ledger,
            self.provider,
            self.model,
            messages,
            max_tokens=params.get("max_tokens", 4096),
            temperature=0.0,
            purpose="second_judge",
        )
        return {"content": text, "usage": {}}


def second_judge(ledger, content, gold, date, model=SECOND_JUDGE):
    """Held-out rows: ask halo-eval's judge_support_keep, in groups of SECOND_JUDGE_GROUP, about every required item; a
    planned item must be supported, a labeller item supported and worth keeping, else it goes to gold.optional.
    Returns (asked, moved)."""
    client = _LedgerClient(ledger, *model)
    asked = [(key, it) for key in ("facts", "notes") for it in gold[key]]
    moved = 0
    for k in range(0, len(asked), SECOND_JUDGE_GROUP):
        group = asked[k : k + SECOND_JUDGE_GROUP]
        verdicts, _ = judge.judge_support_keep(client, content, [it for _, it in group], date=date)
        for (key, it), verdict in zip(group, verdicts, strict=True):
            planned = it.get("source") == "planned"
            if not verdict or not verdict[0] or (not planned and not verdict[1]):
                gold[key].remove(it)
                _to_optional(gold, it, key[:-1], "second judge: unsupported or not worth keeping")
                moved += 1
    return len(asked), moved


def planned_lost(gold):
    """The planned items that ended in gold.optional, with the step that moved each."""
    return [
        {"text": o["text"], "dropped_by": o.get("dropped_by", "labelling")}
        for o in gold.get("optional", [])
        if o.get("source") == "planned"
    ]


def fold_same_day_notes(sk, gold):
    """Fold the weaker of two required notes due the same day, about the same person (the text's first two words), that
    share NOTE_OVERLAP of the smaller one's content words, into gold.optional with same_as. Returns how many folded."""
    notes = sorted(gold["notes"], key=lambda n: n["spans"][0][0])
    gone = set()
    for k, b in enumerate(notes):
        for a in notes[:k]:
            if a["id"] in gone or b["id"] in gone or not a.get("due") or a.get("due") != b.get("due"):
                continue
            same_subject = fold(a["text"]).split()[:2] == fold(b["text"]).split()[:2]
            if same_subject and _overlap(a["text"], b["text"]) >= NOTE_OVERLAP:
                keep = _prefer(dict(a, type="note"), dict(b, type="note"), sk["owner"])
                drop = b if keep["id"] == a["id"] else a
                gone.add(drop["id"])
                gold["notes"] = [n for n in gold["notes"] if n["id"] != drop["id"]]
                _to_optional(gold, drop, "note", "same-day note", same_as=keep["id"])
    return len(gone)


def drop_undated_page_notes(sk, gold):
    """On a web page, a note is what a reader acts on by a date (registration closes, a price ends, a recall); move an
    undated one to gold.optional. Returns how many moved."""
    if sk["source_type"] != "web_page":
        return 0
    undated = [g for g in gold["notes"] if not g.get("due")]
    for g in undated:
        gold["notes"].remove(g)
        _to_optional(gold, g, "note", "a page note with no date")
    return len(undated)


def drop_idle_notes(gold):
    """Move every note with no due date and a normal stake to gold.optional: a note needs a date or a stake. Runs
    after classify. Returns how many moved."""
    idle = [n for n in gold["notes"] if not n.get("due") and n.get("stake") == "normal"]
    for n in idle:
        gold["notes"].remove(n)
        _to_optional(gold, n, "note", "no date and no stake")
    return len(idle)


def fold_duplicates(sk, gold):
    """Move the weaker of two facts or notes whose content words overlap at least memeval's NEAR_DUPLICATE (Jaccard) to
    gold.optional with same_as naming the one kept. Returns how many moved."""
    items = sorted(
        [dict(it, type=key[:-1]) for key in ("facts", "notes") for it in gold[key]], key=lambda g: g["spans"][0][0]
    )
    words = {it["id"]: content_stems(it["text"]) for it in items}
    gone = {}
    for k, b in enumerate(items):
        for a in items[:k]:
            if a["id"] in gone or b["id"] in gone:
                continue
            wa, wb = words[a["id"]], words[b["id"]]
            if wa and wb and len(wa & wb) / len(wa | wb) >= checks.NEAR_DUPLICATE:
                keep = _prefer(a, b, sk["owner"])
                drop = b if keep is a else a
                gone[drop["id"]] = (drop, keep["id"])
    for drop, keep_id in gone.values():
        key = drop["type"] + "s"
        gold[key] = [g for g in gold[key] if g["id"] != drop["id"]]
        _to_optional(gold, drop, drop["type"], "near duplicate", same_as=keep_id)
    return len(gone)


def apply_judge_checks(ledger, sk, content, gold, model, title):
    """Run the repairs in order and return their counts; `title` is the page title of a web page. Code first (speakers,
    speaker labels in quotes), then the ground pass (every text written from its quote), the relative-time rewrite of
    what ground leaves, the date check, dated plans to notes, the support call and the folds."""
    if author := source_author(sk, title):
        relabelled, moved, dropped = fix_page_speakers(gold, author), 0, 0
    else:
        relabelled, moved, dropped = fix_speakers(sk, content, gold)
    prefixes = strip_speaker_prefix(sk, content, gold)
    grounded = ground(ledger, sk, content, gold, checks.headers(content, sk["source_type"], sk["owner"]))
    rewritten, rt_dropped, converted = rewrite_texts(ledger, sk, content, gold, model)
    dates = check_dates(ledger, sk, content, gold, model)
    made, folded = dated_plans_to_notes(sk, content, gold)
    support = check_support(ledger, sk, content, gold, model)
    return (
        grounded
        | support
        | dates
        | {
            "speaker_prefix_cut": prefixes,
            "dated_plans_made_notes": made,
            "dated_plans_folded": folded,
            "same_day_notes": fold_same_day_notes(sk, gold),
            "speaker_relabelled": relabelled,
            "speaker_moved_to_owner_line": moved,
            "speaker_dropped": dropped,
            "texts_rewritten": rewritten,
            "texts_dropped": rt_dropped,
            "remember_notes_made_facts": converted,
            "near_duplicates": fold_duplicates(sk, gold),
        }
    )
