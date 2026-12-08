"""Script-built Ask-loop trajectories: no model writes any reply.

A ScriptPolicy plays the model's part in gen.ask_loop.run_loop for one question whose gold is known (gen.ask_banks):

- Answerable: it searches with queries made by rule from the question (its content words, a synonym swap, the names
  and rarest words), one or two a step, until every evidence turn shows in a search result; then it opens each
  evidence conversation around those turns with cicada_sources; then it answers with the gold answer, citing the
  evidence conversations. If the evidence cannot be reached within the loop's limits, there is no trajectory.
- Null: three to six different searches over two to four steps and one opened conversation (around the first hit),
  then a short refusal sentence. It says only what was searched and that nothing found answers the question, or that
  no conversation mentions a word of the question when no result in the trace and no turn in the bank holds it.

Which choices a trajectory takes (two searches in one step or not, a search limit, the number of searches before a
refusal, the window opened, the refusal sentence) is fixed by a hash of the question id, so a rebuild gives the same rows.
"""

import hashlib
import json
import re

from . import ask_loop
from .ask_sim import words

QUESTION_WORDS = frozenset(
    "what when where which who whom whose why how many much long did do does was were is are am have has had i my me "
    "mine you your we our can could would should will tell remind name names kind type last first ever".split()
)
SYNONYMS = {
    "bought": "purchased",
    "buy": "purchase",
    "purchased": "bought",
    "started": "began",
    "start": "begin",
    "began": "started",
    "trip": "travel",
    "travel": "trip",
    "travelled": "visited",
    "traveled": "visited",
    "visited": "went",
    "visit": "go",
    "go": "went",
    "went": "visited",
    "attend": "went",
    "attended": "went",
    "job": "work",
    "work": "job",
    "class": "lesson",
    "classes": "lessons",
    "lessons": "classes",
    "lesson": "class",
    "festival": "concert",
    "concert": "show",
    "movie": "film",
    "film": "movie",
    "pet": "animal",
    "dog": "puppy",
    "cat": "kitten",
    "car": "vehicle",
    "house": "home",
    "home": "house",
    "apartment": "flat",
    "doctor": "appointment",
    "spend": "cost",
    "spent": "paid",
    "cost": "price",
    "price": "cost",
    "favourite": "love",
    "favorite": "love",
    "planted": "garden",
    "garden": "plants",
    "cook": "recipe",
    "cooking": "recipe",
    "recipe": "cook",
    "made": "finished",
    "finished": "made",
    "making": "building",
    "team": "club",
    "club": "team",
    "joined": "member",
    "member": "joined",
    "learning": "practising",
    "tried": "first time",
    "countries": "country",
    "sports": "sport",
    "colour": "color",
    "color": "colour",
    "city": "town",
    "times": "often",
    "days": "date",
    "weeks": "week",
    "years": "year",
    "book": "reading",
    "read": "book",
    "gift": "present",
    "present": "gift",
    "wedding": "marriage",
    "birthday": "party",
    "party": "celebration",
    "hobby": "pastime",
    "exercise": "workout",
    "workout": "gym",
    "gym": "workout",
    "run": "running",
    "running": "run",
    "race": "marathon",
    "marathon": "race",
    "bike": "bicycle",
    "bicycle": "bike",
    "phone": "mobile",
    "game": "play",
    "music": "song",
    "song": "music",
    "restaurant": "dinner",
    "dinner": "meal",
    "meal": "food",
    "painting": "paint",
    "paint": "painting",
}
# Refusal sentences for script-built nulls. SEARCHED ones claim only what was searched and that nothing found answers
# the question: {q1}, {q2}, {q3} are the first, second and last searches, {qs} all of them, {n} their number. ABSENT ones
# say no conversation mentions {topic}, and are used only when every topic word is absent from every tool result in the
# trace and from the whole bank (gen.ask_script.absent_topic).
SEARCHED = (
    "The memory does not hold this: I searched for {q1} and {q2} and found nothing that answers it.",
    "Nothing in the stored conversations answers this; searches for {qs} turned up nothing relevant.",
    "I searched the conversations several ways ({q1}, {q2}) and none of them records this.",
    "I couldn't find this: searching for {q1} and {q3} found no conversation that says it.",
    "The memory holds nothing on this. I looked for {qs} and read the closest conversation, and none of it answers the "
    "question.",
    "This isn't in the memory: the searches for {q2} and {q3} came back without anything that answers it.",
    "I ran {n} searches ({qs}) and opened the closest conversation; none of it answers this, so the memory doesn't hold "
    "it.",
    "The memory doesn't have the answer. I searched for {q1}, {q2} and more, and nothing I found says this.",
    "I can't answer this from the memory: {n} searches, {q1} and {q3} among them, found nothing that answers it.",
)
ABSENT = (
    "I can't find this in the memory: no conversation I searched mentions {topic}.",
    "The stored conversations don't mention {topic}, so the memory can't answer this.",
    "No conversation in the memory mentions {topic}; I can't answer this from what is stored.",
    "The memory does not record this; I found no mention of {topic} in any conversation.",
    "Nothing stored answers this. The conversations I found don't mention {topic}.",
)
REFUSALS = SEARCHED + ABSENT
# Words too plain to name as what the memory lacks ("no conversation mentions “go”").
GENERIC = frozenset(
    "about after again ago also any back before being called change could day days each else even ever every "
    "first from going good got have instead just keep know last later like long made make many more most much need "
    "never next number often once only other over part place plan put really right same save should since some "
    "something start started still such sure take than that their them then there these thing things think this time "
    "times today total trip used want week weeks well went were what when where which while with would year years "
    "yesterday".split()
)
NUMBERS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven", 8: "eight", 9: "nine", 10: "ten"}
# First person to second, for LongMemEval golds written in the person's voice ("I started ...", "my sister").
SECOND_PERSON = {
    "i": "you",
    "me": "you",
    "my": "your",
    "mine": "yours",
    "myself": "yourself",
    "i'm": "you're",
    "i've": "you've",
    "i'd": "you'd",
    "i'll": "you'll",
}


def _h(text):
    return int(hashlib.sha256(text.encode()).hexdigest()[:12], 16)


def content_words(question):
    return [w for w in words(question) if w not in QUESTION_WORDS and len(w) > 1]


def queries(q):
    """Distinct search queries for question `q`, by rule: content words, a synonym swap, names with the rarest words,
    the rarest words alone, and smaller slices."""
    content = content_words(q["question"])
    names = [n for n in q.get("names", []) if n.lower() in q["question"].lower()]
    lowered = {n.lower() for n in names}
    plain = [w for w in content if w not in lowered]
    bank = q["bank"]
    idf = bank._bm25.idf
    rare = sorted(dict.fromkeys(plain), key=lambda w: -idf.get(w, 0.0))
    out = []

    def add(ws):
        s = " ".join(ws).strip()
        if s and s.lower() not in {x.lower() for x in out}:
            out.append(s)

    add(content)
    swapped = [SYNONYMS.get(w, w) for w in content]
    if swapped != content:
        add(swapped)
    add(names[:1] + rare[:2])
    add(rare[:2])
    add(rare[:3])
    add(plain)
    add([SYNONYMS.get(w, w) for w in rare[:2]])
    add(rare[:1])
    add(rare[1:3])
    return out


def answer_text(q):
    """The gold answer as a reply: LongMemEval's grader notes ("... is also acceptable") are dropped, and a gold in the
    person's own voice is said to them ("I started ..." becomes "You started ..."), except where the question is about
    what the assistant itself said."""
    text = q["answer"].strip()
    parts = re.split(r"(?<=[.!?])\s+", text)
    kept = [p for p in parts if "acceptable" not in p.lower()]
    text = " ".join(kept).strip() or text
    if q["source"] == "lme" and q.get("kind") != "single-session-assistant":
        text = second_person(text)
    return text


def second_person(text):
    """`text` with first-person words (I, me, my, mine, myself, I'm ...) turned to the second person; a sentence's
    first word is capitalised."""

    def swap(m):
        w = m.group(0)
        out = SECOND_PERSON[w.lower().replace("\u2019", "'")]
        start = m.start() == 0 or re.search(r"[.!?]\s+$", text[: m.start()])
        return out[0].upper() + out[1:] if start else out

    return re.sub(r"\b(?:I['\u2019](?:m|ve|d|ll)|I|me|my|mine|myself)\b", swap, text, flags=re.I)


def _stem_seen(word, texts):
    """Whether a word starting like `word` (its first len-2 letters, at least 4) is in any of `texts`: "garden" is seen
    in "gardening", "planted" in "plants"."""
    stem = word[: max(4, len(word) - 2)]
    pat = re.compile(r"\b" + re.escape(stem), re.I)
    return any(pat.search(t) for t in texts)


def absent_topic(q, result_texts):
    """Up to two of the question's own words that no tool result in the trace and no turn in the bank contains (by
    _stem_seen), longest first, as they stand in the question; [] when there are none. Names count; plain words
    (GENERIC), numbers and words under 4 letters do not."""
    bank_texts = [t.text for e in q["bank"].episodes for t in e.turns]
    out = []
    for w in dict.fromkeys(content_words(q["question"])):
        if len(w) < 4 or not w.isalpha() or w in GENERIC:
            continue
        if _stem_seen(w, result_texts) or _stem_seen(w, bank_texts):
            continue
        out.append(w)
    keep = set(sorted(out, key=lambda w: -len(w))[:2])
    return [w for w in out if w in keep]


def _quoted_list(qs):
    return qs[0] if len(qs) == 1 else ", ".join(qs[:-1]) + " and " + qs[-1]


def refusal_text(q, searched=(), result_texts=()):
    """A short sentence saying the memory does not hold the answer, chosen by the question id and filled with what was
    searched. An ABSENT sentence ("no conversation mentions “kayak”") only when absent_topic finds words that neither
    the trace's results (`result_texts`) nor the bank hold; otherwise a SEARCHED one. LongMemEval's own abstention
    answers ("You did not mention ...") are kept as they are."""
    if q["source"] == "lme" and q.get("gold_text", "").startswith("You did not mention"):
        return q["gold_text"].strip()
    topic_words = absent_topic(q, list(result_texts))
    qs = [f"\u201c{x}\u201d" for x in dict.fromkeys(searched)] or ["\u201cthe question\u2019s words\u201d"]
    qs += [qs[-1]] * (3 - len(qs))
    h = _h("refusal|" + q["qid"])
    pool = REFUSALS if topic_words else SEARCHED
    template = pool[h % len(pool)]
    topic = " or ".join(f"\u201c{w}\u201d" for w in topic_words)
    n = len(dict.fromkeys(searched))
    return template.format(
        topic=topic, q1=qs[0], q2=qs[1], q3=qs[-1], qs=_quoted_list(qs[:n] or qs[:1]), n=NUMBERS.get(n, str(n))
    )


def null_shape(q, n_queries):
    """How a null trace searches, fixed by a hash of the question id: (sizes, open_at). sizes[k] is the number of
    searches in tool step k, 3 to 6 in all (at most `n_queries`), one or two a step over 2 to 4 steps; the closest
    conversation is opened in step `open_at` (1 to len(sizes); len(sizes) is a step of its own after the searches).
    sizes is [] when fewer than 3 distinct queries can be made."""
    h = _h("null|" + q["qid"])
    n = min(3 + h % 4, n_queries)
    if n < 3:  # too few distinct searches for a refusal: no trajectory
        return [], 1
    lo, hi = max(2, -(-n // 2)), min(n, 4)
    k = lo + (h >> 8) % (hi - lo + 1)
    sizes = [1] * k
    for i in sorted(range(k), key=lambda i: _h(f"null-step|{q['qid']}|{i}"))[: n - k]:
        sizes[i] = 2
    return sizes, 1 + (h >> 16) % k


class ScriptPolicy:
    """The model and the tools for one scripted run. `model(messages)` returns the next reply; `tools(tool, args)`
    runs the bank's tool and records what it showed. After the run, `ok` says whether a trajectory was made."""

    def __init__(self, q, limits=ask_loop.LIMITS):
        self.q = q
        self.limits = limits
        self.queries = queries(q)
        self.results = []  # (tool, args, text as the loop shows it)
        self.searched = 0
        self.steps = 0
        self.opened = False
        self.ok = True
        h = _h("shape|" + q["qid"])
        self.pair_first = h % 3 == 0  # two searches in the first step
        self.limit = (None, None, 10, 15)[(h >> 4) % 4]
        self.sizes, self.open_at = null_shape(q, len(self.queries)) if q["null"] else ([], 0)

    # the loop cuts long results; the policy sees what the loop's next user message will show
    def tools(self, tool, args):
        text = self.q["bank"].run(tool, args)
        text = ask_loop.clip(text, self.limits.result_chars)
        self.results.append((tool, args, text))
        return text

    def _seen_in_search(self, eid, turn):
        mark = f"- {eid} · turn {turn} · "
        return any(t == "cicada_search_conversations" and mark in text for t, _, text in self.results)

    def _seen_in_sources(self, eid, turn):
        mark = f"[{turn}] "
        return any(
            t == "cicada_sources" and a.get("entity_id") == eid and f"\n{mark}" in text and "\n[... " not in text
            for t, a, text in self.results
        )

    def _search(self, n):
        calls = []
        while len(calls) < n and self.searched < len(self.queries):
            args = {"query": self.queries[self.searched]}
            if self.limit:
                args["limit"] = self.limit
            calls.append({"tool": "cicada_search_conversations", "args": args})
            self.searched += 1
        return calls

    def _reply(self, calls=None, answer=None):
        self.steps += 1
        if calls:
            return json.dumps({"calls": calls})
        return json.dumps(answer, ensure_ascii=False)

    def _windows(self, ev):
        """One cicada_sources call per evidence conversation, around its evidence turns."""
        by_ep = {}
        for eid, turn in ev:
            by_ep.setdefault(eid, []).append(turn)
        calls = []
        for eid, turns in by_ep.items():
            n = len(self.q["bank"].episode(eid).turns)
            pad = 2 if self.q["source"] == "dialog" else 1
            a, b = max(1, min(turns) - pad), min(n, max(turns) + pad)
            text = self.q["bank"].run("cicada_sources", {"entity_id": eid, "from_turn": a, "to_turn": b})
            if len(text) > self.limits.result_chars:  # too long to show whole: open the evidence turns alone
                a, b = min(turns), max(turns)
            calls.append({"tool": "cicada_sources", "args": {"entity_id": eid, "from_turn": a, "to_turn": b}})
        return calls

    def model(self, messages):
        q = self.q
        user = messages[-1]["content"]
        last_call = ask_loop.NO_MORE.split(":")[0] in user
        if q["null"]:
            return self._null_step(last_call)
        ev = q["evidence"]
        found = [e for e in ev if self._seen_in_search(*e)]
        read = [e for e in ev if self._seen_in_sources(*e)]
        if ev and len(read) == len(ev):
            return self._reply(
                answer={
                    "answer": answer_text(q),
                    "confidence": round(0.85 + (_h("conf|" + q["qid"]) % 11) / 100, 2),
                    "used_entities": [],
                    "used_conversations": sorted({e for e, _ in ev}),
                    "gaps": [],
                }
            )
        if last_call:
            self.ok = False
            return self._reply(answer={"answer": "", "confidence": 0.0})
        if ev and len(found) == len(ev) and not self.opened:
            self.opened = True
            calls = self._windows(ev)
            if len(calls) > self.limits.per_step or len(calls) + len(self.results) > self.limits.tool_calls:
                self.ok = False
            return self._reply(calls=calls[: self.limits.per_step])
        if not ev or self.opened or self.searched >= len(self.queries) or self.steps >= 3:
            self.ok = False
            return self._reply(answer={"answer": "", "confidence": 0.0})
        calls = self._search(2 if (self.steps == 0 and self.pair_first) or len(ev) > 2 else 1)
        return self._reply(calls=calls)

    def _null_step(self, last_call):
        """Search as null_shape says, open the closest conversation around the first hit, then refuse."""
        searches = [a["query"] for t, a, _ in self.results if t == "cicada_search_conversations"]
        if self.opened and len(searches) >= sum(self.sizes):
            return self._reply(
                answer={
                    "answer": refusal_text(self.q, searches, [text for _, _, text in self.results]),
                    "confidence": round(0.2 + (_h("conf|" + self.q["qid"]) % 21) / 100, 2),
                    "used_entities": [],
                    "used_conversations": [],
                    "gaps": [f"No conversation answers: {self.q['question']}"],
                }
            )
        if last_call or sum(self.sizes) < 3:
            self.ok = False
            return self._reply(answer={"answer": "", "confidence": 0.0})
        step = self.steps
        calls = self._search(self.sizes[step]) if step < len(self.sizes) else []
        if not self.opened and step >= self.open_at:
            top = self._top_hit()
            if top is not None:
                self.opened = True
                eid, turn = top
                n = len(self.q["bank"].episode(eid).turns)
                calls.append(
                    {
                        "tool": "cicada_sources",
                        "args": {"entity_id": eid, "from_turn": max(1, turn - 2), "to_turn": min(n, turn + 2)},
                    }
                )
        if not calls:
            self.ok = False
            return self._reply(answer={"answer": "", "confidence": 0.0})
        return self._reply(calls=calls)

    def _top_hit(self):
        for t, _, text in self.results:
            if t != "cicada_search_conversations":
                continue
            m = re.search(r"^- (ep_\S+) · turn (\d+) · ", text, re.M)
            if m:
                return m.group(1), int(m.group(2))
        return None


def build(q, limits=ask_loop.LIMITS):
    """(trace, policy) for question `q`; trace is None when no trajectory could be made."""
    p = ScriptPolicy(q, limits)
    trace = ask_loop.run_loop(q["question"], q["today"], p.model, p.tools, limits)
    if not p.ok or trace["status"] != "answer" or trace["mixed"] or trace["bad"]:
        return None, p
    return trace, p
