"""Ask-loop training rows on dates, durations, counts and sums across chats, from gen.timeline_plan's banks.

Every question, search, opened window and answer is made by code from the plan: no model writes a target.
DeepSeek-V4.1-Flash writes only the chats, around the planned words, and code refuses a chat whose other messages carry
a date, a time word, an amount or a planned subject. A question with a fact that did not get written is dropped. Banks
are filled up with chats that hold no planned fact, shared between banks. No LongMemEval or LoCoMo text is read here.

Run from competition/data (NEBIUS_API_KEY in the environment for `write`):
  python3 -m gen.ask_timeline write --out DIR --banks 32 --fillers 120 --budget 2.6
  python3 -m gen.ask_timeline rows --out DIR
DIR holds chats.jsonl (appended as they are kept, so a killed run resumes), timeline.ledger.jsonl, traces.jsonl and
timeline_rows.jsonl (gen.ask_teacher's row layout, `data` "timeline", `source` "script").
"""

import argparse
import collections
import hashlib
import json
import logging
import random
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import ask_loop, ask_script, ask_sim, ask_teacher, llm
from .picker_dialog import CALENDAR, TIME_WORDS
from .timeline_check import answer_faults
from .timeline_plan import Plan, cap

logger = logging.getLogger(__name__)

WRITER = ("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017#writer")
SEED = 1
FILLERS_PER_BANK = (
    34  # with the planned chats about 47 a bank, so a search brings back mostly lines that do not matter
)
MIN_MESSAGES = 4
SHAPES = (((1, False), 5), ((1, True), 2), ((2, False), 4), ((2, True), 5))  # (search steps, open all): weight
MIN_REFUSAL_SEARCHES = 3
ASSISTANT_WORDS = 25  # a shorter "assistant" message is nearly always the person's: the writer lost the turns
TOPICS = (
    "descaling a kettle,choosing a password manager,a packed lunch that isn't sandwiches,a wobbly table,how tides work,"
    "wording an awkward email to a landlord,learning the Greek alphabet,getting red wine out of a rug,"
    "what to ask at a dentist check-up,sharpening a kitchen knife,naming a Wi-Fi network,a toast for a retirement do,"
    "why bread goes stale,keeping a toddler busy on a train,stretching before bed,the rules of cricket,"
    "a slow laptop,the difference between jam and marmalade,writing a haiku about rain,packing light,"
    "a polite way to decline an invitation,how noise-cancelling headphones work,a vegetarian chilli,"
    "explaining inflation to a teenager,a squeaky door,choosing a desk lamp,remembering people's names,"
    "what makes a good cover letter,a riddle for a treasure hunt,folding a fitted sheet,how vaccines are tested,"
    "fixing a dripping radiator valve,a quiz round about rivers,pronouncing Welsh place names,small talk at work,"
    "storing winter coats,a spreadsheet formula for a running total,how to read a nutrition label,"
    "a name for a village newsletter,the history of the umbrella,cleaning a cast-iron pan,mindful breathing,"
    "what a mortgage broker does,a limerick about a goose,muting a group chat politely,how barcodes work,"
    "choosing running socks,a cold that won't shift,a five-minute breakfast,the plot of Hamlet in three lines"
).split(",")
PROMPT = """You write one chat between a person and an AI assistant, on one day. You get the chat's topic, how many exchanges to write (one message of the person and the assistant's answer to it) and the planned words: each go into the person's message of the exchange named.

Return JSON only: {"exchanges": [{"person": "...", "assistant": "..."}, ...]}, exactly the number asked.
- The person asks for help with the topic and follow-up questions, in one to three casual sentences a message.
- A planned message contains its given words exactly as written (only the case of the first letter may change), kept together, dropped in as an aside next to what the person is asking. It adds no other purchase, visit, amount or date.
- The assistant answers usefully in 50 to 120 words, and may react to the aside in half a sentence.
- Apart from the given words the person writes no dates, no day or month names, no years, no amounts of money, no numbers of days, weeks, months or years, and no words such as today, yesterday, tomorrow, ago, this morning, weekend, or last, next or this week, month or year.
- A planned subject comes up only in its planned message and in the reply to it.
- No names of people."""
NOW_WORDS = re.compile(
    r"\b(?:today|tonight|this (?:morning|afternoon|evening)|earlier on|the other day|recently)\b|\$", re.I
)
MORE_ITEMS = re.compile(r"\b(?:another|as well|second one|both|a few more)\b", re.I)


def _h(text):
    return int(hashlib.sha256(text.encode()).hexdigest()[:12], 16)


# ---- the chats -----------------------------------------------------------------------------------------------------


def request(plan, s, filler=None):
    """What the writer gets for session `s` of `plan`, or for filler chat number `filler`, and the session's facts."""
    facts = [] if plan is None else [plan.facts[f] for f in plan.sessions[s]["facts"]]
    rng = random.Random(f"chat|{plan.id}|{s}" if plan else f"filler|{filler}")
    size = max(rng.randint(3, 5), len(facts) + 2)
    places = sorted(rng.sample(range(1, size + 1), len(facts)))
    planned = [{"exchange": k, "words": cap(f["words"])} for k, f in zip(places, facts, strict=True)]
    topic = rng.choice(TOPICS) if filler is None else TOPICS[filler % len(TOPICS)]
    return {"topic": topic, "exchanges": size, "planned": planned}, facts


def placed(messages, facts):
    """{turn: [fact]}: the person's message that holds each fact's words; a fact with no such message is left out."""
    out = {}
    for f in facts:
        turn = next((k for k, m in enumerate(messages, 1) if k % 2 and f["words"].lower() in m.lower()), None)
        if turn:
            out.setdefault(turn, []).append(f)
    return out


def chat_faults(messages, facts, marks=()):
    """Why a written chat is refused: [] when it is kept. `marks` are patterns of subjects the person may name only in
    a message that holds a planned fact. The assistant's words are never the person's statements, so they are free."""
    if not isinstance(messages, list) or not all(isinstance(m, str) and m.strip() for m in messages):
        return ["reply with a list of non-empty messages"]
    if len(messages) < MIN_MESSAGES:
        return [f"write at least {MIN_MESSAGES} messages"]
    where = placed(messages, facts)
    held = {f["id"] for fs in where.values() for f in fs}
    out = [f"a message of the person must contain exactly: {f['words']}" for f in facts if f["id"] not in held]
    for k, m in enumerate(messages, 1):
        if k % 2 == 0:
            if len(m.split()) < ASSISTANT_WORDS:
                out.append(f"exchange {k // 2}: the assistant's answer is too short")
            continue
        rest = m
        for f in where.get(k, ()):
            at = rest.lower().find(f["words"].lower())
            rest = rest[:at] + " " + rest[at + len(f["words"]) :]
        if k in where and (hit := MORE_ITEMS.search(rest)):
            out.append(f"message {k} must not mention a further item ({hit.group()!r})")
        if hit := TIME_WORDS.search(rest) or CALENDAR.search(rest) or NOW_WORDS.search(rest):
            out.append(f"message {k} must not say {hit.group()!r}")
        if k not in where:
            out += [f"message {k} must not mention {h.group()!r}" for p in marks if (h := re.search(p, m, re.I))]
    return out


def write_chat(ledger, key, req, facts, marks, attempts=4):
    note = ""
    for _ in range(attempts):
        user = json.dumps(req, ensure_ascii=False) + (
            f"\nYour last try broke these rules; fix them: {note}" if note else ""
        )
        llm.call_context.row = key
        try:
            text = llm.chat(
                ledger,
                *WRITER,
                [{"role": "system", "content": PROMPT}, {"role": "user", "content": user}],
                max_tokens=3000,
                purpose="timeline chat",
            )
            messages = [x[who] for x in llm.parse_json(text)["exchanges"] for who in ("person", "assistant")]
        except (ValueError, KeyError, TypeError, OSError) as e:
            note = f"reply with the JSON object only ({type(e).__name__})"
            continue
        faults = chat_faults(messages, facts, marks)
        if not faults:
            return messages
        note = "; ".join(faults[:6])
        logger.info("%s refused: %s", key, note)
    logger.warning("%s not written: %s", key, note)
    return None


def write(args):
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "chats.jsonl"
    done = {r["key"] for r in ask_teacher.read_jsonl(path)}
    ledger_path = out / "timeline.ledger.jsonl"
    ledger = llm.Ledger(args.budget - ask_teacher.prior_spend(ledger_path), str(ledger_path))
    jobs = []
    for n in range(args.banks):
        plan = Plan(SEED, n)
        for s, session in enumerate(plan.sessions):
            if session["facts"]:
                jobs.append((f"{plan.id}/{s}", *request(plan, s), plan.marks))
    jobs += [(f"filler/{k}", *request(None, None, k), ()) for k in range(args.fillers)]
    jobs = [j for j in jobs if j[0] not in done]
    lock = threading.Lock()

    def one(job):
        try:
            messages = write_chat(ledger, *job)
        except llm.BudgetExceeded as e:
            logger.warning("stopped: %s", e)
            return
        if messages:
            with lock, path.open("a") as f:
                f.write(json.dumps({"key": job[0], "messages": messages}, ensure_ascii=False) + "\n")

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(one, jobs))
    logger.info("done: %d chats asked, spent %.3f USD this run", len(jobs), ledger.spent)


# ---- banks and questions -------------------------------------------------------------------------------------------


def build_bank(plan, chats):
    """(Bank, {fact id: (episode id, turn)}) from the written chats: the planned ones that were written, and fillers on
    other days, none of whose messages by the person touches the plan's subjects and none of whose messages at all
    the absent event."""
    entries = []
    for s, session in enumerate(plan.sessions):
        messages = chats.get(f"{plan.id}/{s}")
        if messages:
            entries.append((session["day"], messages, [plan.facts[f] for f in session["facts"]]))
    used = {s["day"] for s in plan.sessions}
    rng = random.Random(f"fillers|{plan.id}")
    marks = re.compile("|".join(plan.marks), re.I)
    absent = re.compile("|".join(rf"\b{re.escape(e[2])}\b" for e in plan.absent), re.I)
    keys = sorted(k for k in chats if k.startswith("filler/"))
    rng.shuffle(keys)
    first, span = plan.sessions[0]["day"], (plan.today - plan.sessions[0]["day"]).days
    free = [first + type(plan.today - first)(days=d) for d in range(span)]
    free = [d for d in free if d not in used]
    fits = [k for k in keys if not marks.search(" ".join(chats[k][::2])) and not absent.search(" ".join(chats[k]))]
    for day, k in zip(rng.sample(free, min(len(free), FILLERS_PER_BANK)), fits, strict=False):
        entries.append((day, chats[k], []))
    entries.sort(key=lambda e: e[0])
    episodes, where = [], {}
    for eid, (day, messages, facts) in zip(
        ask_sim.episode_ids([e[0].isoformat() for e in entries]), entries, strict=True
    ):
        turns = [ask_sim.Turn(k, "person" if k % 2 else "agent", m.strip()) for k, m in enumerate(messages, 1)]
        episodes.append(ask_sim.Episode(eid, day.isoformat(), f"Chat · {day.isoformat()}", turns))
        where |= {f["id"]: (eid, t) for t, fs in placed(messages, facts).items() for f in fs}
    return ask_sim.Bank(episodes), where


def questions(plan, chats):
    """The plan's questions as gen.ask_teacher's question dicts, each with its planned searches and answer; a question
    whose facts were not all written, or whose missing event an assistant names, is left out."""
    bank, where = build_bank(plan, chats)
    text = " ".join(t.text for e in bank.episodes for t in e.turns).lower()
    out = []
    for q in plan.questions:
        if not set(q["needs"]) <= where.keys() or (q.get("missing") and q["missing"].lower() in text):
            continue
        evidence = [where[f] for f in q["support"]]
        out.append(
            {
                "qid": q["qid"],
                "source": "timeline",
                "bank_id": plan.id,
                "question": q["question"],
                "today": plan.today.isoformat(),
                "answer": None if q["null"] else q["answer"],
                "gold_text": q["answer"],
                "null": q["null"],
                "kind": q["kind"],
                "evidence": evidence,
                "cite": sorted({where[f][0] for f in q.get("cite", q["support"])}),
                "words": [(where[f], plan.facts[f]["words"]) for f in q["support"]],
                "steps": q["steps"],
                "gap": q.get("gap"),
                "names": [],
                "bank": bank,
            }
        )
    return out


def shape(qid):
    """(steps of searches, whether to open the conversations) for a question, drawn from its id alone and never from its
    kind, so that the length of a trace says nothing about whether it ends in an answer or a refusal."""
    kinds, weights = zip(*SHAPES, strict=True)
    return random.Random(f"shape|{qid}").choices(kinds, weights)[0]


class TimelinePolicy(ask_script.ScriptPolicy):
    """Plays the model for one planned question: its searches, in the one step or the two its `shape` gives, then any
    left until every fact has shown; then the conversations whose excerpts cut the words short (by its shape, all of
    them); then the planned answer."""

    def __init__(self, q, limits=ask_loop.LIMITS):
        super().__init__(q | {"null": False}, limits)
        self.null = q["null"]
        self.search_steps, self.open_all = shape(q["qid"])
        self.left = [list(s) for s in q["steps"]]
        if self.search_steps == 1:  # the first searches of both steps at once
            flat = [c for s in self.left for c in s]
            self.left = [flat[: limits.per_step], *([flat[limits.per_step :]] if flat[limits.per_step :] else [])]
        self.searched = 0
        self.to_open = None

    def _shown_whole(self, ref, words):
        return any(
            f"- {ref[0]} · turn {ref[1]} · " in line and words.lower() in line.lower()
            for tool, _, text in self.results
            if tool == "cicada_search_conversations"
            for line in text.split("\n")
        )

    def _choose(self):
        cut = [ref for ref, words in self.q["words"] if not self._shown_whole(ref, words)]
        if cut or not self.open_all:
            return self._windows(cut)
        return self._windows(self.q["evidence"])[: self.limits.per_step]

    def model(self, messages):
        found = all(self._seen_in_search(*e) for e in self.q["evidence"])
        if self.left and (self.searched < self.search_steps or not found):
            self.searched += 1
            return self._reply(calls=self.left.pop(0))
        if not found:
            self.ok = False
            return self._reply(answer={"answer": "", "confidence": 0.0})
        if self.to_open is None:
            self.to_open = self._choose()
        if self.to_open:
            calls, self.to_open = self.to_open[: self.limits.per_step], self.to_open[self.limits.per_step :]
            return self._reply(calls=calls)
        if ask_loop.NO_MORE.split(":")[0] in messages[-1]["content"] and self.to_open:
            self.ok = False
        return self._reply(answer=self._answer())

    def _answer(self):
        q = self.q
        searched = [f"“{a['query']}”" for t, a, _ in self.results if t == "cicada_search_conversations"]
        low = _h("conf|" + q["qid"]) % 11 / 100
        return {
            "answer": q["gold_text"].replace("{qs}", " and ".join([", ".join(searched[:-1]), searched[-1]])),
            "confidence": round((0.2 if self.null else 0.85) + low, 2),
            "used_entities": [],
            "used_conversations": q["cite"],
            "gaps": [q["gap"]] if self.null else [],
        }


def trace_of(q):
    """gen.ask_teacher's trace record for `q`, or None when its facts could not be reached within the loop's limits."""
    policy = TimelinePolicy(q)
    trace = ask_loop.run_loop(q["question"], q["today"], policy.model, policy.tools)
    if not policy.ok or trace["status"] != "answer":
        return None
    rec = ask_teacher.record(q, trace, "script", "correct_refusal" if q["null"] else "right", None)
    if rec["faults"] == ["early_refusal"] and len(set(ask_teacher.searches(trace))) >= MIN_REFUSAL_SEARCHES:
        # the teacher's rule also asks for an opened conversation; here the excerpts hold all the bank says on the two
        # subjects, and opening one only before a refusal made the length of a trace give the refusal away
        rec |= {"faults": [], "keep": True}
    return rec


def rows(args):
    out = Path(args.out)
    chats = {r["key"]: r["messages"] for r in ask_teacher.read_jsonl(out / "chats.jsonl")}
    tally, written = collections.Counter(), []
    with (out / "traces.jsonl").open("w") as tf, (out / "timeline_rows.jsonl").open("w") as rf:
        for n in range(args.banks):
            plan = Plan(SEED, n)
            got = questions(plan, chats)
            tally["planned"] += len(plan.questions)
            tally["facts not written"] += len(plan.questions) - len(got)
            planned = {q["qid"]: q for q in plan.questions}
            for q in got:
                rec = trace_of(q)
                if rec is None or not rec["keep"]:
                    tally["no trace" if rec is None else "faults: " + ",".join(rec["faults"])] += 1
                    continue
                trace_rows = ask_teacher.loop_rows(rec)
                reply = json.loads(trace_rows[-1]["messages"][-1]["content"])["answer"]
                if faults := answer_faults(plan, planned[q["qid"]], reply):
                    sys.exit(f"{q['qid']}: {faults} in {reply!r}")
                tally["answers checked"] += 1
                if ask_teacher.too_long(trace_rows):
                    tally["too long"] += 1
                    continue
                tally["traces " + q["kind"]] += 1
                tf.write(json.dumps(rec, ensure_ascii=False) + "\n")
                for r in trace_rows:
                    rf.write(json.dumps(r, ensure_ascii=False) + "\n")
                    written.append(r["null"])
    report = {"rows": len(written), "null_rows": sum(written), **dict(sorted(tally.items()))}
    sys.stdout.write(json.dumps(report, indent=1) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["write", "rows"])
    ap.add_argument("--out", required=True)
    ap.add_argument("--banks", type=int, default=32)
    ap.add_argument("--fillers", type=int, default=120)
    ap.add_argument("--budget", type=float, default=2.6, help="USD over every run in DIR, VAT included")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    {"write": write, "rows": rows}[args.cmd](args)


if __name__ == "__main__":
    main()
