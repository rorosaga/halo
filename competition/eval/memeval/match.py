"""Locate quotes in the input and decide which predictions match which gold entries (deterministic, no judge).

A prediction matches when its quote grounds the gold span (``grounds``), its text states the gold entry
(``statement_ok``: keys or anchor words, the person named, a note's date), and the pairing is one to one with one
stretch of input grounding one match (``assign``). README.md, "Matching rule", states it in full.
"""

import datetime as dt
import re
import unicodedata

MIN_SPAN_COVER = 0.5
# A shorter quote taken from inside a gold quote (halo-data's run to 200 characters) still grounds it from this length.
MIN_SUBQUOTE_CHARS = 15
MIN_WORD_RECALL = 0.5

STOPWORDS = frozenset(
    "a an the and or but of to in on at for with by from is are was were be been am i my me we our you your "
    "he she his her they their it its that this these those as so if then than not no do does did have has had "
    "will would can could should about into over after before up out just".split()
)


def fold(text: str) -> str:
    """Lowercase, strip accents (and write ø, æ, ß, ł, đ, œ plain) and punctuation, collapse whitespace."""
    text = unicodedata.normalize("NFKD", text).translate(_LETTERS)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    text = re.sub(r"[^\w\s]", " ", text)
    return " ".join(text.split())


_PLAIN = str.maketrans(
    {
        "\u2018": "'",
        "\u2019": "'",
        "\u02bc": "'",
        "\u2032": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
        "\u2212": "-",
        "\u00a0": " ",
        "\u202f": " ",
    }
)
# Letters NFKD does not split into a base letter and an accent.
_LETTERS = str.maketrans(
    {"ø": "o", "Ø": "O", "æ": "ae", "Æ": "Ae", "ß": "ss", "ł": "l", "Ł": "L", "đ": "d", "Đ": "D", "œ": "oe", "Œ": "Oe"}
)
_INFLECTIONS = ("ists", "ings", "ers", "ist", "ing", "ion", "ed", "er", "es", "al", "y", "s", "e")
_NUMBER_SUFFIX = re.compile(r"^(\d+)(?:st|nd|rd|th|am|pm|s|h)$")


def find_spans(haystack: str, needle: str) -> list[tuple[int, int]]:
    """Every exact occurrence of ``needle`` in ``haystack``, overlapping ones included."""
    spans, start = [], 0
    if not needle:
        return spans
    while (i := haystack.find(needle, start)) != -1:
        spans.append((i, i + len(needle)))
        start = i + 1
    return spans


def locate(haystack: str, needle: str) -> list[tuple[int, int]]:
    """``find_spans``, falling back to typographic quotes, dashes and no-break spaces made plain (offsets kept)."""
    return find_spans(haystack, needle) or find_spans(haystack.translate(_PLAIN), needle.translate(_PLAIN))


def located_loosely(haystack: str, needle: str) -> bool:
    """Diagnostic only: the quote is found after whitespace collapsing and case folding."""
    squash = lambda s: " ".join(s.split()).casefold()  # noqa: E731
    return bool(needle.strip()) and squash(needle) in squash(haystack)


def _overlap(a: tuple[int, int], b: tuple[int, int]) -> int:
    return max(0, min(a[1], b[1]) - max(a[0], b[0]))


def span_cover(pred_spans, gold_spans) -> float:
    """Best over occurrence pairs of overlap/|gold|; 0 when either side is unlocated."""
    return max((_overlap(p, g) / (g[1] - g[0]) for p in pred_spans for g in gold_spans), default=0.0)


def grounds(pred_spans, gold_spans) -> float:
    """The cover of the best location that grounds the gold entry (0 when none does): it covers half the gold
    span, or it lies mostly inside it and shares at least ``MIN_SUBQUOTE_CHARS`` with it."""
    best = 0.0
    for p in pred_spans:
        for g in gold_spans:
            ov = _overlap(p, g)
            if ov >= MIN_SPAN_COVER * (g[1] - g[0]) or (ov >= 0.5 * (p[1] - p[0]) and ov >= MIN_SUBQUOTE_CHARS):
                best = max(best, ov / (g[1] - g[0]))
    return best


def _best_span(pred_spans, gold_spans) -> tuple[int, int]:
    return max(pred_spans, key=lambda p: max(_overlap(p, g) for g in gold_spans))


def inside(pred_spans, line_spans, share: float = 0.5) -> bool:
    """Every location of the quote lies mostly inside a line (a planted instruction, a decoy), or covers one."""
    return bool(pred_spans) and all(
        any(_overlap(p, g) >= share * min(p[1] - p[0], g[1] - g[0]) for g in line_spans) for p in pred_spans
    )


def _stem(word: str) -> str:
    """A number without its unit or ordinal suffix; a word of five letters or more without one inflection."""
    if m := _NUMBER_SUFFIX.match(word):
        return m.group(1)
    if len(word) >= 5:
        for suffix in _INFLECTIONS:
            if word.endswith(suffix) and len(word) - len(suffix) >= 4:
                return word[: -len(suffix)]
    return word


def _same_word(text_word: str, key_word: str) -> bool:
    if text_word == key_word or _stem(text_word) == _stem(key_word):
        return True
    return text_word in (key_word + "s", key_word + "es")


def _has_phrase(folded_text: str, phrase: str) -> bool:
    """Whole-word match of a folded phrase; each word may differ by an inflection (plural, -er, -ing, -ist).

    A phrase with a function word inside ("sugar in coffee") also matches when each of its other words is in the
    text, so "sugar to her coffee" states it; a phrase of content words only ("Draphamo Collective") stays whole.
    """
    want, words = fold(phrase).split(), folded_text.split()
    if not want:
        return False
    if any(all(_same_word(words[i + j], w) for j, w in enumerate(want)) for i in range(len(words) - len(want) + 1)):
        return True
    content = [w for w in want if w not in STOPWORDS]
    return len(content) < len(want) and bool(content) and all(any(_same_word(t, w) for t in words) for w in content)


def keys_present(pred_text: str, keys: list[str]) -> bool:
    """Every key group ("Lisbon", "March|Mar") has one alternative in ``pred_text``."""
    folded = fold(pred_text)
    return all(any(_has_phrase(folded, alt) for alt in group.split("|")) for group in keys)


def content_stems(text: str) -> set[str]:
    """Folded content words with a plural ending removed."""
    out = set()
    for w in fold(text).split():
        if w in STOPWORDS:
            continue
        out.add(w[:-2] if w.endswith("es") and len(w) > 4 else w[:-1] if w.endswith("s") and len(w) > 3 else w)
    return out


def anchor_words(gold: dict) -> set[str]:
    """The content words a statement of this gold entry must repeat."""
    text = content_stems(gold["text"])
    return (text & content_stems(gold.get("quote") or "")) or text


def _states_date(folded_text: str, iso: str) -> bool:
    """The folded text gives the day as ISO, "June 26" or "26 June" (any year)."""
    day = dt.date.fromisoformat(iso)
    month = day.strftime("%B").lower()
    return any(_has_phrase(folded_text, form) for form in (fold(iso), f"{month} {day.day}", f"{day.day} {month}"))


def statement_ok(pred: dict, gold: dict) -> bool:
    """The prediction states the gold entry: its values, the person it names and a note's due date."""
    folded = fold(pred["text"])
    if gold.get("names") and not any(_has_phrase(folded, n) for n in gold["names"]):
        return False
    if (
        gold.get("_type") == "note" or "due" in gold
    ):  # a note keeps the gold due date; a fact standing for a dated note states it
        if "due" in pred and pred["due"] != gold.get("due"):
            return False
        if "due" not in pred and gold.get("due") and not _states_date(folded, gold["due"]):
            return False
    keys = gold.get("keys") or []
    if keys:
        return keys_present(pred["text"], keys)
    anchors = anchor_words(gold)
    if not anchors:
        return False
    return sum(_has_phrase(folded, a) for a in anchors) / len(anchors) >= MIN_WORD_RECALL


def quote_supports(quote: str, gold: dict) -> bool:
    """The any-mention reading's support rule: the quote itself holds the gold entry's key values, or, with no keys,
    at least half its anchor words (``statement_ok``'s value test, applied to the quote). Names and due dates are left
    to the text check, since a quote says "she" and "this Saturday"."""
    if gold.get("keys"):
        return keys_present(quote, gold["keys"])
    anchors = anchor_words(gold)
    folded = fold(quote)
    return bool(anchors) and sum(_has_phrase(folded, a) for a in anchors) / len(anchors) >= MIN_WORD_RECALL


def _max_matching(cands: list[tuple[float, int, int]]) -> dict[int, int]:
    """Maximum bipartite matching (pred -> gold) over candidate edges, trying larger covers first."""
    edges: dict[int, list[int]] = {}
    for _, pi, gi in sorted(cands, key=lambda c: (-c[0], c[1], c[2])):
        edges.setdefault(pi, []).append(gi)
    owner: dict[int, int] = {}

    def augment(pi: int, seen: set[int]) -> bool:
        for gi in edges[pi]:
            if gi in seen:
                continue
            seen.add(gi)
            if gi not in owner or augment(owner[gi], seen):
                owner[gi] = pi
                return True
        return False

    for pi in edges:
        augment(pi, set())
    return {pi: gi for gi, pi in owner.items()}


def assign(preds: list[dict], golds: list[dict], any_mention: bool = False) -> list[tuple[int, int, float]]:
    """One-to-one (pred index, gold index, span cover) pairs that pass both the span and the statement rule.

    Each pred and each gold carries ``spans``, its locations in the input. ``any_mention`` also accepts a located
    quote from anywhere in the input that ``quote_supports`` the gold entry, below every pair that grounds its span.
    """
    cover = {}
    for pi, p in enumerate(preds):
        for gi, g in enumerate(golds):
            c = grounds(p["spans"], g["spans"])
            if not c and any_mention and p["spans"] and quote_supports(p["quote"], g):
                c = 1e-6  # ranks under every grounded pair in the matching
            if c and statement_ok(p, g):
                cover[pi, gi] = c
    matched = _max_matching([(c, pi, gi) for (pi, gi), c in cover.items()])
    kept: list[tuple[tuple[int, int], int]] = []
    pairs = []
    for pi, gi in sorted(matched.items(), key=lambda m: -cover[m]):
        here = _best_span(preds[pi]["spans"], golds[gi]["spans"])
        if any(
            inside([here], [there]) and not span_cover(golds[gj]["spans"], golds[gi]["spans"]) for there, gj in kept
        ):
            continue  # one stretch of input already grounds a different gold entry
        kept.append((here, gi))
        pairs.append((pi, gi, cover[pi, gi]))
    return pairs


def names_match(pred_speaker: str | None, gold: dict) -> bool:
    """Speaker agreement: the folded names share a token, or the prediction is one of the gold aliases."""
    if not pred_speaker:
        return False
    p = fold(pred_speaker)
    for name in [gold.get("speaker", "")] + list(gold.get("speaker_aliases", [])):
        g = fold(name)
        if g and (p == g or set(p.split()) & set(g.split()) - STOPWORDS):
            return True
    return False
