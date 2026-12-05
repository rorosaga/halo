"""Run-2 picker rows: dialog banks planned by code (gen.picker_dialog) with two more kinds, answered by a teacher model
and kept only when code and judges agree with the plan.

The plan still holds the truth; the teacher writes what code cannot: a free-form answer, the choice of evidence and a
short work line. The kinds (TEACHER-PLAN section 2):
- inference: a hidden trait of one friend (2 to 3 supporting messages in different chats, and one decoy message of
  the same sort said by the other friend), asked as "would X likely ...", "X or Y" or "what kind of ...". Kept when
  the answer has the planned leaning (code), quotes are verbatim and cover at least 2 planned turns (code), the J judge
  says it matches the plan, and DeepSeek-V4-Pro, asked apart, agrees (it can drop a row, never keep one).
- multihop: a set described in words (2 to 4 items in different chats, one decoy item of the other friend), an event
  and its reason (two chats), what X took up after Y (two chats, a decoy taken up before Y). Kept when every planned
  part's key words are in the answer and every planned turn is quoted (code) and the J judge agrees.
- null: the twin of an inference or multihop question, its supporting messages taken out and its decoys kept. Kept
  when the teacher answers null and run 1's null judge finds no hit that answers it.
- run1: run 1's kinds (dates, lists, speakers, counts), RUN1_PER_BANK of them on each bank. Kept when the answer has run 1's key words
  and none of its stale ones, the planned turns are quoted, and the J judge says it matches code's gold.
Every row is in the LoCoMo arm's layout (PICKER_SYSTEM, picker_prompt). The teacher sees exactly that, plus one
generation-only line (WORK_ASK) that asks for the work line; that line never enters a row. Inference, multihop and
null rows carry the teacher's work line, checked by picker_dialog.work_faults; run1 rows carry run 1's code line.

Spend goes to one ledger per provider (STEM.<provider>.ledger.jsonl), under one cap across providers and a cap per
provider; reaching any cap stops the build, and a rerun resumes it (the ledgers are read back).

Run from competition/data (keys in the environment):
  python3 -m gen.picker_teacher build --banks 8 --n 30 --seed 11 --locomo LOCOMO10.json --out OUT.jsonl \\
      --ledger-stem DIR/pilot --budget 1 --cap openai=0.3
  python3 -m gen.picker_teacher audit RUN1.jsonl AUDIT.jsonl --ledger-stem DIR/audit --budget 1.5 --cap openai=0.4
The audit asks the teacher every run-1 row (arm layout) and lists where it disagrees with code's gold; it never
changes a row.
"""

import argparse
import json
import logging
import random
import re
import sys
import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import llm
from . import picker_dialog as pd
from .llm import BudgetExceeded, Ledger, call_context, parse_json
from .picker import keys_present

logger = logging.getLogger(__name__)

TEACHER_VERSION = 1
# The teacher: DeepSeek-V4.1-Flash-1017 with its default thinking, on the HF router pinned to deepinfra or on Baseten
# (same weights). The check model: DeepSeek-V4-Pro-0813 on Baseten. The bank writer: Flash with thinking off.
TEACHERS = {
    "hf": ("hf", "deepseek-ai/DeepSeek-V4.1-Flash-1017:deepinfra#teacher"),
    "baseten": ("baseten", "deepseek-ai/DeepSeek-V4.1-Flash-1017#teacher"),
}
CHECKER = ("baseten", "deepseek-ai/DeepSeek-V4-Pro-0813")
WRITERS = {
    "baseten": ("baseten", "deepseek-ai/DeepSeek-V4.1-Flash-1017#writer"),
    "hf": ("hf", "deepseek-ai/DeepSeek-V4.1-Flash-1017:deepinfra"),
}
J = pd.JUDGE  # gpt-5-mini: the J judge and run 1's null judge
TEACHER_TOKENS = 6000  # thinking included
BASETEN_PER_MINUTE = 14  # Baseten allows 15 requests a minute
# Rows wanted of each kind, per 1,000 (TEACHER-PLAN section 2).
MIX = {"inference": 350, "multihop": 350, "null": 150, "run1": 150}
NEW_KINDS = ("inference", "multihop")
# Per bank. The pilot (seed 11, 3 traits of 2 questions, 2 sets, 2 causes, all of run 1's questions) kept 2.55
# inference and 2.82 multihop questions a bank of 6 and 5 planned (MEASURED): too few for 1,000 rows under the cap. So
# a bank keeps 4 of run 1's questions (run1 wants 150 rows) and their facts only, and plans more of the new kinds.
TRAITS_PER_BANK, QUESTIONS_PER_TRAIT, SETS_PER_BANK, CAUSES_PER_BANK, NULLS_PER_BANK = 4, 3, 3, 3, 8
RUN1_PER_BANK = 4
# Seeds other builds used; a teacher build takes none of them, so its banks are new.
USED_SEEDS = {1: "run-1 pilot", 2: "run-1 pilot", 3: "run-1 train", 9001: "run-1 dev"}

# Leaning of a yes/no answer. A "yes" answer holds YES and not NEG; a "no" answer holds NEG.
YES = "yes|likely|probably|definitely|certainly|would|keen|enjoy|love"
NEG = "no|not|unlikely|never|hardly|wouldn t|won t|isn t|doesn t|don t|didn t|dislike|hate|avoid"

# Traits: (words, key) messages that show it (one of them is the other friend's decoy), questions as (template,
# check, planned answer), and run-1 fact keys that would contradict it in the same person.
TRAITS = (
    {
        "name": "outdoors",
        "support": [
            ("I'd rather sleep in a tent than in a hotel", "tent"),
            ("I spent the whole day walking in the hills", "hills"),
            ("I can't stay indoors when the sun is out", "indoors"),
            ("the forest is where I feel most at home", "forest"),
        ],
        "questions": [
            (
                "Would {name} likely enjoy a hiking holiday in the mountains?",
                "yes",
                "Likely yes; {name} loves being outdoors in nature.",
            ),
            (
                "Would {name} likely enjoy spending a sunny day in a shopping mall?",
                "no",
                "Likely not; {name} loves being outdoors in nature.",
            ),
            (
                "What kind of holiday would {name} most likely enjoy?",
                ["outdoor|nature|hiking|camping|mountain|forest|hills|walking"],
                "An outdoor holiday in nature, such as hiking or camping.",
            ),
        ],
        "clash": [],
    },
    {
        "name": "water",
        "support": [
            ("I never learned to swim", "swim"),
            ("I get seasick on every boat", "seasick"),
            ("deep water makes me panic", "deep water"),
            ("I won't even wade into the sea", "wade"),
        ],
        "questions": [
            (
                "Would {name} likely enjoy a week-long sailing trip?",
                "no",
                "Likely not; {name} is afraid of deep water and gets seasick on boats.",
            ),
            (
                "Would {name} likely sign up for a scuba diving course?",
                "no",
                "Likely not; {name} is afraid of deep water and cannot swim.",
            ),
            (
                "What kind of holiday would {name} most likely avoid?",
                ["boat|sailing|cruise|water|sea|swim|diving|beach"],
                "Anything on boats or in deep water, such as a cruise or a sailing trip.",
            ),
        ],
        "clash": [
            "kayaking",
            "fishing",
            "surfing",
            "sailing",
            "scuba diving",
            "kitesurfing",
            "paddleboarding",
            "water polo",
            "dragon boat",
            "cold plunge",
            "beach clean-up",
        ],
    },
    {
        "name": "animals",
        "support": [
            ("I stop to pet every dog I see", "pet every dog"),
            ("I would foster every stray cat if my landlord allowed it", "stray cat"),
            ("watching wildlife documentaries is how I relax", "wildlife documentaries"),
            ("I spent the afternoon at the petting zoo", "petting zoo"),
        ],
        "questions": [
            ("Would {name} likely volunteer at an animal shelter?", "yes", "Likely yes; {name} loves animals."),
            ("Would {name} likely enjoy a day at a farm sanctuary?", "yes", "Likely yes; {name} loves animals."),
            (
                "What kind of volunteer work might {name} enjoy?",
                ["animal|shelter|dog|cat|pet|wildlife|sanctuary"],
                "Work with animals, such as at an animal shelter.",
            ),
        ],
        "clash": [],
    },
    {
        "name": "quiet",
        "support": [
            ("big crowds drain me", "big crowds"),
            ("my ideal evening is a book and a cup of tea at home", "cup of tea"),
            ("I left the party early because it was too loud", "too loud"),
            ("I'd much rather have one friend over than go out", "one friend over"),
        ],
        "questions": [
            (
                "Would {name} likely enjoy a packed music festival?",
                "no",
                "Likely not; {name} finds big crowds draining and prefers quiet evenings.",
            ),
            (
                "Would {name} likely enjoy a quiet evening at home with a friend?",
                "yes",
                "Likely yes; {name} prefers quiet evenings to crowds.",
            ),
            (
                "What kind of evening would {name} most likely prefer?",
                ["quiet|home|calm|cosy|cozy|book|small"],
                "A quiet evening at home.",
            ),
        ],
        "clash": ["music festival", "karaoke", "open mic", "swing dance", "balloon festival"],
    },
    {
        "name": "art",
        "support": [
            ("I filled another sketchbook", "sketchbook"),
            ("I lose hours mixing paint colours", "paint colours"),
            ("I've been sketching strangers on the train", "sketching strangers"),
            ("art galleries are my happy place", "art galleries"),
        ],
        "questions": [
            (
                "Would {name} likely enjoy a career in illustration?",
                "yes",
                "Likely yes; {name} loves drawing and painting.",
            ),
            ("Would {name} likely find a museum of modern art boring?", "no", "Likely not; {name} loves art."),
            (
                "What kind of birthday present might {name} appreciate?",
                ["art|paint|sketch|drawing|pencil|brush|canvas"],
                "Art supplies, such as paints or a new sketchbook.",
            ),
        ],
        "clash": [],
    },
    {
        "name": "green",
        "support": [
            ("I cycle everywhere to cut my carbon footprint", "carbon footprint"),
            ("I stopped eating meat for the planet", "for the planet"),
            ("I refuse plastic bags at every shop", "plastic bags"),
            ("I signed a petition to protect the wetlands", "wetlands"),
        ],
        "questions": [
            (
                "Would {name} likely support a tax on plastic packaging?",
                "yes",
                "Likely yes; {name} cares about the environment.",
            ),
            ("Would {name} likely buy a big petrol SUV?", "no", "Likely not; {name} cares about the environment."),
            (
                "What might {name}'s stance on climate policy be?",
                ["support|green|environment|climate action|favour|favor|strong"],
                "In favour of strong climate action; {name} cares about the environment.",
            ),
        ],
        "clash": [],
    },
    {
        "name": "frugal",
        "support": [
            ("I never pay full price for anything", "full price"),
            ("I mend my clothes instead of buying new ones", "mend my clothes"),
            ("I only buy second-hand furniture", "second-hand furniture"),
            ("I track every penny I spend", "every penny"),
        ],
        "questions": [
            (
                "Would {name} likely buy a designer handbag on a whim?",
                "no",
                "Likely not; {name} is careful with money.",
            ),
            ("Would {name} likely shop at a thrift store?", "yes", "Likely yes; {name} is careful with money."),
            (
                "Would {name} rather stay in a luxury hotel or a cheap guesthouse?",
                ["cheap|guesthouse|budget"],
                "A cheap guesthouse; {name} is careful with money.",
            ),
        ],
        "clash": [],
    },
    {
        "name": "morning",
        "support": [
            ("I'm up before sunrise most days", "sunrise"),
            ("I go for a run at dawn", "dawn"),
            ("late nights wipe me out", "late nights"),
            ("my brain works best before breakfast", "before breakfast"),
        ],
        "questions": [
            ("Would {name} likely enjoy working night shifts?", "no", "Likely not; {name} is an early riser."),
            ("Would {name} likely enjoy an early-morning yoga class?", "yes", "Likely yes; {name} is an early riser."),
            ("Is {name} more of a morning person or a night owl?", ["morning|early"], "A morning person."),
        ],
        "clash": [],
    },
    {
        "name": "offline",
        "support": [
            ("I still use a flip phone", "flip phone"),
            ("smart speakers creep me out", "smart speakers"),
            ("I write everything in a paper diary", "paper diary"),
            ("I deleted all my social media accounts", "social media"),
        ],
        "questions": [
            (
                "Would {name} likely want a smartwatch as a gift?",
                "no",
                "Likely not; {name} avoids modern gadgets and apps.",
            ),
            (
                "Would {name} likely enjoy a retreat without phones or internet?",
                "yes",
                "Likely yes; {name} avoids modern gadgets and apps.",
            ),
            (
                "Would {name} likely want a fully app-controlled smart home?",
                "no",
                "Likely not; {name} avoids modern gadgets and apps.",
            ),
        ],
        "clash": [],
    },
    {
        "name": "spicy",
        "support": [
            ("I put hot sauce on everything", "hot sauce"),
            ("the spicier the curry the happier I am", "spicier"),
            ("I grow my own ghost peppers", "ghost peppers"),
            ("mild food bores me", "mild food"),
        ],
        "questions": [
            ("Would {name} likely enjoy a chili-eating contest?", "yes", "Likely yes; {name} loves very spicy food."),
            (
                "Would {name} likely order the mildest dish on the menu?",
                "no",
                "Likely not; {name} loves very spicy food.",
            ),
            (
                "What kind of food would {name} most likely order?",
                ["spicy|hot|chili|chilli|curry|pepper"],
                "Something very spicy.",
            ),
        ],
        "clash": [],
    },
    {
        "name": "reader",
        "support": [
            ("I underline my favourite lines in every book", "underline"),
            ("the library is my second home", "second home"),
            ("I always carry a novel in my bag", "novel"),
            ("I finished another fat Russian classic", "Russian classic"),
        ],
        "questions": [
            ("Would {name} likely enjoy a career as a book editor?", "yes", "Likely yes; {name} loves reading."),
            ("Would {name} likely skip a visit to a big bookshop?", "no", "Likely not; {name} loves reading."),
            ("What kind of gift might {name} like?", ["book|novel|reading|bookshop|library"], "A book."),
        ],
        "clash": [],
    },
    {
        "name": "civic",
        "support": [
            ("I go to every town council meeting", "council meeting"),
            ("I helped organise the petition for safer bike lanes", "bike lanes"),
            ("I volunteer at the polling station", "polling station"),
            ("I wrote to my local representative about the bus routes", "representative"),
        ],
        "questions": [
            (
                "Would {name} likely consider standing for the local council?",
                "yes",
                "Likely yes; {name} is very involved in local politics.",
            ),
            (
                "Would {name} likely skip voting in a local election?",
                "no",
                "Likely not; {name} is very involved in local politics.",
            ),
            (
                "How involved in local politics is {name} likely to be?",
                ["very|active|involved|engaged"],
                "Very involved and active.",
            ),
        ],
        "clash": [],
    },
)
# Sets described in words: items as (words, key, answer key group, how the planned answer shows it).
MH_SETS = (
    {
        "name": "relax",
        "q": "What does {name} do to relax?",
        "items": [
            ("a hot bath with a podcast is how I switch off", "hot bath", "bath", "a hot bath with a podcast"),
            ("nothing calms me down like playing the piano", "piano", "piano", "playing the piano"),
            ("when I'm stressed I go and do some gardening", "gardening", "gardening|garden", "gardening"),
            ("jigsaw puzzles keep my mind quiet", "jigsaw", "jigsaw|puzzle", "jigsaw puzzles"),
            ("a long walk by the canal clears my head", "canal", "walk|canal", "long walks by the canal"),
            ("I knit to calm my nerves", "knit", "knit", "knitting"),
        ],
    },
    {
        "name": "gifts",
        "q": "What gifts has {name} been given?",
        "items": [
            ("my sister gave me a leather journal", "leather journal", "journal", "a leather journal"),
            ("my coworkers got me a fancy teapot", "teapot", "teapot", "a teapot"),
            ("I got a telescope as a present", "telescope", "telescope", "a telescope"),
            ("my aunt sent me a box of homemade fudge", "fudge", "fudge", "homemade fudge"),
            ("my friends chipped in for a record player", "record player", "record player", "a record player"),
            ("my neighbour gave me a little lemon tree", "lemon tree", "lemon tree", "a lemon tree"),
        ],
    },
    {
        "name": "injuries",
        "q": "What injuries has {name} had?",
        "items": [
            ("I sprained my ankle on the stairs", "sprained my ankle", "ankle", "a sprained ankle"),
            ("I broke a finger catching a ball", "broke a finger", "finger", "a broken finger"),
            ("I pulled a muscle in my shoulder", "pulled a muscle", "muscle|shoulder", "a pulled shoulder muscle"),
            ("I burned my hand on the oven", "burned my hand", "burn|hand", "a burned hand"),
            ("I chipped a tooth on a cherry stone", "chipped a tooth", "tooth", "a chipped tooth"),
        ],
    },
)
# An event and its reason, said in two different chats: the event's message points at the reason, the reason's message
# gives it.
CAUSES = (
    {
        "event": ("I signed up for a swimming course, like the doctor suggested", "swimming course"),
        "reason": ("the doctor says my back pain comes from sitting all day", "back pain"),
        "q": "Why did {name} sign up for a swimming course?",
        "gold": "Because of back pain from sitting all day; the doctor suggested swimming.",
        "groups": ["back"],
    },
    {
        "event": ("I've started learning Italian for the move", "Italian"),
        "reason": ("my partner got a job offer in Milan, so we're moving there", "Milan"),
        "q": "Why is {name} learning Italian?",
        "gold": "Because {name} is moving to Milan, where their partner got a job.",
        "groups": ["Milan"],
    },
    {
        "event": ("I quit my evening shifts at the café because of the course", "evening shifts"),
        "reason": ("I got a place on a nursing course that runs in the evenings", "nursing course"),
        "q": "Why did {name} quit the evening shifts at the café?",
        "gold": "To attend a nursing course that runs in the evenings.",
        "groups": ["nursing"],
    },
    {
        "event": ("I sold my drum kit to make space for the cot", "drum kit"),
        "reason": ("my sister and her baby are moving in with me", "her baby"),
        "q": "Why did {name} sell the drum kit?",
        "gold": "To make room for a cot: {name}'s sister and her baby are moving in.",
        "groups": ["sister|baby"],
    },
    {
        "event": ("I cancelled my trip to the coast because of the vet bills", "vet bills"),
        "reason": ("my cat swallowed a hair tie and needed surgery", "hair tie"),
        "q": "Why did {name} cancel the trip to the coast?",
        "gold": "Because of vet bills: {name}'s cat swallowed a hair tie and needed surgery.",
        "groups": ["cat|surgery|hair tie"],
    },
    {
        "event": ("I moved my desk into the spare room because of the drilling", "spare room"),
        "reason": ("the builders next door are drilling all day", "builders"),
        "q": "Why did {name} move the desk into the spare room?",
        "gold": "Because the builders next door are drilling all day.",
        "groups": ["builder|drilling|noise"],
    },
    {
        "event": ("I've given up my gym membership to pay for the course", "gym membership"),
        "reason": ("I enrolled in a photography course that costs a fortune", "photography course"),
        "q": "Why did {name} give up the gym membership?",
        "gold": "To pay for an expensive photography course.",
        "groups": ["photography"],
    },
    {
        "event": ("I started cycling to work since the strike began", "cycling to work"),
        "reason": ("the bus drivers have gone on strike", "on strike"),
        "q": "Why did {name} start cycling to work?",
        "gold": "Because the bus drivers went on strike.",
        "groups": ["strike|bus"],
    },
)
# What X took up after Y: Y as (words, key, as the question says it); what was taken up as (words, key, group, shown).
AFTER_Y = (
    ("I've quit the choir", "choir", "quitting the choir"),
    ("I've left my job at the bank", "job at the bank", "leaving the job at the bank"),
    ("I finally handed in my thesis", "thesis", "handing in the thesis"),
    ("my broken wrist has finally healed", "broken wrist", "the broken wrist healed"),
    ("I moved out of my parents' house", "parents' house", "moving out of the family home"),
)
AFTER_Z = (
    ("I've taken up the bagpipes", "bagpipes", "bagpipe", "The bagpipes."),
    ("I've taken up archery", "archery", "archery", "Archery."),
    ("I've taken up rowing", "rowing", "rowing", "Rowing."),
    ("I've taken up yoga", "yoga", "yoga", "Yoga."),
    ("I've taken up juggling", "juggling", "juggl", "Juggling."),
    ("I've taken up origami", "origami", "origami", "Origami."),
)

# The bank writer's instruction: run 1's, but the messages the request names in long_messages (LONG_SHARE of them) are
# long, so that hits are cut at EXCERPT characters with the arm's "…" at the cut, as 32% of Cicada's LoCoMo dev hits
# are (MEASURED; run 1's: none). Asked only as "one message in three", the writer kept 3% of messages over 200
# characters (pilot, 1,364 messages, MEASURED). Naming 20% of them cut 8% of hits (3 banks, 1,230 hits); naming 50%
# cut 19% (2 banks, 660 hits), at the cost of more chats refused (MEASURED). 50%: nearer Cicada without losing banks.
LONG_SHARE = 0.5
LONG = "One to three sentences each, casual, like real texts."
WRITE_PROMPT = pd.WRITE_PROMPT.replace(
    LONG,
    "Casual, like real texts. Each message whose number is in long_messages is long: four to six sentences and over "
    "250 characters, telling a small story; the others are one to three sentences.",
)

# Generation only: added after the arm's user message when a work line is wanted; it never enters a row.
WORK_ASK = (
    'For this reply only, also give "work" as the first key: one line of at most 40 words that names each hit you '
    'combine as "turn N of DATE" (that hit\'s own turn and date) and the step from them to the answer, for example: '
    'turn 4 of 2023-03-02, <name>: "<their words>"; turn 9 of 2023-06-11: <their words> -> <the step> -> <answer>. '
    "Use only names, dates and numbers that are in the hits, the question, today's date or your answer. When no hit "
    "answers, the work says what no hit says and the answer is null. Reply with JSON only: "
    '{"work": "...", "answer": "<short answer>" or null, "evidence": [{"id": "<id>", "turn": <turn>, "quote": "<exact '
    'words>"}]}'
)
# Mem0's LoCoMo "J" prompt (Mem0, arXiv:2504.19413, appendix A), as Cicada's public benchmarks/public/judges.py has it:
# the judge the LoCoMo reading is scored with.
J_PROMPT = """Your task is to label an answer to a question as "CORRECT" or "WRONG".
You will be given the following data:
(1) a question (posed by one user to another user),
(2) a ‘gold’ (ground truth) answer,
(3) a generated answer
which you will score as CORRECT/WRONG.

The point of the question is to ask about something one user should know about the other user based on their prior conversations.
The gold answer will usually be a concise and short answer that includes the referenced topic, for example:

Question: Do you remember what I got the last time I went to Hawaii?

Gold answer: A shell necklace

The generated answer might be much longer, but you should be generous with your grading - as long as it touches on the same topic as the gold answer, it should be counted as CORRECT.

For time related questions, the gold answer will be a specific date, month, year, etc. The generated answer might be much longer or use relative time references (like ‘last Tuesday’ or ‘next month’), but you should be generous with your grading - as long as it refers to the same date or time period as the gold answer, it should be counted as CORRECT. Even if the format differs (e.g., ‘May 7th’ vs ‘7 May’), consider it CORRECT if it’s the same date.

Now it’s time for the real question:

Question: {question}

Gold answer: {gold_answer}

Generated answer: {generated_answer}

First, provide a short (one sentence) explanation of your reasoning, then finish with CORRECT or WRONG.
Do NOT include both CORRECT and WRONG in your response, or it will break the evaluation script.

Just return the label CORRECT or WRONG in a json format with the key as "label"."""  # noqa: E501


def _other(sp):
    return "B" if sp == "A" else "A"


# ---- the plan: trait and multihop facts on top of run 1's ------------------------------------------------------------


def extend_plan(plan):
    """Add traits, sets in words, causes and an "after" to a run-1 plan (picker_dialog.make_plan's `extend`). A new
    fact's key is in no other fact's words and no other fact's key is in its words, so no message speaks for two
    plans; a trait goes to a friend none of whose facts contradicts it."""
    rng = random.Random(pd._h(f"teacher|{plan['seed']}|{plan['bank']}"))
    facts, questions, who, n = plan["facts"], plan["questions"], plan["names"], len(plan["sessions"])
    questions[:] = rng.sample(questions, RUN1_PER_BANK)
    used = {x for q in questions for x in q["support"] + q["decoys"]}
    facts[:] = [f for f in facts if f["id"] in used]
    new = []

    def free(words, key):
        return all(key.lower() not in f["words"].lower() and f["key"].lower() not in words.lower() for f in facts)

    def fact(speaker, session, words, key):
        facts.append({"id": f"n{len(facts):02d}", "speaker": speaker, "session": session, "words": words, "key": key})
        return facts[-1]["id"]

    def ask(kind, sub, about, template, support, decoys, gold, keys, check, withheld, stale=()):
        name = who[about]
        q = {
            "id": f"t{len(new):02d}",
            "kind": kind,
            "sub": sub,
            "about": about,
            "template": template.replace("{name}", name),
            "support": support,
            "decoys": decoys,
            "answers": dict.fromkeys(("anchored", "iso", "sentence"), gold.replace("{name}", name)),
            "keys": keys,  # what the question must not give away (paraphrase)
            "stale": list(stale),  # what the answer must not hold
            "check": check,  # "yes", "no", or the key groups the answer must hold
            "withheld": withheld,  # what no hit of the null twin may hold
            "null_ok": True,
            "null": False,
        }
        questions.append(q)
        new.append(q)

    placed = 0
    for trait in rng.sample(TRAITS, len(TRAITS)):
        if placed == TRAITS_PER_BANK:
            break
        clash = set(trait["clash"])
        sp = next(
            (x for x in rng.sample("AB", 2) if not any(f["speaker"] == x and f["key"] in clash for f in facts)), None
        )
        k = rng.randint(2, 3)
        options = [s for s in trait["support"] if free(*s)]
        if sp is None or len(options) < k + 1:
            continue
        chosen, sessions = rng.sample(options, k + 1), rng.sample(range(n), k + 1)
        support = [fact(sp, s, w, key) for (w, key), s in zip(chosen[:k], sessions[:k], strict=True)]
        decoys = [fact(_other(sp), sessions[k], *chosen[k])]
        keys = [key for _, key in chosen[:k]]
        for template, check, gold in rng.sample(trait["questions"], QUESTIONS_PER_TRAIT):
            ask("inference", trait["name"], sp, template, support, decoys, gold, keys, check, keys)
        placed += 1

    for cat in rng.sample(MH_SETS, SETS_PER_BANK):
        sp, k = rng.choice("AB"), rng.randint(2, 4)
        options = [it for it in cat["items"] if free(it[0], it[1])]
        if len(options) < k + 1:
            continue
        chosen, sessions = rng.sample(options, k + 1), rng.sample(range(n), k + 1)
        items = sorted(zip(sessions[:k], chosen[:k], strict=True))
        support = [fact(sp, s, it[0], it[1]) for s, it in items]
        decoys = [fact(_other(sp), sessions[k], chosen[k][0], chosen[k][1])]
        shown = pd._join([it[3] for _, it in items])
        groups = [it[2] for _, it in items]
        withheld = [it[1] for _, it in items]
        ask("multihop", cat["name"], sp, cat["q"], support, decoys, shown[0].upper() + shown[1:] + ".", groups,
            groups, withheld, stale=[chosen[k][2]])  # fmt: skip

    for c in rng.sample(CAUSES, CAUSES_PER_BANK):
        if not (free(*c["event"]) and free(*c["reason"])):
            continue
        sp, (i, j) = rng.choice("AB"), rng.sample(range(n), 2)
        support = [fact(sp, i, *c["event"]), fact(sp, j, *c["reason"])]
        ask("multihop", "cause", sp, c["q"], support, [], c["gold"], [c["reason"][1], *c["groups"]], c["groups"],
            [c["reason"][1]])  # fmt: skip

    y, zs = rng.choice(AFTER_Y), [z for z in AFTER_Z if free(z[0], z[1])]
    if free(y[0], y[1]) and len(zs) >= 2 and n >= 3:
        (z_after, z_before), sp = rng.sample(zs, 2), rng.choice("AB")
        i = rng.randrange(1, n - 1)
        before, after = rng.randrange(0, i), rng.randrange(i + 1, n)
        support = [fact(sp, i, y[0], y[1]), fact(sp, after, z_after[0], z_after[1])]
        decoys = [fact(sp, before, z_before[0], z_before[1])]
        ask("multihop", "after", sp, f"What did {{name}} take up after {y[2]}?", support, decoys, z_after[3],
            [z_after[2]], [z_after[2]], [z_after[1]], stale=[z_before[2]])  # fmt: skip

    for q in rng.sample(new, min(NULLS_PER_BANK, len(new))):
        q["null"] = True


def make_teacher_plan(seed, bank):
    """A teacher bank's plan: RUN1_PER_BANK of run 1's questions with their facts (train names), plus extend_plan's."""
    return pd.make_plan(seed, bank, "train", extend=extend_plan)


# ---- calls ----------------------------------------------------------------------------------------------------------


class Ledgers:
    """One spend ledger per provider, each its own file STEM.<provider>.ledger.jsonl, under one cap across them all
    and a cap per provider. chat() calls check() before each request and add() after it; reaching any cap stops every
    call. Each file's earlier spend counts, so the caps hold across restarts."""

    def __init__(self, stem, budget, caps):
        if "ledger" in Path(stem).name:
            raise ValueError("the ledger stem holds no 'ledger': each file's name holds it once")
        self.stem, self.budget, self.caps = stem, budget, dict(caps)
        self.by = {}
        self._lock = threading.Lock()
        for provider in llm.PROVIDERS:
            if Path(self.path(provider)).exists():
                self._get(provider)

    def path(self, provider):
        return f"{self.stem}.{provider}.ledger.jsonl"

    def _get(self, provider):
        with self._lock:
            if provider not in self.by:
                ledger = Ledger(self.caps.get(provider, self.budget), self.path(provider))
                ledger.spent = pd.prior_spend(self.path(provider))
                self.by[provider] = ledger
            return self.by[provider]

    @property
    def spent(self):
        return sum(x.spent for x in list(self.by.values()))

    def spend(self):
        return {p: round(x.spent, 4) for p, x in sorted(self.by.items())}

    def check(self):
        if self.spent >= self.budget:
            raise BudgetExceeded(f"spent ${self.spent:.3f} of ${self.budget:.2f} across providers")
        for ledger in list(self.by.values()):
            ledger.check()

    def add(self, provider, model, usage, seconds, purpose, served=None):
        return self._get(provider).add(provider, model, usage, seconds, purpose, served)


def parse_reply(text, work):
    """A teacher's reply as {"work"?, "answer", "evidence": [{"id", "turn", "quote"}]}, or None when it is not one."""
    try:
        obj = parse_json(text)
    except ValueError:
        return None
    answer, evidence = obj.get("answer"), obj.get("evidence")
    if not (answer is None or (isinstance(answer, str) and answer.strip())) or not isinstance(evidence, list):
        return None
    out = []
    for e in evidence:
        if not isinstance(e, dict) or not isinstance(e.get("id"), str) or not isinstance(e.get("quote"), str):
            return None
        turn = e.get("turn")
        if isinstance(turn, str) and turn.isdigit():
            turn = int(turn)
        if not isinstance(turn, int) or isinstance(turn, bool) or not e["quote"]:
            return None
        out.append({"id": e["id"], "turn": turn, "quote": e["quote"]})
    reply = {"answer": answer.strip() if answer else None, "evidence": out}
    if work:
        if not isinstance(obj.get("work"), str) or not obj["work"].strip():
            return None
        reply = {"work": obj["work"].strip(), **reply}
    return reply


def ask_model(ledgers, model, messages, work, purpose):
    """(reply, None) or (None, why): one call of a teacher or the check model, temperature 0 as the arm."""
    if work:
        messages = [messages[0], {"role": "user", "content": messages[1]["content"] + "\n\n" + WORK_ASK}]
    try:
        text = pd.chat(ledgers, *model, messages, max_tokens=TEACHER_TOKENS, temperature=0, purpose=purpose)
    except llm.TruncatedError:
        return None, f"{purpose}: cut at max_tokens"
    except (OSError, ValueError) as e:
        return None, f"{purpose}: error {type(e).__name__}"
    reply = parse_reply(text, work)
    return (reply, None) if reply else (None, f"{purpose}: reply is not the JSON asked for")


def parse_label(text):
    """The J judge's verdict: True for CORRECT, False for WRONG, None when it gives neither (Cicada's parse_mem0)."""
    text = str(text or "")
    for m in re.finditer(r"\{[^{}]*\}", text):
        try:
            label = str(json.loads(m.group(0)).get("label", "")).strip().upper()
        except (ValueError, AttributeError):
            continue
        if label in ("CORRECT", "WRONG"):
            return label == "CORRECT"
    upper = text.upper()
    has_c, has_w = bool(re.search(r"\bCORRECT\b", upper)), bool(re.search(r"\bWRONG\b", upper))
    return has_c if has_c != has_w else None


def j_correct(ledgers, question, gold, answer):
    prompt = J_PROMPT.format(question=question, gold_answer=gold, generated_answer=answer)
    text = pd.chat(ledgers, *J, [{"role": "user", "content": prompt}], max_tokens=1000, purpose="teacher J")
    return parse_label(text) is True


# ---- rows -----------------------------------------------------------------------------------------------------------


def answer_check(q, answer):
    """(keys, stale, None) for the row's gold when the answer holds what the plan says it must, else (.., why)."""
    check = q.get("check")
    if check == "yes":
        if not keys_present(answer, [YES]) or keys_present(answer, [NEG]):
            return [], [], "answer does not lean yes"
        return [YES], [NEG], None
    if check == "no":
        return ([NEG], [], None) if keys_present(answer, [NEG]) else ([], [], "answer does not lean no")
    groups = check if check is not None else q["keys"]
    if not keys_present(answer, groups):
        return [], [], "answer misses a planned key"
    if q["stale"] and keys_present(answer, q["stale"]):
        return [], [], "answer holds a decoy's value"
    return groups, q["stale"], None


def quote_faults(evidence, hits):
    texts = {(h["id"], h["turn"]): h["text"] for h in hits}
    for e in evidence:
        if (e["id"], e["turn"]) not in texts:
            return f"quote of turn {e['turn']} of {e['id']}, which is no hit"
        if e["quote"] not in texts[(e["id"], e["turn"])]:
            return "a quote is not word for word in its hit"
    return None


def row_id(split, seed, bank, qid, null):
    return f"pt-{split[:2]}-{seed}-{bank:04d}-{qid}" + ("-null" if null else "")


def teacher_row(ledgers, teacher, plan, turns, q, question, null, split="train"):
    """One run-2 row, or (None, why). Code checks run first, then the judges (OpenAI), then the check model."""
    facts = {f["id"]: f for f in plan["facts"]}
    rid = row_id(split, plan["seed"], plan["bank"], q["id"], null)
    call_context.row = rid
    today = pd.row_today(plan, turns, q)
    hits, place = pd.make_hits(plan, turns, q, question, null)
    support = [facts[x] for x in q["support"]]
    new = q["kind"] in NEW_KINDS
    gold_planned = q["answers"]["anchored"]
    messages = pd.render("arm", question, today, hits)
    if null and any(keys_present(h["text"], [g]) for h in hits for g in q.get("withheld") or q["keys"]):
        return None, "a hit holds the withheld answer"
    reply, why = ask_model(ledgers, teacher, messages, work=new, purpose="teacher")
    if why:
        return None, why
    answer, evidence = reply["answer"], reply["evidence"]
    if null:
        if answer is not None:
            return None, f"teacher answers a null twin: {answer[:80]}"
        evidence, keys, stale, acceptable = [], [], [], []
    else:
        if answer is None:
            return None, "teacher answers null"
        why = quote_faults(evidence, hits)
        if why:
            return None, why
        need = {
            (hits[place[(f["session"], f["turn"])]]["id"], hits[place[(f["session"], f["turn"])]]["turn"])
            for f in support
        }
        replies = {
            (hits[place[p]]["id"], hits[place[p]]["turn"])
            for f in support
            if (p := (f["session"], f["turn"] + 1)) in place
        }
        cited = {(e["id"], e["turn"]) for e in evidence}
        if cited - need - replies:
            return None, "teacher cites a hit outside the plan"
        want = min(2, len(need)) if q["kind"] == "inference" else len(need)
        if len(cited & need) < want:
            return None, f"teacher quotes {len(cited & need)} of the {len(need)} planned turns"
        keys, stale, why = answer_check(q, answer)
        if why:
            return None, f"{why}: {answer[:80]}"
        acceptable = [{"id": i, "turn": t} for i, t in sorted(need | replies)]
    target = {"answer": answer, "evidence": evidence}
    gold = {
        "answer": answer,
        "keys": keys,
        "acceptable": acceptable,
        "evidence": evidence,
        "planted": [],
        "current": None,
        "stale_keys": stale,
    }

    def ref(f):
        return {"id": f"ep_{plan['sessions'][f['session']]['date']}_001", "turn": f["turn"] + 1, "words": f["words"]}

    row = {
        "id": rid,
        "job": "picker",
        "split": split,
        "date": today,
        "question": question,
        "hit_length": "snippet",
        "hits": hits,
        "gold": gold,
        "kinds": ["null" if null else "answerable"],
        "meta": {
            "kind": "null" if null else q["kind"],
            "sub": q["sub"],
            "null_of": q["kind"] if null else None,
            "layout": "arm",
            "bank": plan["bank"],
            "seed": plan["seed"],
            "question_id": q["id"],
            "template": q["template"],
            "answers": q["answers"],
            "keys": q["keys"],
            "names": plan["names"],
            "about": plan["names"][q["about"]],
            "support": [ref(f) for f in support],
            "decoys": [ref(facts[d]) for d in q["decoys"]],
            "source": "teacher",
            "work_by": "teacher" if new else "code",
            "writer": None,
            "teacher": teacher[1],
            "judge": J[1],
            "version": TEACHER_VERSION,
        },
        "prompt": [*messages, {"role": "assistant", "content": json.dumps(target, ensure_ascii=False)}],
    }
    try:
        work = reply["work"] if new else pd.work_line(row)
    except ValueError as e:
        return None, f"no code work line: {e}"
    row["gold"] = {"work": work, **gold}
    row["prompt"][-1]["content"] = json.dumps({"work": work, **target}, ensure_ascii=False)
    errors = pd.validate_row(row) + pd.work_faults(row)
    if errors:
        return None, f"invalid row: {errors[0]}"
    if null:
        why = pd.null_judge(ledgers, question, gold_planned, hits)
        return (None, why) if why else (row, None)
    if not j_correct(ledgers, question, gold_planned, answer):
        return None, f"J: the answer does not match the plan: {answer[:80]}"
    if q["kind"] == "inference":
        check, why = ask_model(ledgers, CHECKER, messages, work=False, purpose="check model")
        if why:
            return None, why
        other = check["answer"]
        if other is None:
            return None, "check model answers null"
        if answer_check(q, other)[2] and not j_correct(ledgers, question, gold_planned, other):
            return None, f"check model disagrees: {other[:80]}"
        row["meta"]["checker"] = CHECKER[1]
    return row, None


# ---- the build --------------------------------------------------------------------------------------------------------


def quotas(n):
    total = sum(MIX.values())
    q = {k: round(n * v / total) for k, v in MIX.items()}
    q["inference"] += n - sum(q.values())
    return q


class TeacherBuild(pd.Build):
    """picker_dialog's build with teacher banks, teacher rows, per-provider ledgers and MIX's quotas."""

    write_attempts = 6  # the Flash writer breaks a chat rule in about half its tries (pilot, bank 0)
    long_share = LONG_SHARE

    def __init__(self, args, blocklist):
        self.writer, self.teacher, self.write_prompt = WRITERS[args.writer], TEACHERS[args.teacher], WRITE_PROMPT
        super().__init__(args, blocklist)

    def make_ledger(self):
        return Ledgers(self.args.ledger_stem, self.args.budget, self.args.caps)

    def make_quota(self):
        return quotas(self.args.n)

    def bucket(self, kind):
        return kind if kind in MIX else "run1"

    def plan(self, b):
        return make_teacher_plan(self.args.seed, b)

    def wants(self, q):
        twin = q["kind"] in NEW_KINDS and q["null"]
        return self.open_for(self.bucket(q["kind"])), twin and self.open_for("null")

    def layout(self, plan, q, null):
        return "arm"

    def make_row(self, plan, turns, q, question, null, layout):
        row, why = teacher_row(self.ledger, self.teacher, plan, turns, q, question, null, self.args.split)
        if row:
            row["meta"]["writer"] = self.writer[1]
        return row, why


def _caps(values):
    caps = {}
    for v in values or []:
        provider, _, usd = v.partition("=")
        if provider not in llm.PROVIDERS or not usd:
            sys.exit(f"--cap takes provider=usd with a provider of {sorted(llm.PROVIDERS)}, not {v!r}")
        caps[provider] = float(usd)
    return caps


def _common(ap):
    ap.add_argument(
        "--ledger-stem", dest="ledger_stem", required=True, help="ledgers go to STEM.<provider>.ledger.jsonl"
    )
    ap.add_argument("--budget", type=float, required=True, help="USD across providers, earlier runs included")
    ap.add_argument("--cap", action="append", help="provider=usd, a cap for one provider (repeat)")
    ap.add_argument("--teacher", choices=sorted(TEACHERS), default="hf")
    ap.add_argument("--workers", type=int, default=4)


def build_main(argv):
    ap = argparse.ArgumentParser(prog="gen.picker_teacher build", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)  # fmt: skip
    ap.add_argument("--banks", type=int, required=True, help="banks to plan; the build stops once every kind is full")
    ap.add_argument("--n", type=int, required=True, help="rows wanted, split by kind in MIX's shares")
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--locomo", required=True, help="LoCoMo's locomo10.json, read as an 8-word blocklist only")
    ap.add_argument("--out", required=True)
    ap.add_argument("--writer", choices=sorted(WRITERS), default="baseten", help="host of the bank writer")
    _common(ap)
    args = ap.parse_args(argv)
    if args.seed in USED_SEEDS:
        sys.exit(f"seed {args.seed} was used by the {USED_SEEDS[args.seed]} build: pick a new one")
    args.caps, args.split, args.names = _caps(args.cap), "train", "train"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    llm.RATE_LIMITS["baseten"] = BASETEN_PER_MINUTE
    blocklist, speakers = pd.locomo_blocklist(args.locomo)
    if not speakers <= pd.LOCOMO_SPEAKERS:
        sys.exit(f"LOCOMO_SPEAKERS is out of date: {sorted(speakers)}")
    build = TeacherBuild(args, blocklist)
    if build.kept:
        logger.info("resuming: %d rows kept by an earlier run of this command", sum(build.kept.values()))
    rows = build.run()
    logger.info(
        "kept %d rows %s of %s; dropped %s; banks written %d; spent %.4f of %.2f %s",
        len(rows),
        dict(Counter(build.bucket(r["meta"]["kind"]) for r in rows)),
        build.quota,
        dict(Counter(t["why"].split(":")[0] for t in build.tried.values() if not t["kept"])),
        len(pd._read_jsonl(build.banks_path)),
        build.ledger.spent,
        args.budget,
        build.ledger.spend(),
    )


# ---- the run-1 audit --------------------------------------------------------------------------------------------------


def audit_row(ledgers, teacher, row):
    """The teacher's answer to one run-1 row (arm layout) and whether it agrees with code's gold: by key words when
    they settle it, else by the J judge."""
    call_context.row = row["id"]
    reply, why = ask_model(
        ledgers, teacher, pd.render("arm", row["question"], row["date"], row["hits"]), False, "audit"
    )
    meta, gold = row["meta"], row["gold"]
    out = {"id": row["id"], "kind": meta["kind"], "sub": meta.get("sub"), "question": row["question"]}
    out["gold"] = None if gold["answer"] is None else meta["answers"]["anchored"]
    if why:
        return out | {"teacher": None, "agree": None, "how": why}
    answer = reply["answer"]
    out |= {"teacher": answer, "evidence": reply["evidence"]}
    if gold["answer"] is None or answer is None:
        return out | {"agree": gold["answer"] is None and answer is None, "how": "code: null"}
    stale = gold.get("stale_keys") or []
    if keys_present(answer, gold["keys"]) and not (stale and keys_present(answer, stale)):
        return out | {"agree": True, "how": "code: keys"}
    return out | {"agree": j_correct(ledgers, row["question"], out["gold"], answer), "how": "J"}


def audit_main(argv):
    ap = argparse.ArgumentParser(prog="gen.picker_teacher audit", description=audit_row.__doc__)
    ap.add_argument("src", help="run 1's rows")
    ap.add_argument("out", help="one line a row; a rerun skips the rows already there")
    _common(ap)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    llm.RATE_LIMITS["baseten"] = BASETEN_PER_MINUTE
    ledgers = Ledgers(args.ledger_stem, args.budget, _caps(args.cap))
    teacher, lock, stop = TEACHERS[args.teacher], threading.Lock(), threading.Event()
    done = {r["id"] for r in pd._read_jsonl(args.out)}
    rows = [r for r in pd._read_jsonl(args.src) if r["id"] not in done]

    def one(row):
        if stop.is_set():
            return
        try:
            rec = audit_row(ledgers, teacher, row)
        except BudgetExceeded as e:
            stop.set()
            logger.info("stopped: %s", e)
            return
        with lock, open(args.out, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    with ThreadPoolExecutor(args.workers) as ex:
        list(ex.map(one, rows))
    recs = pd._read_jsonl(args.out)
    disagree = sorted((r for r in recs if r["agree"] is False), key=lambda r: (r["kind"], r["id"]))
    with open(args.out + ".disagree.jsonl", "w", encoding="utf-8") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in disagree)
    by_kind = {}
    for r in recs:
        c = by_kind.setdefault(r["kind"], Counter())
        c[{True: "agree", False: "disagree", None: "no answer"}[r["agree"]]] += 1
    logger.info(
        "audited %d of %d rows: %s; %d disagreements -> %s; spent %.4f of %.2f %s",
        len(recs),
        len(recs) + len(rows) - sum(1 for r in rows if r["id"] in {x["id"] for x in recs}),
        {k: dict(v) for k, v in sorted(by_kind.items())},
        len(disagree),
        args.out + ".disagree.jsonl",
        ledgers.spent,
        args.budget,
        ledgers.spend(),
    )


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    commands = {"build": build_main, "audit": audit_main}
    if argv[:1] and argv[0] in commands:
        return commands[argv[0]](argv[1:])
    sys.exit(f"usage: python3 -m gen.picker_teacher {{{'|'.join(commands)}}} ...  (see --help of each)")


if __name__ == "__main__":
    main()
