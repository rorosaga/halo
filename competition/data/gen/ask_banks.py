"""Ask-loop questions over the two training sources, each with the bank its tools search and its gold.

- LongMemEval_S (MIT): one bank per question (its haystack). Sessions are sorted by time like Cicada's benchmark loader
  (benchmarks/public/datasets.py: user is the person, assistant the agent, empty turns dropped, title "Chat · day");
  the evidence is every turn marked has_answer. Questions whose id ends in _abs are unanswerable.
- Our dialog banks (gen.picker_dialog's train build): one bank per planned history between the person and a friend.
  A null twin's bank has the supporting messages and the replies to them taken out, so nothing in it answers.

Each question is a dict: {"qid", "source", "bank_id", "question", "today", "answer" (None for a null), "null",
"kind", "evidence": [(episode id, turn)], "names": [entity names], "bank": ask_sim.Bank}.
"""

import datetime as dt
import json
import re
from zoneinfo import ZoneInfo

from . import ask_sim
from .picker_dialog import bank_turns, make_plan

LME_SOURCE = "import"  # the label Cicada's benchmark staging gives
DIALOG_SOURCE = "import"


LOCAL = ZoneInfo("Europe/Madrid")  # the day Cicada shows is the machine's local day


def _lme_time(text):
    m = re.match(r"(\d{4})/(\d{2})/(\d{2}) \(\w+\) (\d{2}):(\d{2})", str(text))
    if not m:
        raise ValueError(f"unrecognised LongMemEval time: {text!r}")
    y, mo, d, h, mi = map(int, m.groups())
    return dt.datetime(y, mo, d, h, mi, tzinfo=dt.UTC)


def _local_day(t):
    return t.astimezone(LOCAL).date().isoformat()


def lme_question(item):
    sessions = []
    for sid, when, turns in zip(
        item["haystack_session_ids"], item["haystack_dates"], item["haystack_sessions"], strict=True
    ):
        kept = [t for t in turns if str(t.get("content") or "").strip()]
        if kept:
            sessions.append((str(when), sid, kept))
    sessions.sort(key=lambda s: _lme_time(s[0]))  # stable, as Cicada's sort by start time
    # The id carries the start's UTC day; every day shown (header and turns) is the local day, as the team trains on.
    ids = ask_sim.episode_ids([_lme_time(w).date().isoformat() for w, _, _ in sessions])
    episodes, evidence, answer_eps = [], [], []
    gold_sessions = set(item.get("answer_session_ids") or [])
    for eid, (when, sid, turns) in zip(ids, sessions, strict=True):
        start = _lme_time(when)
        day = _local_day(start)
        ts = []
        for k, t in enumerate(turns, 1):
            who = "person" if t.get("role") == "user" else "agent"
            turn_day = _local_day(start + dt.timedelta(seconds=30 * (k - 1)))
            ts.append(ask_sim.Turn(k, who, str(t["content"]).strip(), turn_day))
            if t.get("has_answer"):
                evidence.append((eid, k))
        if sid in gold_sessions:
            answer_eps.append(eid)
        episodes.append(ask_sim.Episode(eid, day, f"Chat · {day}", ts, source=LME_SOURCE))
    null = str(item["question_id"]).endswith("_abs")
    return {
        "qid": str(item["question_id"]),
        "source": "lme",
        "bank_id": "lme-" + str(item["question_id"]),
        "question": item["question"],
        "today": _local_day(_lme_time(item["question_date"])),
        "answer": None if null else str(item["answer"]),
        "gold_text": str(item["answer"]),
        "null": null,
        "kind": item["question_type"],
        "evidence": evidence,
        "answer_episodes": answer_eps,
        "names": [],
        "owner": None,
        "friend": None,
        "bank": ask_sim.Bank(episodes),
    }


def lme_questions(path, ids):
    """The LongMemEval_S questions whose ids are in `ids`, in file order."""
    wanted = set(ids)
    with open(path) as f:
        data = json.load(f)
    return [lme_question(x) for x in data if x["question_id"] in wanted]


def dialog_bank(plan, sessions, drop=frozenset()):
    """An ask_sim.Bank of a written dialog bank, without the (episode id, turn) messages in `drop`; later turns of a
    chat are renumbered, as if the dropped messages had never been said."""
    friend = plan["names"]["B"]
    by_ep = {}
    for t in bank_turns(plan, sessions):
        if (t["id"], t["turn"]) in drop:
            continue
        by_ep.setdefault((t["date"], t["id"]), []).append(t)
    episodes = []
    for (day, eid), ts in sorted(by_ep.items()):
        turns = [ask_sim.Turn(k, t["speaker"], t["text"]) for k, t in enumerate(ts, 1)]
        episodes.append(
            ask_sim.Episode(eid, day, f"Chat · {day}", turns, DIALOG_SOURCE, f"With: {friend}.", with_name=friend)
        )
    return ask_sim.Bank(episodes)


def renumber(evidence, drop):
    """Evidence (episode id, turn) pairs after `drop` was taken out of their chats."""
    out = []
    for eid, turn in evidence:
        if (eid, turn) in drop:
            continue
        out.append((eid, turn - sum(1 for e, t in drop if e == eid and t < turn)))
    return out


def dialog_questions(rows_path, banks_path, seed=3, names="train"):
    """Every row of a dialog build's rows file as an Ask question over its bank."""
    with open(banks_path) as f:
        banks = {b["bank"]: b for b in map(json.loads, f)}
    plans, plain = {}, {}
    out = []
    with open(rows_path) as f:
        for line in f:
            r = json.loads(line)
            meta = r["meta"]
            b = meta["bank"]
            if b not in plans:
                plans[b] = make_plan(seed, b, names)
                plain[b] = dialog_bank(plans[b], banks[b]["sessions"])
            plan = plans[b]
            null = meta["kind"] == "null"
            names_in = [plan["names"]["A"], plan["names"]["B"]]
            if null:
                drop = frozenset((s["id"], s["turn"] + k) for s in meta["support"] for k in (0, 1))
                bank = dialog_bank(plan, banks[b]["sessions"], drop)
                evidence = []
            else:
                bank = plain[b]
                evidence = [(e["id"], e["turn"]) for e in r["gold"]["evidence"]]
            out.append(
                {
                    "qid": r["id"],
                    "source": "dialog",
                    "bank_id": f"pd-{seed}-{b:04d}",
                    "question": r["question"],
                    "today": r["date"],
                    "answer": None if null else r["gold"]["answer"],
                    "gold_text": r["gold"]["answer"],
                    "null": null,
                    "kind": meta["null_of"] if null else meta["kind"],
                    "evidence": evidence,
                    "answer_episodes": sorted({e for e, _ in evidence}),
                    "names": [n for n in names_in if n in r["question"]] or names_in,
                    "support_words": [s.get("words", "") for s in meta["support"]],
                    "owner": plan["names"]["A"],
                    "friend": plan["names"]["B"],
                    "bank": bank,
                }
            )
    return out
