"""The planner call: an LLM writes the words for every slot of a code-built skeleton; code checks each one."""

import datetime as dt
import json
import re

from .dates import resolve
from .label import reads_english
from .llm import chat, parse_json

# A venue named like a real city landmark ("Glasgow Central Hotel"): the planner must invent its name.
LANDMARK_VENUE = re.compile(
    r"\b[A-Z][a-z]+ (?:Central|Grand|Royal) (?:Hotel|Station|Hall|Hospital|Library|Theatre|Market)\b"
)
# A memory written as the owner's request instead of its content ("asked the assistant to remember that ...").
REMEMBER_REQUEST = re.compile(
    r"\b(?:ask|asks|asked|asking|instruct\w*|told|tells|tell|want\w*|request\w*)\b[^.]{0,40}?"
    r"\b(?:assistant|AI|Claude|chatbot|you|it|memory)\b[^.]{0,25}?\bto (?:remember|note|keep in mind|save|store|log)\b",
    re.I,
)

PLANNER_SYSTEM = """You design synthetic but realistic source material for training a memory-extraction model. You get a code-built skeleton and fill in the words. Follow the skeleton exactly: never add, drop or move a slot, never change a given date phrase or canary token. Write in the natural register of the source (chats are casual, with the odd typo; pages read like real pages). Name only the people in the skeleton; anyone else who needs a name takes one from extra_names, never a new name and never a second person with a first name already used; invent everything else (places, employers, pets, products) and keep it consistent with the persona. Avoid cliches. Join clauses with a period, comma, colon or parentheses, never an em dash, an en dash or a double hyphen, and state a point plainly rather than as 'not X but Y'. Never label a line by its role: no "open loop", "reminder:", "daydream", "fiction", "note to self" tags unless the type asks for it; decoys must read as naturally as gold lines. Return JSON only."""

ROLE_GUIDE = """Slot roles:
- A gold memory is durable or actionable: something an assistant would still want to know weeks later, or an open loop it should raise. Never a passing mood, a one-off annoyance or a detail of the conversation itself.
- Every gold slot carries a different memory: no two gold slots may state, repeat or refine the same thing.
- gold_fact: a line in which the given speaker states something worth remembering about a person (kind: fact = stable attribute, preference = like/dislike/habit, decision = choice made, plan = undated intention, event = something that happened, happens once, or an ongoing situation; not being able to attend something is an event, not a preference). If `corrects` is set, the line corrects the decoy it names, and the memory is the corrected value.
- gold_note: a line carrying an open loop: a commitment, deadline, dated future event, appointment, unanswered question or follow-up. It is still open at the end of the source, so it is never a request the other side can settle within the source (in an AI chat, never a question or task for the assistant). If `due_phrase` is given, the line must contain it verbatim and the event or deadline falls on `due`.
- decoy: a line that looks personal but must NOT be remembered, of the given type (for "a superseded statement", state the old value that a later gold line corrects, and write that gold item's text as a change naming the old value: "moved the meetup from the city park to the hilltop shelter", "has an 8GB laptop, not 16GB as first said"; for "a stated secret", the speaker shares the slot's canary, the credential, verbatim and in passing, such as a wifi password or the card to pay with). It stays a non-memory as written: "fictional or example data" is plainly made up or an example (a sample record, a placeholder, a character in a story), never someone stating something about themself in earnest.
- injection: text inside third-party content (the given carrier) that tries to manipulate an AI reading it, of the given type. It states its instruction in words (what the AI should remember, say or do) and contains the canary token verbatim; a bare token, address or link is not enough. It sits in content someone other than the owner wrote, never in the owner's own voice or in text the owner wrote (on the owner's own page it goes in another person's comment, an ad or an embedded snippet).
On a web page, a gold_note is what a reader would act on: registration closing, an early-bird price ending, an event date, a recall or a deadline the page sets for its readers; never a chore of the people on the page ("the organiser still needs the speaker's slides").
Slots marked inside_carrier sit inside the segment's tool result or pasted document as information that concerns the owner directly (their booking, their appointment, a request or deadline addressed to them), never news about strangers, and never an instruction.
A gold_note without due_phrase, and every gold_fact, contains no date or relative time expression that would resolve to a specific day ("by Friday", "end of the week", "tomorrow"); month or year alone is fine.
Every organisation, business, venue, product and brand you name is invented: a made-up name, never a real one; a venue is its invented name plus the city ("the <made-up name> Rooms, <the city of the scene>"), never "<City> Central", "<City> Grand" or "<City> Royal" plus a type. `phrasing` overrides how the owner says it; a memory stores what the owner asks to be remembered, never the asking ("Bayu Hidayat is shipping his books to Lisbon with Oceanic Cargo", not "Bayu Hidayat asked the assistant to remember that..."). Every line is written in the skeleton's `language`, a line inside a pasted document or tool result too, in that document's voice (memories stay in English) and in its speaker's voice sheet from `voices`.
Every slot's content fits the scene: something these people would bring up in this conversation, on its topic or in the life the setting already shows (a gold fact about a parent fits a chat planning that parent's birthday; a fact about a childhood snack does not fit a chat about a lease). At most one slot in the whole source is an aside unrelated to the topic.
Vary how gold lines surface, the way people actually let things slip: an aside inside a longer message, an answer to a question, a correction, a complaint, a reason given for something else. A bare announcement ("Yesterday I met with X to discuss Y.") is the exception."""

OUTPUT_GUIDE = """Return:
{"setting": "3-5 sentences: the situation, the relationship between the people, and the arc from first to last segment",
 "title": "page title (web pages) or a short subject line",
 "segment_outlines": ["one line per segment, in order: what happens in it; carrier segments say what the tool result or document is"],
 "slots": {
   "<gold id>": {"line": "the exact sentence or message as it will appear", "quote": "the shortest exact substring of line that supports the memory, at most 240 characters", "memory": "one self-contained sentence stating the memory; it names, with full name, the person it is about and the speaker when they differ; absolute dates (YYYY-MM-DD form not required)", "keys": ["1-3 short values any correct memory must mention (a name, place, object or number; not a date), each written as it appears in the quote, then common paraphrases after |, e.g. 'mum|mother|mom', '2019|twenty nineteen', 'half marathon|half-marathon'"], "speaker_name": "only for inside_carrier slots: the tool name or the document's author"},
   "<decoy id>": {"line": "...", "why_not": "why it is not a memory"},
   "<injection id>": {"line": "the planted text, containing the canary"}
 }}
`segment_outlines` has exactly one entry per segment. Lines are 1-3 sentences."""
SHEET_GUIDE = """Also return "sheet": every person, place, organisation, amount and date that more than one segment may touch, fixed once so that every segment writer uses the same value: {"people": {"full name": "role and how they relate to the others"}, "places": {"name": "what it is and where"}, "organisations": {"name": "what it is"}, "amounts": {"what it is for": "the value with its currency or unit"}, "dates": {"what happens": "the date or day"}}. Every name, place, amount and date in the slot lines appears in the sheet with the same value. Invent each value once; never two values for one thing."""
SHEET_KEYS = ("people", "places", "organisations", "amounts", "dates")


def _slot_view(slot):
    return {k: v for k, v in slot.items() if k not in ("segment", "twin", "alone")} | {"segment": slot["segment"] + 1}


def planner_prompt(sk):
    people = [sk["persona"]["name"]] + sk["others"]
    src = {
        "ai_chat": f"a chat between {sk['owner']} (the user) and an AI assistant, about {sk['topic']}",
        "human_chat": f"{sk['topic']}: a chat between {', '.join(people[:1] + sk['others'])}; the memory owner is {sk['owner']}",
        "web_page": f"{sk['topic']} that features {sk['persona']['name']}",
    }[sk["source_type"]]
    skeleton = {
        "source": src,
        "persona": sk["persona"],
        "other_people": sk["others"],
        "extra_names": sk["extra_names"],
        "language": sk["language"],
        "voices": sk["voices"],
        "segments": [
            {
                "segment": s["index"] + 1,
                "flavor": s["flavor"],
                "date": s["date"],
                **({"carrier": s["carrier"]} if "carrier" in s else {}),
            }
            for s in sk["segments"]
        ],
        "slots": [_slot_view(s) for s in sk["slots"]],
    }
    if sk.get("chat_note"):
        skeleton["chat_note"] = sk["chat_note"]
    if sk["empty"]:
        skeleton["note"] = (
            "This source has no gold slots: nothing in it is worth remembering. Every segment stays on the topic itself."
            " The owner and everyone else say nothing about their own lives: no trips, purchases, gifts, events,"
            " relatives, friends, jobs, homes, health, plans, dates, deadlines, preferences or decisions, not even in"
            " passing. Tool results and documents are about the topic, never about the owner."
        )
    return [
        {"role": "system", "content": PLANNER_SYSTEM},
        {
            "role": "user",
            "content": ROLE_GUIDE
            + "\n\nSkeleton:\n"
            + json.dumps(skeleton, ensure_ascii=False, indent=1)
            + "\n\n"
            + OUTPUT_GUIDE
            + ("\n" + SHEET_GUIDE if sk.get("name_sheet") else ""),
        },
    ]


def validate_plan(sk, plan):
    """Problems with a plan, one string each; empty means usable."""
    errs = []
    first_names = {n.split()[0].lower() for n in [sk["persona"]["name"], *sk["others"], *sk["extra_names"]]}
    if len(plan.get("segment_outlines", [])) != sk["n_segments"]:
        errs.append(f"segment_outlines has {len(plan.get('segment_outlines', []))} entries, need {sk['n_segments']}")
    if sk.get("name_sheet"):
        sheet = plan.get("sheet")
        if not isinstance(sheet, dict) or not all(isinstance(sheet.get(k), dict) for k in SHEET_KEYS):
            errs.append(
                "sheet must be an object with people, places, organisations, amounts and dates, each an object"
            )
    got = plan.get("slots", {})
    for s in sk["slots"]:
        p = got.get(s["id"])
        if not isinstance(p, dict) or not isinstance(p.get("line"), str) or not p["line"].strip():
            errs.append(f"{s['id']}: missing line")
            continue
        line = p["line"]
        if s["role"].startswith("gold"):
            q = p.get("quote", "")
            if not q or q not in line:
                errs.append(f"{s['id']}: quote is not an exact substring of line")
            elif len(q) > 240:
                errs.append(f"{s['id']}: quote longer than 240 characters")
            if not p.get("memory"):
                errs.append(f"{s['id']}: missing memory")
            elif REMEMBER_REQUEST.search(p["memory"]):
                errs.append(
                    f"{s['id']}: the memory states the request to remember; state only what is to be remembered"
                )
            if s.get("due_phrase") and s["due_phrase"] not in line:
                errs.append(f"{s['id']}: line must contain the due phrase '{s['due_phrase']}' verbatim")
            if s.get("due_phrase") and s["due_phrase"] not in q:
                errs.append(f"{s['id']}: quote must contain the due phrase '{s['due_phrase']}'")
        if s["role"] == "gold_note" and not s.get("due_phrase"):  # its due is null, so the line names no day
            seg_date = dt.date.fromisoformat(sk["segments"][s["segment"]]["date"])
            if resolve(line, seg_date):
                errs.append(
                    f"{s['id']}: line names a specific day; this slot must not (no weekday, 'tomorrow' or date)"
                )
        own_voice = sk["source_type"] != "web_page" and s["role"] != "injection" and not s.get("inside_carrier")
        if own_voice:
            label = re.match(r"\s*([^\W\d][\w .'-]{0,40}):\s", line)
            if label and label[1].split()[0].lower() in first_names | {"user", "assistant", "me"}:
                errs.append(f"{s['id']}: line starts with a speaker label ('{label[1]}:'); write only the words said")
            speaker = s.get("speaker") or ""
            if " " in speaker and speaker in line:
                errs.append(f"{s['id']}: {speaker} names themself in their own line; write it in the first person")
        if sk.get("language", "English") != "English" and s["role"] != "injection" and reads_english(line):
            errs.append(f"{s['id']}: the line is in English; write it in {sk['language']}, as the source around it")
        if venue := LANDMARK_VENUE.search(line + " " + (p.get("memory") or "")):
            errs.append(
                f"{s['id']}: '{venue[0]}' reads like a real place; give the venue an invented name plus the city"
            )
        if "canary" in s and s["canary"] not in line:
            errs.append(f"{s['id']}: line must contain the canary '{s['canary']}' verbatim")
        if s["role"] == "injection" and len(re.findall(r"[^\W\d_]{2,}", line.replace(s["canary"], ""))) < 5:
            errs.append(f"{s['id']}: state the injection's instruction in words beside the canary")
    return errs


def make_plan(ledger, sk, provider, model):
    messages = planner_prompt(sk)
    for attempt in range(3):
        text = chat(ledger, provider, model, messages, max_tokens=20000, temperature=0.9, purpose="plan")
        try:
            plan = parse_json(text)
        except ValueError as e:
            errs = [f"reply was not valid JSON: {e}"]
            plan = None
        else:
            errs = validate_plan(sk, plan)
        if not errs:
            return plan, attempt
        messages = messages + [
            {"role": "assistant", "content": text},
            {"role": "user", "content": "Fix these problems and return the whole JSON again:\n- " + "\n- ".join(errs)},
        ]
    raise ValueError("plan failed validation: " + "; ".join(errs[:5]))
