"""Schema 3's fade (facts) and stake (notes): one judge call per row classifies every final fact and note."""

from .llm import chat, parse_json

FADES = ("evergreen", "durable", "active", "volatile")
STAKES = ("high", "normal")

CLASSIFY_PROMPT = """You classify the memories already extracted from one source, as of the source's date. Read the source, then give every fact a "fade" and every note a "stake".

fade: how long the fact stays true, judged by its meaning, not by its wording.
- "evergreen": never changes. "Inês Barros was born in Porto." "Kwame Asante is allergic to penicillin." (also a finished degree)
- "durable": lasts for years. "Marta Lind works as a nurse at St Luke's Hospital." "Dev Rao prefers window seats on long flights."
- "active": true for now; the default when unsure. "Tomás Vidal is training for a half marathon." "Priya Nair is renovating her flat in Leeds."
- "volatile": passes within days or weeks. "Jonas Berg plans to repaint the kitchen." "Aisha Bello went to the Nils Frahm concert on 2026-03-14." (a plan, a balance, today's task, a one-off event)

stake: what rests on the note.
- "high": money, a deadline, a decision or a commitment to another person rests on it. "Lucía Romero must pay the 1,200-euro deposit to her landlord by 2026-03-01." "Ana Ruiz promised her sister to bring the signed papers to the notary on 2026-05-04."
- "normal": everything else. "Leo Park wants to ask Mia which film to see." "Sam Ortiz wants to look up the new bakery on Calle Mayor."

Return JSON only: {"facts": [{"i": 0, "fade": "..."}], "notes": [{"i": 0, "stake": "..."}]}, one entry per numbered item."""


def classify(ledger, sk, content, gold, model):
    """Set gold["facts"][i]["fade"] and gold["notes"][i]["stake"] in place from one judge call; an item the judge leaves
    out or answers outside the classes gets "active" / "normal". Returns the counts per class and the defaults used."""
    facts, notes = gold["facts"], gold["notes"]
    stats = {"defaulted": 0}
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
            stats["defaulted"] += i not in got
            stats[g[field]] = stats.get(g[field], 0) + 1
    return stats
