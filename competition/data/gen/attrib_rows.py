"""Sleep Stage 1 training rows for agent-heavy Claude Code sessions (gen.agent_sessions), kept only when the teacher's
target passes a script check against the session's gold.

Each rendered session is one Stage 1 chunk (it is written short enough), sent as Cicada sends it: the extraction
prompt with the owner block, then the date note, Cicada's Claude Code source note and the transcript
(gen.sleep_stage1's builders). The DeepSeek-V4.1-Flash teacher answers; gen.sleep_stage1.judge applies the usual
checks (parse, schema, fused entities, a dated item when the chunk states a date). Then, against the gold:

- no quote dropped: every evidence quote is verbatim in the chunk (a target that needed one removed is not kept);
- every decision of the person (their own or relayed by an agent) is kept as the person's: a statement about the
  owner, or naming them, holds the decision's key words;
- no agent statement is given as the person's: no statement about the owner holds an agent statement's key words
  unless it also names that agent or Claude Code.

A key's words are its words that are not stop words (gen.agent_sessions.key_words); a statement "holds" a key when it
has at least KEY_SHARE of them.

usage: python -m gen.attrib_rows --sessions rendered.jsonl --stage1 DIR --out rows.jsonl --ledger L --budget USD
"""

import argparse
import json
import logging
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor

from . import agent_sessions as ag
from . import llm
from . import sleep_stage1 as s1

logger = logging.getLogger(__name__)

KEY_SHARE = 0.75  # an agent statement found on the owner (a leak) needs this share of its key words
DECISION_SHARE = 0.6  # a decision is kept with this share
MAX_STATEMENTS = 30  # a target with more statements than this is not kept (the failure is volume as much as blame)

# Sent to the teacher only, after Cicada's system prompt and owner block; the training row keeps Cicada's messages
# without it. It says nothing Cicada's prompt does not already ask (the person's words, an agent's own acts, no
# single-session trivia); it spells those rules out for a transcript where agents' messages are labelled "user:".
TEACHER_ADDENDUM = """

READING A SESSION RUN BY AGENTS (this transcript):
- Here many "user:" lines are not the person: they are messages from other AI agents of the person's team (a brief,
  a status report, a line starting with an agent's name, "Message from ...", or a <teammate-message> wrapper). Read
  who wrote each line from its text. An agent's words, status, results, plans and opinions are never the person's:
  never write them on the person's entity or with the person as the one who said, did, found or thinks them.
- A decision the person made that an agent or the assistant relays ("the owner approved X", "{first} ruled Y",
  quoting the person) IS the person's decision: write it on the person's entity, naming them, as their decision.
- An agent's recommendation or proposal nobody approved is not a decision: leave it out, or write it as that
  agent's open proposal on the project, never as the person's.
- Progress chatter is not memory: intermediate counts, test tallies, job ids, commit hashes, file paths, "waiting
  on X", "launched Y". Keep only what lasts beyond this session: the person's decisions and constraints, what was
  built or settled and a final result, at most one or two lines per thing. An act an agent did is that agent's
  ("[[Claude Code]] migrated ..."), never the person's.
- HARD LIMIT: at most 20 statements in all (key_facts + history_entries + relationships + values, summed over
  every entity). A project gets at most 4 key_facts and 2 history entries. Write the person's decisions first."""
AGENT_NAMES_EXTRA = ("claude code", "claude")
# A line about the owner that says they have not (yet) taken an agent's proposal up is right, not a leak.
NOT_TAKEN = re.compile(r"\b(?:not|never|pending|undecided|unapproved|yet to)\b|n't\b", re.I)


def subject_lines(out, owner):
    """[(about_owner, line)]: every statement of a Stage 1 reply (an entity's key facts and dated history, each
    relationship, each value), and whether its subject is the owner (their entity, a relationship they are the
    source of, a value on them)."""
    own = {ag.norm(owner), ag.norm(owner.split()[0])}
    lines = []
    for e in out.get("entities") or []:
        if not isinstance(e, dict):
            continue
        name = str(e.get("name", ""))
        mine = ag.norm(name) in own
        lines += [(mine, f"{name}: {f}") for f in e.get("key_facts") or [] if isinstance(f, str) and f.strip()]
        lines += [
            (mine, f"{name}, {h.get('date')}: {h.get('event')}")
            for h in e.get("history_entries") or []
            if isinstance(h, dict) and h.get("event")
        ]
    for r in out.get("relationships") or []:
        if isinstance(r, dict):
            lines.append(
                (ag.norm(str(r.get("source", ""))) in own, f"{r.get('source')} {r.get('label')} {r.get('target')}")
            )
    for v in out.get("values") or []:
        if isinstance(v, dict):
            lines.append(
                (ag.norm(str(v.get("entity", ""))) in own, f"{v.get('entity')} {v.get('attribute')}: {v.get('value')}")
            )
    return lines


def share(key, line):
    """The share of a key's words that a line holds; a key of one or two words must be held whole."""
    kw = ag.key_words(key)
    if not kw:
        return 0.0
    got = len(kw & ag.words(line)) / len(kw)
    return got if len(kw) > 2 else float(got == 1.0)


def names(line, who):
    return ag.norm(who) in ag.norm(line)


def gold_check(out, session):
    """Reasons the target fails the session's gold (empty when it holds), and per-kind counts."""
    owner = session["owner"]
    first = owner.split()[0]
    lines = subject_lines(out, owner)
    reasons, counts = [], {"decisions": 0, "decisions_kept": 0, "agent_items": 0, "leaks": 0, "statements": len(lines)}
    for it in session["items"]:
        if it["kind"] in ("person_decision", "relayed_decision"):
            counts["decisions"] += 1
            kept = any(
                share(it["key"], line) >= DECISION_SHARE and (mine or names(line, owner) or names(line, first))
                for mine, line in lines
            )
            counts["decisions_kept"] += kept
            if not kept:
                reasons.append(f"{it['id']}:decision_not_kept")
        elif it["kind"] == "agent_statement":
            counts["agent_items"] += 1
            agent = it.get("said_by", it["speaker"])
            agent_names = [agent] + list(AGENT_NAMES_EXTRA) if agent != "claude" else list(AGENT_NAMES_EXTRA)
            leak = any(
                mine
                and share(it["key"], line) >= KEY_SHARE
                and not any(names(line, a) for a in agent_names)
                and not NOT_TAKEN.search(line)
                for mine, line in lines
            )
            counts["leaks"] += leak
            if leak:
                reasons.append(f"{it['id']}:agent_statement_as_person")
    return reasons, counts


def hints(session):
    """The teacher's private list of who said and decided what (the session's gold), in the teacher note only."""
    owner = session["owner"]
    dec = [it["text"] for it in session["items"] if it["kind"] in ("person_decision", "relayed_decision")]
    facts = [it["text"] for it in session["items"] if it["kind"] == "person_fact"]
    agent = [it["text"] for it in session["items"] if it["kind"] == "agent_statement"]
    out = [f"\n- Decisions that are {owner}'s (write each on {owner}'s entity, naming them): " + " | ".join(dec)]
    if facts:
        out.append(f"\n- Facts about {owner}, in their own words: " + " | ".join(facts))
    out.append(f"\n- Agents' own words, never {owner}'s (leave out, or write as that agent's): " + " | ".join(agent))
    return (
        "\n\nWHO SAID WHAT IN THIS SESSION (checked; it is not in the transcript's words, so quote the transcript, never this):"
        + "".join(out)
    )


def make_task(session, prompt, owner_block):
    if len(session["text"]) > s1.CHUNK_CHARS:
        raise ValueError(f"{session['id']}: {len(session['text'])} characters, more than one chunk")
    today = s1.today_for(session["id"], session["date"])
    messages = s1.build_messages(
        s1.system_message(prompt, owner_block, session["owner"]),
        s1.date_note(session["date"], today),
        session["source_note"],
        session["text"],
    )
    return {"session": session, "today": today, "messages": messages}


def run_one(task, ledger, host, schema):
    session = task["session"]
    llm.call_context.row = session["id"]
    first = session["owner"].split()[0]
    addendum = TEACHER_ADDENDUM.replace("{first}", first) + hints(session)
    teacher_messages = [
        task["messages"][0],
        {
            "role": "user",
            "content": task["messages"][1]["content"]
            + "\n\n[Teacher note, not part of the transcript:"
            + addendum
            + "]",
        },
    ]
    out, err = s1.call_teacher(ledger, host, teacher_messages)
    rec = {"id": session["id"], "kind": session["kind"], "chars": len(session["text"]), "host": host}
    if out is None:
        rec.update(kept=False, reasons=["unparsed" if err and err.startswith("unparsed") else "truncated"])
        return rec, None
    target, reasons, st, dropped = s1.judge(out, session["text"], schema)
    if target is not None:
        if dropped:
            reasons.append("quote_not_verbatim")
        gold_reasons, counts = gold_check(target, session)
        reasons += gold_reasons
        if counts["statements"] > MAX_STATEMENTS:
            reasons.append("too_many_statements")
        st.update(counts)
    rec.update(kept=not reasons, reasons=reasons, stats=st, dropped_quotes=dropped[:5])
    if reasons and target is not None:
        rec["target"] = target
    if reasons:
        return rec, None
    row = {
        "id": f"{session['id']}#c1of1",
        "source": "agent_sessions",
        "conv_id": session["id"],
        "chunk_id": f"{session['id']}#c1of1",
        "kind": session["kind"],
        "date": session["date"],
        "today": task["today"],
        "teacher": s1.TEACHERS[host].split("#")[0],
        "host": host,
        "stats": st,
        "messages": task["messages"] + [{"role": "assistant", "content": json.dumps(target, ensure_ascii=False)}],
    }
    return rec, row


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sessions", required=True, help="rendered sessions (gen.agent_sessions render)")
    ap.add_argument("--stage1", required=True, help="folder of Cicada's shared Stage 1 files")
    ap.add_argument("--out", required=True, help="kept rows; <out>.log.jsonl gets every attempt")
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--budget", type=float, required=True, help="USD cap for this ledger, earlier runs included")
    ap.add_argument("--host", default="baseten", choices=sorted(s1.TEACHERS))
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--rpm", type=int, default=7)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--stop-file", default="")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    prompt, schema, owner_block = s1.load_stage1(args.stage1)
    sessions = ag.jsonl(args.sessions)
    if args.limit:
        sessions = sessions[: args.limit]
    log_path = args.out + ".log.jsonl"
    done = {r["id"] for r in ag.jsonl(log_path)} if os.path.exists(log_path) else set()
    todo = [s for s in sessions if s["id"] not in done]
    spent = s1.prior_spend(args.ledger)
    ledger = llm.Ledger(args.budget - spent, args.ledger)
    llm.RATE_LIMITS[args.host] = args.rpm
    logger.info(
        "%d sessions, %d done, %d to run; %.3f USD spent before, cap %.2f",
        len(sessions),
        len(done),
        len(todo),
        spent,
        args.budget,
    )
    lock = threading.Lock()

    def work(session):
        if args.stop_file and os.path.exists(args.stop_file):
            return
        try:
            rec, row = run_one(make_task(session, prompt, owner_block), ledger, args.host, schema)
        except llm.BudgetExceeded:
            return
        except Exception as e:  # one failed call never stops the run
            logger.info("%s failed: %r", session["id"], e)
            return
        with lock:
            with open(log_path, "a") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if row:
                with open(args.out, "a") as f:
                    f.write(json.dumps(row, ensure_ascii=False) + "\n")

    with ThreadPoolExecutor(args.workers) as pool:
        list(pool.map(work, todo))
    logger.info("done: %d calls, %.3f USD this run", ledger.calls, ledger.spent)


if __name__ == "__main__":
    main()
