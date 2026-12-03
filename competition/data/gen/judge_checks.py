"""Make gold pass halo-eval's gold-free checks (memeval.checks): each fact's speaker is the author of the line holding
its quote, no text uses a relative time word, and no two items say the same thing."""

import datetime as dt
import re
import sys
from pathlib import Path

from .dates import anchor_date
from .label import _prefer
from .llm import chat, parse_json
from .plan import REMEMBER_REQUEST

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))  # memeval: halo-eval's package, stdlib only
from memeval import checks, judge  # noqa: E402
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
    gold.setdefault("optional", []).append(
        {k: it[k] for k in ("text", "quote", "spans")}
        | {"type": kind, "source": it.get("source", "labellers"), "dropped_by": why}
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
                it["quote"] = it["quote"][m.end() :]
                it["spans"] = [[it["spans"][0][0] + m.end(), it["spans"][0][1]]] + it["spans"][1:]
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


def _best_sentence(content, marks, it):
    """The sentence of the message holding the item's quote with the most of its key phrases, then the most of its
    text's content words, as (quote, span); None when it is the quote already or shares nothing."""
    pos = it["spans"][0][0]
    bounds = [p for p, _ in marks] + [len(content)]
    start = max((p for p in bounds[:-1] if p <= pos), default=0)
    end = min((p for p in bounds if p > pos), default=len(content))
    keys = [k.split("|")[0].strip().lower() for k in it.get("keys") or [] if k.strip()]
    want = content_stems(it["text"])
    best, best_score = None, (0, 0)
    for m in SENTENCE.finditer(content, start, end):
        quote = HEADER.sub("", m[0]).strip() if m.start() == start else m[0].strip()
        if not quote or len(quote) > 240 or quote == it["quote"]:
            continue
        score = (sum(k in quote.lower() for k in keys), len(want & content_stems(quote)))
        if score > best_score:
            begin = content.index(quote, m.start())
            best, best_score = (quote, [begin, begin + len(quote)]), score
    return best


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
    goes to its author. An unsupported planned item moves to the best sentence of its own message if a second call
    accepts it; every other unsupported item, and every passing labeller item, goes to gold.optional. An item the judge
    leaves out stands. Returns the counts."""
    items = [(key, it) for key in ("facts", "notes") for it in gold[key]]
    if not items:
        return {"unsupported": 0, "requoted": 0, "support_dropped": 0, "passing": 0, "document_author": 0}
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
    retry = []
    for key, it in failing:
        found = _best_sentence(content, marks, it) if it.get("source") == "planned" else None
        if found:
            retry.append((key, it, found))
        else:
            gold[key].remove(it)
            _to_optional(gold, it, key[:-1], "quote does not state the item")
    requoted = 0
    if retry:
        moved = [dict(it, quote=q, spans=[span]) for _, it, (q, span) in retry]
        again = _judge_support(ledger, sk, content, moved, model)
        for key, it, (q, span) in retry:
            if again.get(it["id"], {}).get("supported") is True:
                it["quote"], it["spans"] = q, [span]
                requoted += 1
            else:
                gold[key].remove(it)
                _to_optional(gold, it, key[:-1], "quote does not state the item")
    return {
        "unsupported": len(failing),
        "requoted": requoted,
        "support_dropped": len(failing) - requoted,
        "passing": len(passing),
        "document_author": authored,
    }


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


def second_judge(ledger, content, gold, model=SECOND_JUDGE):
    """Held-out rows: ask halo-eval's judge_support_keep, in groups of SECOND_JUDGE_GROUP, about every required item the
    labellers added; one it does not call both supported and worth keeping goes to gold.optional. Planned items are
    not asked. Returns (asked, moved)."""
    client = _LedgerClient(ledger, *model)
    asked = [(key, it) for key in ("facts", "notes") for it in gold[key] if it.get("source") != "planned"]
    moved = 0
    for k in range(0, len(asked), SECOND_JUDGE_GROUP):
        group = asked[k : k + SECOND_JUDGE_GROUP]
        verdicts, _ = judge.judge_support_keep(client, content, [it for _, it in group])
        for (key, it), verdict in zip(group, verdicts, strict=True):
            if verdict != (True, True):
                gold[key].remove(it)
                _to_optional(gold, it, key[:-1], "second judge: unsupported or not worth keeping")
                moved += 1
    return len(asked), moved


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
    speaker labels in quotes), then the text rewrite, dated plans to notes, the support call and the folds."""
    if author := source_author(sk, title):
        relabelled, moved, dropped = fix_page_speakers(gold, author), 0, 0
    else:
        relabelled, moved, dropped = fix_speakers(sk, content, gold)
    prefixes = strip_speaker_prefix(sk, content, gold)
    rewritten, rt_dropped, converted = rewrite_texts(ledger, sk, content, gold, model)
    made, folded = dated_plans_to_notes(sk, content, gold)
    support = check_support(ledger, sk, content, gold, model)
    return support | {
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
