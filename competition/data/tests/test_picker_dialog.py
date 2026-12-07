"""Tests for gen.picker_dialog: the gold worked out from relative phrases, the plan, the chat checks, hits, quotes, both
layouts, a whole build against a fake LLM (rows valid, null rows without their support, resume, budget), and the
"work" line of arm-layout rows.

Run from competition/data: python3 -m pytest -q tests
"""

import datetime as dt
import hashlib
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gen import picker_dialog as pd  # noqa: E402
from gen.picker import PICKER_PROMPT  # noqa: E402
from memeval.match import keys_present  # noqa: E402
from picker.rows import validate_row  # noqa: E402

D = dt.date.fromisoformat


def fake_session(req):
    """Messages that follow a writer request exactly: planned words, a reply naming their writer, plain small talk."""
    planned = {p["message"] - 1: p for p in req["planned"]}
    out = []
    for i in range(req["messages"]):
        if i in planned:
            out.append(f"Oh, guess what. {planned[i]['words']}. It was a lot of fun.")
        elif i - 1 in planned:
            out.append(f"That sounds great, {planned[i - 1]['from']}! Tell me more.")
        else:
            out.append(f"Just chatting about {req['small_talk'][i % len(req['small_talk'])]}, nothing new here {i}.")
    return out


class FakeLLM:
    """Stands in for gen.llm.chat: answers each prompt as a careful writer and judge would, and charges the ledger."""

    def __init__(self, support_words):
        self.support_words = support_words  # anchored answer -> the planned words that support it
        self.calls = 0

    def __call__(self, ledger, provider, model, messages, *, max_tokens, purpose="", **_):
        ledger.check()
        ledger.add(provider, model, {"prompt_tokens": 1000, "completion_tokens": 1000}, 1.0, purpose)
        self.calls += 1
        system, user = messages[0]["content"], messages[1]["content"]
        if system == pd.WRITE_PROMPT:
            return json.dumps({"messages": fake_session(json.loads(user.split("\nYour last try")[0]))})
        if system == pd.PARAPHRASE_PROMPT:
            return json.dumps({"questions": json.loads(user)["questions"]})
        if system == pd.NULL_JUDGE_PROMPT:
            return json.dumps({"answers": False, "which": []})
        answer = re.search(r"^Answer: (.*)$", user, re.M)[1]
        words = [w.lower() for w in self.support_words[answer]]
        lines = re.findall(r"^(\d+): \[[^\]]*\] (.*)$", user, re.M)
        hits = [{"i": int(i), "quote": t} for i, t in lines if any(w in t.lower() for w in words)]
        return json.dumps({"supported": True, "hits": hits, "gives_away": False})


def support_words(seed, banks):
    out = {}
    for b in range(banks):
        plan = pd.make_plan(seed, b)
        facts = {f["id"]: f for f in plan["facts"]}
        for q in plan["questions"]:
            out[q["answers"]["anchored"]] = [facts[x]["words"] for x in q["support"]]
    return out


LOCOMO = [
    {
        "sample_id": "x",
        "conversation": {
            "speaker_a": "Caroline",
            "speaker_b": "Melanie",
            "session_1": [
                {"speaker": "Caroline", "text": "the quick brown fox jumps over the lazy dog every single day"}
            ],
        },
        "qa": [],
    }
]


class Resolve(unittest.TestCase):
    def test_days(self):
        sat = D("2023-07-15")
        self.assertEqual(pd.resolve("last Friday", sat)["day"], D("2023-07-14"))
        self.assertEqual(pd.resolve("last Saturday", sat)["day"], D("2023-07-08"))  # never the chat's own day
        self.assertEqual(pd.resolve("yesterday", sat)["day"], D("2023-07-14"))
        self.assertEqual(pd.resolve("two days ago", sat)["day"], D("2023-07-13"))

    def test_spans(self):
        wed = D("2023-06-07")
        self.assertEqual(pd.resolve("last weekend", wed)["day"], D("2023-06-03"))
        self.assertEqual(pd.resolve("two weekends ago", wed)["day"], D("2023-05-27"))
        self.assertEqual(pd.resolve("last weekend", D("2023-06-05"))["day"], D("2023-06-03"))  # a Monday
        with self.assertRaises(ValueError):
            pd.resolve("last weekend", D("2023-06-04"))  # a Sunday: ambiguous, never planned
        month = pd.resolve("last month", D("2023-03-10"))
        self.assertEqual((month["month"], month["year"]), (2, 2023))
        month = pd.resolve("next month", D("2023-12-31"))
        self.assertEqual((month["month"], month["year"]), (1, 2024))
        self.assertEqual(pd.resolve("five years ago", D("2023-05-01"))["year"], 2018)
        self.assertEqual(pd.resolve("last year", D("2023-05-01"))["year"], 2022)

    def test_gold_text(self):
        answers, keys = pd.event_gold(
            "Mira", "ran a half marathon", "run a half marathon", "last Friday", D("2023-07-15")
        )
        self.assertEqual(answers["anchored"], "2023-07-14, the Friday before the 15 July 2023 chat")
        self.assertEqual(answers["sentence"], "Mira ran a half marathon on 2023-07-14.")
        answers, keys = pd.event_gold("Mira", "went", "go", "last week", D("2023-06-09"))
        self.assertEqual(answers["iso"], "the week before 2023-06-09")
        for text in answers.values():
            self.assertTrue(keys_present(text, keys), text)
        answers, keys = pd.event_gold("Mira", "went", "go", "five years ago", D("2023-06-09"))
        self.assertEqual((answers["iso"], keys), ("2018", ["2018"]))


class Plan(unittest.TestCase):
    def test_seeded_and_names(self):
        self.assertEqual(pd.make_plan(3, 7), pd.make_plan(3, 7))
        self.assertNotEqual(pd.make_plan(3, 7), pd.make_plan(3, 8))
        self.assertFalse(set(pd.NAMES["train"]) & set(pd.NAMES["dev"]))
        self.assertFalse(pd.LOCOMO_SPEAKERS & set(pd.NAMES["train"] + pd.NAMES["dev"]))
        dev = pd.make_plan(3, 7, "dev")
        self.assertTrue(set(dev["names"].values()) <= set(pd.NAMES["dev"]))

    def test_slots_and_gold(self):
        for bank in range(25):
            plan = pd.make_plan(1, bank)
            dates = [s["date"] for s in plan["sessions"]]
            self.assertEqual(dates, sorted(set(dates)))
            self.assertTrue(8 <= len(dates) <= 20)
            for s, sess in enumerate(plan["sessions"]):
                here = [f for f in plan["facts"] if f["session"] == s]
                taken = [t for f in here for t in (f["turn"], f["turn"] + 1)]
                self.assertEqual(len(taken), len(set(taken)))
                self.assertTrue(all(t < sess["size"] for t in taken))
                for f in here:
                    self.assertEqual(pd.speaker_at(sess["first"], f["turn"]), f["speaker"])
            self.assertEqual(sum(q["null"] for q in plan["questions"]), pd.NULLS_PER_BANK)
            for q in plan["questions"]:
                for style, text in q["answers"].items():
                    self.assertTrue(keys_present(text, q["keys"]), (style, text, q["keys"]))
                    self.assertFalse(q["stale"] and keys_present(text, q["stale"]), text)
                self.assertFalse(any(keys_present(q["template"], [g]) for g in q["keys"]), q["template"])
                self.assertIn(plan["names"][q["about"]], q["template"])


class Checks(unittest.TestCase):
    def setUp(self):
        self.plan = pd.make_plan(1, 0)
        self.s = next(
            s for s in range(len(self.plan["sessions"])) if any(f["session"] == s for f in self.plan["facts"])
        )
        self.msgs = fake_session(pd.session_request(self.plan, self.s))
        self.runs = pd.eight_runs(LOCOMO[0]["conversation"]["session_1"][0]["text"])

    def test_clean(self):
        self.assertEqual(pd.check_session(self.plan, self.s, self.msgs, self.runs), ([], [], []))

    def test_faults(self):
        planned = {f["turn"] for f in self.plan["facts"] if f["session"] == self.s}
        free = next(i for i in range(len(self.msgs)) if i not in planned and i - 1 not in planned)
        writer = self.plan["names"][pd.speaker_at(self.plan["sessions"][self.s]["first"], free)]
        for text, want in (
            ("We went out yesterday.", "time word"),
            ("See you on Tuesday.", "time word"),
            ("That was in 2019.", "time word"),
            (f"Hi, it's {writer}.", f"writes {writer}"),
            ("Say hi to Melanie.", "not allowed"),
            ("Ha, the quick brown fox jumps over the lazy dog every day.", "too close"),
        ):
            msgs = list(self.msgs)
            msgs[free] = text
            bad, _, _ = pd.check_session(self.plan, self.s, msgs, self.runs)
            self.assertTrue(any(want in b for b in bad), (text, bad))
        f = next(f for f in self.plan["facts"] if f["session"] == self.s)
        msgs = list(self.msgs)
        msgs[f["turn"]] = "Nothing to report."
        self.assertEqual(pd.check_session(self.plan, self.s, msgs, self.runs)[1], [f["id"]])
        msgs = list(self.msgs)
        msgs[f["turn"] + 1] = "Nice one!"
        self.assertTrue(pd.check_session(self.plan, self.s, msgs, self.runs)[2])
        self.assertTrue(pd.check_session(self.plan, self.s, self.msgs[:-1], self.runs)[0])

    def test_leaks(self):
        sessions = [fake_session(pd.session_request(self.plan, s)) for s in range(len(self.plan["sessions"]))]
        self.assertEqual(pd.leaked(self.plan, sessions, set()), set())
        f = self.plan["facts"][0]
        other = (f["session"] + 1) % len(sessions)
        free = next(
            i for i in range(len(sessions[other])) if not re.search(r"guess what|sounds great", sessions[other][i])
        )
        sessions[other][free] = f"I keep thinking about the {f['key']}."
        self.assertIn(f["id"], pd.leaked(self.plan, sessions, set()))


class HitsAndLayouts(unittest.TestCase):
    def test_windows_and_quotes(self):
        words = "I went to a jazz concert last Friday"
        text = "Long day. " * 30 + f"Oh, {words}! It was loud. " + "More filler here. " * 20
        hit = pd.fact_window(text, words)
        self.assertIn(words, hit)
        self.assertTrue(hit.startswith("…") and hit.endswith("…") and len(hit) <= 200)
        quote = pd.quote_around(hit, words.lower())
        self.assertEqual(quote, f"Oh, {words}!")
        self.assertIn(quote, hit)
        self.assertEqual(pd.fact_window("short one", "short"), "short one")

    def test_arm_layout_verbatim(self):
        # sha256 of PICKER_SYSTEM in Cicada's public retrieval_arms.py, read on 2026-12-05; the LoCoMo-200 run's
        # system line and user messages match this copy byte for byte
        digest = hashlib.sha256(pd.PICKER_SYSTEM.encode()).hexdigest()
        self.assertEqual(digest, "16409e1614a16da6ba75da465f48745b0e3c7123e26e859e359cc48d0148c030")
        hits = [
            {
                "id": "ep_2023-07-20_001",
                "turn": 5,
                "date": "2023-07-20",
                "source": "chat",
                "speaker": "person",
                "text": "…hé…",
            }
        ]
        self.assertEqual(
            pd.picker_prompt("When?", "2023-10-22", hits),
            'Today is 2023-10-22.\nQuestion: When?\n\nHits:\n[\n{\n"id": "ep_2023-07-20_001",\n"turn": 5,\n'
            '"date": "2023-07-20",\n"speaker": "person",\n"text": "…hé…"\n}\n]',
        )
        arm = pd.render("arm", "When?", "2023-10-22", hits)
        ours = pd.render("ours", "When?", "2023-10-22", hits)
        self.assertEqual((arm[0]["content"], ours[0]["content"]), (pd.PICKER_SYSTEM, PICKER_PROMPT))
        self.assertTrue(ours[1]["content"].startswith("Today: 2023-10-22\nQuestion: When?\nResults:\n{"))

    def test_hits(self):
        plan = pd.make_plan(1, 0)
        sessions = [fake_session(pd.session_request(plan, s)) for s in range(len(plan["sessions"]))]
        turns = pd.bank_turns(plan, sessions)
        facts = {f["id"]: f for f in plan["facts"]}
        for q in plan["questions"]:
            hits, place = pd.make_hits(plan, turns, q, q["template"], False)
            self.assertEqual(len(hits), pd.HITS)
            for x in q["support"] + q["decoys"]:
                f = facts[x]
                self.assertIn((f["session"], f["turn"]), place)
                self.assertIn(f["words"].lower(), hits[place[(f["session"], f["turn"])]]["text"].lower())
            null_hits, null_place = pd.make_hits(plan, turns, q, q["template"], True)
            for x in q["support"]:
                f = facts[x]
                self.assertNotIn((f["session"], f["turn"]), null_place)
                self.assertNotIn((f["session"], f["turn"] + 1), null_place)
            for x in q["decoys"]:
                self.assertIn((facts[x]["session"], facts[x]["turn"]), null_place)


class JudgeAndParaphrase(unittest.TestCase):
    def test_disagreement(self):
        hits = [
            {"speaker": "person", "text": "x"},
            {"speaker": "other", "text": "Nice, Mira!"},
            {"speaker": "other", "text": "y"},
        ]
        ok = {"supported": True, "gives_away": False, "hits": [{"i": 0}, {"i": 1}]}
        self.assertIsNone(pd.disagreement(ok, {0}, {0}, hits, {1}))  # a reply naming the asked person shows who is who
        self.assertIn("outside the plan", pd.disagreement(ok, {0}, {0}, hits))
        self.assertIn("misses", pd.disagreement(ok | {"hits": [{"i": 1}]}, {0}, {0, 1}, hits))
        self.assertIn("not supported", pd.disagreement(ok | {"supported": False}, {0}, {0}, hits))
        self.assertIn("gives it away", pd.disagreement(ok | {"gives_away": True}, {0}, {0}, hits))

    def test_paraphrase_keeps_shape(self):
        plan = pd.make_plan(1, 0)
        qs = [q for q in plan["questions"] if q["template"].startswith("When")][:2]
        name = plan["names"][qs[0]["about"]]
        reply = json.dumps(
            {"questions": [f"On what date did {name} do it?", qs[1]["template"].replace("When", "When exactly", 1)]}
        )
        with mock.patch.object(pd, "chat", lambda *a, **k: reply):
            out = pd.paraphrase(None, qs, plan["names"])
        self.assertEqual(out[qs[0]["id"]], qs[0]["template"])  # "On what date" for a When question: template kept
        self.assertTrue(out[qs[1]["id"]].startswith("When exactly"))


class Build(unittest.TestCase):
    def _run(self, tmp, budget, fake, banks=2, n=20):
        locomo = Path(tmp) / "locomo10.json"
        locomo.write_text(json.dumps(LOCOMO))
        out = str(Path(tmp) / "rows.jsonl")
        argv = ["--banks", str(banks), "--n", str(n), "--seed", "1", "--locomo", str(locomo), "--out", out]
        argv += ["--ledger", str(Path(tmp) / "rows.ledger.jsonl"), "--budget", str(budget), "--arm_share", "0.6"]
        with mock.patch.object(pd, "chat", fake):
            pd.main(argv)
        return [json.loads(x) for x in Path(out).read_text().splitlines()] if Path(out).exists() else []

    def test_rows(self):
        fake = FakeLLM(support_words(1, 2))
        with tempfile.TemporaryDirectory() as tmp:
            rows = self._run(tmp, 1.0, fake)
            self.assertEqual(len(rows), 20)
            self.assertEqual(len({r["id"] for r in rows}), 20)
            kinds = {r["meta"]["kind"] for r in rows}
            self.assertEqual(kinds, set(pd.MIX))
            self.assertEqual({r["meta"]["layout"] for r in rows}, {"arm", "ours"})
            for r in rows:
                self.assertEqual(validate_row(r), [], r["id"])
                system = pd.PICKER_SYSTEM if r["meta"]["layout"] == "arm" else PICKER_PROMPT
                self.assertEqual(r["prompt"][0]["content"], system)
                texts = {(h["id"], h["turn"]): h["text"] for h in r["hits"]}
                target = json.loads(r["prompt"][-1]["content"])
                for e in target["evidence"]:
                    self.assertIn(e["quote"], texts[(e["id"], e["turn"])])
                if r["meta"]["kind"] == "null":
                    self.assertIsNone(target["answer"])
                    for s in r["meta"]["support"]:
                        self.assertNotIn((s["id"], s["turn"]), texts)
                        self.assertNotIn((s["id"], s["turn"] + 1), texts)
                else:
                    self.assertEqual(len(target["evidence"]), len(r["meta"]["support"]))
            calls = fake.calls
            again = self._run(tmp, 1.0, fake)  # a rerun resumes: nothing new to write or judge
            self.assertEqual(fake.calls, calls)
            self.assertEqual(again, rows)

    def test_budget(self):
        fake = FakeLLM(support_words(1, 2))
        with tempfile.TemporaryDirectory() as tmp:
            self._run(tmp, 0.01, fake)
            spent = pd.prior_spend(str(Path(tmp) / "rows.ledger.jsonl"))
            self.assertLess(spent, 0.01 + 4 * 0.00225 + 1e-9)  # at most one call a worker past the cap
            calls = fake.calls
            self._run(tmp, 0.01, fake)  # the budget counts the earlier run's spend: no new call
            self.assertEqual(fake.calls, calls)


class Twins(unittest.TestCase):
    def test_twins(self):
        fake = FakeLLM(support_words(1, 2))
        with tempfile.TemporaryDirectory() as tmp:
            rows = Build()._run(tmp, 1.0, fake)
            pool = Path(tmp) / "rows.jsonl"
            out, ledger = str(Path(tmp) / "twins.jsonl"), str(Path(tmp) / "twins.ledger.jsonl")
            argv = ["twins", str(pool), "--banks", f"{pool}.banks.jsonl", "--seed", "1", "--out", out]
            argv += ["--ledger", ledger, "--budget", "1.0", "--workers", "2"]
            with mock.patch.object(pd, "chat", fake):
                pd.main(argv)
            twins = [json.loads(x) for x in Path(out).read_text().splitlines()]
            by_id = {r["id"]: r for r in rows}
            answerable = [r for r in rows if r["meta"]["kind"] != "null"]
            has_null = {r["id"] for r in answerable if f"{r['id']}-null" in by_id}
            self.assertTrue(twins)
            self.assertEqual({t["meta"]["twin_of"] for t in twins} & has_null, set())
            for t in twins:
                src = by_id[t["meta"]["twin_of"]]
                self.assertEqual(t["id"], f"{src['id']}-twin")
                self.assertEqual(validate_row(t), [], t["id"])
                self.assertEqual(
                    (t["question"], t["date"], t["meta"]["layout"]),
                    (src["question"], src["date"], src["meta"]["layout"]),
                )
                self.assertIsNone(t["gold"]["answer"])
                self.assertIsNone(json.loads(t["prompt"][-1]["content"])["answer"])
                texts = {(h["id"], h["turn"]): h["text"] for h in t["hits"]}
                for s in src["meta"]["support"]:  # no supporting message and no reply to one
                    self.assertNotIn((s["id"], s["turn"]), texts)
                    self.assertNotIn((s["id"], s["turn"] + 1), texts)
                    self.assertFalse(any(s["words"].lower() in x.lower() for x in texts.values()))
                for d in src["meta"]["decoys"]:  # every decoy kept, with its words
                    self.assertIn(d["words"].lower(), texts[(d["id"], d["turn"])].lower())
                self.assertEqual(t["meta"]["decoys"], src["meta"]["decoys"])
            calls = fake.calls
            with mock.patch.object(pd, "chat", fake):
                pd.main(argv)  # a rerun resumes: no new judge call
            self.assertEqual(fake.calls, calls)

    def test_judge_refuses(self):
        plan = pd.make_plan(1, 0)
        sessions = [fake_session(pd.session_request(plan, s)) for s in range(len(plan["sessions"]))]
        turns = pd.bank_turns(plan, sessions)
        q = next(q for q in plan["questions"] if q["null_ok"])
        led = pd.Ledger(1.0, str(Path(tempfile.mkdtemp()) / "x.ledger.jsonl"))
        with mock.patch.object(pd, "chat", lambda *a, **k: json.dumps({"answers": True, "which": [3]})):
            row, why = pd.twin_row(led, plan, turns, q, q["template"], "ours", "pd-tr-1-0000-q00")
        self.assertIsNone(row)
        self.assertIn("null judge", why)
        q = next((q for q in plan["questions"] if not q["null_ok"]), None)
        if q is not None:
            self.assertEqual(
                pd.twin_row(led, plan, turns, q, q["template"], "ours", "x")[1], "no null twin for this question"
            )


PHRASES = (
    ["yesterday", "two days ago", "last weekend", "two weekends ago", "last week", "last month", "next month"]
    + ["last year"]
    + [f"last {d}" for d in pd.WEEKDAYS]
    + [f"{pd.NUMBER[n]} years ago" for n in range(2, 11)]
)


def phrase_of(words):
    return max((p for p in PHRASES if words.endswith(" " + p)), key=len)


class WorkLines(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.rows = Build._run(None, tmp, 10.0, FakeLLM(support_words(1, 4)), banks=4, n=48)
        cls.arm = [r for r in cls.rows if r["meta"]["layout"] == "arm"]

    def test_the_build_covers_every_kind_in_the_arm_layout(self):
        self.assertEqual({r["meta"]["kind"] for r in self.arm}, set(pd.MIX))
        self.assertTrue(any(r["meta"]["layout"] == "ours" for r in self.rows))

    def test_arm_rows_open_with_a_short_work_line(self):
        for r in self.arm:
            out = pd.add_work(r)
            work = out["gold"]["work"]
            self.assertEqual(list(out["gold"])[0], "work", r["id"])
            target = json.loads(out["prompt"][-1]["content"])
            self.assertEqual(list(target), ["work", "answer", "evidence"], r["id"])
            self.assertEqual(target["work"], work)
            self.assertTrue(0 < len(work.split()) <= pd.WORK_WORDS, work)
            self.assertEqual(validate_row(out), [], r["id"])
            self.assertEqual(pd.work_faults(out), [], r["id"])
            old = json.loads(r["prompt"][-1]["content"])
            self.assertEqual((target["answer"], target["evidence"]), (old["answer"], old["evidence"]))
            self.assertEqual(pd.add_work(out), out)  # a second pass changes nothing

    def test_ours_rows_are_unchanged(self):
        for r in self.rows:
            if r["meta"]["layout"] == "ours":
                self.assertEqual(pd.add_work(r), r)
                self.assertNotIn("work", r["gold"])

    def test_answerable_work_holds_the_answer_and_only_dates_from_the_support(self):
        for r in self.arm:
            meta, work = r["meta"], pd.work_line(r)
            refs = meta["support"] + meta["decoys"]
            days = {x["id"].split("_")[1] for x in refs}
            allowed = set(days)
            if meta["kind"] == "relative":
                s = meta["support"][0]
                got = pd.resolve(phrase_of(s["words"]), D(s["id"].split("_")[1]))
                allowed |= {str(got[k]) for k in ("day", "end") if k in got}
            self.assertLessEqual(set(re.findall(r"\d{4}-\d\d-\d\d", work)), allowed, work)
            if meta["kind"] == "null":
                self.assertFalse(any(keys_present(work, [g]) for g in meta["keys"]), work)
            else:
                self.assertTrue(keys_present(work, r["gold"]["keys"]), work)

    def test_null_rows_say_why(self):
        nulls = [r for r in self.arm if r["meta"]["kind"] == "null"]
        self.assertTrue(nulls)
        for r in nulls:
            work = pd.work_line(r)
            self.assertTrue(work.startswith("no hit "), work)
            self.assertIn(r["meta"]["about"], work)
            self.assertEqual(
                work.count(" is only a wish") + work.count("'s;") + work.endswith("'s"), len(r["meta"]["decoys"])
            )

    def test_a_gold_not_derivable_from_the_support_is_refused(self):
        for kind in ("relative", "list", "speaker", "derive"):
            r = next(x for x in self.arm if x["meta"]["kind"] == kind)
            bad = r | {"meta": r["meta"] | {"answers": r["meta"]["answers"] | {"iso": "1999-01-01"}, "keys": ["x"]}}
            with self.assertRaises(ValueError, msg=kind):
                pd.work_line(bad)

    def test_work_faults(self):
        r = pd.add_work(self.arm[0])
        ours = next(x for x in self.rows if x["meta"]["layout"] == "ours")
        self.assertEqual(pd.work_faults(ours), [])
        target = json.loads(r["prompt"][-1]["content"])

        def with_target(row, obj, gold=None):
            content = json.dumps(obj)
            return (
                row
                | {"prompt": [*row["prompt"][:-1], {"role": "assistant", "content": content}]}
                | ({"gold": gold} if gold else {})
            )

        moved = {"answer": target["answer"], "work": target["work"], "evidence": target["evidence"]}
        self.assertIn("work is not the first key of the target and of the gold", pd.work_faults(with_target(r, moved)))
        other = with_target(r, target | {"work": "turn 1 of 2020-01-01"})
        self.assertIn("the target's work line is not the gold's", pd.work_faults(other))
        long = " ".join(["word"] * (pd.WORK_WORDS + 1))
        self.assertTrue(pd.work_faults(with_target(r, target | {"work": long}, r["gold"] | {"work": long})))
        on_ours = ours | {"gold": {"work": "x", **ours["gold"]}}
        self.assertEqual(pd.work_faults(on_ours), ["a work line on a row that is not in the arm's layout"])

    def test_the_pass_over_a_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "rows.jsonl", Path(tmp) / "rows.work.jsonl"
            src.write_text("".join(json.dumps(r) + "\n" for r in self.rows))
            with mock.patch("sys.stdout"):
                pd.main(["add-work", str(src), str(out)])
            got = [json.loads(x) for x in out.read_text().splitlines()]
            self.assertEqual([r["id"] for r in got], [r["id"] for r in self.rows])
            self.assertEqual(sum("work" in r["gold"] for r in got), len(self.arm))
            with self.assertRaises(SystemExit):
                pd.main(["add-work", str(src), str(src)])


if __name__ == "__main__":
    unittest.main()
