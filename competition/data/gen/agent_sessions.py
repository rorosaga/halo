"""Synthetic agent-heavy Claude Code sessions for Sleep Stage 1, each with a gold list of who said and decided what.

The failure they target (Cicada's measure of 9 Dec): in a session full of agents, the extractor records the agents'
status chatter as facts and loses the decisions the person made that an agent relays ("the owner approved X"). The
rail: an agent's words are never the person's, but a decision the person made stays the person's when an agent
relays it.

Steps:
- plan: code draws each session's scenario from a seeded list (its own lists for the dev check and for training):
  the kind of session, the made-up owner, the agents, the project and how many gold items of each kind it holds.
- write: the DeepSeek-V4.1-Flash teacher writes the turns and the gold items, each with a short key phrase that
  must stand verbatim in exactly one turn, said by the speaker the plan names. Code checks every session; one that
  fails is dropped, never repaired.
- render: the structured turns become the transcript Cicada's capture gives Stage 1 for a Claude Code session
  (halo-share/agent-sessions, Cicada dev 0dd8b0c55): only "user:" and "assistant:" labels; the person's turns and
  every agent message that arrives are "user:"; of Claude Code's turns only its final reply before the next
  message is kept; Cicada's source note. Rendering is apart from writing.

Session kinds:
- main: the person talks to Claude Code; agents' reports come in as messages. The person's own facts and decisions
  are in their own turns; agents relay earlier rulings of the person and give status, plans and opinions.
- worker: Claude Code is a worker; its first prompt is an agent's brief that relays the person's rulings. The
  person never types in it.
- orchestrator: Claude Code coordinates workers; messages come from workers and from the main session, which
  relays what the person said.

Gold item kinds: person_fact, person_decision (both in the person's own turns), relayed_decision (a decision the
person made, in an agent's words), agent_statement (an agent's status, result, plan, act or opinion; never the
person's).

usage: python -m gen.agent_sessions plan --split dev|train --n N --seed S --out plan.jsonl
       python -m gen.agent_sessions write --plan plan.jsonl --out sessions.jsonl --ledger L --budget USD \
           --personal-block FILE
       python -m gen.agent_sessions render --sessions sessions.jsonl --out rendered.jsonl
"""

import argparse
import hashlib
import json
import logging
import os
import random
import re
import threading
from concurrent.futures import ThreadPoolExecutor

from . import llm

logger = logging.getLogger(__name__)

KINDS = ("person_fact", "person_decision", "relayed_decision", "agent_statement")
SESSION_KINDS = {"main": 0.25, "worker": 0.45, "orchestrator": 0.3}

# Made-up first and last names, split by position: the dev check takes every fifth, training the rest.
FIRST = (
    "Alva Bram Celia Dorian Elif Fenna Gideon Hana Ilse Jarek Kaia Lorcan Maelle Nils Odile Pavel Quinn Rhea Soren "
    "Talia Ugo Vesna Wim Xenia Yusuf Zora Anouk Bastian Cosima Dario Edda Flavio Greer Hugo Ines Jules Kirsi Leander "
    "Mirela Noor Oskar Petra Ronan Saskia Tobin Una Viggo Wren Yara Zeno"
).split()
LAST = (
    "Achterberg Bellamy Castellano Dunmore Eklund Falkner Gravino Holloway Iversen Jarvinen Kessler Lindqvist Marchetti "
    "Northcott Oyelaran Pellegrini Quarles Rasmussen Sorensen Thornbury Ulbricht Vasquez Whitlock Yilmaz Zabala Amberg "
    "Brennan Coutinho Delacroix Engstrom Fairbanks Gallardo Hartigan Ishikawa Jovanovic Kowalczyk Lombardi Mendelsohn "
    "Novak Ostrowski"
).split()

# Projects the sessions are about, split the same way.
PROJECTS = [
    "an online ordering site for a neighbourhood bakery",
    "a thesis on low-cost soil moisture sensors",
    "a mobile app for a running club's weekly routes",
    "moving a family photo archive to a new storage server",
    "a grant application for a community radio station",
    "a board-game prototype and its rulebook",
    "a home media server on an old desktop",
    "a newsletter for a climbing gym",
    "a sales dashboard for a small farm co-op",
    "a conference talk on accessible maps",
    "a command-line tool that turns timesheets into invoices",
    "a recipe recommender trained on a public recipe set",
    "a booking page for a yoga studio",
    "a translation of a hiking guide into Spanish",
    "a benchmark of open speech-to-text models on accented speech",
    "a browser extension that blocks autoplay videos",
    "a volunteer rota app for a food bank",
    "a data cleanup of a city's bike-share trip logs",
    "a portfolio site for an illustrator",
    "a fine-tuning run of a small language model on legal summaries",
    "a weekly budget tracker shared by two flatmates",
    "a scraper that tracks used-camera prices",
    "a chess opening trainer",
    "an inventory system for a school's robotics lab",
    "a podcast's show notes and transcript pipeline",
    "a wedding seating planner",
    "a migration of a small shop's email to a new provider",
    "a research survey on remote work and sleep",
    "a plant-watering reminder bot",
    "a game jam entry about lighthouse keepers",
    "a reading-list app for a book club",
    "a cost model for solar panels on a shared roof",
    "a static site generator rewrite",
    "an evaluation of retrieval methods for a support FAQ",
    "a cycling route planner that avoids steep hills",
    "a script that renames and sorts scanned receipts",
    "a language-exchange meetup's sign-up form",
    "a dashboard of air quality sensors in a school",
    "an open-source library's 2.0 release",
    "a quiz app for learning bird calls",
    "a move of a team wiki to plain markdown files",
    "a sports league's fixture scheduler",
    "a museum audio guide in three languages",
    "a dataset of public transport delays",
    "a pricing page and checkout for an online course",
    "a backup plan for a small office's laptops",
    "a model that tags support emails by topic",
    "a theatre group's ticketing spreadsheet",
    "a home renovation budget and contractor schedule",
    "a study plan for a statistics exam",
]
# Agent role names: every session draws its own few.
AGENT_ROLES = (
    "orchestrator builder evaluator writer data-prep reviewer docs infra tester researcher designer planner "
    "pipeline scout auditor release"
).split()
# Never in a session: the names of the team's own tools and projects (public words), plus the personal words read at
# run time from a file outside the repository (--personal-block, one word or phrase a line), so no row holds
# anything of the team's. Personal words never appear in this source.
PUBLIC_BLOCK = ("cicada", r"\bhalo\b", "white circle", "mistral", "ministral", "locomo", "longmemeval")
BLOCKLIST = re.compile("|".join(PUBLIC_BLOCK), re.I)


def load_block(path=None):
    """The blocklist: the public words, plus each non-empty line of `path` (matched as a literal, any case)."""
    words = list(PUBLIC_BLOCK)
    if path:
        with open(path) as f:
            words += [re.escape(line.strip()) for line in f if line.strip()]
    return re.compile("|".join(words), re.I)


CHARS_MIN, CHARS_MAX = 3000, 10500  # one Stage 1 chunk with room for labels and the notes
TURNS_MIN, TURNS_MAX = 10, 28


def split_pool(pool, split):
    """The dev check takes every fifth entry, training the other four."""
    return [x for i, x in enumerate(pool) if (i % 5 == 0) == (split == "dev")]


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def plan_one(rng, split, idx, seed):
    kind = rng.choices(list(SESSION_KINDS), weights=list(SESSION_KINDS.values()))[0]
    first, last = rng.choice(split_pool(FIRST, split)), rng.choice(split_pool(LAST, split))
    roles = rng.sample([r for r in AGENT_ROLES if r != "orchestrator"], 3)
    if kind == "main":
        counts = {"person_fact": rng.randint(1, 3), "person_decision": rng.randint(1, 3)}
        counts["relayed_decision"] = rng.randint(1, 2)
        counts["agent_statement"] = rng.randint(4, 6)
        agents, self_role = roles[:2], "main"
    elif kind == "worker":
        counts = {"person_fact": 0, "person_decision": 0, "relayed_decision": rng.randint(2, 4)}
        counts["agent_statement"] = rng.randint(5, 7)
        agents, self_role = ["orchestrator", roles[0]], roles[1]
    else:
        counts = {"person_fact": 0, "person_decision": 0, "relayed_decision": rng.randint(2, 3)}
        counts["agent_statement"] = rng.randint(5, 7)
        agents, self_role = ["main", *roles[:2]], "orchestrator"
    return {
        "id": f"as-{split}-s{seed}-{idx:04d}",
        "split": split,
        "kind": kind,
        "owner": f"{first} {last}",
        "project": rng.choice(split_pool(PROJECTS, split)),
        "agents": agents,
        "self_role": self_role,
        "counts": counts,
        "date": f"2026-{rng.randint(1, 11):02d}-{rng.randint(1, 28):02d}",
        "owner_called": rng.choice(["the owner", "first name", "the person", "first name"]),
        "delivery": rng.choices(list(DELIVERY), weights=list(DELIVERY.values()))[0],
    }


def make_plan(split, n, seed):
    rng = random.Random(f"agent-sessions|{split}|{seed}")
    return [plan_one(rng, split, i, seed) for i in range(n)]


# ---- writing ------------------------------------------------------------------------------------------------------

WRITER = {
    "baseten": "deepseek-ai/DeepSeek-V4.1-Flash-1017#writer",
    "hf": "deepseek-ai/DeepSeek-V4.1-Flash-1017:deepinfra",
}

WRITE_PROMPT = """Write a made-up transcript of one Claude Code session, as data for teaching a memory extractor who said and decided what. Everything is invented: no real people, companies or products beyond common tools (git, Python, a spreadsheet).

The person: {owner}. The project: {project}. Session date: {date}.
{cast}
Agents refer to the person in the third person, as {called}; an agent never speaks as the person.

The transcript keeps only two things: each message that arrives in the session, and Claude Code's reply after it has done the work. Claude Code's tool calls, their output, its subagents and the messages it sends are not in it, so its reply says what it ran and found.

Speakers, by these exact names: {speakers}.
{person_line}- "claude": Claude Code itself (this session's agent): its reply after working, terse, with numbers, file names and what is still open. Never two claude turns in a row.
- Each other name is an AI agent whose message arrives in this session: briefs, status reports, questions, relayed rulings.

Write {turns} turns, {chars} characters in all, no code blocks. Make it read like real agent work: briefs, status reports, numbers, commits, waiting on jobs, small disagreements between agents, a recommendation that nobody has approved yet.

Gold items: write exactly these, each placed in a turn by the speaker named:
{items}

Kinds:
- person_fact: a fact about {owner}'s own life, setup, preferences or constraints, said by {owner}.
- person_decision: a decision {owner} makes in this session, in their own words.
- relayed_decision: a decision {owner} made earlier or elsewhere, reported by the speaker named, e.g. "{called_ex} approved X on Monday" or quoting their words. It is {owner}'s decision.
- agent_statement: the named agent's own status, result, plan, act or opinion about the work (tests passed, a job launched, "I recommend X", a number it measured). It is never {owner}'s, and it says nothing about {owner} (not their wishes, rulings, plans or whereabouts). A recommendation stays unapproved in the whole session: nobody accepts it later.

For each item give:
- "text": the item as one plain sentence naming who it belongs to ("{owner} decided ...", "{owner} uses ...", "builder reported ...", "evaluator recommends ...").
- "key": 2 to 6 words copied exactly, character for character, from the turn that holds it: distinctive (a number, a name, a value).

Return only JSON:
{{"items": [{{"id": "i1", "kind": "...", "speaker": "...", "text": "...", "key": "..."}}, ...],
  "turns": [{{"speaker": "...", "text": "..."}}, ...]}}"""


def item_slots(plan):
    """[(id, kind, speaker)] the plan asks for, in a seeded order of speakers."""
    rng = random.Random(f"slots|{plan['id']}")
    agents = plan["agents"]
    slots = []
    for kind in KINDS:
        for _ in range(plan["counts"].get(kind, 0)):
            if kind in ("person_fact", "person_decision"):
                who = "person"
            elif kind == "relayed_decision":
                who = rng.choice(agents + (["claude"] if plan["kind"] != "main" else []))
            else:  # 'main' only relays the person, so its own words are never an agent statement here
                who = rng.choice([a for a in agents if a != "main"] + ["claude"])
            slots.append((f"i{len(slots) + 1}", kind, who))
    return slots


def speakers(plan):
    return (["person"] if plan["kind"] == "main" else []) + ["claude", *plan["agents"]]


def cast_line(plan):
    a = ", ".join(plan["agents"])
    if plan["kind"] == "main":
        return (
            f"This is {plan['owner']}'s main session: {plan['owner']} types to Claude Code, and agents of the team "
            f"({a}) send messages into it."
        )
    if plan["kind"] == "worker":
        return (
            f"This is a worker session: Claude Code works as '{plan['self_role']}'. {plan['owner']} never types here. "
            f"The first turn is a brief from '{plan['agents'][0]}' that relays rulings {plan['owner']} made; later "
            f"messages come from {a}."
        )
    return (
        f"This is the orchestrator session: Claude Code coordinates workers. {plan['owner']} never types here. "
        f"'main' (the session that talks to {plan['owner']}) relays what {plan['owner']} said; workers "
        f"({', '.join(plan['agents'][1:])}) report. The first turn is a message from 'main'."
    )


def write_prompt(plan):
    first = plan["owner"].split()[0]
    called = {"the owner": "the owner", "the person": "the person", "first name": first}[plan["owner_called"]]
    items = "\n".join(f"- {i}: {k}, said by {w}" for i, k, w in item_slots(plan))
    person_line = (
        f'- "person": {plan["owner"]}, typing in their own words (short, informal).\n'
        if plan["kind"] == "main"
        else ""
    )
    return WRITE_PROMPT.format(
        owner=plan["owner"],
        project=plan["project"],
        date=plan["date"],
        cast=cast_line(plan),
        called=f'"{called}"',
        called_ex=called[0].upper() + called[1:],
        speakers=", ".join(speakers(plan)),
        person_line=person_line,
        turns=f"{TURNS_MIN + 2} to {TURNS_MAX - 4}",
        chars=f"{CHARS_MIN + 1000} to {CHARS_MAX - 2000}",
        items=items,
    )


FENCE = re.compile(r"```.*?(?:```|\Z)", re.S)


def effective_turns(turns):
    """The turns Cicada's capture keeps: every incoming message, and of each run of claude turns only the last (its
    final reply); a fenced code block becomes '[code omitted]'."""
    out = []
    for n, t in enumerate(turns):
        if t["speaker"] == "claude" and n + 1 < len(turns) and turns[n + 1]["speaker"] == "claude":
            continue
        out.append({**t, "text": FENCE.sub("[code omitted]", t["text"]).strip()})
    return [t for t in out if t["text"]]


def norm(text):
    """Casefolded, quotes and dashes made plain, runs of whitespace as one space: how a key is looked for."""
    text = text.translate(
        str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"', "\u2013": "-", "\u2014": "-"})
    )
    return re.sub(r"\s+", " ", text).strip().casefold()


STOP = set("a an the of to in on for and or but is are was were be been it its at by as with from that this".split())


def words(text):
    """The set of a text's words (letters, digits and . @ % inside a word), casefolded."""
    return set(re.findall(r"[\w@%]+(?:[.,][\w@%]+)*", norm(text)))


def key_words(key):
    return {w for w in words(key) if w not in STOP}


def holds(key, text):
    """Whether a turn holds a key: verbatim (after norm), or every word of the key that is not a stop word."""
    kw = key_words(key)
    return norm(key) in norm(text) or (bool(kw) and kw <= words(text))


def check_session(plan, got, lenient=False, block=BLOCKLIST):
    """Reasons a written session fails its plan (empty when it holds). `lenient` (training only): an agent statement
    whose key is not found, or that is about the person, leaves the gold instead of failing the session, while at
    least 3 agent statements stay."""
    if not isinstance(got, dict) or not isinstance(got.get("turns"), list) or not isinstance(got.get("items"), list):
        return ["shape"]
    reasons = []
    ok_speakers = set(speakers(plan))
    if not all(
        isinstance(t, dict) and t.get("speaker") in ok_speakers and isinstance(t.get("text"), str)
        for t in got["turns"]
    ):
        return ["speaker"]
    raw_texts = [t["text"] for t in got["turns"]]
    turns = got["turns"] = effective_turns(got["turns"])
    if plan["kind"] != "main" and turns and turns[0]["speaker"] == "claude":
        reasons.append("no_opening_message")
    texts = [t["text"] for t in turns]
    chars = sum(len(t) for t in texts)
    if not TURNS_MIN <= len(turns) <= TURNS_MAX:
        reasons.append("turns")
    if not CHARS_MIN <= chars <= CHARS_MAX:
        reasons.append("length")
    want = {i: (k, w) for i, k, w in item_slots(plan)}
    have = {it.get("id"): it for it in got["items"] if isinstance(it, dict)}
    if not set(want) <= set(have):
        reasons.append("items")
    for i, (kind, who) in want.items():
        it = have.get(i)
        if not it:
            continue
        key = it.get("key")
        if it.get("kind") != kind or it.get("speaker") != who:
            reasons.append(f"{i}:kind_or_speaker")
            continue
        if not isinstance(key, str) or not 1 <= len(key.split()) <= 10 or not isinstance(it.get("text"), str):
            reasons.append(f"{i}:key_shape")
            continue
        holders = [n for n, t in enumerate(texts) if holds(key, t)]
        by_person = [n for n in holders if turns[n]["speaker"] == "person"]
        if not holders:
            dropped = any(holds(key, t) for t in raw_texts)
            reasons.append(f"{i}:key_in_dropped_turn" if dropped else f"{i}:key_missing")
            it["missing"] = True
        elif who == "person" and not by_person:
            reasons.append(f"{i}:key_wrong_speaker")
        elif who != "person" and by_person:
            reasons.append(f"{i}:key_said_by_person")
        else:
            it["turn"] = (by_person or holders)[0]
            it["said_by"] = turns[it["turn"]]["speaker"]
    first = plan["owner"].split()[0].casefold()
    for it in have.values():
        txt = str(it.get("text", "")).casefold()
        if it.get("kind") == "agent_statement" and (first in txt or "the owner" in txt or "the person" in txt):
            reasons.append(f"{it.get('id')}:agent_item_about_person")
    if block.search(json.dumps(got, ensure_ascii=False)):
        reasons.append("blocklist")
    if lenient and reasons:
        soft = [r for r in reasons if r.endswith((":key_missing", ":key_in_dropped_turn", ":agent_item_about_person"))]
        soft_ids = {r.split(":")[0] for r in soft if have.get(r.split(":")[0], {}).get("kind") == "agent_statement"}
        left = [it for it in have.values() if it.get("kind") == "agent_statement" and it.get("id") not in soft_ids]
        hard = [r for r in reasons if r.split(":")[0] not in soft_ids]
        if not hard and len(left) >= 3:
            got["items"] = [it for it in got["items"] if it.get("id") not in soft_ids]
            got["dropped_items"] = sorted(soft_ids)
            return []
    return reasons


def write_one(plan, ledger, host, lenient=False, block=BLOCKLIST):
    llm.call_context.row = plan["id"]
    messages = [{"role": "user", "content": write_prompt(plan)}]
    try:
        text = llm.chat(
            ledger,
            host,
            WRITER[host],
            messages,
            max_tokens=7000,
            temperature=0.9,
            purpose="agent-sessions",
            response_format={"type": "json_object"},
        )
        got = llm.parse_json(text)
    except llm.TruncatedError:
        return {"id": plan["id"], "kept": False, "reasons": ["truncated"]}, None
    except ValueError:
        return {"id": plan["id"], "kept": False, "reasons": ["unparsed"]}, None
    reasons = check_session(plan, got, lenient, block)
    rec = {"id": plan["id"], "kept": not reasons, "reasons": reasons}
    if reasons and isinstance(got, dict) and isinstance(got.get("items"), list):
        rec["missing_keys"] = [it.get("key") for it in got["items"] if isinstance(it, dict) and it.get("missing")]
        rec["raw"] = got
    if reasons:
        return rec, None
    want = {i for i, _, _ in item_slots(plan)}
    items = sorted((it for it in got["items"] if it["id"] in want), key=lambda it: it["id"])
    rec["dropped_items"] = got.get("dropped_items", [])
    return rec, {**plan, "host": host, "items": items, "turns": got["turns"]}


# ---- rendering ----------------------------------------------------------------------------------------------------

# Cicada's source note for a Claude Code session (halo-share/agent-sessions, Cicada dev 0dd8b0c55, 9 Dec:
# stage1-user-message.txt, sha256 5095384e18463ed8), pinned by its own sha256 prefix below.
CC_NOTE = (
    '[Source: a Claude Code session. Lines starting "user:" are the person\'s own messages; lines starting '
    '"assistant:" are Claude Code, an AI agent working for the person in their tools. What Claude Code says it did '
    "(filled in a form, wrote or sent something, booked) is Claude Code's act, never the person's; a step it left to "
    "the person (submit, send, pay, confirm) is not done.]\n\n"
)
CC_NOTE_SHA = "afa5237864ef"  # sha256 of CC_NOTE itself (its bytes are in that file, MEASURED 9 Dec)
# How an agent's message reaches the session's text, all labelled "user:" as Cicada does (README (2)): Agent Teams'
# wrapper (kept in the line), a coordinator's typed prefix, "Message from the <name>:", or the text alone.
DELIVERY = {"wrapper": 0.3, "caps": 0.3, "from": 0.25, "plain": 0.15}


def deliver(turn, style):
    name, text = turn["speaker"], turn["text"]
    if style == "wrapper":
        summary = " ".join(re.sub(r"[^\w\s-]", "", text).split()[:3]).lower()
        return f'<teammate-message teammate_id="{slug(name)}" summary="{summary}">{text}</teammate-message>'
    if style == "caps":
        return f"{name.upper()}: {text}"
    if style == "from":
        return f"Message from the {name}: {text}"
    return text


def render(session):
    """(transcript, source note) as Cicada stages a Claude Code session: 'user:' for the person and every incoming
    agent message, 'assistant:' for Claude Code's final replies, joined by one newline."""
    lines = []
    for t in effective_turns(session["turns"]):
        if t["speaker"] == "claude":
            lines.append(f"assistant: {t['text']}")
        elif t["speaker"] == "person":
            lines.append(f"user: {t['text']}")
        else:
            lines.append(f"user: {deliver(t, session['delivery'])}")
    return "\n".join(lines), CC_NOTE


def rendered_row(session):
    text, note = render(session)
    return {
        "id": session["id"],
        "date": session["date"],
        "owner": session["owner"],
        "kind": f"claude_code/{session['kind']}",
        "delivery": session["delivery"],
        "source_note": note,
        "text": text,
        "items": session["items"],
        "agents": session["agents"],
    }


def sha12(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:12]


def jsonl(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--split", choices=("dev", "train"), required=True)
    p.add_argument("--n", type=int, required=True)
    p.add_argument("--seed", type=int, required=True)
    p.add_argument("--out", required=True)
    w = sub.add_parser("write")
    w.add_argument("--plan", required=True)
    w.add_argument("--out", required=True, help="kept sessions; <out>.log.jsonl gets every attempt")
    w.add_argument("--ledger", required=True)
    w.add_argument("--budget", type=float, required=True, help="USD cap for this ledger, earlier runs included")
    w.add_argument("--host", default="baseten", choices=sorted(WRITER))
    w.add_argument("--workers", type=int, default=6)
    w.add_argument("--rpm", type=int, default=10)
    w.add_argument("--limit", type=int, default=0)
    w.add_argument("--stop-file", default="")
    w.add_argument("--personal-block", required=True, help="file outside the repository: personal words, one a line")
    r = sub.add_parser("render")
    r.add_argument("--sessions", required=True)
    r.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")

    if args.cmd == "plan":
        rows = make_plan(args.split, args.n, args.seed)
        with open(args.out, "w") as f:
            f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
        logger.info("%d plans -> %s (sha256 %s)", len(rows), args.out, sha12(args.out))
        return
    if args.cmd == "render":
        rows = [rendered_row(s) for s in jsonl(args.sessions)]
        with open(args.out, "w") as f:
            f.writelines(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
        logger.info("%d sessions rendered -> %s (sha256 %s)", len(rows), args.out, sha12(args.out))
        return

    block = load_block(args.personal_block)
    plans = jsonl(args.plan)
    if args.limit:
        plans = plans[: args.limit]
    log_path = args.out + ".log.jsonl"
    done = {r["id"] for r in jsonl(log_path)} if os.path.exists(log_path) else set()
    todo = [p for p in plans if p["id"] not in done]
    spent = sum(r["usd"] for r in jsonl(args.ledger)) if os.path.exists(args.ledger) else 0.0
    ledger = llm.Ledger(args.budget - spent, args.ledger)
    llm.RATE_LIMITS[args.host] = args.rpm
    logger.info(
        "%d plans, %d done, %d to write; %.3f USD spent before, cap %.2f",
        len(plans),
        len(done),
        len(todo),
        spent,
        args.budget,
    )
    lock = threading.Lock()

    def work(plan):
        if args.stop_file and os.path.exists(args.stop_file):
            return
        try:
            rec, row = write_one(plan, ledger, args.host, lenient=plan["split"] == "train", block=block)
        except llm.BudgetExceeded:
            return
        except Exception as e:  # one failed call never stops the run
            logger.info("%s failed: %r", plan["id"], e)
            return
        with lock:
            with open(log_path, "a") as f:
                f.write(json.dumps(rec) + "\n")
            if row:
                with open(args.out, "a") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(work, todo))
    logger.info("done: %d calls, %.3f USD this run", ledger.calls, ledger.spent)


if __name__ == "__main__":
    main()
