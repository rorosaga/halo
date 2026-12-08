"""Script-built Ask-loop trajectories: no model writes any reply.

A ScriptPolicy plays the model's part in gen.ask_loop.run_loop for one question whose gold is known (gen.ask_banks):

- Answerable: it searches with queries made by rule from the question (its content words, a synonym swap, the names
  and rarest words), one or two a step, until every evidence turn shows in a search result; then it opens each
  evidence conversation around those turns with cicada_sources; then it answers with the gold answer, citing the
  evidence conversations. If the evidence cannot be reached within the loop's limits, there is no trajectory.
- Null: at least three different searches and one opened conversation (around the best hit), then a short refusal
  sentence saying the memory does not hold it.

Which choices a trajectory takes (two searches in one step or not, a search limit, the window opened) is fixed by a
hash of the question id, so a rebuild gives the same rows.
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
# Refusal sentences for script-built nulls: {topic} is the question's two rarest words, quoted; {q1} to {q3} the
# searches made.
REFUSALS = (
    "The memory does not hold this: I searched for {q1} and {q2} and found no mention of it.",
    "I can't find this in the memory: no conversation I searched mentions {topic}.",
    "Nothing in the stored conversations answers this; searches for {q1}, {q2} and {q3} turned up nothing relevant.",
    "The memory does not say: none of the conversations mention {topic}.",
    "I searched the conversations several ways ({q1}, {q2}) and none of them records this.",
    "There is no record of this in the memory: nothing about {topic} comes up in the conversations.",
    "The stored conversations don't mention {topic}, so the memory can't answer this.",
    "I couldn't find this: searching for {q1} and {q3} found no conversation that says it.",
    "No conversation in the memory mentions {topic}; I can't answer this from what is stored.",
    "The memory holds nothing on this. I looked for {q1}, {q2} and {q3} and read the closest conversation, and none of "
    "it answers the question.",
    "This isn't in the memory: the searches for {q2} and {q3} came back without anything that answers it.",
    "I don't have this in the memory; no stored conversation talks about {topic}.",
    "Nothing stored answers this. The conversations I found don't mention {topic}.",
    "The memory does not record this; I found no mention of {topic} in any conversation.",
)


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
    """The gold answer as a reply: LongMemEval's grader notes ("... is also acceptable") are dropped."""
    text = q["answer"].strip()
    parts = re.split(r"(?<=[.!?])\s+", text)
    kept = [p for p in parts if "acceptable" not in p.lower()]
    return " ".join(kept).strip() or text


def refusal_text(q, searched=()):
    """A short sentence saying the memory does not hold the answer, chosen by the question id from REFUSALS and filled
    with what was searched; LongMemEval's own abstention answers ("You did not mention ...") are kept as they are."""
    if q["source"] == "lme" and q.get("gold_text", "").startswith("You did not mention"):
        return q["gold_text"].strip()
    content = content_words(q["question"])
    names = {n.lower() for n in q.get("names", [])}
    idf = q["bank"]._bm25.idf
    rare = sorted(dict.fromkeys(w for w in content if w not in names), key=lambda w: -idf.get(w, 0.0))[:2]
    topic = " or ".join(f"\u201c{w}\u201d" for w in rare) or "it"
    qs = [f"\u201c{x}\u201d" for x in dict.fromkeys(searched)] or [f"\u201c{topic}\u201d"]
    qs += [qs[-1]] * (3 - len(qs))
    return REFUSALS[_h("refusal|" + q["qid"]) % len(REFUSALS)].format(topic=topic, q1=qs[0], q2=qs[1], q3=qs[2])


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
        self.need = 3 if q["null"] else 1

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
        searches = sum(1 for t, _, _ in self.results if t == "cicada_search_conversations")
        if searches >= 3 and self.opened:
            return self._reply(
                answer={
                    "answer": refusal_text(
                        self.q, [a["query"] for t, a, _ in self.results if t == "cicada_search_conversations"]
                    ),
                    "confidence": round(0.2 + (_h("conf|" + self.q["qid"]) % 21) / 100, 2),
                    "used_entities": [],
                    "used_conversations": [],
                    "gaps": [f"No conversation answers: {self.q['question']}"],
                }
            )
        if last_call:
            self.ok = False
            return self._reply(answer={"answer": "", "confidence": 0.0})
        if searches >= 2 and not self.opened:
            top = self._top_hit()
            if top is None:
                if searches >= 3:
                    self.ok = False
                    return self._reply(answer={"answer": "", "confidence": 0.0})
                return self._reply(calls=self._search(1))
            self.opened = True
            eid, turn = top
            n = len(self.q["bank"].episode(eid).turns)
            calls = [
                {
                    "tool": "cicada_sources",
                    "args": {"entity_id": eid, "from_turn": max(1, turn - 2), "to_turn": min(n, turn + 2)},
                }
            ]
            if searches < 3:
                calls = self._search(1) + calls
            return self._reply(calls=calls)
        if self.searched >= len(self.queries):
            self.ok = False
            return self._reply(answer={"answer": "", "confidence": 0.0})
        return self._reply(calls=self._search(2 if self.steps == 0 and self.pair_first else 1))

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
