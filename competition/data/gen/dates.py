"""Code-computed due dates: find the anchor date of a span and resolve the date expression in a quote against it."""

import datetime as dt
import re

MONTHS = [
    "january",
    "february",
    "march",
    "april",
    "may",
    "june",
    "july",
    "august",
    "september",
    "october",
    "november",
    "december",
]
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
# Weekday names of the other languages renderers write chats in, Monday first.
WEEKDAY_NAMES = [
    WEEKDAYS,
    ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"],
    ["lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"],
    ["montag", "dienstag", "mittwoch", "donnerstag", "freitag", "samstag", "sonntag"],
    ["lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica"],
]
_WEEKDAY = {name: i for names in WEEKDAY_NAMES for i, name in enumerate(names)}
# "next Friday" is read as two different dates, so a quote saying it names no date.
_NEXT = re.compile(r"\bnext \w+|\w+ prochain\b|\bpróximo \w+|\bnächsten \w+|\w+ prossimo\b")
_MON = {m[:3]: i + 1 for i, m in enumerate(MONTHS)}
_MONTH_RE = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b"
_ORD = r"(\d{1,2})(?:st|nd|rd|th)?"
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10}

# Message timestamps of the rendering styles that carry a date (gen/render.py), newest match before a span wins.
_ANCHORS = [
    (re.compile(r"(\d{2})/(\d{2})/(\d{4}), \d{2}:\d{2} - "), lambda m, y: dt.date(int(m[3]), int(m[2]), int(m[1]))),
    (re.compile(r'"date": "(\d{4})-(\d{2})-(\d{2})T'), lambda m, y: dt.date(int(m[1]), int(m[2]), int(m[3]))),
    (
        re.compile(r"Date: \w{3}, (\d{2}) (\w{3}) (\d{4}) "),
        lambda m, y: dt.date(int(m[3]), _MON[m[2].lower()], int(m[1])),
    ),
    (re.compile(r"  \w{3} (\d{2}) (\w{3}), \d{2}:\d{2}\n"), lambda m, y: dt.date(y, _MON[m[2].lower()], int(m[1]))),
]


def anchor_date(content, pos, source_date):
    """The timestamp of the message holding `pos`, else the source date."""
    best, best_end = None, -1
    for pattern, make in _ANCHORS:
        for m in pattern.finditer(content, 0, pos):
            if m.end() > best_end:
                try:
                    best, best_end = make(m, source_date.year), m.end()
                except (ValueError, KeyError):
                    continue
    if best and best > source_date:  # a year-less stamp read in the wrong year
        best = best.replace(year=best.year - 1)
    return best or source_date


def _next_on_or_after(anchor, month, day):
    for year in (anchor.year, anchor.year + 1):
        try:
            d = dt.date(year, month, day)
        except ValueError:
            return None
        if d >= anchor:
            return d
    return None


# A weekday used as a schedule ("every Tuesday", "Tuesday evenings", "los martes") names no single day.
_SCHEDULE_BEFORE = re.compile(r"\b(every|each|most|alternate|other|cada|todos los|los|tous les|jeden|ogni)\s+$")
_SCHEDULE_AFTER = re.compile(r"\s+(mornings|afternoons|evenings|nights|lunchtimes|sessions|classes|shifts)\b")


def resolve(quote, anchor):
    """The one date `quote` names relative to `anchor`, or None when it names none or several."""
    q = quote.lower()
    found = set()
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", q):
        found.add(dt.date(int(m[1]), int(m[2]), int(m[3])))
    for m in re.finditer(rf"\b{_ORD} (?:of )?{_MONTH_RE}(?:,? (\d{{4}}))?", q):
        month, day = _MON[m[2][:3]], int(m[1])
        d = dt.date(int(m[3]), month, day) if m[3] else _next_on_or_after(anchor, month, day)
        found.add(d)
    for m in re.finditer(rf"\b{_MONTH_RE} {_ORD}\b(?:,? (\d{{4}}))?", q):
        month, day = _MON[m[1][:3]], int(m[2])
        d = dt.date(int(m[3]), month, day) if m[3] else _next_on_or_after(anchor, month, day)
        found.add(d)
    if re.search(r"\btomorrow\b", q):
        found.add(anchor + dt.timedelta(days=1))
    if re.search(r"\bdemain\b", q):
        found.add(anchor + dt.timedelta(days=1))
    if re.search(r"(?<!from )\b(today|tonight|aujourd'hui|ce soir|hoy|heute)\b", q):
        found.add(anchor)
    m = re.search(
        r"\b(?:in|within) (?:exactly )?(\d+|" + "|".join(_NUMBERS) + r") (day|week)s?\b|\b(two) weeks from today\b", q
    )
    if m:
        n = _NUMBERS.get(m[1] or m[3]) or int(m[1] or 0)
        found.add(anchor + dt.timedelta(days=n * (7 if (m[2] or "week") == "week" else 1)))
    if re.search(r"\bend of (the|this) month\b", q):
        nxt = dt.date(anchor.year + anchor.month // 12, anchor.month % 12 + 1, 1)
        found.add(nxt - dt.timedelta(days=1))
    m = re.search(r"\bon the " + _ORD + r"\b", q)
    if m and not re.search(r"\bon the " + _ORD + r" (?:of )?" + _MONTH_RE, q):
        day = int(m[1])
        for k in range(2):
            month, year = (anchor.month + k - 1) % 12 + 1, anchor.year + (anchor.month + k - 1) // 12
            try:
                d = dt.date(year, month, day)
            except ValueError:
                continue
            if d >= anchor:
                found.add(d)
                break
    for m in re.finditer(r"\b(" + "|".join(_WEEKDAY) + r")\b(?!,? (?:the )?\d)", q):
        if any(m[1] in n[0] for n in _NEXT.finditer(q)) or _SCHEDULE_BEFORE.search(q[: m.start()]):
            continue
        if _SCHEDULE_AFTER.match(q[m.end() :]):  # "Tuesday evenings": a weekly slot, not a day
            continue
        ahead = (_WEEKDAY[m[1]] - anchor.weekday()) % 7 or 7  # said on that weekday: the one a week later
        found.add(anchor + dt.timedelta(days=ahead))
    found.discard(None)
    if len(found) != 1:
        return None
    return found.pop()
