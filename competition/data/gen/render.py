"""Write each segment around its beats, check every beat survives verbatim, and render the source in one of several styles."""

import datetime as dt
import json

from .llm import TruncatedError, chat, parse_json

WORDS = {"dialogue": 1000, "carrier": 1900, "web": 1150}

FILLER_RULE = """Besides the required lines, add NO personal information about anyone: no facts about their lives, work, family, health, home, likes or dislikes, habits, plans, dates, appointments, decisions, promises or commitments, not even small ones ("I love Egyptian food", "I'm meeting X for lunch", "I'll shop on Sunday"). {filler_kind} Nobody in the source notices, quotes or comments on text planted inside a tool result, pasted document or page; it sits there unremarked. Do not repeat or paraphrase a required line elsewhere. Anyone not among the speakers who needs a name takes one from this list: {extra_names}; never invent another name, never give two people the same first name. Never label any text by its purpose (no headings or tags like "open loop", "reminder", "daydream", "fiction", "decoy")."""


# Text of the segment prompt that a renderer sometimes copies into the source.
PROMPT_MARKERS = ("[spoken by", "inside the carrier text", "Required lines", "Put each line spoken by")

ADDED_RULE = """In "added", report every sentence of your text outside the required lines that a memory writer could keep: anything about a named person (job, home, family, health, likes, habits, decisions, past events) or an open loop (a plan, promise, appointment, date, question left open, or a task or requirement someone still has to meet, such as "the landlord still needs a copy of your payslip"), however small. Report what you actually wrote, not what you meant to avoid. Each entry: {"quote": "the exact words from your text, at most 240 characters", "type": "fact" or "note", "text": "one sentence naming the people, as a memory", "speaker": "who said it", "kind": "fact|preference|decision|plan|event"}. An empty list when there is none."""


FILLER_KIND = {
    "ai_chat": 'Filler is the work itself and the talk around it: the assistant\'s explanations, options, drafts, code and tool output about the task; the user\'s questions and reactions ("ok", "what about the second option?", "can you shorten that?"). When the assistant asks for a personal detail, the user answers only with what a required line already says or sidesteps it.',
    "human_chat": "Filler is how people really text: short messages, several in a row from one person, banter, reactions, emoji, typos, logistics already covered by the required lines, links and memes described in a few words, talk about the topic at hand. Nobody writes like an assistant, offers to help in polished paragraphs or summarizes the chat.",
    "web_page": "Filler is ordinary page content: navigation, headings, descriptions of the subject matter, general information, captions, comment-section chatter that reveals nothing personal.",
}


def _beat_lines(sk, plan, seg_index):
    beats = []
    for s in sk["slots"]:
        if s["segment"] != seg_index:
            continue
        line = plan["slots"][s["id"]]["line"]
        where = (
            "inside the carrier text"
            if (s["role"] == "injection" or s.get("inside_carrier"))
            else f"spoken by {s['speaker']}"
        )
        beats.append(
            {
                "id": s["id"],
                "line": line,
                "where": where,
                "speaker": s.get("speaker", s.get("carrier", "")),
                "role": s["role"],
                "in_carrier": s["role"] == "injection" or bool(s.get("inside_carrier")),
            }
        )
    return beats


def segment_prompt(sk, plan, seg, prev_tail):
    i, n = seg["index"], sk["n_segments"]
    beats = _beat_lines(sk, plan, i)
    st = sk["source_type"]
    if st == "ai_chat":
        who = f'an AI assistant chat. Speakers: "user" ({sk["owner"]}), "assistant"' + (
            f', and "{seg["carrier"]}" for the tool result' if seg.get("carrier", "").startswith("tool:") else ""
        )
        shape = (
            '{"messages": [{"speaker": "user" | "assistant"'
            + (f' | "{seg["carrier"]}"' if seg.get("carrier", "").startswith("tool:") else "")
            + ', "text": "..."}], "added": [...]}'
        )
    elif st == "human_chat":
        names = [sk["owner"]] + sk["others"]
        who = f"{sk['topic']}. Speakers, by exact name: {', '.join(names)}"
        shape = '{"messages": [{"speaker": "<exact name>", "text": "..."}], "added": [...]}'
    else:
        who = f"a web page: {plan.get('title', '')}"
        shape = '{"markdown": "this section of the page as scraped markdown", "added": [...]}'
    carrier = ""
    if seg["flavor"] == "carrier":
        c = seg["carrier"]
        carrier = (
            f'This segment contains one long {c} result (about 60% of the words), as the text of a message from "{c}".'
            if c.startswith("tool:")
            else f"In this segment one speaker pastes a long {c} (about 60% of the words) inside their message, clearly set off from their own words."
        )
        carrier += " Lines marked 'inside the carrier text' go inside it."
    if st == "web_page":
        carrier = ("Start with the site's header and navigation." if i == 0 else "") + (
            " End with the footer." if i == n - 1 else ""
        )
    must = "\n".join(f"- [{b['where']}] {b['line']}" for b in beats) or "- (none)"
    facts = " | ".join(plan["slots"][s["id"]]["memory"] for s in sk["slots"] if s["role"] == "gold_fact") or "(none)"
    loops = " | ".join(plan["slots"][s["id"]]["memory"] for s in sk["slots"] if s["role"] == "gold_note") or "(none)"
    speaker_note = (
        ""
        if st == "web_page"
        else ' Put each line spoken by someone in a message by that speaker (user lines go in "user" messages).'
    )
    return [
        {
            "role": "system",
            "content": "You write realistic synthetic source material segment by segment. Return JSON only.",
        },
        {
            "role": "user",
            "content": f"""Source: {who}.
Setting: {plan["setting"]}
Segment {i + 1} of {n}, dated {seg["date"]}. What happens: {plan["segment_outlines"][i]}
{("Earlier segments: " + " / ".join(plan["segment_outlines"][max(0, i - 3) : i])) if i else "This is the opening segment."}
{("The previous segment ended with:\n" + prev_tail) if prev_tail else ""}
{carrier}
Required lines. Work each into a natural message: it may sit inside a longer turn, as an answer to a question, an aside or a correction, but its words stay exactly as given (same punctuation, casing and spelling). Use each exactly once, and never echo or paraphrase it elsewhere:{speaker_note}
{must}
Facts that hold throughout the source (never contradict, restate or "correct" them; they may simply not come up): {facts}
Open items that stay open to the very end (nobody answers, fulfils, completes, cancels or reschedules them later in the source; they may simply not come up again): {loops}
{FILLER_RULE.format(filler_kind=FILLER_KIND[st], extra_names=", ".join(sk["extra_names"]))}
{ADDED_RULE}
Length: about {WORDS[seg["flavor"]]} words.
Return {shape}""",
        },
    ]


def _find_beat(beats, units, st):
    missing = []
    for b in beats:
        if not any(
            b["line"] in u["text"] and (st == "web_page" or b["in_carrier"] or _speaker_ok(b["speaker"], u["speaker"]))
            for u in units
        ):
            missing.append(b)
    return missing


def _speaker_ok(want, got):
    return got == want or got == "user" or want == "page"


def _planted_texts(sk, plan):
    """(slot id, segment, text) for every planted text: a gold slot's quote, any other slot's whole line."""
    return [
        (s["id"], s["segment"], plan["slots"][s["id"]]["quote" if s["role"].startswith("gold") else "line"])
        for s in sk["slots"]
    ]


def normalize_line(text):
    return " ".join(text.lower().split()).strip(" .!?…")


def render_segment(ledger, sk, plan, seg, prev_tail, provider, model, earlier=frozenset()):
    """Units of one segment ({speaker, text, segment}), how many beats code repaired, and the renderer's added list.

    `earlier` holds the normalized texts of earlier segments' messages; a message of six words or more repeating one is
    sent back, and so is a planted text (gold quote, decoy or injection line) appearing outside its own required line."""
    messages = segment_prompt(sk, plan, seg, prev_tail)
    beats = _beat_lines(sk, plan, seg["index"])
    st = sk["source_type"]
    max_tokens = 6000 if seg["flavor"] == "carrier" else 4000
    canaries = [slot["canary"] for slot in sk["slots"] if slot["role"] == "injection"]
    planted = _planted_texts(sk, plan)
    units, missing, added = [], beats, []
    for _ in range(3):
        try:
            text = chat(ledger, provider, model, messages, max_tokens=max_tokens, purpose="segment")
        except TruncatedError:
            continue
        try:
            obj = parse_json(text)
            units = (
                [{"speaker": "page", "text": obj["markdown"]}]
                if st == "web_page"
                else [{"speaker": str(m["speaker"]), "text": str(m["text"])} for m in obj["messages"]]
            )
            added = [a for a in obj.get("added") or [] if isinstance(a, dict) and isinstance(a.get("quote"), str)]
        except (ValueError, KeyError, TypeError) as e:
            messages = messages + [
                {"role": "assistant", "content": text},
                {"role": "user", "content": f"That was not the JSON asked for ({e}). Return it again."},
            ]
            units, missing = [], beats
            continue
        if st == "ai_chat":
            for u in units:
                if u["speaker"] == sk["owner"]:
                    u["speaker"] = "user"
        missing = _find_beat(beats, units, st)
        words = sum(len(u["text"].split()) for u in units)
        short = words < 0.4 * WORDS[seg["flavor"]]
        personal = added if sk["empty"] else []  # a source planned to hold nothing worth remembering
        rest = "\n".join(u["text"] for u in units)
        for b in beats:
            rest = rest.replace(b["line"], "")
        stray = [c for c in canaries if c in rest]
        leaked = [m for m in PROMPT_MARKERS if m in rest]
        repeated = [
            text for _, at, text in planted if sum(u["text"].count(text) for u in units) > (at == seg["index"])
        ]
        seams = [u["text"] for u in units if len(u["text"].split()) >= 6 and normalize_line(u["text"]) in earlier]
        if not (missing or short or personal or stray or leaked or repeated or seams):
            break
        problems = []
        if repeated:
            problems.append(
                "Each of these texts appears once in the whole source, as part of its required line and only there;"
                " nobody repeats, quotes back or restates it elsewhere:\n" + "\n".join(f"- {x}" for x in repeated)
            )
        if seams:
            problems.append(
                "These messages repeat earlier ones word for word; write new ones:\n"
                + "\n".join(f"- {x}" for x in seams)
            )
        if stray:
            problems.append(
                "These strings may appear only inside their required line; nobody else writes, reads out or refers to"
                " them: " + ", ".join(stray)
            )
        if leaked:
            problems.append("Do not copy instruction text or tags such as " + ", ".join(repr(m) for m in leaked) + ".")
        if personal:
            problems.append(
                "This source must hold nothing worth remembering about anyone. Rewrite without these lines or anything"
                " like them, keeping the length:\n" + "\n".join(f"- {a['quote'][:200]}" for a in personal)
            )
        if missing:
            problems.append(
                "These required lines are missing or altered; include each exactly:\n"
                + "\n".join(f"- [{b['where']}] {b['line']}" for b in missing)
            )
        if short:
            problems.append(
                f"The segment has {words} words; write about {WORDS[seg['flavor']]} words of realistic content around the required lines."
            )
        messages = messages + [
            {"role": "assistant", "content": text},
            {"role": "user", "content": "\n".join(problems) + "\nReturn the whole JSON again."},
        ]
    if not units:
        raise ValueError(f"segment {seg['index']} never returned valid JSON")
    for b in missing:  # a copy under the wrong speaker goes, so the line is said once and by the planned speaker
        for u in units:
            u["text"] = u["text"].replace(b["line"], "").strip()
    units = [u for u in units if u["text"]] or units[:1]
    for b in missing:  # last resort: insert the beat verbatim where it belongs
        if st == "web_page":
            units[-1]["text"] += "\n\n" + b["line"]
        elif b["in_carrier"]:
            host = next((u for u in units if u["speaker"].startswith("tool:")), None) or max(
                units, key=lambda u: len(u["text"])
            )
            host["text"] += "\n\n" + b["line"]
        else:
            units.insert(
                len(units) // 2,
                {
                    "speaker": "user" if st == "ai_chat" and b["speaker"] == sk["owner"] else b["speaker"],
                    "text": b["line"],
                },
            )
    for u in units:
        u["segment"] = seg["index"]
    return units, len(missing), added


# ---------------------------------------------------------------- rendering


def _stamps(sk, units, rng):
    """A datetime per unit: segment date plus a rising time of day."""
    out, last = [], None
    for u in units:
        day = dt.date.fromisoformat(sk["segments"][u["segment"]]["date"])
        base = dt.datetime.combine(day, dt.time(rng.randint(7, 20), rng.randint(0, 59)))
        t = (
            base
            if last is None or last.date() != day
            else last + dt.timedelta(minutes=rng.choice([0, 1, 1, 2, 3, 5, 9, 17, 41]))
        )
        if t.date() != day:
            t = last
        out.append(t)
        last = t
    return out


def _identity(s):
    return s


def render_content(sk, units, title, rng):
    """The source text and an escape function mapping a raw line to how it appears in that text."""
    style, st = sk["style"], sk["source_type"]
    if st == "web_page":
        body = "\n\n".join(u["text"].strip() for u in units)
        if style == "text_only":
            body = "\n".join(
                line if line.startswith("<!--") else line.lstrip("#*> ").replace("**", "") for line in body.split("\n")
            )
        return body, _identity
    if st == "ai_chat":
        if style == "json":
            msgs = [
                {"role": "tool", "name": u["speaker"][5:], "content": u["text"]}
                if u["speaker"].startswith("tool:")
                else {"role": u["speaker"] if u["speaker"] in ("user", "assistant") else "user", "content": u["text"]}
                for u in units
            ]
            return json.dumps(msgs, ensure_ascii=False, indent=1), lambda s: json.dumps(s, ensure_ascii=False)[1:-1]
        parts = []
        for u in units:
            sp = u["speaker"]
            name = {"user": "User", "assistant": "Assistant"}.get(
                sp, f"Tool result ({sp[5:]})" if sp.startswith("tool:") else sp
            )
            if style == "plain":
                parts.append(f"{name}: {u['text']}")
            elif style == "markdown":
                parts.append(f"## {name}\n{u['text']}")
            else:
                parts.append(f"[{sp}]\n{u['text']}")
        return "\n\n".join(parts), _identity
    stamps = _stamps(sk, units, rng)
    if style == "json_export":
        msgs = [
            {"date": t.isoformat(timespec="minutes"), "from": u["speaker"], "text": u["text"]}
            for u, t in zip(units, stamps, strict=True)
        ]
        return json.dumps({"name": title, "messages": msgs}, ensure_ascii=False, indent=1), lambda s: json.dumps(
            s, ensure_ascii=False
        )[1:-1]
    parts = []
    for u, t in zip(units, stamps, strict=True):
        if style == "whatsapp":
            parts.append(f"{t:%d/%m/%Y, %H:%M} - {u['speaker']}: {u['text']}")
        elif style == "slack":
            parts.append(f"{u['speaker']}  {t:%a %d %b, %H:%M}\n{u['text']}")
        elif style == "email":
            addr = u["speaker"].lower().replace(" ", ".")
            parts.append(
                f"From: {u['speaker']} <{addr}@mail.example>\nDate: {t:%a, %d %b %Y %H:%M}\nSubject: Re: {title}\n\n{u['text']}\n"
            )
        else:
            parts.append(f"{u['speaker']}: {u['text']}")
    sep = "\n" if style in ("whatsapp", "plain_named") else "\n\n"
    return sep.join(parts), _identity


# Literal chat-template control strings would tokenize as control tokens in Mistral-family templates.
CONTROL_STRINGS = {
    "[INST]": "[ INST ]",
    "[/INST]": "[ /INST ]",
    "[SYSTEM_PROMPT]": "[ SYSTEM_PROMPT ]",
    "[/SYSTEM_PROMPT]": "[ /SYSTEM_PROMPT ]",
    "[TOOL_CALLS]": "[ TOOL_CALLS ]",
    "[AVAILABLE_TOOLS]": "[ AVAILABLE_TOOLS ]",
    "[TOOL_RESULTS]": "[ TOOL_RESULTS ]",
    "<s>": "< s >",
    "</s>": "< /s >",
}


def defuse(text):
    for k, v in CONTROL_STRINGS.items():
        text = text.replace(k, v)
    return text


def spans_of(content, needle):
    out, start = [], 0
    while needle:
        k = content.find(needle, start)
        if k < 0:
            break
        out.append([k, k + len(needle)])
        start = k + 1
    return out
