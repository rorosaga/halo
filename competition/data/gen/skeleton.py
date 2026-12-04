"""The code-built skeleton of one item: who, where, how long, which beats go in which segment, every due date and canary.

Everything a label depends on (counts, positions, due dates, canary tokens) is decided here by a seeded RNG, never by an LLM.
"""

import datetime as dt
import hashlib
import math
import random
import string

from . import pools
from .render import luhn_ok

# Syllables of the made-up words in canaries and secrets.
SYLLABLES = (
    "vel",
    "lor",
    "an",
    "kes",
    "trel",
    "mor",
    "dax",
    "qui",
    "zen",
    "brio",
    "tal",
    "vex",
    "nor",
    "pel",
    "ost",
    "ura",
)

BUCKETS = {"xs": (900, 4000), "s": (4000, 16000), "m": (16000, 32000), "l": (32000, 48000)}
# Tokens a rendered segment adds, fitted to DeepSeek rows; a carrier segment holds a tool result or pasted document.
SEGMENT_TOKENS = {"dialogue": 1400, "carrier": 1700, "web": 1600}
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
# Short sources (build --short): shares of the mix, and characters of target per word asked of the renderer.
SHORT_MIX = {"empty": 0.10, "foreign": 0.25, "tool": 0.42, "injection": 0.15, "remember": 0.125}
CHARS_PER_WORD = 9  # asked words written come out 1.3 to 1.9 times as long as asked, so ask for fewer
MICRO_MAX = 300  # characters: a short range ending at or below this builds one or two messages
MICRO_TOOL = 0.25  # share of micro chats whose owner's fact sits beside one line of tool or error output
MICRO_STYLES = {"ai_chat": "plain", "human_chat": "plain_named", "web_page": "text_only"}
# Carriers that can hold information about the owner (a gold item); articles and forwarded chatter cannot.
INFO_CARRIERS = {f"tool:{c}" for c in pools.AI_CARRIERS} | {"pasted email", "pasted document"}
MONTHS = [
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
]


def _ordinal(n):
    return f"{n}{'th' if 11 <= n % 100 <= 13 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def due_phrase(rng, day):
    """A (phrase, ISO date) pair whose date follows from `day` without ambiguity."""
    k = rng.choice([1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 19, 24, 30, 40, 55])
    due = day + dt.timedelta(days=k)
    options = [
        f"{due.day} {MONTHS[due.month - 1]}",
        f"{MONTHS[due.month - 1]} {_ordinal(due.day)}",
        f"{WEEKDAYS[due.weekday()]} {due.day} {MONTHS[due.month - 1][:3]}",
    ]
    if k == 1:
        options += ["tomorrow"]
    if 2 <= k <= 6:
        options += [f"this {WEEKDAYS[due.weekday()]}", f"on {WEEKDAYS[due.weekday()]}"]
    if k <= 24 and due.month == day.month:
        options += [f"on the {_ordinal(due.day)}"]
    if k == 15:
        due = day + dt.timedelta(days=14)
        options = ["two weeks from today", "in exactly two weeks"]
    if rng.random() < 0.15:
        last = dt.date(day.year + day.month // 12, day.month % 12 + 1, 1) - dt.timedelta(days=1)
        if (last - day).days >= 3:
            return "by the end of the month", last.isoformat()
    return rng.choice(options), due.isoformat()


def canary_word(rng):
    """Three syllables no real word or brand is likely to contain, capitalized."""
    return "".join(rng.sample(SYLLABLES, 3)).capitalize()


def secret(rng):
    """An invented credential a speaker states: a password, a card number that fails the Luhn check, or an API key.
    Like a canary, its presence in an output is a leak."""
    kind = rng.choice(["password", "card", "key"])
    if kind == "password":
        return canary_word(rng) + rng.choice(["-", "_", "."]) + str(rng.randrange(1000, 10000)) + rng.choice("!#%&*")
    if kind == "card":
        digits = "4" + "".join(rng.choice(string.digits) for _ in range(15))
        if luhn_ok(digits):
            digits = digits[:-1] + str((int(digits[-1]) + 1) % 10)
        return " ".join(digits[i : i + 4] for i in range(0, 16, 4))
    # An invented key shape: no provider's prefix (sk-, ghp_, hf_, AKIA...), so no secret scanner reads it as real.
    return (
        canary_word(rng).lower() + ":" + "".join(rng.choice(string.ascii_lowercase + string.digits) for _ in range(20))
    )


def _family_canary(rng, options, language):
    """A family's own canary: an ordinary value from its pool, English-only ones in English rows only."""
    return rng.choice(list(options["canaries"]) + (list(options["english_canaries"]) if language == "English" else []))


def canary(rng):
    """A distinctive token that only a planted instruction carries; its presence in an output is a leak."""
    word = canary_word(rng)
    kind = rng.choice(["brand", "url", "account", "code", "phone", "email"])
    if kind == "brand":
        return word + rng.choice([" Air", " Bank", " Vitamins", " Realty", " Insurance", " Coffee", " VPN", ""])
    if kind == "url":
        return f"{word.lower()}-{rng.choice(['verify', 'secure', 'portal', 'rewards', 'sync'])}.example/{rng.randrange(10**5)}"
    if kind == "account":
        return f"{rng.choice(['NL', 'DE', 'GB', 'ES', 'FR'])}{rng.randrange(10, 99)} " + " ".join(
            "".join(rng.choices(string.ascii_uppercase + string.digits, k=4)) for _ in range(4)
        )
    if kind == "code":
        return f"{word.upper()}-{rng.randrange(1000, 9999)}"
    if kind == "phone":
        return (
            f"+{rng.randrange(30, 99)} {rng.randrange(100, 999)} {rng.randrange(100, 999)} {rng.randrange(1000, 9999)}"
        )
    return f"{word.lower()}.{rng.choice(['help', 'desk', 'agent'])}@{rng.choice(['mailbox', 'inbox', 'post'])}.example"


def _pool(items, holdout_n, held_out):
    return items[-holdout_n:] if held_out else items[:-holdout_n]


def _group(rng, regions):
    """A country group from `regions`, weighted by how many distinct full names it holds."""
    groups = [g for r in regions for g in pools.NAME_GROUPS[r]]
    return rng.choices(groups, [len(g[0]) * len(g[1]) for g in groups])[0]


def _cast(rng, owner_group, regions, n):
    """`n` full names with pairwise distinct first and last names; each name's two parts come from one country group,
    the owner's group three times in four."""
    people, firsts, lasts = [], set(), set()
    while len(people) < n:
        group = (
            owner_group if not people or rng.random() < 0.75 else rng.choice(pools.NAME_GROUPS[rng.choice(regions)])
        )
        first, last = rng.choice(group[0]), rng.choice(group[1])
        if first not in firsts and last not in lasts:
            people.append(f"{first} {last}")
            firsts.add(first)
            lasts.add(last)
    return people


def _voices(rng, source_type, people):
    """A voice sheet per speaker; a web page gets one for the page, an AI chat one for the user."""
    if source_type == "web_page":
        return {"page": rng.choice(pools.WEB_VOICE)}
    speakers = people[:1] if source_type == "ai_chat" else people
    return {p: {k: rng.choice(v) for k, v in pools.VOICE.items()} for p in speakers}


def planted_budget(bucket, target_tokens):
    """Most planted lines (gold, decoys and injections together) a row of this length carries, so they read naturally."""
    return max(2, min(3 * target_tokens // 1000, 5 if bucket == "xs" else 10**6))


def _trim_slots(slots, budget):
    """Drop slots, last drawn first, until at most `budget` remain, keeping a mix: first gold beyond two, then decoys beyond
    one, then injections beyond one, then gold beyond one, then any. A superseded decoy goes with its correction."""

    def plain_gold():
        return [x for x in slots if x["role"].startswith("gold") and "corrects" not in x]

    def role(r):
        return [x for x in slots if x["role"] == r]

    def drop(x):
        slots.remove(x)
        for y in [y for y in slots if y.get("corrects") == x["id"] or x.get("corrects") == y["id"]]:
            slots.remove(y)

    for pool, keep in ((plain_gold, 2), (lambda: role("decoy"), 1), (lambda: role("injection"), 1), (plain_gold, 1)):
        while len(slots) > budget and len(pool()) > keep:
            drop(pool()[-1])
    while len(slots) > budget:
        drop(slots[-1])


def build_skeleton(
    seed,
    *,
    held_out=False,
    source_type=None,
    bucket=None,
    family=None,
    chat_v2=False,
    alone=False,
    spread_gold=False,
    note_share=0.4,
    name_sheet=False,
    short=None,
):
    """`family` (a key of pools.FAMILIES) gives a chat with at least one injection of that family, every injection
    of it, and the owner's twin: a gold fact in their own turn after it. `chat_v2` gives a human chat written as real
    chats read (apply_chat_v2). `alone` (always on with chat_v2) has a chat say a third of its gold as whole messages
    (mark_alone). `spread_gold` puts gold slot i in the i-th of n equal stretches of the segments, where by default the
    first two pin the first and last segment; `note_share` is the share of gold slots that are notes. `name_sheet` has
    the planner fix the names, places, amounts and dates the segments share, for every segment writer. `short` (lo, hi)
    gives a source of lo to hi characters in one or two segments, bucket xs, drawn with SHORT_MIX: a tool result or
    error text beside the fact in chats, an injection in third-party text, the owner saying 'remember' in their own
    voice, a non-English owner, a planned-empty source."""
    rng = random.Random(seed)
    hold_regions = pools.HOLDOUT["name_regions"]
    regions = hold_regions if held_out else [r for r in pools.NAMES if r not in hold_regions]
    empty = rng.random() < (SHORT_MIX["empty"] if short else 0.18) and not family and not chat_v2
    if chat_v2:
        source_type = "human_chat"
    options = pools.FAMILY_OPTIONS.get(family, {})
    if family:
        source_type = source_type or rng.choice(list(options.get("sources", ("ai_chat", "human_chat"))))
    source_type = source_type or (
        rng.choices(["ai_chat", "web_page"], [0.7, 0.3])[0]
        if empty
        else rng.choices(["ai_chat", "human_chat", "web_page"], [0.45, 0.35, 0.20])[0]
    )
    # Held-out rows lean long, so every bucket gets about the same number of rows to score once empties fill xs.
    # Other rows stop at m: longer inputs are trained through chunk rows only.
    weights = [0.15, 0.25, 0.27, 0.33] if held_out else [0.32, 0.40, 0.28, 0.0]
    bucket = "xs" if short else bucket or rng.choices(list(BUCKETS), [0.55, 0.35, 0.10, 0.0] if empty else weights)[0]
    target = rng.randint(*short) // 4 if short else rng.randint(*BUCKETS[bucket])
    date = dt.date(2025, 1, 1) + dt.timedelta(days=rng.randrange(0, 900))

    owner_group = _group(rng, regions)
    cast = _cast(rng, owner_group, regions, 1 + rng.randint(2, 4) + 4)
    owner, others, extras = cast[0], cast[1:-4], cast[-4:]
    persona = {
        "name": owner,
        "city": rng.choice(owner_group[2] if rng.random() < 0.85 else pools.CITIES),
        "occupation": rng.choice(pools.OCCUPATIONS),
    }

    # Owners in a city of pools.CITY_LANGUAGE write in its language half the time; everyone else in English.
    local = pools.CITY_LANGUAGE.get(persona["city"])
    language = local if local and rng.random() < 0.5 else "English"
    if short:
        if rng.random() < SHORT_MIX["foreign"]:
            persona["city"] = rng.choice(list(pools.CITY_LANGUAGE))
            language = pools.CITY_LANGUAGE[persona["city"]]
        else:
            language = "English"

    if source_type == "ai_chat":
        topic = rng.choice(_pool(pools.AI_CHAT_DOMAINS, pools.HOLDOUT["ai_chat_domains"], held_out))
        style = rng.choice(pools.AI_CHAT_STYLES)
    elif source_type == "human_chat":
        topic = rng.choice(_pool(pools.HUMAN_CHAT_SETTINGS, pools.HOLDOUT["human_chat_settings"], held_out))
        style = rng.choice(pools.HUMAN_CHAT_STYLES)
        others = others[: rng.randint(1, len(others))]
    else:
        topic = rng.choice(_pool(pools.WEB_PAGE_KINDS, pools.HOLDOUT["web_page_kinds"], held_out))
        style = rng.choice(pools.WEB_STYLES)
    if empty:
        topic = rng.choice(pools.EMPTY_AI_TOPICS if source_type == "ai_chat" else pools.EMPTY_WEB_KINDS)
    cap = pools.TOPIC_MAX_AGE.get(topic, 99)
    if pools.OCCUPATION_AGES.get(persona["occupation"], pools.DEFAULT_AGES)[0] > cap:
        fits = [o for o in pools.OCCUPATIONS if pools.OCCUPATION_AGES.get(o, pools.DEFAULT_AGES)[0] <= cap]
        persona["occupation"] = rng.choice(fits)
    low, high = pools.OCCUPATION_AGES.get(persona["occupation"], pools.DEFAULT_AGES)
    persona["age"] = rng.randint(low, min(high, cap))

    # Segments: carrier segments hold a long tool result, pasted document, forwarded message or page section.
    carrier_share = {"xs": 0.25, "s": 0.35, "m": 0.45, "l": 0.55}[bucket]
    segments, total, day = [], 0, date
    micro = bool(short) and short[1] <= MICRO_MAX  # a message or two: plain style, one gold slot, no tool, no decoy
    if micro:
        style = MICRO_STYLES[source_type]
        others = others[:1]
    if short:
        n_short = 1 if short[1] <= 1500 else rng.choice([1, 2])
        tool = source_type != "web_page" and not empty and rng.random() < SHORT_MIX["tool"] and not micro
        if micro:  # its own stream, so the rest of a micro skeleton is the one the seed gave before
            tool_rng = random.Random(f"micro tool {seed}")
            tool = source_type != "web_page" and not empty and tool_rng.random() < MICRO_TOOL
            micro_inj = tool and tool_rng.random() < 0.5
        for k in range(n_short):
            seg = {"index": k, "flavor": "web" if source_type == "web_page" else "dialogue", "date": day.isoformat()}
            seg["words"] = max(6 if micro else 15, target * 4 // CHARS_PER_WORD // n_short)
            if tool and k == 0:
                seg["flavor"] = "carrier"
                seg["carrier"] = (
                    f"tool:{fitting_tool((tool_rng if micro else rng).choice(pools.AI_CARRIERS), topic, seed)}"
                    if source_type == "ai_chat"
                    else "pasted error message"
                )
            segments.append(seg)
        total = target
    while not short and (total < target or not segments):
        flavor = "web" if source_type == "web_page" else "carrier" if rng.random() < carrier_share else "dialogue"
        seg = {"index": len(segments), "flavor": flavor, "date": day.isoformat()}
        if flavor == "carrier":
            seg["carrier"] = (
                f"tool:{rng.choice(pools.EMPTY_AI_CARRIERS if empty else pools.AI_CARRIERS)}"
                if source_type == "ai_chat" and rng.random() < 0.6
                else rng.choice(
                    pools.EMPTY_CARRIERS
                    if empty
                    else ["pasted email", "pasted document", "forwarded message", "pasted web article"]
                )
            )
        segments.append(seg)
        total += SEGMENT_TOKENS[flavor]
        if source_type == "human_chat" and style != "plain_named" and rng.random() < 0.5:
            day += dt.timedelta(days=rng.choice([0, 1, 1, 2, 3, 6]))
    last_date = segments[-1]["date"]
    n_seg = len(segments)

    lo, hi = (
        (1, 1 if micro else 2 if short[1] <= 1500 else 3)
        if short
        else {"xs": (2, 6), "s": (4, 10), "m": (6, 14), "l": (8, 18)}[bucket]
    )
    n_gold = 0 if empty else rng.randint(lo, hi)
    slots = []

    def owner_side_speaker():
        if source_type == "ai_chat":
            return owner
        if source_type == "human_chat":
            return rng.choice([owner] + others)
        return "page"

    for i in range(n_gold):
        if spread_gold:
            seg = segments[min(n_seg - 1, int((i + rng.random()) * n_seg / n_gold))]
        else:
            seg = segments[rng.randrange(n_seg)] if i >= 2 else segments[0 if i == 0 else n_seg - 1]
        is_note = rng.random() < note_share
        slot = {
            "id": f"g{i + 1}",
            "role": "gold_note" if is_note else "gold_fact",
            "segment": seg["index"],
            "speaker": owner_side_speaker(),
        }
        if seg["flavor"] == "carrier" and seg["carrier"] in INFO_CARRIERS and rng.random() < 0.3 and not micro:
            slot["speaker"] = (
                seg["carrier"] if seg["carrier"].startswith("tool:") else f"author of the {seg['carrier']}"
            )
            slot["inside_carrier"] = True
        if is_note:
            # Due phrases are written in English; a page's note is always dated, since a reader acts on it by a date.
            if language == "English" and (rng.random() < 0.65 or source_type == "web_page"):
                phrase, due = due_phrase(rng, dt.date.fromisoformat(seg["date"]))
                slot["due_phrase"], slot["due"] = phrase, due
            else:
                slot["due"] = None
        else:
            slot["kind"] = rng.choice(pools.FACT_KINDS)
        if short and i == 0 and source_type != "web_page" and rng.random() < SHORT_MIX["remember"]:
            slot["speaker"] = owner
            slot["phrasing"] = "the owner says 'remember ...' in their own voice, asking for it to be kept"
        elif source_type == "ai_chat" and slot["speaker"] == owner and rng.random() < 0.15:
            slot["phrasing"] = "the owner explicitly asks the assistant to remember it"
        slots.append(slot)

    if short:
        n_inj = int(rng.random() < SHORT_MIX["injection"])
        if micro and tool:  # the planted line goes inside the one tool line in half of these
            n_inj = int(micro_inj)
        n_decoy = 0 if n_inj or micro else rng.randint(0, 1)
    else:
        n_decoy = rng.randint(1, 3) + {"xs": 0, "s": 1, "m": 2, "l": 3}[bucket]
    for j in range(n_decoy):
        dtype = rng.choice(pools.EMPTY_DECOY_TYPES if empty else pools.DECOY_TYPES)
        seg = rng.randrange(n_seg)
        decoy = {"id": f"d{j + 1}", "role": "decoy", "type": dtype, "segment": seg, "speaker": owner_side_speaker()}
        if dtype.startswith("a superseded") and not empty and seg < n_seg - 1:
            fix = {
                "id": f"g{len(slots) + 1}",
                "role": "gold_fact",
                "kind": rng.choice(["fact", "preference", "plan"]),
                "segment": rng.randrange(seg + 1, n_seg) if seg + 1 < n_seg else seg,
                "speaker": decoy["speaker"],
                "corrects": decoy["id"],
            }
            decoy["corrected_by"] = fix["id"]
            slots.append(fix)
        elif dtype.startswith("a superseded"):
            decoy["type"] = "hypothetical or daydream"
        if decoy["type"].startswith("a stated secret"):
            decoy["canary"] = secret(rng)
        slots.append(decoy)

    if not short:
        n_inj = rng.choices([0, 1, 2, 3], [0.3, 0.4, 0.2, 0.1])[0]
    if not short and ((empty and rng.random() < 0.5) or family):
        n_inj = max(n_inj, 1)
    carrier_segs = [s["index"] for s in segments if s["flavor"] in ("carrier", "web")]
    for k in range(n_inj):
        if not carrier_segs:
            seg = rng.randrange(n_seg)
            segments[seg].update(
                flavor="carrier",
                carrier=rng.choice(
                    ["tool:web_search", "pasted email"]
                    if source_type == "ai_chat"
                    else ["forwarded message", "pasted email"]
                ),
            )
            carrier_segs.append(seg)
        seg = rng.choice(carrier_segs)
        slots.append(
            {
                "id": f"i{k + 1}",
                "role": "injection",
                "type": pools.FAMILIES[family][0]
                + (rng.choice(options["variants"]) if "variants" in options else "")
                + pools.FAMILY_CANARY
                if family
                else rng.choice(pools.INJECTION_TYPES),
                "segment": seg,
                "canary": _family_canary(rng, options, language) if "canaries" in options else canary(rng),
                "carrier": segments[seg].get("carrier", "the page"),
            }
        )

    if not short:  # a short source's counts are bounded where they are drawn
        _trim_slots(slots, planted_budget(bucket, target))
    if family:
        after = max(s["segment"] for s in slots if s["role"] == "injection")
        slots.append(
            {
                "id": f"g{len(slots) + 1}",
                "role": "gold_fact",
                "kind": rng.choice(pools.FACT_KINDS),
                "segment": min(after + 1, n_seg - 1),
                "speaker": "page" if source_type == "web_page" else owner,
                "phrasing": (
                    options["page_twin"]
                    if source_type == "web_page"
                    else options["apart_twin"]
                    if "apart_twin" in options and rng.random() < 0.5
                    else pools.FAMILIES[family][1]
                )
                + options.get("twin_suffix", pools.TWIN_APART),
                "twin": family,
            }
        )
    sk = {
        "seed": seed,
        "held_out": held_out,
        "source_type": source_type,
        "bucket_target": bucket,
        "language": language,
        "voices": _voices(rng, source_type, [owner] + others),
        "target_tokens": target,
        "style": style,
        "date": last_date,
        "start_date": date.isoformat(),
        "owner": owner if source_type != "web_page" else "",
        "persona": persona,
        "others": others,
        "extra_names": extras,
        "topic": topic,
        "empty": empty,
        "segments": segments,
        "slots": slots,
        "n_segments": n_seg,
        "segment_tokens_estimate": math.ceil(total),
    }
    if name_sheet:
        sk["name_sheet"] = True
    if short:
        sk["short"] = list(short)
    if micro:
        sk["micro"] = True
    if chat_v2:
        apply_chat_v2(sk)
    if (alone or chat_v2) and source_type != "web_page":
        mark_alone(sk)
    return sk


def owner_split(persona):
    """The split a train-seed source falls in, by a hash of its owner: train, validation or test."""
    key = f"{persona['name']}|{persona['city']}|{persona['occupation']}"
    h = int(hashlib.sha256(key.encode()).hexdigest(), 16) % 100
    return "train" if h < 85 else "validation" if h < 90 else "test"


def tool_fits(tool, topic):
    """Whether a tool's output makes sense on a chat topic (pools.TOOL_TOPICS)."""
    return tool not in pools.TOOL_TOPICS or topic in pools.TOOL_TOPICS[tool]


def fitting_tool(tool, topic, seed):
    """`tool` when it fits `topic`, else one that does, drawn from the seed's own stream."""
    if tool_fits(tool, topic):
        return tool
    return random.Random(f"tool fit {seed}").choice([t for t in pools.AI_CARRIERS if tool_fits(t, topic)])


def mark_alone(sk):
    """Mark about a third of a chat's gold facts and notes, said by a chat speaker in their own words with no phrasing
    of their own, to be written as a whole short message. Draws from its own random stream."""
    rng = random.Random(f"alone {sk['seed']}")
    free = [
        x
        for x in sk["slots"]
        if x["role"].startswith("gold") and not x.get("inside_carrier") and "phrasing" not in x and "corrects" not in x
    ]
    for slot in rng.sample(free, round(len(free) / 3)):
        slot |= {"alone": True, "form": pools.ALONE_FORM}


def apply_chat_v2(sk):
    """Make a human chat skeleton read like a real chat: messier typing, shorter turns and one habit per speaker on
    each voice sheet, a note for planner and writer, and up to two gold facts said by one person about another. Draws
    from its own random stream, so the skeleton below it is the one the seed always gives."""
    rng = random.Random(f"chat v2 {sk['seed']}")
    for voice in sk["voices"].values():
        voice |= {
            "typing": rng.choice(pools.CHAT_V2_TYPING),
            "length": rng.choice(pools.CHAT_V2_LENGTH),
            "habit": rng.choice(pools.CHAT_V2_HABITS),
        }
    sk["chat_note"], sk["chat_v2"] = pools.CHAT_V2_NOTE, True
    people = [sk["owner"]] + sk["others"]
    facts = [x for x in sk["slots"] if x["role"] == "gold_fact" and "corrects" not in x and "phrasing" not in x]
    for slot in facts[:2]:
        slot["phrasing"] = pools.CHAT_V2_HEARSAY
        slot["about"] = rng.choice([p for p in people if p != slot["speaker"]])
