"""Check an answer of gen.timeline_plan against the facts of its plan, from the answer's text alone: every date, count,
amount and step of arithmetic in it is worked out again here, sharing no code with the plan that wrote it.

`answer_faults` returns what is wrong, [] for a right answer; a number it cannot account for is a fault too.
"""

import calendar
import datetime as dt
import re

ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
SAID = re.compile(r"(\d{4}-\d{2}-\d{2})([^\d“”]*) \(“([^”]+)” on (\d{4}-\d{2}-\d{2})\)")
WORDS = "zero one two three four five six seven eight nine ten eleven twelve".split()
MONTH = "|".join(calendar.month_name[1:])


def day_meant(phrase, said):
    """The date of "yesterday", "last Monday" and the like, said on the day `said`."""
    day = dt.timedelta(days=1)
    if phrase in ("today", "this morning"):
        return said
    if phrase == "yesterday":
        return said - day
    if m := re.fullmatch(r"(\w+) days ago", phrase):
        return said - WORDS.index(m[1]) * day
    d = said - day
    if m := re.fullmatch(r"last (\w+)", phrase):
        while d.strftime("%A") != m[1]:
            d -= day
        return d
    m = re.fullmatch(r"on (\w+) (\d+)", phrase)
    d = said
    while (d.strftime("%B"), d.day) != (m[1], int(m[2])):
        d -= day
    return d


def _between(text, a, b):
    """Faults of "5 to the end of July + 5 in August = 10 days" for the days from `a` to `b`, and of its weeks."""
    n, out = (b - a).days, []
    m = re.search(r"\. ([^.]*?) = (\d+) days", text)
    if not m:
        return ["no arithmetic"]
    if (a.year, a.month) == (b.year, b.month):
        want = f"{b.day} - {a.day}"
    else:
        steps, month = [f"{calendar.monthrange(a.year, a.month)[1] - a.day} to the end of {a:%B}"], a
        while True:
            month = month.replace(day=1) + dt.timedelta(days=calendar.monthrange(month.year, month.month)[1])
            if (month.year, month.month) == (b.year, b.month):
                break
            steps.append(f"{calendar.monthrange(month.year, month.month)[1]} in {month:%B}")
        want = " + ".join([*steps, f"{b.day} in {b:%B}"])
    if m[1] != want:
        out.append(f"the working is {m[1]!r}, not {want!r}")
    if int(m[2]) != n:
        out.append(f"{m[2]} days, not {n}")
    rest = text[m.end() :]
    if w := re.search(r"which is (?:exactly )?(\d+) weeks?(?: and (\d+) days?)?(?: \(about (\d+) weeks\))?", rest):
        if 7 * int(w[1]) + int(w[2] or 0) != n or (w[3] and abs(7 * int(w[3]) - n) > 3):
            out.append(f"{w[0]!r} is not {n} days")
        rest = rest.replace(w[0], "")
    return out + [f"a number not accounted for: {k}" for k in re.findall(r"\d+", rest)]


def _facts(plan, ids):
    """{fact id: the day it happened}, from the words the chat carries and the chat's date."""
    out = {}
    for f in (plan.facts[i] for i in ids):
        if "phrase" in f:
            if not f["words"].endswith(f["phrase"]):
                raise AssertionError(f"{f['id']}: the chat does not say {f['phrase']!r}")
            out[f["id"]] = day_meant(f["phrase"], plan.sessions[f["session"]]["day"])
    return out


def answer_faults(plan, q, answer):
    """What is wrong with `answer`, the reply's text, to the plan's question `q`."""
    out, kind, asked = [], q["kind"], q["question"]
    happened = _facts(plan, q["support"])
    for day, _, phrase, said in SAID.findall(answer):
        if day_meant(phrase, dt.date.fromisoformat(said)).isoformat() != day:
            out.append(f"“{phrase}” on {said} is not {day}")
        source = [i for i, d in happened.items() if d.isoformat() == day]
        if not source or plan.facts[source[0]]["phrase"] != phrase:
            out.append(f"no chat says “{phrase}” for {day}")
        elif plan.sessions[plan.facts[source[0]]["session"]]["day"].isoformat() != said:
            out.append(f"“{phrase}” was not said on {said}")
    plain = SAID.sub(r"\1\2", answer)  # each day once, without where it came from
    dates = [dt.date.fromisoformat(d) for d in ISO.findall(plain)]
    days = sorted(happened.values())
    if kind in ("between", "ago"):
        want = days if kind == "between" else [*days, plan.today]
        if dates != want:
            return [*out, f"dates {dates}, not {want}"]
        return out + _between(plain, *want)
    if kind == "order":
        return out if dates == days else [*out, f"dates {dates}, not {days}"]
    if kind == "on_day":
        if m := re.match(r"(\d+) days before (\S+) is (\S+)\. ", plain):
            if f"{m[1]} days ago" not in asked or dates[0] - dt.timedelta(days=int(m[1])) != dates[1]:
                out.append(f"{m[0]!r} is wrong")
            dates = dates[2:] if dates[0] == plan.today else dates
        elif f"{days[0]:%B} {days[0].day}" not in asked and f"{days[0].day} {days[0]:%B}" not in asked:
            out.append("the question names another day")
        return out if dates == days else [*out, f"dates {dates}, not {days}"]
    if kind == "count":
        listed, _, rest = plain.partition(". That makes ")
        inside = days
        if m := re.search(rf"in ({MONTH}) (\d{{4}})", asked):
            inside = [d for d in days if f"{d:%B %Y}" == f"{m[1]} {m[2]}"]
            if f" {m[0]}." not in rest:
                out.append(f"does not repeat {m[0]!r}")
        if ISO.findall(listed) != [d.isoformat() for d in inside]:
            out.append(f"lists {ISO.findall(listed)}, not {[str(d) for d in inside]}")
        if ISO.findall(rest) != [d.isoformat() for d in days if d not in inside]:
            out.append(f"the ones left out are dated {ISO.findall(rest)}")
        if rest.split()[0] != WORDS[len(inside)]:
            out.append(f"counts {rest.split()[0]}, not {WORDS[len(inside)]}")
        for i, d in happened.items():  # each date beside its own item
            item = re.search(rf"(?:^You (?:put together|[a-z]+) |, |: )([^,:]+?) \({d}\)", plain)
            if not item or item[1].rsplit(") and ", 1)[-1].lower() not in plan.facts[i]["words"].lower():
                out.append(f"{d} is beside the wrong item")
        return out
    if kind == "sum":
        told = [re.search(r"\$(\d+)|(\d+) (?:hours|km)", plan.facts[i]["words"]) for i in q["support"]]
        told = [int(m[1] or m[2]) for m in told]
        listed, _, rest = plain.partition(". ")
        if sorted(int(a or b) for a, b in re.findall(r"\$(\d+) \(|(\d+) (?:hours|km) \(", listed)) != sorted(told):
            out.append(f"the amounts are not {told}")
        said = sorted(plan.sessions[plan.facts[i]["session"]]["day"] for i in q["support"])
        if dates != said:
            out.append(f"said on {dates}, not {said}")
        left, _, total = rest.partition(" = ")
        if sorted(map(int, re.findall(r"\d+", left))) != sorted(told) or re.findall(r"\d+", total) != [str(sum(told))]:
            out.append(f"{rest!r}: the sum is {sum(told)}")
        return out
    said = [plan.sessions[plan.facts[i]["session"]]["day"] for i in q["support"]]
    if dates != (days if kind == "null_one_of_two" else said):
        out.append(f"dates {dates} in a refusal")
    return out
