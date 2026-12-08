"""Source conversations for the Sleep Stage 1 rows (gen.sleep_stage1): public or synthetic only, rendered as Cicada
stages a chat for Stage 1 (its episode_staging: one "<speaker>: <text>" line a turn, joined by one newline, no
timestamps; speakers `user`, `assistant`, and `speaker:<id>` for another person, with a source note).

- export_ai: our synthetic AI chats, train split of the final export (whole sources), parsed back into turns from
  their four styles; a tool result is an assistant turn.
- export_human: our synthetic human chats of exactly two speakers (the owner and one other), from whatsapp, slack,
  plain and JSON exports; group chats and email are left out until Cicada's note for them is known.
- dialog: single chats of the synthetic picker banks (seed 3, train names), each with its planned date.
- lme: LongMemEval_S sessions (MIT) of the 400 training questions, never a session that any of the 100 held-out
  questions holds.
- (the later chatv2 human chats are not read: every train-split one is already in the export, MEASURED 8 Dec.)

Sleep-dev's chats are left out by id, by id + '-c' and by content sha256. No LoCoMo file is read.

usage: python -m gen.sleep_sources --export train.jsonl --banks banks.jsonl --lme lme.json --lme-split split.json
       --exclude sleep-dev.ids.tsv --out convs.jsonl
"""

import argparse
import datetime as dt
import hashlib
import json
import logging
import random
import re
import unicodedata

from . import picker_dialog as pd

logger = logging.getLogger(__name__)

# Conversations wanted per source (850 in all; ESTIMATE of 600-700 kept).
MIX = {"export_ai": 300, "export_human": 120, "lme_evidence": 180, "lme_filler": 50, "dialog": 200}
LME_OWNERS = "train"  # owner names for LongMemEval's unnamed user, from the picker banks' invented train names

# Cicada's source note for a two-person text-message chat (format-check/stage1-user-two-people.txt, 8 Dec).
TEXT_NOTE = (
    '[Source: a text-message conversation. Lines starting "user:" are the person\'s own messages. Lines starting '
    '"speaker:" are messages from {name}, someone else: their words, never the person\'s. "I", "me" or "my" in such '
    "a line is {name}.]\n\n"
)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def load_exclude(path):
    ids, shas = set(), set()
    with open(path) as f:
        for line in f:
            parts = line.split()
            if parts:
                ids.add(parts[0])
                shas.update(parts[1:2])
    return ids, shas


def excluded(conv_id, text, ids, shas):
    return conv_id in ids or any(conv_id.startswith(i + "-c") for i in ids) or sha(text) in shas


# ---- rendering ----------------------------------------------------------------------------------------------------


def slug(name):
    """'Bob Example' -> 'bob-example' (accents dropped)."""
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")


def render_turns(turns):
    """[(speaker label, text)] as Cicada's transcript: '<label>: <text>' joined by one newline."""
    return "\n".join(f"{label}: {text.strip()}" for label, text in turns if text.strip())


def two_person(turns, owner):
    """(transcript, source note) for a chat of the owner and one other person; None for any other cast."""
    names = {s for s, _ in turns}
    others = names - {owner}
    if owner not in names or len(others) != 1:
        return None
    other = others.pop()
    labelled = [("user" if s == owner else f"speaker:{slug(other)}", t) for s, t in turns]
    return render_turns(labelled), TEXT_NOTE.format(name=other)


_AI_HEADERS = {
    "markdown": re.compile(r"(?:^|\n\n)## (User|Assistant|Tool result \([^)\n]*\))\n"),
    "plain": re.compile(r"(?:^|\n\n)(User|Assistant|Tool result \([^)\n]*\)): "),
    "bracket": re.compile(r"(?:^|\n\n)\[(user|assistant|tool:[^\]\n]*)\]\n"),
}


def ai_turns(content, style):
    """[(user|assistant, text)] from an AI chat rendered by gen.render; a tool turn becomes an assistant turn."""
    if style == "json":
        msgs = json.loads(content)
        return [("user" if m["role"] == "user" else "assistant", m["content"]) for m in msgs]
    pat = _AI_HEADERS[style]
    marks = list(pat.finditer(content))
    turns = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(content)
        role = "user" if m.group(1).lower() == "user" else "assistant"
        turns.append((role, content[m.end() : end]))
    return turns


def human_turns(content, style, names):
    """[(speaker name, text)] from a human chat rendered by gen.render (not email); `names` are its cast."""
    if style == "json_export":
        return [(m["from"], m["text"]) for m in json.loads(content)["messages"]]
    if style == "whatsapp":
        pat = re.compile(r"^\d\d/\d\d/\d{4}, \d\d:\d\d - (.+?): ", re.M)
    elif style == "slack":
        pat = re.compile(r"^(.+?)  \w{3} \d\d \w{3}, \d\d:\d\d\n", re.M)
    elif style == "plain_named":
        pat = re.compile(r"^(" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r"): ", re.M)
    else:
        raise ValueError(f"no parser for {style}")
    marks = list(pat.finditer(content))
    return [
        (m.group(1), content[m.end() : marks[i + 1].start() if i + 1 < len(marks) else len(content)])
        for i, m in enumerate(marks)
    ]


# ---- sources ------------------------------------------------------------------------------------------------------


def from_export(path, ids, shas):
    """(AI chats, two-person human chats) of the export's whole train sources, rendered."""
    ai, human = [], []
    with open(path) as f:
        for line in f:
            r = json.loads(line)
            if r.get("mode") != "whole" or r.get("source_type") not in ("ai_chat", "human_chat"):
                continue
            if excluded(r["id"], r["content"], ids, shas):
                continue
            style = r.get("style")
            if r["source_type"] == "ai_chat":
                text = render_turns(ai_turns(r["content"], style))
                if text:
                    ai.append(_conv("export", r["id"], r["date"], r["owner"], text, f"ai_chat/{style}"))
            elif style != "email":
                got = two_person(human_turns(r["content"], style, [r["owner"], *r["meta"]["others"]]), r["owner"])
                if got:
                    conv = _conv("export", r["id"], r["date"], r["owner"], got[0], f"human_chat/{style}")
                    human.append(dict(conv, source_note=got[1]))
    return ai, human


def from_banks(path, seed=3, names="train"):
    out = []
    with open(path) as f:
        for line in f:
            bank = json.loads(line)
            plan = pd.make_plan(seed, bank["bank"], names)
            if len(plan["sessions"]) != len(bank["sessions"]):
                raise ValueError(
                    f"bank {bank['bank']}: plan has {len(plan['sessions'])} chats, file has {len(bank['sessions'])}"
                )
            who = plan["names"]
            for s, msgs in enumerate(bank["sessions"]):
                if not msgs:
                    continue
                sess = plan["sessions"][s]
                turns = [(who[pd.speaker_at(sess["first"], i)], m) for i, m in enumerate(msgs)]
                text, note = two_person(turns, who["A"])
                conv = _conv(
                    "dialog", f"dialog-b{bank['bank']}-s{s}", sess["date"], who["A"], text, "human_chat/dialog"
                )
                out.append(dict(conv, source_note=note))
    return out


def lme_date(stamp):
    """'2023/05/20 (Sat) 02:21' -> '2023-05-20'."""
    return dt.datetime.strptime(stamp.split(" ")[0], "%Y/%m/%d").date().isoformat()


def render_lme(turns):
    return render_turns([("user" if t["role"] == "user" else "assistant", t["content"]) for t in turns])


def from_lme(path, split_path):
    with open(split_path) as f:
        split = json.load(f)
    with open(path) as f:
        data = json.load(f)
    train, held = set(split["train"]), set(split["heldout"])
    banned = {sid for q in data if q["question_id"] in held for sid in q["haystack_session_ids"]}
    evidence, filler, seen = [], [], set()
    owners = pd.NAMES[LME_OWNERS]
    for q in data:
        if q["question_id"] not in train:
            continue
        answer = set(q["answer_session_ids"])
        for sid, stamp, turns in zip(
            q["haystack_session_ids"], q["haystack_dates"], q["haystack_sessions"], strict=True
        ):
            if sid in banned or sid in seen or not turns:
                continue
            seen.add(sid)
            owner = owners[int(sha(sid)[:8], 16) % len(owners)]
            conv = _conv("lme", f"lme-{sid}", lme_date(stamp), owner, render_lme(turns), "ai_chat/lme")
            (evidence if sid in answer else filler).append(conv)
    return evidence, filler, len(banned)


def _conv(source, conv_id, date, owner, text, kind):
    return {
        "id": conv_id,
        "source": source,
        "date": date,
        "owner": owner,
        "kind": kind,
        "text": text,
        "source_note": "",
    }


def pick(pool, n, rng):
    pool = sorted(pool, key=lambda c: c["id"])
    return rng.sample(pool, min(n, len(pool)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--export", required=True)
    ap.add_argument("--banks", required=True)
    ap.add_argument("--lme", required=True)
    ap.add_argument("--lme-split", required=True)
    ap.add_argument("--exclude", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    rng = random.Random(args.seed)
    ids, shas = load_exclude(args.exclude)
    ai, human = from_export(args.export, ids, shas)
    evidence, filler, n_banned = from_lme(args.lme, args.lme_split)
    pools = {
        "export_ai": ai,
        "export_human": human,
        "lme_evidence": evidence,
        "lme_filler": filler,
        "dialog": from_banks(args.banks),
    }
    chosen = []
    for name, n in MIX.items():
        got = pick(pools[name], n, rng)
        logger.info("%s: %d of %d", name, len(got), len(pools[name]))
        chosen += got
    rng.shuffle(chosen)
    with open(args.out, "w") as f:
        for c in chosen:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    logger.info("%d conversations; %d LongMemEval sessions banned as held-out haystack", len(chosen), n_banned)


if __name__ == "__main__":
    main()
