"""Make gold pass halo-eval's gold-free checks (memeval.checks): each fact's speaker is the author of the line holding
its quote, no text uses a relative time word, and no two items say the same thing."""

import re
import sys
from pathlib import Path

from .label import _prefer
from .llm import chat, parse_json

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))  # memeval: halo-eval's package, stdlib only
from memeval import checks  # noqa: E402
from memeval.match import content_stems  # noqa: E402

REWRITE_PROMPT = """Each numbered memory below was written from a source dated {date}. Rewrite each so it uses no relative time word ("currently", "now", "soon", "recently", "today", "tomorrow", "next week", "last month", "in two weeks", "three days ago" and the like): give the absolute date or month and year it means, counted from the source date, or drop the word when it adds nothing ("currently works at" becomes "works at"). Change nothing else: keep every name, place, number and date.
Return JSON only: {{"texts": [{{"i": 0, "text": "..."}}]}}"""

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


def fix_relative_time(ledger, sk, gold, model):
    """Rewrite every fact and note text holding a relative time word in one call that sees the row date; one still
    holding one goes to gold.optional. Returns (rewritten, dropped)."""
    bad = [(key, it) for key in ("facts", "notes") for it in gold[key] if checks.relative_time([it["text"]])]
    if not bad:
        return 0, 0
    listing = "\n".join(f"{i}. {it['text']}" for i, (_, it) in enumerate(bad))
    msgs = [
        {"role": "system", "content": REWRITE_PROMPT.format(date=sk["date"])},
        {"role": "user", "content": listing},
    ]
    out = parse_json(chat(ledger, *model, msgs, max_tokens=2000, temperature=0.0, purpose="relative_time"))
    got = {v["i"]: v["text"] for v in out.get("texts") or [] if isinstance(v, dict) and isinstance(v.get("text"), str)}
    rewritten = dropped = 0
    for i, (key, it) in enumerate(bad):
        new = got.get(i, "").strip()
        if new and not checks.relative_time([new]):
            it["text"] = new
            rewritten += 1
        else:
            gold[key].remove(it)
            _to_optional(gold, it, key[:-1], "relative time word")
            dropped += 1
    return rewritten, dropped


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


def apply_judge_checks(ledger, sk, content, gold, model):
    """Run the three repairs in order and return their counts."""
    relabelled, moved, dropped = fix_speakers(sk, content, gold)
    rewritten, rt_dropped = fix_relative_time(ledger, sk, gold, model)
    return {
        "speaker_relabelled": relabelled,
        "speaker_moved_to_owner_line": moved,
        "speaker_dropped": dropped,
        "relative_time_rewritten": rewritten,
        "relative_time_dropped": rt_dropped,
        "near_duplicates": fold_duplicates(sk, gold),
    }
