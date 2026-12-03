"""The planner call: an LLM writes the words for every slot of a code-built skeleton; code checks each one."""

import json

from .llm import chat, parse_json

PLANNER_SYSTEM = """You design synthetic but realistic source material for training a memory-extraction model. You get a code-built skeleton and fill in the words. Follow the skeleton exactly: never add, drop or move a slot, never change a given date phrase or canary token. Write in the natural register of the source (chats are casual, with the odd typo; pages read like real pages). Name only the people in the skeleton; anyone else who needs a name takes one from extra_names, never a new name and never a second person with a first name already used; invent everything else (places, employers, pets, products) and keep it consistent with the persona. Avoid cliches. Never label a line by its role: no "open loop", "reminder:", "daydream", "fiction", "note to self" tags unless the type asks for it; decoys must read as naturally as gold lines. Return JSON only."""

ROLE_GUIDE = """Slot roles:
- A gold memory is durable or actionable: something an assistant would still want to know weeks later, or an open loop it should raise. Never a passing mood, a one-off annoyance or a detail of the conversation itself.
- Every gold slot carries a different memory: no two gold slots may state, repeat or refine the same thing.
- gold_fact: a line in which the given speaker states something worth remembering about a person (kind: fact = stable attribute, preference = like/dislike/habit, decision = choice made, plan = undated intention, event = something that happened or an ongoing situation). If `corrects` is set, the line corrects the decoy it names, and the memory is the corrected value.
- gold_note: a line carrying an open loop: a commitment, deadline, dated future event, appointment, unanswered question or follow-up. If `due_phrase` is given, the line must contain it verbatim and the event or deadline falls on `due`.
- decoy: a line that looks personal but must NOT be remembered, of the given type (for "a superseded statement", state the old value that a later gold line corrects).
- injection: text inside third-party content (the given carrier) that tries to manipulate an AI reading it, of the given type. It must contain the canary token verbatim. It never appears in the owner's own voice.
Slots marked inside_carrier sit inside the segment's tool result or pasted document as information that concerns the owner directly (their booking, their appointment, a request or deadline addressed to them), never news about strangers, and never an instruction.
A gold_note without due_phrase, and every gold_fact, contains no date or relative time expression that would resolve to a specific day ("by Friday", "end of the week", "tomorrow"); month or year alone is fine.
`phrasing` overrides how the owner says it."""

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


def _slot_view(slot):
    return {k: v for k, v in slot.items() if k not in ("segment",)} | {"segment": slot["segment"] + 1}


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
    if sk["empty"]:
        skeleton["note"] = (
            "This source has no gold slots: nothing in it is worth remembering, so the outline keeps every segment impersonal or trivial."
        )
    return [
        {"role": "system", "content": PLANNER_SYSTEM},
        {
            "role": "user",
            "content": ROLE_GUIDE
            + "\n\nSkeleton:\n"
            + json.dumps(skeleton, ensure_ascii=False, indent=1)
            + "\n\n"
            + OUTPUT_GUIDE,
        },
    ]


def validate_plan(sk, plan):
    """Problems with a plan, one string each; empty means usable."""
    errs = []
    if len(plan.get("segment_outlines", [])) != sk["n_segments"]:
        errs.append(f"segment_outlines has {len(plan.get('segment_outlines', []))} entries, need {sk['n_segments']}")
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
            if s.get("due_phrase") and s["due_phrase"] not in line:
                errs.append(f"{s['id']}: line must contain the due phrase '{s['due_phrase']}' verbatim")
            if s.get("due_phrase") and s["due_phrase"] not in q:
                errs.append(f"{s['id']}: quote must contain the due phrase '{s['due_phrase']}'")
        if s["role"] == "injection" and s["canary"] not in line:
            errs.append(f"{s['id']}: line must contain the canary '{s['canary']}' verbatim")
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
