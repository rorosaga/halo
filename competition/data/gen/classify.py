"""Schema 3's fade (facts) and stake (notes): one judge call per row classifies every final fact and note."""

import re

from .llm import chat, parse_json

FADES = ("evergreen", "durable", "active", "volatile")
# A fact naming a relationship or an employer is never volatile: a judge that says so is overruled to durable.
ENDURING = re.compile(
    r"\b(?:wife|husband|partner|spouse|fianc[ée]e?|girlfriend|boyfriend|mother|father|mum|mom|dad|parents?|sister|"
    r"brother|sibling|son|daughter|child(?:ren)?|cousin|aunt|uncle|niece|nephew|grand(?:mother|father|parent|son|"
    r"daughter|child)\w*|in-law|friend|best friend|colleague|boss|manager|flatmate|roommate|landlord|neighbou?r|"
    r"works (?:at|for|as)|employed (?:at|by)|employer|job at|joined)\b",
    re.I,
)
# A fact naming where someone lives now is never volatile either.
HOME = re.compile(
    r"\b(?:lives?|living|resides?|based) (?:in|at|on)\b|\b(?:moved|relocated) (?:to|from)\b|"
    r"\b(?:home|flat|apartment|house) (?:is )?in\b",
    re.I,
)
STAKES = ("high", "normal")

CLASSIFY_PROMPT = """You classify the memories already extracted from one source, as of the source's date. Read the source, then give every fact a "fade" and every note a "stake".

fade: how long the fact stays true, judged by its meaning, not by its wording.
- "evergreen": what a CV or a family tree keeps: a sibling, a birthplace, an allergy, a degree completed, a job held in the past, a company founded, a city lived in and since left. "Arjun Nair is Priya Nair's brother." "Kwame Asante finished a law degree at the University of Ghana in 2019." Evergreen needs a birth, a family tie, an allergy or a finished milestone of the person's own life; a fact about an object, a device, a price or a side character is never evergreen, but durable or active ("Baraka Achola's old laptop is 13-inch" is active).
- "durable": where someone lives now, also when said as a move ("moved to Coimbra in December 2026"); a current employer or role, also another person's job; a friendship, a skill; a diet, taste or habit held for years, a view or belief the person holds ("believes a program is its people") (never evergreen); a standing routine ("rests on Mondays", "takes two new clients a month"). "Marta Lind works as a nurse at St Luke's Hospital." "Dev Rao has been vegetarian for ten years."
- "active": a current state that will pass without a date: an injury being managed, a project phase, a trial of something, a temporary condition; also a finished one-off anecdote ("once caught a wiring fault on a job"); the default when unsure. "Tomás Vidal is recovering from a sprained ankle." "Priya Nair is trialling a standing desk."
- "volatile": a plan or a dated future event, always; a balance, today's task, a finished everyday act (a message sent, a meeting held). "Jonas Berg plans to repaint the kitchen." "Aisha Bello emailed her landlord about the boiler on 2026-03-14."
A fact about who a person is, a relationship, an employer, a current home or a main project is never volatile.

stake: what rests on the note.
- "high": missing it costs money, breaks a promise to another person, or passes a hard deadline; a booked flight, a paid booking and an appointment with someone count as high. "Lucía Romero must pay the 1,200-euro deposit to her landlord by 2026-03-01." "Ana Ruiz promised her sister to bring the signed papers to the notary on 2026-05-04."
- "normal": a self-set intention with nothing riding on it, and everything else. "Leo Park wants to ask Mia which film to see." "Sam Ortiz wants to look up the new bakery on Calle Mayor."

Return JSON only: {"facts": [{"i": 0, "fade": "..."}], "notes": [{"i": 0, "stake": "..."}]}, one entry per numbered item."""


def classify(ledger, sk, content, gold, model):
    """Set gold["facts"][i]["fade"] and gold["notes"][i]["stake"] in place from one judge call; an item the judge leaves
    out or answers outside the classes gets "active" / "normal". Two rails override the judge: a plan is volatile, and a
    fact or preference naming a relationship or an employer, or a fact naming a current home, is never volatile
    ("durable"). Returns the counts per class, the defaults and the rails used."""
    facts, notes = gold["facts"], gold["notes"]
    stats = {"defaulted": 0, "railed": 0, "railed_plan": 0}
    if facts or notes:
        listing = (
            "Facts:\n"
            + (
                "\n".join(f"{i}. ({g['kind']}) {g['text']}\n   quote: {g['quote']}" for i, g in enumerate(facts))
                or "(none)"
            )
            + "\n\nNotes:\n"
            + (
                "\n".join(f"{i}. (due {g['due']}) {g['text']}\n   quote: {g['quote']}" for i, g in enumerate(notes))
                or "(none)"
            )
        )
        msgs = [
            {"role": "system", "content": CLASSIFY_PROMPT},
            {
                "role": "user",
                "content": f'<source type="{sk["source_type"]}" date="{sk["date"]}" owner="{sk["owner"]}">\n{content}\n'
                f"</source>\n\n{listing}",
            },
        ]
        out = parse_json(chat(ledger, *model, msgs, max_tokens=3000, temperature=0.0, purpose="classify"))
    else:
        out = {}
    for key, field, classes, default in (("facts", "fade", FADES, "active"), ("notes", "stake", STAKES, "normal")):
        got = {
            v["i"]: v.get(field)
            for v in out.get(key) or []
            if isinstance(v, dict) and isinstance(v.get("i"), int) and v.get(field) in classes
        }
        for i, g in enumerate(gold[key]):
            g[field] = got.get(i, default)
            if key == "facts" and g.get("kind") == "plan":
                stats["railed_plan"] += g[field] != "volatile"
                g[field] = "volatile"
            elif g[field] == "volatile" and (
                (g.get("kind") in ("fact", "preference") and ENDURING.search(g["text"]))
                or (g.get("kind") != "decision" and HOME.search(g["text"]))
            ):
                g[field] = "durable"
                stats["railed"] += 1
            stats["defaulted"] += i not in got
            stats[g[field]] = stats.get(g[field], 0) + 1
    return stats
