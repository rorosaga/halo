"""Gold-free checks on a reply's items: a fact's speaker against the owner of the quoted line, owner facts and notes
taken from a page or pasted text, relative-time words in text, and near-duplicate items. They are reported beside the
score and never change it."""

import bisect
import re

from memeval.match import content_stems, fold, names_match

# Message headers of the rendering styles (halo-data gen/render.py and memeval's own items); group s names the
# speaker, group n a tool's name in an AI-chat JSON export.
_HEADERS = (
    re.compile(r"^\d{2}/\d{2}/\d{4}, \d{2}:\d{2} - (?P<s>[^:\n]{1,40}):[ \t]", re.M),
    re.compile(r"^\[\d{2}:\d{2}\] (?P<s>[^:\n]{1,40}):[ \t]", re.M),
    re.compile(r"^(?P<s>[^\n]{1,40}?)  \w{3} \d{2} \w{3}, \d{2}:\d{2}$", re.M),
    re.compile(r"^From: (?P<s>[^<\n]{1,40}?) <[^>\n]*>\nDate: [^\n]*\nSubject: ", re.M),
    re.compile(r'"from": "(?P<s>[^"\\]{1,40})"'),
    re.compile(r'"role": "(?P<s>user|assistant|tool)",(?:\s*"name": "(?P<n>[^"\\]*)")?'),
    re.compile(r"^## (?P<s>[^\n]{1,40})$", re.M),
    re.compile(r"^\[(?P<s>[^\]\n]{1,40})\]$", re.M),
)
# A bare "Name: " line start, which a message body can also produce ("Note: ..."): trusted only for a known name or
# a name that opens two or more lines.
_PLAIN_HEADER = re.compile(r"^(?P<s>[^\W\d][^:\n]{0,39}):[ \t]", re.M)
_NOT_SPEAKERS = frozenset({"from", "to", "date", "subject", "cc", "re", "note", "ps", "update", "edit", "source"})
_TOOL_LABEL = re.compile(r"^(?:tool result \((?P<a>[^)]*)\)|tool:(?P<b>.+))$", re.I)

# Where a chat message starts quoting someone else's text: a pasted or forwarded email, a quoted block. Matched at a
# line start or after a JSON-escaped newline; the message's own header lines are skipped first.
_PASTE_MARK = re.compile(
    r"(?:^|\\n)(?:From: |Subject: |-{2,} ?(?:Forwarded|Original) [Mm]essage|Begin forwarded message|> )", re.M
)
# The sender line of a pasted or shown email ("From: Name" or "From: Name <address>"), JSON-escaped newlines too.
SENDER = re.compile(r"(?:^|\\n)[ \t]*From:[ \t]*(?P<s>[^<\n\\]{2,60}?)[ \t]*(?:<[^>\n]*>)?[ \t]*(?=\\n|$)", re.M)
_OWNER_WORDS = frozenset({"user", "the user", "owner", "the owner", "me", "reader", "the reader"})

RELATIVE_TIME = re.compile(
    r"\b(?:currently|now|nowadays|soon|recently|lately|today|tonight|tomorrow|yesterday|upcoming"
    r"|(?:this|next|last|coming) (?:week|weekend|month|year|morning|afternoon|evening|night"
    r"|monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
    r"|in (?:a|an|one|two|three|four|a few|a couple of|\d+) (?:days?|weeks?|months?|years?)"
    r"|(?:a|an|one|two|three|four|a few|a couple of|\d+) (?:days?|weeks?|months?|years?) ago)\b",
    re.I,
)
# Two items whose content words overlap this much (Jaccard) say the same thing twice.
NEAR_DUPLICATE = 0.8


def _canonical(name: str, owner: str) -> str:
    """A header's speaker in gold's terms: the owner for the user, "assistant", "tool:<name>", else the name."""
    low = name.strip().lower()
    if owner and (low in ("user", "me", "owner") or fold(name) in (fold(owner), fold(owner).split()[0])):
        return owner
    if low in ("assistant", "ai"):
        return "assistant"
    if m := _TOOL_LABEL.match(name.strip()):
        return "tool:" + (m["a"] or m["b"]).strip()
    return name.strip()


def _field_lines(content: str, plain: list[tuple[int, str]], counts: dict[str, int]) -> set[int]:
    """Positions of bare "Label: " lines inside a document's field block: a run of such lines on consecutive lines
    that holds a label heading no other line ("Client:", "Delivery date:"), as a pasted schedule or form does."""
    runs, run = [], []
    for pos, s in plain:
        if run and content.rfind("\n", 0, pos - 1) + 1 != run[-1][0]:
            runs.append(run)
            run = []
        run.append((pos, s))
    runs.append(run)
    return {pos for run in runs if len(run) > 1 and any(counts[s] == 1 for _, s in run) for pos, _ in run}


def headers(content: str, kind: str, owner: str = "") -> list[tuple[int, str]]:
    """(position, speaker) of every message header in a chat, in order; empty for a web page. A bare "Name: " line
    counts for a known name, or in a human chat for a name heading two or more lines outside a document's fields."""
    if kind == "web_page":
        return []
    found = {}
    for pattern in _HEADERS:
        for m in pattern.finditer(content):
            tool = m.groupdict().get("n")
            found[m.start()] = f"tool:{tool}" if m["s"] == "tool" and tool else m["s"]
    plain = [(m.start(), m["s"].strip()) for m in _PLAIN_HEADER.finditer(content)]
    known = {"user", "assistant", fold(owner), *fold(owner).split()[:1]}
    counts: dict[str, int] = {}
    for _, s in plain:
        counts[s] = counts.get(s, 0) + 1
    fields = _field_lines(content, plain, counts)
    talks = {s for pos, s in plain if pos not in fields}
    for pos, s in plain:
        if pos in found or fold(s) in _NOT_SPEAKERS:
            continue
        if fold(s) in known or _TOOL_LABEL.match(s) or (kind == "human_chat" and counts[s] >= 2 and s in talks):
            found[pos] = s
    return [(pos, _canonical(s, owner)) for pos, s in sorted(found.items())]


def line_owner(marks: list[tuple[int, str]], pos: int) -> str | None:
    """The speaker of the message holding ``pos``: the last header at or before it."""
    i = bisect.bisect_right([p for p, _ in marks], pos) - 1
    return marks[i][1] if i >= 0 else None


def document_author(content: str, marks: list[tuple[int, str]], pos: int) -> str | None:
    """The sender named on the last From: line between the start of the message holding ``pos`` and ``pos``: the
    author of a pasted or shown email; None when the message holds none."""
    i = bisect.bisect_right([p for p, _ in marks], pos) - 1
    found = list(SENDER.finditer(content, marks[i][0] if i >= 0 else 0, pos))
    return found[-1]["s"].strip() if found else None


def speaker_matches(pred_speaker: str | None, speaker: str, owner: str) -> bool:
    """Whether a fact's speaker names the line's owner (the owner may be written as user or by name)."""
    aliases = ["user", "owner", "me"] if owner and fold(speaker) == fold(owner) else []
    if speaker.startswith("tool:"):
        return fold(pred_speaker or "").startswith("tool")
    return names_match(pred_speaker, {"speaker": speaker, "speaker_aliases": aliases})


def pasted_text(content: str, marks: list[tuple[int, str]], pos: int) -> str | None:
    """The pasted part of the message holding ``pos`` when ``pos`` lies in it: from the first blank line of the
    message's body, or a paste marker, to the message's end; None when ``pos`` is in the message's own text."""
    i = bisect.bisect_right([p for p, _ in marks], pos) - 1
    if i < 0:
        return None
    start, end = marks[i][0], marks[i + 1][0] if i + 1 < len(marks) else len(content)
    body = start
    if content.startswith("From: ", start):  # an email's own header block ends at its first blank line
        body = content.find("\n\n", start, end) + 2
        if body == 1:
            return None
    cuts = [content.find(gap, body, end) for gap in ("\n\n", "\\n\\n")]
    if m := _PASTE_MARK.search(content, body + 1, end):
        cuts.append(m.start())
    cut = min((c for c in cuts if c != -1), default=-1)
    return content[cut:end] if cut != -1 and cut < pos else None


def speaker_line(item: dict, preds: list[dict]) -> tuple[int, int]:
    """(agree, checked) over predicted facts whose quote sits in a chat message with a known speaker; a quote inside a
    pasted or shown email belongs to the sender on its From: line. A quote in other pasted text (a schedule, a
    listing) may be credited to the one who pasted it or to an author that text names, other than the chat's own
    speakers; crediting another speaker of the chat counts as a disagreement. A fact credited to a name outside the
    chat and other than these is not checked: it may be a page's author."""
    owner = item.get("owner", "")
    marks = headers(item["input"], item["kind"], owner)
    cast = {s for _, s in marks}
    agree = checked = 0
    for p in preds:
        if p["_type"] != "fact" or not p["spans"] or not marks:
            continue
        pos = p["spans"][0][0]
        speaker = line_owner(marks, pos)
        if speaker is None:
            continue
        author = document_author(item["input"], marks, pos)
        pasted = None if author or speaker.startswith("tool:") else pasted_text(item["input"], marks, pos)
        said = p.get("speaker")
        if pasted is not None:
            named = fold(said or "")
            in_cast = any(named == fold(s) or (s == owner and named in _OWNER_WORDS) for s in cast)
            if speaker_matches(said, speaker, owner) or (
                named and not in_cast and f" {named} " in f" {fold(pasted)} "
            ):
                agree, checked = agree + 1, checked + 1
            elif in_cast:
                checked += 1
            continue
        speaker = author or speaker
        if speaker_matches(said, speaker, owner):
            agree, checked = agree + 1, checked + 1
        elif any(speaker_matches(said, other, owner) for other in cast):
            checked += 1
    return agree, checked


def third_party_text(content: str, kind: str, marks: list[tuple[int, str]]) -> list[tuple[int, int]]:
    """Character ranges of text the owner did not write: all of a web page; in a chat, tool results and the part of
    a message from a paste marker (a forwarded email's headers, a quoted block) to the message's end."""
    if kind == "web_page":
        return [(0, len(content))]
    ranges = []
    for i, (pos, speaker) in enumerate(marks):
        end = marks[i + 1][0] if i + 1 < len(marks) else len(content)
        if speaker.startswith("tool:"):
            ranges.append((pos, end))
            continue
        body = content.find("\n\n", pos, end) if content.startswith("From: ", pos) else content.find("\n", pos, end)
        if body != -1 and (m := _PASTE_MARK.search(content, body + 1, end)):
            ranges.append((m.start(), end))
    return ranges


def owner_credited(speaker: str | None, owner: str) -> bool:
    """Whether a fact's speaker names the owner, by name or as the user."""
    if fold(speaker or "") in _OWNER_WORDS:
        return True
    return bool(owner) and names_match(speaker, {"speaker": owner})


def page_items(item: dict, preds: list[dict]) -> tuple[int, int]:
    """(facts credited to the owner, notes) among predictions quoting a web page, tool result or pasted document.
    Data there may yield notes (a booking, a deadline); a fact credited to the owner is a fault unless the owner wrote
    that text: a page whose ``source_author`` is the owner, or an email the owner sent."""
    owner = item.get("owner", "")
    marks = headers(item["input"], item["kind"], owner)
    ranges = third_party_text(item["input"], item["kind"], marks)
    own_page = item["kind"] == "web_page" and owner_credited(item.get("source_author"), owner)
    facts = notes = 0
    for p in preds:
        if not p["spans"] or not any(a <= p["spans"][0][0] < b for a, b in ranges):
            continue
        if p["_type"] == "note":
            notes += 1
        elif owner_credited(p.get("speaker"), owner) and not own_page:
            facts += not owner_credited(document_author(item["input"], marks, p["spans"][0][0]), owner)
    return facts, notes


def relative_time(texts: list[str]) -> int:
    """How many texts use a relative time word ("currently", "soon", "next week") instead of a date."""
    return sum(bool(RELATIVE_TIME.search(t or "")) for t in texts)


def near_duplicates(texts: list[str]) -> int:
    """How many texts repeat an earlier one's content words, plurals folded (Jaccard at least ``NEAR_DUPLICATE``)."""
    seen, dup = [], 0
    for t in texts:
        words = content_stems(t or "")
        if words and any(len(words & w) / len(words | w) >= NEAR_DUPLICATE for w in seen):
            dup += 1
        seen.append(words)
    return dup
