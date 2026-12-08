"""A stand-in for Cicada's conversation tools, so the Ask loop can run over a public or synthetic bank.

Cicada's loop (see gen/cicada_share/) gives a model five tools. Two of them read the stored conversations and are
simulated here over a bank of dated conversations:

- cicada_search_conversations: BM25 over turns, ranked best first, 25 hits unless `limit` says otherwise, filtered by
  `since`, `until` and `speaker`. The listing copies the example trajectory's layout: a header line, one line per hit
  (`- <episode> · turn <n> · <date> · <source> · <speaker>: <excerpt>`) and the read-around hint.
- cicada_sources: one conversation, or a window of its turns, in the example's layout (a bold header with the id, day
  and title, a `With:` line, `Turns a–b of n.`, then `[n] speaker · day: text`).

The other three read Sleep's pages. A bank here has never been through Sleep, so they answer honestly that no pages
exist yet and point to the conversation search (NO_PAGES and friends below). Cutting a result at 6,000 characters is
the loop's job (gen.ask_loop), as in Cicada.

The fixed parts follow real Cicada output on a public LongMemEval bank (Cicada dev 230c13114, 8 Dec 2026; Cicada's
format-check files, as the Ask loop shows them): the no-match lines, the error lines, the `Not yet read by Sleep.` line,
the window's `[n] speaker · day: text` lines and its `_Turn k on: ..._` hint, the whole read's `user:` / `assistant:`
lines, the `import` source label, and excerpts of about 200 characters with `…` where cut. Two parts were not shown
and are this module's own: the `With:` line of a bank with a named friend, and the replies of the three page tools.
"""

import datetime as dt
import re
from dataclasses import dataclass, field

from .picker import STOP, Bm25

SEARCH_LIMIT = 25
MAX_LIMIT = 50
EXCERPT = 200  # characters of a long turn shown in a hit line, ellipses included
HINT = '_Read around a hit: `cicada_sources(entity_id="<id>", from_turn=<turn - 2>, to_turn=<turn + 2>)`._'
WITH_NOBODY = "With: nobody else is named on this record (the person's own capture)."
NO_HITS = "No conversation turn matches. Try other words."
NO_HITS_FILTERED = "No conversation turn matches. Try without the filters, or other words."
NOT_READ = "Not yet read by Sleep."
BAD_DATE = "Invalid arguments: `{name}` must be a date (YYYY-MM-DD)."
BAD_RANGE = "Invalid arguments: `to_turn` must not be before `from_turn`."
PAST_LAST = "It has {n} turn(s); turn {k} is past the last."
NEXT_HINT = '_Turn {k} on: `cicada_sources(entity_id="{id}", from_turn={k})`._'
NO_PAGES = (
    "No pages yet: Sleep has not consolidated this memory, so it holds no pages on any topic. "
    "The stored conversations are searchable with cicada_search_conversations."
)
NO_PAGE = "No page `{id}`: Sleep has not consolidated this memory, so it holds no pages yet. " + (
    "Pass an ep_ id from a search result to read a conversation."
)
NO_ASK = (
    "cicada_ask has nothing to answer from: Sleep has not consolidated this memory, so it holds no pages yet. "
    "Search the stored conversations with cicada_search_conversations instead."
)
NO_CONVERSATION = "No page or conversation '{id}'."
NO_SOURCES = "No source episodes found for '{id}'."
WINDOW_ON_PAGE = (
    "Invalid arguments: `from_turn` and `to_turn` read a conversation's turns: pass an episode id (ep_<date>_<n>) as "
    "`entity_id`."
)
WHOLE_CHARS = 12000  # a whole read is cut at the last line break before this, with WHOLE_NOTE
WHOLE_NOTE = '… (the first {n:,} of {total:,} characters. `cicada_continue(session="{id}")` pages the rest by turn.)'
WHOLE_LABEL = {"person": "user", "agent": "assistant"}
SPEAKERS = ("person", "agent", "other")
TOOLS = (
    "cicada_search_conversations",
    "cicada_sources",
    "cicada_recall",
    "cicada_recall_detail",
    "cicada_ask",
)


def words(text):
    """Lower-case word tokens without stop words; numbers stay (a year or a count is often the key)."""
    return [w for w in re.findall(r"\w+", text.lower()) if w not in STOP]


@dataclass
class Turn:
    turn: int
    speaker: str
    text: str
    day: str = ""  # the turn's local day; the episode's day when empty


@dataclass
class Episode:
    id: str
    date: str
    title: str
    turns: list
    source: str = "import"
    with_line: str = WITH_NOBODY
    with_name: str = ""  # the named friend's label in a whole read


@dataclass
class Bank:
    """Dated conversations, searchable turn by turn."""

    episodes: list
    _flat: list = field(default_factory=list, repr=False)
    _bm25: object = field(default=None, repr=False)
    _by_id: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        self._by_id = {e.id: e for e in self.episodes}
        if len(self._by_id) != len(self.episodes):
            raise ValueError("duplicate episode ids")
        self._flat = [(e, t) for e in self.episodes for t in e.turns]
        self._bm25 = Bm25([words(t.text) for _, t in self._flat])

    def episode(self, eid):
        return self._by_id.get(eid)

    # ---- the tools ---------------------------------------------------------------------------------------------

    def run(self, tool, args):
        """The text a tool call returns, never an exception: a bad call gets an error line, as a tool would."""
        if not isinstance(args, dict):
            return "Error: args must be a JSON object."
        if tool == "cicada_search_conversations":
            query = args.get("query")
            if not isinstance(query, str) or not query.strip():
                return "Invalid arguments: `query` is required."
            for name in ("since", "until"):
                if args.get(name) is not None and _day(args.get(name)) is None:
                    return BAD_DATE.format(name=name)
            return self.search(query, args.get("since"), args.get("until"), args.get("speaker"), args.get("limit"))
        if tool == "cicada_sources":
            eid = args.get("entity_id")
            if not isinstance(eid, str) or not eid.strip():
                return "Invalid arguments: `entity_id` is required."
            return self.sources(eid.strip(), args.get("from_turn"), args.get("to_turn"))
        if tool == "cicada_recall":
            return NO_PAGES
        if tool == "cicada_recall_detail":
            return NO_PAGE.format(id=args.get("entity_id", ""))
        if tool == "cicada_ask":
            return NO_ASK
        return f"Invalid arguments: unknown tool `{tool}`. The tools are: {', '.join(TOOLS)}."

    def hits(self, query, since=None, until=None, speaker=None, limit=None):
        """[(episode, turn, score)] best first: turns sharing a word with the query, after the filters."""
        limit = _int(limit, SEARCH_LIMIT)
        limit = max(1, min(MAX_LIMIT, limit))
        since, until = _day(since), _day(until)
        terms = words(query)
        scores = self._bm25.scores(terms) if terms else [0.0] * len(self._flat)
        out = []
        for k in sorted(range(len(self._flat)), key=lambda k: (-scores[k], k)):
            if scores[k] <= 0:
                break
            e, t = self._flat[k]
            day = t.day or e.date
            if since and day < since or until and day > until:
                continue
            if speaker in SPEAKERS and t.speaker != speaker:
                continue
            out.append((e, t, scores[k]))
            if len(out) == limit:
                break
        return out

    def search(self, query, since=None, until=None, speaker=None, limit=None):
        found = self.hits(query, since, until, speaker, limit)
        if not found:
            return NO_HITS_FILTERED if (since or until or speaker) else NO_HITS
        return format_search(
            [(e.id, t.turn, t.day or e.date, e.source, t.speaker, excerpt(t.text, query)) for e, t, _ in found]
        )

    def sources(self, eid, from_turn=None, to_turn=None):
        e = self._by_id.get(eid)
        if e is None:
            if not eid.startswith("ep_") and (from_turn is not None or to_turn is not None):
                return WINDOW_ON_PAGE
            return NO_CONVERSATION.format(id=eid) if eid.startswith("ep_") else NO_SOURCES.format(id=eid)
        head = [f"**Conversation `{e.id}`** · {e.date} · {e.title}", e.with_line, NOT_READ]
        n = len(e.turns)
        if from_turn is None and to_turn is None:
            body = "\n".join(f"{WHOLE_LABEL.get(t.speaker, e.with_name or 'other')}: {t.text}" for t in e.turns)
            if len(body) > WHOLE_CHARS:
                cut = body.rfind("\n", 0, WHOLE_CHARS)
                cut = cut if cut > 0 else WHOLE_CHARS
                body = body[:cut] + "\n" + WHOLE_NOTE.format(n=cut, total=len(body), id=e.id)
            return "\n".join([*head, "", body])
        a = _int(from_turn, 1)
        if to_turn is not None and _int(to_turn, n) < a:
            return BAD_RANGE
        if a > n:
            return "\n".join([*head, PAST_LAST.format(n=n, k=a)])
        b = _int(to_turn, n)
        a, b = max(1, a), min(n, b)
        lines = [f"[{t.turn}] {t.speaker} · {t.day or e.date}: {t.text}" for t in e.turns if a <= t.turn <= b]
        out = head + [f"Turns {a}–{b} of {n}.", ""] + lines
        if b < n:
            out.append(NEXT_HINT.format(k=b + 1, id=e.id))
        return "\n".join(out)


def _int(v, default):
    if isinstance(v, bool):
        return default
    if isinstance(v, int):
        return v
    if isinstance(v, str) and v.strip().lstrip("-").isdigit():
        return int(v)
    return default


def _day(v):
    """A YYYY-MM-DD day string, or None when `v` is not one."""
    if not isinstance(v, str):
        return None
    try:
        return dt.date.fromisoformat(v.strip()[:10]).isoformat()
    except ValueError:
        return None


def one_line(text):
    return re.sub(r"\s+", " ", text).strip()


LEAD = 65  # characters shown before the first query word in a long turn's excerpt (measured on Cicada's output)


def excerpt(text, query, size=EXCERPT):
    """The turn on one line; a long one cut to at most `size` characters (ellipses included) starting about LEAD
    characters before the first query word, on word boundaries, with `…` where
    text was left out."""
    flat = one_line(text)
    if len(flat) <= size:
        return flat
    terms = set(words(query))
    first = next((m.start() for m in re.finditer(r"\w+", flat) if m.group().lower() in terms), 0)
    start = max(0, first - LEAD)
    if start > 0 and flat[start - 1] != " ":
        sp = flat.find(" ", start)
        start = sp + 1 if 0 <= sp < first else start
    start = min(start, max(0, len(flat) - (size - 1)))
    room = size - (1 if start > 0 else 0)
    if start + room >= len(flat):
        return ("…" if start > 0 else "") + flat[start:]
    end = start + room - 1  # room for the closing ellipsis
    sp = flat.rfind(" ", start, end + 1)
    if sp > end - 25:
        end = sp
    return ("…" if start > 0 else "") + flat[start:end].rstrip(" ,;:") + "…"


def format_search(hits):
    """The search result text for [(episode id, turn, day, source, speaker, excerpt)], best first."""
    if not hits:
        return NO_HITS
    lines = [f"{len(hits)} turn(s), best first."]
    lines += [f"- {eid} · turn {n} · {day} · {src} · {who}: {text}" for eid, n, day, src, who, text in hits]
    lines.append(HINT)
    return "\n".join(lines)


def episode_ids(dates):
    """ep_<day>_<nnn> for each session day in `dates` (ISO days, in the order sessions were captured): numbered from
    001 within each day."""
    seen, out = {}, []
    for d in dates:
        seen[d] = seen.get(d, 0) + 1
        out.append(f"ep_{d}_{seen[d]:03d}")
    return out
