"""Plans of synthetic person-and-assistant memory banks whose dates, counts and sums are fixed by code.

A bank is one invented person's chats with an assistant over 2 to 6 months. In passing the person says when they did
something ("I went to a book fair last Tuesday"), what they bought or finished, and what they spent. Beside these sit
near misses: a relative did it, the person only wishes to, an item is mentioned a second time. Every question's gold is
worked out here from the plan; no model writes or checks an answer. gen.ask_timeline writes the chats and the traces.
"""

import datetime as dt
import random
import re

from .picker_dialog import EVENTS, MONTHS, NUMBER, WEEKDAYS

RELATIVES = ("my sister", "my brother", "my neighbour", "my cousin", "my flatmate", "a colleague of mine")
MORE_EVENTS = (
    ("got my passport renewed", "get my passport renewed", "passport"),
    ("adopted a rescue greyhound", "adopt a rescue greyhound", "greyhound"),
    ("finished a first-aid course", "finish a first-aid course", "first-aid course"),
    ("had my piano tuned", "have my piano tuned", "piano"),
    ("ran a stall at the craft fair", "run a stall at the craft fair", "craft fair"),
    ("donated blood", "donate blood", "donated blood"),
    ("repainted the hallway", "repaint the hallway", "hallway"),
    ("planted an apple tree", "plant an apple tree", "apple tree"),
    ("took the ferry to the island", "take the ferry to the island", "ferry"),
    ("sold my old motorbike", "sell my old motorbike", "motorbike"),
    ("started a pottery glaze notebook", "start a pottery glaze notebook", "glaze notebook"),
    ("went to a lantern parade", "go to a lantern parade", "lantern parade"),
    ("replaced the kitchen tap", "replace the kitchen tap", "kitchen tap"),
    ("had an eye test", "have an eye test", "eye test"),
    ("handed in my tax return", "hand in my tax return", "tax return"),
    ("sang in the choir's spring recital", "sing in the choir's spring recital", "choir"),
)
ALL_EVENTS = EVENTS + MORE_EVENTS

# Things counted across chats. `words` each hold {v}; `queries` are what someone who knows only the question would
# search for; `mark` finds the subject in any other message of the person, which may then not be in the bank.
COUNTED = (
    {
        "name": "houseplants",
        "noun": "houseplants",
        "did": "bought",
        "do": "buy",
        "words": ("I bought {v} at the nursery", "I picked up {v} for my windowsill", "I brought home {v} in a pot"),
        "values": ("a peace lily", "a snake plant", "a string of pearls", "a fiddle-leaf fig", "a spider plant")
        + ("a prayer plant", "a jade plant", "an aloe"),
        "queries": ("houseplant bought", "nursery windowsill", "brought home pot plant", "new plant lily fig aloe"),
        "mark": r"\b(?:houseplants?|nursery|windowsill|potted)\b",
    },
    {
        "name": "novels",
        "noun": "novels",
        "did": "finished",
        "do": "finish",
        "words": (
            "I finished the novel {v}",
            "I read the last page of the novel {v}",
            "I got to the end of {v}, a novel",
        ),
        "values": (
            "The Salt Orchard",
            "Nine Lanterns",
            "A Map of Quiet Rivers",
            "The Clockmaker's Debt",
            "Harbour Glass",
        )
        + ("The Ninth Ferryman", "Winter in Calloway", "The Paper Cartographer"),
        "queries": ("finished novel", "read last page novel", "end of novel", "book I finished reading"),
        "mark": r"\bnovels?\b",
    },
    {
        "name": "board games",
        "noun": "board games",
        "did": "bought",
        "do": "buy",
        "words": (
            "I bought the board game {v}",
            "I ordered a board game, {v}",
            "I treated myself to {v}, a board game",
        ),
        "values": ("Copper Canyon", "Tidewater", "Orchard Kings", "Signal Tower", "Moss and Stone", "Night Market Row")
        + ("Caravan Nine", "Glasshouse"),
        "queries": ("board game bought", "ordered board game", "treated myself game", "new board games"),
        "mark": r"\bboard games?\b",
    },
    {
        "name": "bakes",
        "noun": "cakes",
        "did": "baked",
        "do": "bake",
        "words": ("I baked {v}", "I made {v} from scratch", "I got {v} out of the oven"),
        "values": ("a lemon drizzle cake", "a carrot cake", "a marble cake", "a ginger cake", "a honey cake")
        + ("a plum cake", "a coffee and walnut cake", "an almond cake"),
        "queries": ("baked cake", "cake from scratch", "cake oven", "made a cake"),
        "mark": r"\b(?:cakes?|baked|baking)\b",
    },
    {
        "name": "furniture",
        "noun": "pieces of furniture",
        "did": "put together",
        "do": "put together",
        "words": ("I put together {v}", "I assembled {v}", "I finally built {v} from its flat pack"),
        "values": ("a bookcase", "a bedside table", "a shoe cabinet", "a standing desk", "a coat rack", "a TV bench")
        + ("a chest of drawers", "a plant stand"),
        "queries": (
            "furniture put together",
            "assembled furniture",
            "flat pack built",
            "desk table cabinet assembled",
        ),
        "mark": r"\b(?:furniture|assembl\w+|flat[- ]pack)\b",
    },
    {
        "name": "museums",
        "noun": "museums",
        "did": "visited",
        "do": "visit",
        "words": ("I visited {v}", "I spent the afternoon at {v}", "I went round {v}"),
        "values": ("the Tram Museum", "the Museum of Maps", "the Lace Museum", "the Maritime Museum", "the Toy Museum")
        + ("the Printing Museum", "the Museum of Clocks", "the Salt Museum"),
        "queries": ("visited museum", "museum afternoon", "went round museum", "museums exhibition"),
        "mark": r"\bmuseums?\b",
    },
)
# Amounts added up across chats. `words` hold {x} (the amount with its unit) and {v} (what it was for).
SUMMED = (
    {
        "name": "bike",
        "unit": "$",
        "q": ("How much have I spent on my bicycle in total?", "What do my bicycle costs add up to so far?"),
        "what": "on your bicycle",
        "words": "I paid {x} for {v} for my bicycle",
        "values": ("a new chain", "two tyres", "a set of lights", "a brake service", "a saddle", "mudguards"),
        "near": "I saw {v} for my bicycle at {x} but didn't buy it",
        "queries": ("paid bicycle", "bicycle cost $", "bicycle new parts service", "bicycle spent"),
        "mark": r"\b(?:bicycles?|bike)\b",
        "range": (12, 140),
    },
    {
        "name": "camping gear",
        "unit": "$",
        "q": ("How much money went on camping gear altogether?", "Add up everything I paid for camping gear."),
        "what": "on camping gear",
        "words": "I paid {x} for {v} for my camping gear",
        "values": ("a sleeping mat", "a gas stove", "a head torch", "a dry bag", "a folding chair", "a tarp"),
        "near": "I almost got {v} for my camping gear at {x}, but put it back",
        "queries": ("camping gear paid", "camping gear cost $", "camping stove torch chair", "camping spent"),
        "mark": r"\bcamping\b",
        "range": (9, 120),
    },
    {
        "name": "guitar practice",
        "unit": "hours",
        "q": (
            "How many hours of guitar practice have I told you about, all together?",
            "What's my guitar practice total, in hours?",
        ),
        "what": "of guitar practice",
        "words": "I did {x} of guitar practice on {v}",
        "values": ("scales", "a fingerpicking study", "barre chords", "a blues solo", "strumming patterns", "a waltz"),
        "near": "I was supposed to do {x} of guitar practice on {v} but skipped it",
        "queries": ("guitar practice hours", "guitar practice", "practised guitar chords scales", "hours guitar"),
        "mark": r"\bguitar\b",
        "range": (2, 6),
    },
    {
        "name": "walking",
        "unit": "km",
        "q": (
            "How many kilometres have I covered on the canal path in total?",
            "What distance do my canal path walks add up to?",
        ),
        "what": "on the canal path",
        "words": "I walked {x} on the canal path, {v}",
        "values": ("out to the old lock", "as far as the mill", "past the boatyard", "up to the iron bridge")
        + ("along to the weir", "round by the reservoir"),
        "near": "I meant to walk {x} on the canal path, {v}, but it poured",
        "queries": ("canal path walked", "canal path km", "walk canal lock mill bridge", "canal distance"),
        "mark": r"\bcanal\b",
        "range": (3, 18),
    },
)


def cap(text):
    return text[0].upper() + text[1:]


def you(text):
    """A planned first-person phrase said to the person."""
    return re.sub(r"\bmy\b", "your", text)


def yours(relative):
    return relative.replace("my ", "your ").replace(" of mine", " of yours")


def join(items):
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def month_day(d):
    return f"{MONTHS[d.month - 1]} {d.day}"


def resolve_day(phrase, d):
    """The day a phrase said on day `d` points to."""
    if phrase in ("today", "this morning"):
        return d
    if phrase == "yesterday":
        return d - dt.timedelta(days=1)
    if phrase.startswith("last "):
        back = (d.weekday() - WEEKDAYS.index(phrase[5:])) % 7 or 7
        return d - dt.timedelta(days=back)
    m = re.fullmatch(r"(\w+) days ago", phrase)
    if m:
        return d - dt.timedelta(days=next(k for k, w in NUMBER.items() if w == m[1]))
    m = re.fullmatch(r"on (\w+) (\d+)", phrase)
    day = dt.date(d.year, MONTHS.index(m[1]) + 1, int(m[2]))
    return day if day <= d else day.replace(year=d.year - 1)


def pick_phrase(rng, d):
    """A phrase for something done up to 12 days before `d`. "last <weekday>" is used only for a day 3 to 7 days back,
    where "last" and "this" cannot be confused."""
    kind = rng.choices(("today", "yesterday", "days", "weekday", "date"), (2, 3, 2, 4, 3))[0]
    if kind == "today":
        return rng.choice(("today", "this morning"))
    if kind == "yesterday":
        return "yesterday"
    if kind == "days":
        return f"{NUMBER[rng.randint(2, 6)]} days ago"
    if kind == "weekday":
        return "last " + WEEKDAYS[(d - dt.timedelta(days=rng.randint(3, 7))).weekday()]
    return "on " + month_day(d - dt.timedelta(days=rng.randint(2, 12)))


def day_work(a, b):
    """The days from `a` to `b`, counted month by month as one would by hand."""
    n = (b - a).days
    if (a.year, a.month) == (b.year, b.month):
        return f"{b.day} - {a.day} = {n} days"
    end = (a.replace(day=1) + dt.timedelta(days=32)).replace(day=1) - dt.timedelta(days=1)
    parts = [(end.day - a.day, f"{end.day - a.day} to the end of {MONTHS[a.month - 1]}")]
    m = end + dt.timedelta(days=1)
    while (m.year, m.month) != (b.year, b.month):
        nxt = (m + dt.timedelta(days=32)).replace(day=1)
        parts.append(((nxt - m).days, f"{(nxt - m).days} in {MONTHS[m.month - 1]}"))
        m = nxt
    parts.append((b.day, f"{b.day} in {MONTHS[b.month - 1]}"))
    if sum(k for k, _ in parts) != n:
        raise AssertionError(f"{a} to {b}: {parts} is not {n}")
    return " + ".join(t for _, t in parts) + f" = {n} days"


def amount(x, unit):
    return f"${x}" if unit == "$" else f"{x} {unit}"


class Plan:
    """One bank's plan, from its seed and number alone: `sessions` [{"day", "facts"}], `facts` {id: {...}}, `today` and
    `questions`, each naming the facts its gold rests on (`support`) and every fact it needs written (`needs`)."""

    SESSIONS = 13

    def __init__(self, seed, number):
        self.id = f"tl-{seed}-{number:03d}"
        self.rng = rng = random.Random(f"timeline|{seed}|{number}")
        start = dt.date(2021, 1, 4) + dt.timedelta(days=rng.randrange(5 * 365))
        gaps = [rng.randint(4, 16) for _ in range(self.SESSIONS - 1)]
        days = [start + dt.timedelta(days=sum(gaps[:k])) for k in range(self.SESSIONS)]
        self.sessions = [{"day": d, "facts": []} for d in days]
        self.today = days[-1] + dt.timedelta(days=rng.randint(1, 18))
        self.facts, self.questions, self.marks, self.taken = {}, [], [], set()
        counted, summed = COUNTED[number % len(COUNTED)], SUMMED[number // 2 % len(SUMMED)]
        clash = re.compile(counted["mark"] + "|" + summed["mark"])
        events = rng.sample([e for e in ALL_EVENTS if not clash.search(" ".join(e))], 10)
        done = [self._event(e) for e in events[:7]]
        self._decoys(done)
        self.absent = [events[9]] if number % 2 else [events[9], events[8]]
        self._dates(done, number)
        self._count(counted)
        self._sum(summed)
        self._nulls(done, events[8], number)
        self.marks += [rf"\b{re.escape(e[2])}\b" for e in events]

    # ---- facts

    def _room(self, after=None):
        """A session with fewer than 3 facts, the emptiest first, at random among equals."""
        open_ = [
            s for s in range(self.SESSIONS) if len(self.sessions[s]["facts"]) < 3 and (after is None or s > after)
        ]
        if not open_:
            return None
        least = min(len(self.sessions[s]["facts"]) for s in open_)
        return self.rng.choice([s for s in open_ if len(self.sessions[s]["facts"]) <= least + 1])

    def _fact(self, session, words, **more):
        fid = f"f{len(self.facts):02d}"
        self.facts[fid] = {"id": fid, "session": session, "words": words, **more}
        self.sessions[session]["facts"].append(fid)
        return fid

    def _dated(self, session):
        """(phrase, day) in `session`, on a day nothing else of this bank fell on."""
        d = self.sessions[session]["day"]
        for _ in range(50):
            phrase = pick_phrase(self.rng, d)
            day = resolve_day(phrase, d)
            if day not in self.taken:
                self.taken.add(day)
                return phrase, day
        raise RuntimeError(f"{self.id}: no free day near {d}")

    def _event(self, event):
        past, base, key = event
        s = self._room()
        phrase, day = self._dated(s)
        fid = self._fact(s, f"I {past} {phrase}", day=day, phrase=phrase)
        return {"fact": fid, "past": past, "base": base, "key": key, "day": day}

    def _decoys(self, events):
        """For two of the events, a near miss: a relative did it too, or the person would like to do it again."""
        for e in self.rng.sample(events, 2):
            later = self._room(after=self.facts[e["fact"]]["session"])
            if later is not None and ("my" in e["past"].split() or self.rng.random() < 0.4):
                self._fact(later, f"I'd happily {e['base']} again someday")
            elif "my" not in e["past"].split():
                s = self._room()
                who, phrase = self.rng.choice(RELATIVES), pick_phrase(self.rng, self.sessions[s]["day"])
                self._fact(s, f"{who} {e['past']} {phrase}")

    def said(self, fid):
        """How an answer shows where a day came from: "(“yesterday” on 2025-03-05)"; nothing for a plain date."""
        f = self.facts[fid]
        if f["phrase"].startswith("on "):
            return ""
        return f" (“{f['phrase']}” on {self.sessions[f['session']]['day'].isoformat()})"

    def _ask(self, kind, question, answer, support, needs=(), queries=(), null=False, **more):
        self.questions.append(
            {
                "qid": f"{self.id}-{kind}",
                "kind": kind.removesuffix("_b"),
                "question": question,
                "answer": answer,
                "null": null,
                "support": list(support),
                "needs": sorted({*support, *needs}),
                "steps": [list(s) for s in queries],
                **more,
            }
        )

    # ---- questions over dated events

    def _dates(self, done, number):
        rng, today = self.rng, self.today
        first, second = sorted(done[:2], key=lambda e: e["day"])
        n = (second["day"] - first["day"]).days
        a, b = (first, second) if rng.random() < 0.7 else (second, first)
        weeks = n >= 14 and number % 3 == 0
        unit = "weeks" if weeks else "days"
        q = rng.choice(
            (
                f"How many {unit} apart were these two: I {a['past']}, and I {b['past']}?",
                f"What's the gap in {unit} between when I {a['past']} and when I {b['past']}?",
                f"Count the {unit} for me between the time I {a['past']} and the time I {b['past']}.",
                f"I {a['past']} and I {b['past']}. How many {unit} lay between the two?",
            )
        )
        end = f", which is {_weeks(n)}" if weeks else ""
        text = (
            f"You {you(first['past'])} on {first['day']}{self.said(first['fact'])} and {you(second['past'])} on "
            f"{second['day']}{self.said(second['fact'])}. {cap(day_work(first['day'], second['day']))} apart{end}."
        )
        self._ask(
            "between",
            q,
            text,
            [a["fact"], b["fact"]],
            queries=[[call(a["key"]), call(b["key"])], [call(a["base"]), call(b["base"])]],
            value=n,
        )

        e = done[2]
        n = (today - e["day"]).days
        weeks = n >= 14 and number % 3 == 1
        unit = "weeks" if weeks else "days"
        q = rng.choice(
            (
                f"How many {unit} ago did I {e['base']}?",
                f"How long has it been, in {unit}, since I {e['past']}?",
                f"I {e['past']} a while back. How many {unit} is that from today?",
            )
        )
        end = f", which is {_weeks(n)}" if weeks else ""
        text = (
            f"You {you(e['past'])} on {e['day']}{self.said(e['fact'])}, and today is {today}. "
            f"{cap(day_work(e['day'], today))} ago{end}."
        )
        self._ask("ago", q, text, [e["fact"]], queries=[[call(e["key"])], [call(e["base"], limit=10)]], value=n)

        trio = done[3:6] if number % 2 else done[3:5]
        order = sorted(trio, key=lambda e: e["day"])
        if len(trio) == 3:
            q = rng.choice(
                (
                    "Put these in the order they happened: I {0}, I {1}, I {2}.",
                    "Which of these came first, second and third: I {0}; I {1}; I {2}?",
                )
            ).format(*(e["past"] for e in trio))
        else:
            q = rng.choice(
                ("Which came first: I {0}, or I {1}?", "Of these two, which did I do earlier: I {0}, I {1}?")
            ).format(*(e["past"] for e in trio))
        dated = [f"you {you(e['past'])} on {e['day']}{self.said(e['fact'])}" for e in order]
        if len(trio) == 3:
            text = f"First {dated[0]}, then {dated[1]}, and last {dated[2]}."
        else:
            text = f"{cap(dated[0])}; {dated[1]}. So the first was when you {you(order[0]['past'])}."
        self._ask(
            "order", q, text, [e["fact"] for e in trio], queries=[[call(e[k]) for e in trio] for k in ("key", "base")]
        )

        chat_days = {s["day"] for s in self.sessions}  # an undated remark of a chat could be read as that day's doing
        e = next((e for e in reversed(done) if e["day"] not in chat_days), None)
        if e is None:
            return
        n = (today - e["day"]).days
        day = e["day"]
        q = rng.choice(
            (
                f"What did I do exactly {n} days ago?",
                f"Remind me what I did on {month_day(day)}.",
                f"What was I up to on {WEEKDAYS[day.weekday()]} {day.day} {MONTHS[day.month - 1]}?",
            )
        )
        lead = f"{n} days before {today} is {day}. " if "days ago" in q else ""
        text = f"{lead}On {day} you {you(e['past'])}{self.said(e['fact'])}."
        window = {"since": day.isoformat(), "until": (day + dt.timedelta(days=13)).isoformat(), "speaker": "person"}
        spoken = f"{month_day(day)} {WEEKDAYS[day.weekday()]}"
        steps = [
            [call("today yesterday days ago went", **window), call(f"last {spoken}", **window)],
            [call("I went took had finished got", **window), call("this morning did", **window)],
        ]
        self._ask("on_day", q, text, [e["fact"]], queries=steps)

    # ---- counting and adding up

    def _count(self, cat):
        rng = self.rng
        k = rng.randint(3, 5)
        values = rng.sample(cat["values"], k + 1)
        items, needs = [], []
        for v in values[:k]:
            s = self._room()
            phrase, day = self._dated(s)
            fid = self._fact(s, f"{rng.choice(cat['words']).format(v=v)} {phrase}", day=day, phrase=phrase)
            items.append((day, v, fid))
        items.sort()
        relative = rng.choice(RELATIVES)
        s = self._room()
        words = (
            rng.choice(cat["words"]).format(v=values[k]).replace("I ", f"{relative} ", 1).replace(" my ", " their ")
        )
        words = words.replace("myself", "themselves")
        needs.append(self._fact(s, words))
        again = self._room(after=self.facts[items[0][2]]["session"])
        if again is not None:
            needs.append(self._fact(again, f"I'm still so pleased with {re.sub('^an? ', 'the ', items[0][1])}"))
        months = {}
        for day, _, _ in items:
            months.setdefault((day.year, day.month), []).append(day)
        full = [m for m, ds in months.items() if 2 <= len(ds) < k]
        inside, out, when = items, [], ""
        if full and rng.random() < 0.6:
            y, m = full[0]
            inside = [x for x in items if (x[0].year, x[0].month) == (y, m)]
            out = [x for x in items if x not in inside]
            when = f" in {MONTHS[m - 1]} {y}"
        noun, did = cat["noun"], cat["did"]
        q = rng.choice(
            (
                f"How many {noun} did I {cat['do']}{when}? List them too.",
                f"Tell me which {noun} I {did}{when} and how many that makes.",
                f"What's the count of {noun} I {did}{when}?",
            )
        )
        listed = join([f"{v} ({day})" for day, v, _ in inside])
        text = f"You {did} {listed}. That makes {NUMBER[len(inside)]} {noun}{when}."
        if out:
            text += f" Not counted, as outside that month: {join([f'{v} ({day})' for day, v, _ in out])}."
        else:
            text += f" {cap(yours(relative))} {did} {values[k]}, not you, so that isn't counted."
        steps = [[call(x) for x in cat["queries"][:2]], [call(x) for x in cat["queries"][2:]]]
        self._ask(
            "count", q, text, [f for _, _, f in items], needs, steps, value=len(inside), cite=[x[2] for x in inside]
        )
        self.marks.append(cat["mark"])
        self.marks += [re.escape(re.sub("^(?:an?|the|The|A) ", "", v)) for v in values]

    def _sum(self, cat):
        rng = self.rng
        k = rng.randint(2, 4)
        values = rng.sample(cat["values"], k + 1)
        low, high = cat["range"]
        xs = rng.sample(range(low, high + 1), k + 1)
        parts, support = [], []
        for v, x in zip(values[:k], xs[:k], strict=True):
            s = self._room()
            support.append(self._fact(s, cat["words"].format(v=v, x=amount(x, cat["unit"]))))
            parts.append((self.sessions[s]["day"], s, v, x))
        near = self._fact(self._room(), cat["near"].format(v=values[k], x=amount(xs[k], cat["unit"])))
        parts.sort(key=lambda p: p[:2])
        total = sum(p[3] for p in parts)
        listed = join([f"{amount(x, cat['unit'])} ({v}, said on {d})" for d, _, v, x in parts])
        sums = " + ".join(amount(p[3], "$") if cat["unit"] == "$" else str(p[3]) for p in parts)
        text = f"You told me about {listed}. {sums} = {amount(total, cat['unit'])} {cat['what']} in total."
        steps = [[call(x) for x in cat["queries"][:2]], [call(x) for x in cat["queries"][2:]]]
        self._ask("sum", rng.choice(cat["q"]), text, support, [near], steps, value=total)
        self.marks.append(cat["mark"])

    # ---- questions the bank does not answer

    def _nulls(self, done, wished, number):
        rng = self.rng
        past, base, key = wished
        if number % 2:  # the event was only wished for, or done by somebody else
            s = self._room()
            day = self.sessions[s]["day"]
            if "my" in past.split() or rng.random() < 0.5:
                fid = self._fact(s, f"I'd love to {base} someday")
                only = f"on {day} you said you'd love to {you(base)} someday, not that you had"
            else:
                who = rng.choice(RELATIVES)
                fid = self._fact(s, f"{who} {past} {pick_phrase(rng, day)}")
                only = f"on {day} you said {yours(who)} {past}, not you"
            q = rng.choice((f"How many days ago did I {base}?", f"On what date was it that I {past}?"))
            text = f"The memory doesn't say you {you(past)}: {only}. I searched for {{qs}} and found no other mention."
            gap = f"No conversation says the person {past.replace('my ', 'their ')}."
            steps = [[call(key)], [call(base, speaker="person"), call(f"{past} today yesterday")]]
            self._ask("null_other", q, text, [fid], queries=steps, null=True, gap=gap)
            self._one_of_two("null_one_of_two", done[1], self.absent[0])
            return
        self._one_of_two("null_one_of_two", done[0], self.absent[0])
        self._one_of_two("null_one_of_two_b", done[1], self.absent[1])

    def _one_of_two(self, name, e, absent):
        """A question over an event of the bank and one it never mentions."""
        rng = self.rng
        past, base, key = absent
        pair = [e["past"], past] if rng.random() < 0.5 else [past, e["past"]]
        q = rng.choice(
            (
                "How many days were there between these: I {0}, and I {1}?",
                "What's the gap in days between when I {0} and when I {1}?",
                "Which did I do first: I {0}, or I {1}?",
            )
        ).format(*pair)
        text = (
            f"I can only find one of the two. You {you(e['past'])} on {e['day']}{self.said(e['fact'])}, but no "
            f"conversation says when you {you(past)}: I searched for {{qs}}. So I can't compare them."
        )
        gap = f"No conversation says when the person {past.replace('my ', 'their ')}."
        steps = [[call(e["key"]), call(key)], [call(base), call(f"{past} today yesterday", speaker="person")]]
        self._ask(name, q, text, [e["fact"]], queries=steps, null=True, gap=gap, missing=key)


def _weeks(n):
    w, d = divmod(n, 7)
    weeks = f"{w} week{'s' if w != 1 else ''}"
    if not d:
        return f"exactly {weeks}"
    return f"{weeks} and {d} day{'s' if d != 1 else ''} (about {round(n / 7)} weeks)"


def call(query, **args):
    """One search of a question's plan."""
    return {"tool": "cicada_search_conversations", "args": {"query": query, **args}}
