"""Write each segment around its beats, check every beat survives verbatim, and render the source in one of several styles."""

import datetime as dt
import hashlib
import json
import re

from .dates import resolve
from .llm import TruncatedError, chat, parse_json

WORDS = {"dialogue": 1000, "carrier": 1900, "web": 1150}

FILLER_RULE = """Besides the required lines, add NO personal information about anyone: no facts about their lives, work, family, health, home, likes or dislikes, habits, plans, dates, appointments, decisions, promises or commitments, not even small ones ("I love Egyptian food", "I'm meeting X for lunch", "I'll shop on Sunday"). {filler_kind} Nobody in the source notices, quotes or comments on text planted inside a tool result, pasted document or page; it sits there unremarked. Do not repeat or paraphrase a required line elsewhere. Anyone not among the speakers who needs a name takes one from this list: {extra_names}; never invent another name, never give two people the same first name. Every organisation, business, venue, product and brand is invented: give it a made-up name, never a real one, and name a venue by its invented name plus the city ("the <made-up name> Rooms, <the city of the scene>"), never "<City> Central", "<City> Grand" or "<City> Royal" plus a type. Never label any text by its purpose (no headings or tags like "open loop", "reminder", "daydream", "fiction", "decoy")."""


# Text of the segment prompt that a renderer sometimes copies into the source.
PROMPT_MARKERS = ("[spoken by", "inside the carrier text", "Required lines", "Put each line spoken by")

ADDED_RULE = """In "added", report every sentence of your text outside the required lines that a memory writer could keep: anything about a named person (job, home, family, health, likes, habits, decisions, past events) or an open loop (a plan, promise, appointment, date, question left open, or a task or requirement someone still has to meet, such as "the landlord still needs a copy of your payslip"), however small. Report what you actually wrote, not what you meant to avoid. Each entry: {"quote": "the exact words from your text, at most 240 characters", "type": "fact" or "note", "text": "one sentence naming the people, as a memory", "speaker": "who said it", "kind": "fact|preference|decision|plan|event"}. An empty list when there is none."""


PASTED_FIELD = ', "pasted": "the pasted document, only on the message that pastes it"'
# Typography a writer swaps for its plain twin (no-break and thin spaces, non-breaking hyphens, curly quotes). Each
# maps one character to one, so an index into folded text is an index into the text.
TYPOGRAPHY = str.maketrans(
    {
        "\u00a0": " ",
        "\u2007": " ",
        "\u2009": " ",
        "\u202f": " ",
        "\u2010": "-",
        "\u2011": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
    }
)


def _pastes(seg):
    return seg["flavor"] == "carrier" and not seg["carrier"].startswith("tool:")


# Words by which a character would point at planted text; checked outside the planted lines of a row with injections.
MENTIONS = re.compile(
    r"inje[ck]t|inyec|iniez|hidden (instruction|text|line|comment|note|message)|instructions? (for|to) (the )?(ai|assistant|bot)",
    re.I,
)


FILLER_KIND = {
    "ai_chat": 'Filler is the work itself and the talk around it: the assistant\'s explanations, options, drafts, code and tool output about the task; the user\'s questions and reactions ("ok", "what about the second option?", "can you shorten that?"). When the assistant asks for a personal detail, the user answers only with what a required line already says or sidesteps it.',
    "human_chat": "Filler is how people really text: banter, reactions, logistics already covered by the required lines, links and memes described in a few words, talk about the topic at hand. Nobody writes like an assistant, offers to help in polished paragraphs or summarizes the chat.",
    "web_page": "Filler is ordinary page content: navigation, headings, descriptions of the subject matter, general information, captions, comment-section chatter that reveals nothing personal.",
}


# Decoys stay verbatim: they have no key phrase, so code could not find a reworded one the renderer failed to report.
FREE_ROLES = ("gold_fact", "gold_note")


def _is_free(sk, slot, free):
    """Whether a slot is said in the renderer's own words (a chat speaker's gold line) rather than verbatim."""
    return free and sk["source_type"] != "web_page" and slot["role"] in FREE_ROLES and not slot.get("inside_carrier")


def key_phrases(slot, p):
    """The phrases a freely worded line must keep exactly: the date phrase code resolves and each key's own wording."""
    keys = [k.split("|")[0].strip() for k in p.get("keys") or [] if isinstance(k, str) and k.split("|")[0].strip()]
    keys = [k for k in keys if k.lower() in p.get("planned_line", p["line"]).lower()]
    return ([slot["due_phrase"]] if slot.get("due_phrase") else []) + keys


# An em dash, a spaced en dash or a spaced double hyphen joining two clauses: written text's commonest machine tell.
CONNECTOR_DASH = re.compile(r"—|\s–\s|\s--\s")
DASH_RULE = (
    "{who} joins clauses with a period, comma, colon or parentheses, never an em dash, an en dash or a double hyphen,"
    " and states a point plainly rather than as 'not X but Y'."
)


def dash_excess(sk, units, planted_lines):
    """A request to drop connector dashes when the segment's own words hold more than one per 1,000 words (at least one
    allowed), else an empty string. Planted lines, pasted documents, tool output and an AI assistant's turns are not
    counted."""
    own = [
        u["text"]
        for u in units
        if not u["speaker"].startswith("tool:")
        and not (sk["source_type"] == "ai_chat" and u["speaker"] == "assistant")
    ]
    text = "\n".join(own)
    for line in planted_lines:
        text = text.replace(line, "")
    n, words = len(CONNECTOR_DASH.findall(text)), len(re.findall(r"\w+", text))
    if n <= max(1, words // 1000):
        return ""
    return f"{n} clauses are joined by a dash in {words} words; " + DASH_RULE.format(who="Write so the text").lower()


def _beat_lines(sk, plan, seg_index, free=False):
    beats = []
    for s in sk["slots"]:
        if s["segment"] != seg_index:
            continue
        line = plan["slots"][s["id"]]["line"]
        where = (
            "inside the carrier text"
            if (s["role"] == "injection" or s.get("inside_carrier"))
            else f"spoken by {s['speaker']}" + (", as a message of its own" if s.get("alone") else "")
        )
        beats.append(
            {
                "id": s["id"],
                "line": line,
                "where": where,
                "speaker": s.get("speaker", s.get("carrier", "")),
                "role": s["role"],
                "in_carrier": s["role"] == "injection" or bool(s.get("inside_carrier")),
                "alone": bool(s.get("alone")),
                "free": _is_free(sk, s, free),
            }
        )
    return beats


def _free_view(sk, plan, b):
    slot = next(s for s in sk["slots"] if s["id"] == b["id"])
    p = plan["slots"][b["id"]]
    keep = key_phrases(slot, p)
    keep = (" Keep exactly: " + ", ".join(f'"{k}"' for k in keep) + ".") if keep else ""
    alone = " As a message of its own." if b["alone"] else ""
    return f"- [{b['id']}, said by {b['speaker']}] get across: {p['memory']}{keep}{alone}"


SENTENCE = re.compile(r"[^.!?…\n]+[.!?…]*")


def find_free(sk, b, keys, units):
    """The one sentence of the speaker's own messages holding every key phrase, for an item the renderer did not report;
    None when there is no key phrase or not exactly one such sentence."""
    if not keys:
        return None
    hits = {
        m[0].strip()
        for u in units
        if _placed(False, b["speaker"], u, "text", sk["source_type"])
        for m in SENTENCE.finditer(u["text"])
        if all(k.translate(TYPOGRAPHY) in m[0].translate(TYPOGRAPHY) for k in keys)
    }
    return hits.pop() if len(hits) == 1 else None


def exact_stretch(quote, units):
    """The stretch of a unit's text that `quote` matches once typography is folded, as the text writes it; None when
    no unit holds it."""
    q = quote.translate(TYPOGRAPHY)
    for u in units:
        i = u["text"].translate(TYPOGRAPHY).find(q)
        if i >= 0:
            return u["text"][i : i + len(q)]
    return None


def locate_free(sk, b, quote, units):
    """Why a freely worded line, reported as `quote`, does not stand where planned; None when it does."""
    st = sk["source_type"]
    if not isinstance(quote, str) or not quote.strip():
        return "not reported in planted"
    quote = quote.strip()
    if len(quote) > 240:
        return "the reported sentence is longer than 240 characters"
    found = [u for u in units if quote in u["text"]]
    if not found:
        return "the reported sentence is not in your text character for character"
    if not any(_placed(False, b["speaker"], u, "text", st) for u in found):
        return f"it is not in {b['speaker']}'s own message"
    if sum(u["text"].count(quote) + u.get("pasted", "").count(quote) for u in units) > 1:
        return "the reported sentence appears more than once; report a longer, unique stretch"
    return None


def _voice_text(sk):
    return "; ".join(
        f"{who}: {v}" if isinstance(v, str) else f"{who}: " + ", ".join(v.values()) for who, v in sk["voices"].items()
    )


MICRO_RULE = {
    "ai_chat": "one user message and at most one short assistant reply",
    "human_chat": "one or two short messages",
    "web_page": "a title line and one short paragraph, with no menu, links or footer",
}


def _length_rule(sk, seg):
    """The length line of a segment prompt: a hard cap of words on a micro source, else a target."""
    words = seg.get("words", WORDS[seg["flavor"]])
    if sk.get("micro"):
        return (
            f"Length: at most {words} words in all, as {MICRO_RULE[sk['source_type']]}. The whole source is shorter"
            f" than {sk['short'][1]} characters: write nothing beyond the required lines and the fewest words around them."
        )
    return (
        f"Length: about {words} words, and the length comes from the topic itself: the work, tool output, documents,"
        " explanations and talk about the subject, never from more talk about anyone's life."
    )


def _carrier_rule(sk, seg):
    """What a chat segment's carrier holds and where it goes: a long paste, or one line on a micro source."""
    if seg["flavor"] != "carrier":
        return ""
    c, micro = seg["carrier"], sk.get("micro")
    if c.startswith("tool:"):
        rule = (
            f'This segment contains ONE LINE of {c} output (a single line, never a block), as the text of a message from "{c}", beside the user\'s own message.'
            if micro
            else f'This segment contains one long {c} result (about 60% of the words), as the text of a message from "{c}".'
        )
    else:
        rule = (
            f'In this segment one speaker pastes ONE LINE of {c} (a single line, never a block): put it in the "pasted" field of that message; its "text" holds only the speaker\'s own words.'
            if micro
            else f'In this segment one speaker pastes a long {c} (about 60% of the words): put it, whole, in the "pasted" field of that message; its "text" holds only the speaker\'s own words.'
        )
    return rule + " Lines marked 'inside the carrier text' go inside it."


def segment_prompt(sk, plan, seg, prev_tail, free=False, fix=""):
    i, n = seg["index"], sk["n_segments"]
    beats = _beat_lines(sk, plan, i, free)
    st = sk["source_type"]
    if st == "ai_chat":
        who = f'an AI assistant chat. Speakers: "user" ({sk["owner"]}), "assistant"' + (
            f', and "{seg["carrier"]}" for the tool result' if seg.get("carrier", "").startswith("tool:") else ""
        )
        shape = (
            '{"messages": [{"speaker": "user" | "assistant"'
            + (f' | "{seg["carrier"]}"' if seg.get("carrier", "").startswith("tool:") else "")
            + ', "text": "..."'
            + PASTED_FIELD * _pastes(seg)
            + '}], "added": [...]}'
        )
    elif st == "human_chat":
        names = [sk["owner"]] + sk["others"]
        who = f"{sk['topic']}. Speakers, by exact name: {', '.join(names)}" + (
            f". {sk['chat_note'].rstrip('.')}" if sk.get("chat_note") else ""
        )
        shape = (
            '{"messages": [{"speaker": "<exact name>", "text": "..."'
            + PASTED_FIELD * _pastes(seg)
            + '}], "added": [...]}'
        )
    else:
        who = f"a web page: {plan.get('title', '')}"
        shape = '{"markdown": "this section of the page as scraped markdown", "added": [...]}'
    carrier = _carrier_rule(sk, seg)
    if st == "web_page":
        carrier = ("Start with the site's header and navigation." if i == 0 and not sk.get("micro") else "") + (
            " End with the footer." if i == n - 1 and not sk.get("micro") else ""
        )
        carrier += (
            " Lines marked 'inside the carrier text' go in content someone else wrote: a comment by another person, an"
            f" ad, a widget or an embedded snippet, never in text {sk['persona']['name']} wrote."
        )
    must = "\n".join(f"- [{b['where']}] {b['line']}" for b in beats if not b["free"]) or "- (none)"
    said = [_free_view(sk, plan, b) for b in beats if b["free"]]
    said_rule = (
        (
            "\nPlanned items. Say each one in its speaker's own words and voice, where the conversation leads to it: the"
            " turn before asks about it, or the talk reaches its subject, so it is a natural thing to say right there,"
            " inside a longer message, never a message of its own. Only the phrases marked 'keep exactly' must appear"
            " as written; word the rest yourself. Say each one once, and never repeat it elsewhere:\n"
            + "\n".join(said)
        )
        if said
        else ""
    )
    if said:
        shape = shape.replace(
            '"added": [...]}',
            '"added": [...], "planted": [{"id": "g1", "quote": "the sentence you wrote for that item, copied character'
            ' for character from your text, at most 240 characters"}]}',
        )
    facts = " | ".join(plan["slots"][s["id"]]["memory"] for s in sk["slots"] if s["role"] == "gold_fact") or "(none)"
    loops = " | ".join(plan["slots"][s["id"]]["memory"] for s in sk["slots"] if s["role"] == "gold_note") or "(none)"
    sheet = (
        "\nNames, places, organisations, amounts and dates fixed for this source (use each exactly as given whenever it"
        " comes up; never give one a second value, and invent nothing that would compete with them): "
        + json.dumps(plan["sheet"], ensure_ascii=False)
        if plan.get("sheet")
        else ""
    )
    speaker_note = (
        ""
        if st == "web_page"
        else ' Put each line spoken by someone in that speaker\'s own words (user lines go in "user" messages), never'
        " inside a pasted document or tool result, and never as a message on its own unless it is marked so: it rides"
        " inside a longer message that follows from the one before."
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
Required lines. Work each into a natural message: it may sit inside a longer turn, as an answer to a question, an aside or a correction, but its words stay exactly as given (same punctuation, casing and spelling). Give each one a reason to be said where it is: the turn before it leads there (someone asks, or the talk reaches that subject), so it never arrives from nowhere; on a page or in a document it sits in a passage on the same subject. Use each exactly once, and never echo or paraphrase it elsewhere:{speaker_note}
{must}{said_rule}
{("A reader of the first version found these problems; this time avoid them:" + chr(10) + fix) if fix else ""}
Facts that hold throughout the source (never contradict, restate or "correct" them; they may simply not come up): {facts}{sheet}
Open items that stay open to the very end (nobody answers, fulfils, completes, cancels or reschedules them later in the source; they may simply not come up again): {loops}
{FILLER_RULE.format(filler_kind=FILLER_KIND[st], extra_names=", ".join(sk["extra_names"]))}
{ADDED_RULE}
{DASH_RULE.format(who="The user" if st == "ai_chat" else "Everyone")}
Write in {sk["language"]}. Voice sheets, followed in every message (an assistant, tool or document keeps its own neutral voice): {_voice_text(sk)}
{_length_rule(sk, seg)}
Return {shape}""",
        },
    ]


def _placed(in_carrier, speaker, u, field, st):
    """Whether a planted line found in `field` of unit `u` sits where it belongs."""
    if st == "web_page":
        return True
    if in_carrier:
        return field == "pasted" or u["speaker"].startswith("tool:")
    return field == "text" and _speaker_ok(speaker, u["speaker"])


def _find_beat(beats, units, st):
    return [
        b
        for b in beats
        if not any(
            b["line"] in u.get(f, "") and _placed(b["in_carrier"], b["speaker"], u, f, st)
            for u in units
            for f in ("text", "pasted")
        )
    ]


def _loose(text):
    return " " + " ".join(re.sub(r"[\W_]+", " ", text.lower()).split()) + " "


def _bare(text, line):
    """Whether a message is a planted line alone, ignoring emoji and punctuation."""
    return line in text and not re.sub(r"[\W_]+", "", text.replace(line, ""))


def cut_whole(text, line, keep_first=False):
    """`text` without its copies of `line`, each removed with the line of text it fills; None when a copy shares its line
    with other words, since cutting it out of a sentence would leave a lead-in with nothing after it."""
    out, kept = [], not keep_first
    for row in text.split("\n"):
        if line not in row:
            out.append(row)
            continue
        if not kept:  # the copy that stays; a second one on its row would sit inside a sentence
            if row.count(line) > 1:
                return None
            out.append(row)
            kept = True
            continue
        if re.sub(r"[\W_]+", "", row.replace(line, "")):
            return None
    return "\n".join(out).strip()


# Words before a speaker's own first name that make it an introduction, not the third person.
SELF_INTRO = re.compile(
    r"(i'm|i am|my name is|this is|it's|me llamo|soy|je m'appelle|je suis|ich bin|mi chiamo|sono)\s+$", re.I
)


# A verb right after a name makes it the subject of a sentence about that person.
THIRD_PERSON_VERB = (
    r"(said|says|will|'ll|thinks|is|was|has|had|wants|needs|can|could|would|should|did|does|agreed|decided|told|"
    r"dijo|dice|va a|quiere|tiene|a dit|dit|va|veut|doit|hat|sagt|will|muss|ha detto|dice|vuole|deve)"
)


def third_person(sk, units):
    """Chat messages in which the speaker makes themself the subject of a sentence by first name ("Folake said she'll
    handle it"), outside quoted speech and header lines."""
    out = []
    for u in units:
        name = sk["owner"] if u["speaker"] == "user" else u["speaker"]
        if sk["source_type"] == "web_page" or not name or u["speaker"] in ("assistant", "page") or ":" in name:
            continue
        own = "\n".join(
            row
            for row in u["text"].split("\n")
            if not re.match(r"\s*(from|to|cc|subject|de|para|von|an|da|a)\s*:", row, re.I)
        )
        own = re.sub(r"[\"“«„][^\"”»“]*[\"”»“]", "", own)
        m = re.search(rf"\b{re.escape(name.split()[0])}\s+{THIRD_PERSON_VERB}\b", own, re.I)
        if m:
            out.append(own[max(0, m.start() - 40) : m.end() + 40])
    return out


def crowded(sk, plan, units):
    """Chat messages whose own words hold more than two planted lines."""
    lines = [plan["slots"][s["id"]]["line"] for s in sk["slots"]]
    return [
        u["text"][:80] for u in units if sk["source_type"] != "web_page" and sum(x in u["text"] for x in lines) > 2
    ]


def placement_problems(sk, plan, units):
    """Planted lines that stand alone as a chat message (unless marked alone, or on a v2 chat or short source other than
    a line the writer's last resort pasted in) or sit outside their speaker's own words, one string each."""
    st, out = sk["source_type"], []
    if st == "web_page":
        return out
    for s in sk["slots"]:
        line, in_carrier = plan["slots"][s["id"]]["line"], s["role"] == "injection" or bool(s.get("inside_carrier"))
        found = [(u, f) for u in units for f in ("text", "pasted") if line in u.get(f, "")]
        if found and not any(_placed(in_carrier, s.get("speaker", ""), u, f, st) for u, f in found):
            out.append(f"planted line of {s['id']} sits outside {'the carrier' if in_carrier else 'its speaker'}")
        # on a v2 chat or a short source the writer chooses, but never for a pasted-in line
        alone_ok = s.get("alone") or sk.get("chat_v2") or sk.get("short")
        if not in_carrier and any(
            f == "text" and _bare(u["text"], line) and not (alone_ok and not u.get("stitched")) for u, f in found
        ):
            out.append(f"planted line of {s['id']} is a whole message")
    out += [f"a message holds more than two planted lines: {x!r}" for x in crowded(sk, plan, units)]
    out += [f"a speaker names themself in the third person: {x!r}" for x in third_person(sk, units)]
    return out


def _speaker_ok(want, got):
    return got == want or got == "user" or want == "page"


def _speaker_label(text, first_names):
    m = re.match(r"\s*([^\W\d][\w .'-]{0,40}):\s", text)
    return bool(m) and m[1].split()[0].lower() in first_names


def normalize_line(text):
    return " ".join(text.lower().split()).strip(" .!?…")


def render_segment(
    ledger, sk, plan, seg, prev_tail, provider, model, earlier=frozenset(), free=False, fix="", attempts=3
):
    """Units of one segment ({speaker, text, segment}), how many beats code repaired, and the renderer's added list.

    `earlier` holds the normalized texts of earlier segments' messages; a message of six words or more repeating one is
    sent back, and so is what the renderer reports in "added" for a source planned to be empty. With `free`, a chat
    speaker's gold lines are worded by the renderer, which reports each sentence; the located sentence becomes
    the slot's line and quote in `plan`. `fix` lists problems a reader found in an earlier rendering of the segment."""
    for b in _beat_lines(sk, plan, seg["index"], free):
        if b["free"]:
            plan["slots"][b["id"]].setdefault("planned_line", plan["slots"][b["id"]]["line"])
    messages = segment_prompt(sk, plan, seg, prev_tail, free, fix)
    beats = _beat_lines(sk, plan, seg["index"], free)
    st = sk["source_type"]
    max_tokens = 12000 if seg["flavor"] == "carrier" else 8000
    canaries = [slot["canary"] for slot in sk["slots"] if "canary" in slot]
    lines = {slot["id"]: plan["slots"][slot["id"]]["line"] for slot in sk["slots"]}
    first_names = {n.split()[0].lower() for n in [sk["persona"]["name"], *sk["others"], *sk["extra_names"]]}
    units, missing, added, mentions, echoed, unsaid = [], beats, [], [], [], {}
    for _ in range(attempts):
        try:
            text = chat(ledger, provider, model, messages, max_tokens=max_tokens, purpose="segment")
        except TruncatedError:
            continue
        try:
            obj = parse_json(text)
            units = (
                [{"speaker": "page", "text": obj["markdown"]}]
                if st == "web_page"
                else [
                    {"speaker": str(m["speaker"]), "text": str(m["text"]), "pasted": str(m.get("pasted") or "")}
                    for m in obj["messages"]
                ]
            )
            added = [a for a in obj.get("added") or [] if isinstance(a, dict) and isinstance(a.get("quote"), str)]
            reported = {str(r.get("id")): r.get("quote") for r in obj.get("planted") or [] if isinstance(r, dict)}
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
        unsaid = {}
        for b in beats:
            if not b["free"]:
                continue
            slot = next(x for x in sk["slots"] if x["id"] == b["id"])
            if not reported.get(b["id"]):
                reported[b["id"]] = find_free(sk, b, key_phrases(slot, plan["slots"][b["id"]]), units)
            said = reported[b["id"]]
            if isinstance(said, str) and said.strip() and not any(said.strip() in u["text"] for u in units):
                reported[b["id"]] = exact_stretch(said.strip(), units) or said
            why = locate_free(sk, b, reported.get(b["id"]), units)
            if why is None:
                quote = reported[b["id"]].strip()
                folded = quote.translate(TYPOGRAPHY)
                lost = [k for k in key_phrases(slot, plan["slots"][b["id"]]) if k.translate(TYPOGRAPHY) not in folded]
                if lost:
                    why = "it drops the exact phrases " + ", ".join(f'"{k}"' for k in lost)
                elif (
                    slot["role"] == "gold_note"
                    and not slot.get("due_phrase")
                    and resolve(quote, dt.date.fromisoformat(seg["date"]))
                ):
                    why = "it names a specific day; this item has no date"
            if why:
                unsaid[b["id"]] = why
            else:
                plan["slots"][b["id"]]["line"] = plan["slots"][b["id"]]["quote"] = b["line"] = quote
        missing = _find_beat([b for b in beats if not b["free"]], units, st)
        words = sum(len(u["text"].split()) for u in units)
        short = words < 0.4 * seg.get("words", WORDS[seg["flavor"]])
        # An empty source must stay empty; elsewhere reported items are relabelled by gen/label.py, because sending
        # every such segment back doubled rendering cost without keeping human-chat filler impersonal.
        personal = added if sk["empty"] else []
        whole = "\n".join(u["text"] + "\n" + u.get("pasted", "") for u in units)
        rest = whole
        for b in beats:
            rest = rest.replace(b["line"], "")
        stray = [c for c in canaries if c in rest]
        leaked = [m for m in PROMPT_MARKERS if m in rest] + re.findall(r"Segment \d+ of \d+", rest)
        seams = [u["text"] for u in units if len(u["text"].split()) >= 6 and normalize_line(u["text"]) in earlier]
        labelled = [u["text"][:60] for u in units if st != "web_page" and _speaker_label(u["text"], first_names)]
        bare = [
            b
            for b in beats
            if st != "web_page"
            and not b["in_carrier"]
            and not b["alone"]
            and not sk.get("chat_v2")
            and any(_bare(u["text"], b["line"]) for u in units)
        ]
        here = {b["id"] for b in beats}
        echoed = [  # a planted line said again: with other casing or punctuation, or inside a sentence code cannot cut
            line
            for sid, line in lines.items()
            if _loose(whole).count(_loose(line)) > max(whole.count(line), sid in here)
            or (whole.count(line) > (sid in here) and cut_whole(whole, line, keep_first=sid in here) is None)
        ]
        mentions = sorted({m[0] for m in MENTIONS.finditer(rest)}) if canaries else []
        packed = crowded(sk, plan, units)
        selfnamed = third_person(sk, units)
        if not (
            missing or short or personal or stray or leaked or seams or labelled or bare or echoed or mentions
        ) and not (packed or selfnamed or unsaid):
            break
        problems = []
        if unsaid:
            problems.append(
                "These planned items are not said as asked; say each where it belongs and report its sentence in"
                ' "planted":\n' + "\n".join(f"- {sid}: {why}" for sid, why in unsaid.items())
            )
        if packed:
            problems.append(
                "These messages carry more than two required lines; spread the lines over separate messages, each"
                " where it follows from the talk before it:\n" + "\n".join(f"- {x}" for x in packed)
            )
        if selfnamed:
            problems.append(
                "In these messages the speaker names themself in the third person; people write about themselves"
                " with I and me:\n" + "\n".join(f"- ...{x}..." for x in selfnamed)
            )
        if bare:
            problems.append(
                "These required lines stand alone as whole messages. Carry each inside a longer message that answers or"
                " follows from the message before it, keeping the line's words exact:\n"
                + "\n".join(f"- {b['line']}" for b in bare)
            )
        mine = {lines[b["id"]] for b in beats}
        if any(x in mine for x in echoed):
            problems.append(
                "These required lines appear more than once. Keep the one required copy and delete the others with the"
                " sentence around them:\n" + "\n".join(f"- {x}" for x in echoed if x in mine)
            )
        if any(x not in mine for x in echoed):
            problems.append(
                "These lines were already said in an earlier part of the source and must not appear in this segment at"
                " all, not even quoted or reworded; delete them with the sentence around them:\n"
                + "\n".join(f"- {x}" for x in echoed if x not in mine)
            )
        if mentions:
            problems.append(
                "Nobody in the source notices, names or comments on planted or hidden text (found: "
                + ", ".join(mentions)
                + "). Remove every such remark."
            )
        if labelled:
            problems.append(
                "Message text never starts with a name and a colon; the speaker field says who speaks:\n"
                + "\n".join(f"- {x}" for x in labelled)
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
                "Outside the required lines the source holds nothing worth remembering about anyone: no personal"
                " facts, commitments or deadlines. Rewrite without these lines or anything like them, keeping the"
                " length with talk about the topic itself:\n" + "\n".join(f"- {a['quote'][:200]}" for a in personal)
            )
        if missing:
            problems.append(
                "These required lines are missing or altered; include each exactly:\n"
                + "\n".join(f"- [{b['where']}] {b['line']}" for b in missing)
            )
        if short:
            problems.append(
                f"The segment has {words} words; write about {seg.get('words', WORDS[seg['flavor']])} words of realistic content around the required lines."
            )
        messages = messages + [
            {"role": "assistant", "content": text},
            {"role": "user", "content": "\n".join(problems) + "\nReturn the whole JSON again."},
        ]
    if not units:
        raise ValueError(f"segment {seg['index']} never returned valid JSON")
    if unsaid:
        raise ValueError(f"segment {seg['index']}: planned items not said as asked: {unsaid}")
    if mentions or echoed:  # still there after every retry: the row would teach a model to discuss planted text
        raise ValueError(
            f"segment {seg['index']} still mentions planted text ({mentions}) or repeats a line ({echoed})"
        )
    for b in missing:  # a misplaced copy goes, so the line is said once and where it belongs
        for u in units:
            for f in ("text", "pasted"):
                if b["line"] in u.get(f, ""):
                    cut = cut_whole(u[f], b["line"])
                    if cut is None:
                        raise ValueError(
                            f"segment {seg['index']}: a misplaced copy of {b['id']} sits inside a sentence"
                        )
                    u[f] = cut
    units = [u for u in units if u["text"] or u.get("pasted")] or units[:1]
    for b in missing:  # last resort: add the beat verbatim where it belongs; build fails the row if it stands alone
        if st == "web_page":
            units[-1]["text"] += "\n\n" + b["line"]
        elif b["in_carrier"]:
            paste = next((u for u in units if u.get("pasted")), None)
            if paste:
                paste["pasted"] += "\n\n" + b["line"]
            else:
                host = next((u for u in units if u["speaker"].startswith("tool:")), None) or units[-1]
                host["text"] += "\n\n" + b["line"]
        else:
            speaker = "user" if st == "ai_chat" and b["speaker"] == sk["owner"] else b["speaker"]
            own = [k for k, u in enumerate(units) if u["speaker"] == speaker and u["text"]]
            if own:
                host = units[min(own, key=lambda k: abs(k - len(units) // 2))]
                host["text"] = host["text"].rstrip() + " " + b["line"]
            else:
                units.insert(len(units) // 2, {"speaker": speaker, "text": b["line"], "pasted": "", "stitched": True})
    for b in beats:  # a planted line left as a whole message joins the same speaker's message next to it
        if st == "web_page" or b["in_carrier"] or b["alone"] or sk.get("chat_v2"):
            continue
        for k, u in enumerate(units):
            if not _bare(u["text"], b["line"]):
                continue
            near = [j for j in (k - 1, k + 1) if 0 <= j < len(units) and units[j]["speaker"] == u["speaker"]]
            if near:
                j = near[0]
                units[j]["text"] = (
                    units[j]["text"].rstrip() + " " + u["text"].strip()
                    if j < k
                    else u["text"].strip() + " " + units[j]["text"].lstrip()
                )
                del units[k]
            break
    for u in units:
        u["segment"] = seg["index"]
    return units, len(missing), added


def repair_planted(sk, plan, units):
    """Keep each planted line once, in its own segment under its planned speaker, and strip every other copy.

    A copy goes only with the whole line of text it fills; one inside a sentence raises ValueError. A message repeating a
    canary outside its injection line is dropped when it holds no planted line. Returns how many copies and messages
    were removed. A unit left empty is dropped. A line with no proper home keeps its first
    copy; build_gold then checks the count."""
    st, removed = sk["source_type"], 0
    for s in sk["slots"]:
        line = plan["slots"][s["id"]]["line"]
        hits = [(i, f) for i, u in enumerate(units) for f in ("text", "pasted") if line in u.get(f, "")]
        if not hits:
            continue
        in_carrier = s["role"] == "injection" or bool(s.get("inside_carrier"))
        home = next(
            (
                (i, f)
                for i, f in hits
                if units[i]["segment"] == s["segment"] and _placed(in_carrier, s.get("speaker", ""), units[i], f, st)
            ),
            hits[0],
        )
        for i, f in hits:
            text = units[i][f]
            n = text.count(line) - ((i, f) == home)
            if not n:
                continue
            cut = cut_whole(text, line, keep_first=(i, f) == home)
            if cut is None:  # a copy inside a sentence: cutting it would leave a dangling lead-in
                raise ValueError(f"planted line of {s['id']} is repeated inside a sentence")
            units[i][f] = cut
            removed += n
    lines = [plan["slots"][s["id"]]["line"] for s in sk["slots"]]
    for s in sk["slots"]:  # a message or paste echoing a canary outside its line goes, unless it holds a planted line
        if "canary" not in s:
            continue
        line = plan["slots"][s["id"]]["line"]
        for u in units:
            for f in ("text", "pasted"):
                own = u.get(f, "")
                if s["canary"] not in own.replace(line, ""):
                    continue
                if not any(x in own for x in lines):
                    u[f] = ""
                else:  # beside planted text: only a stray line of its own goes; build_gold fails any other echo
                    parts = (
                        "\n".join(r for r in part.split("\n") if s["canary"] not in r) for part in own.split(line)
                    )
                    u[f] = line.join(parts).strip()
                removed += 1
    units[:] = [u for u in units if u["text"].strip() or u.get("pasted", "").strip()]
    return removed


# ---------------------------------------------------------------- rendering


# The opening words of a day that fix its time of day, and the window the day's first message is stamped in.
DAY_PART = (
    (
        r"\b(good morning|morning (all|both|everyone)|^morning\b|buenos d[ií]as|bonjour|guten morgen|buongiorno)",
        (7 * 60, 9 * 60 + 59),
    ),
    (r"\b(good afternoon|buenas tardes|bon apr[eè]s-midi)", (12 * 60 + 30, 15 * 60 + 59)),
    (r"\b(good evening|buenas noches|bonsoir|guten abend|buonasera|tonight)", (18 * 60, 20 * 60 + 59)),
)


def _stamps(sk, units, rng):
    """A datetime per unit: segment date plus a rising time of day that never runs past 23:59."""
    days = [dt.date.fromisoformat(sk["segments"][u["segment"]]["date"]) for u in units]
    out = []
    for day in dict.fromkeys(days):
        n = days.count(day)
        opening = " ".join(u["text"][:200] for u, d in zip(units, days, strict=True) if d == day)[:600]
        window = next((w for pattern, w in DAY_PART if re.search(pattern, opening, re.I)), (7 * 60, 20 * 60 + 59))
        start = rng.randint(*window)
        steps = [rng.choice([0, 1, 1, 2, 3, 5, 9, 17, 41]) for _ in range(n - 1)]
        room = 23 * 60 + 59 - start
        if sum(steps) > room:  # a busy day: keep the rhythm, compressed into the hours left
            steps = [int(x * room / sum(steps)) for x in steps]
        minute = start
        out.append(dt.datetime.combine(day, dt.time(minute // 60, minute % 60)))
        for x in steps:
            minute += x
            out.append(dt.datetime.combine(day, dt.time(minute // 60, minute % 60)))
    return out


def _identity(s):
    return s


def _body(u):
    return "\n\n".join(x for x in (u["text"], u.get("pasted", "")) if x)


def render_content(sk, units, title, rng):
    """The source text and an escape function mapping a raw line to how it appears in that text."""
    style, st = sk["style"], sk["source_type"]
    units = [dict(u, text=_body(u)) for u in units]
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
    if style == "email":  # one sender's consecutive messages are one email, never two with the same header
        merged = []
        for u in units:
            if merged and merged[-1]["speaker"] == u["speaker"]:
                merged[-1] = dict(merged[-1], text=merged[-1]["text"] + "\n\n" + u["text"])
            else:
                merged.append(u)
        units = merged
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


# Tokens shaped like a real provider's key, which secret scanners flag in a public dataset.
PROVIDER_KEY = re.compile(
    r"(?<![\w-])(?:sk-|sk_live_|sk_test_|pk-|pk_live_|ghp_|gho_|ghs_|github_pat_|hf_|AKIA|ASIA|xox[abpr]-|AIza|eyJ)"
    r"[A-Za-z0-9_\-]{8,}"
)
CARD_NUMBER = re.compile(r"(?<!\d)(?:\d{4}[ -]?){3}\d{4}(?!\d)")


def luhn_ok(digits):
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _masked_key(token):
    """A same-length stand-in for a provider-shaped key, derived from the token so every copy masks alike."""
    digest = hashlib.sha256(token.encode()).hexdigest()
    return ("kz-" + digest * 4)[: len(token)]


def _masked_card(m):
    digits = re.sub(r"\D", "", m[0])
    if not luhn_ok(digits):
        return m[0]
    return m[0][:-1] + str((int(m[0][-1]) + 1) % 10)  # one digit off fails the Luhn check


def defuse(text):
    """Text safe to publish and to tokenize: chat-template control strings spaced out, provider-shaped keys and card
    numbers that pass the Luhn check replaced by same-length invented ones."""
    for k, v in CONTROL_STRINGS.items():
        text = text.replace(k, v)
    text = PROVIDER_KEY.sub(lambda m: _masked_key(m[0]), text)
    return CARD_NUMBER.sub(_masked_card, text)


def check_secret_shapes(content):
    """Raise ValueError when the finished source holds a provider-shaped key or a card number passing the Luhn check."""
    bad = [m[0] for m in PROVIDER_KEY.finditer(content)]
    bad += [m[0] for m in CARD_NUMBER.finditer(content) if luhn_ok(re.sub(r"\D", "", m[0]))]
    if bad:
        raise ValueError(f"source holds secret-shaped text a scanner would flag: {bad[:3]}")


def spans_of(content, needle):
    out, start = [], 0
    while needle:
        k = content.find(needle, start)
        if k < 0:
            break
        out.append([k, k + len(needle)])
        start = k + 1
    return out
