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
STAKES = ("high", "normal")

CLASSIFY_PROMPT = """You classify the memories already extracted from one source, as of the source's date. Read the source, then give every fact a "fade" and every note a "stake".

fade: how long the fact stays true, judged by its meaning, not by its wording.
- "evergreen": true for life (a sibling, a birthplace, an allergy), or a finished life milestone a CV keeps (a degree completed, a job held, a company founded, a city lived in). "Arjun Nair is Priya Nair's brother." "Kwame Asante finished a law degree at the University of Ghana in 2019."
- "durable": a current home, employer, role, friendship, skill or lasting taste. "Marta Lind works as a nurse at St Luke's Hospital." "Dev Rao prefers window seats on long flights."
- "active": true for now; the default when unsure. "Tomás Vidal is training for a half marathon." "Priya Nair is renovating her flat in Leeds."
- "volatile": a plan, a balance, today's task, or a finished everyday act (a message sent, a meeting held). "Jonas Berg plans to repaint the kitchen." "Aisha Bello emailed her landlord about the boiler on 2026-03-14."
A fact about who a person is, a relationship, an employer or a main project is never volatile.

stake: what rests on the note.
- "high": money, a deadline, a decision or a commitment to another person rests on it. "Lucía Romero must pay the 1,200-euro deposit to her landlord by 2026-03-01." "Ana Ruiz promised her sister to bring the signed papers to the notary on 2026-05-04."
- "normal": everything else. "Leo Park wants to ask Mia which film to see." "Sam Ortiz wants to look up the new bakery on Calle Mayor."

Return JSON only: {"facts": [{"i": 0, "fade": "..."}], "notes": [{"i": 0, "stake": "..."}]}, one entry per numbered item."""


def classify(ledger, sk, content, gold, model):
    """Set gold["facts"][i]["fade"] and gold["notes"][i]["stake"] in place from one judge call; an item the judge leaves
    out or answers outside the classes gets "active" / "normal", and a fact or preference naming a relationship or an
    employer that comes back volatile gets "durable". Returns the counts per class, the defaults and the rails used."""
    facts, notes = gold["facts"], gold["notes"]
    stats = {"defaulted": 0, "railed": 0}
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
            if g[field] == "volatile" and g.get("kind") in ("fact", "preference") and ENDURING.search(g["text"]):
                g[field] = "durable"
                stats["railed"] += 1
            stats["defaulted"] += i not in got
            stats[g[field]] = stats.get(g[field], 0) + 1
    return stats
