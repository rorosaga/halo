"""Tests for gen.picker_teacher: the trait and multihop plans, the teacher's work line checks, each keep check of a
teacher row (each test fails when its check is taken out), a whole build against a fake teacher (quotas, ledgers per
provider, caps, resume) and the run-1 audit.

Run from competition/data: python3 -m pytest -q tests
"""

import hashlib
import json
import re
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from gen import picker_dialog as pd  # noqa: E402
from gen import picker_teacher as pt  # noqa: E402
from picker.rows import validate_row  # noqa: E402
from test_picker_dialog import LOCOMO, fake_session  # noqa: E402

SEED = 11


def bank(seed=SEED, b=0):
    """A teacher bank written by the fake writer: (plan, turns, usable questions)."""
    plan = pt.make_teacher_plan(seed, b)
    sessions = [fake_session(pd.session_request(plan, s)) for s in range(len(plan["sessions"]))]
    lost = pd.leaked(plan, sessions, set())
    return plan, pd.bank_turns(plan, sessions), pd.usable(plan, lost)


class FakeLLM:
    """Stands in for gen.llm.chat: a writer, a teacher and check model that answer from the plan, and judges. Each
    `bend` hook may change what one of them says, to test the check that should catch it."""

    def __init__(self, seed=SEED, banks=4, **bend):
        self.plans = {}
        for b in range(banks):
            plan = pt.make_teacher_plan(seed, b)
            facts = {f["id"]: f for f in plan["facts"]}
            for q in plan["questions"]:
                self.plans[q["template"]] = (q, facts)
        self.bend = bend
        self.calls = Counter()

    def __call__(self, ledger, provider, model, messages, *, max_tokens, purpose="", **_):
        ledger.check()
        ledger.add(provider, model, {"prompt_tokens": 1000, "completion_tokens": 300}, 1.0, purpose)
        self.calls[purpose] += 1
        first = messages[0]["content"]
        if first in (pd.WRITE_PROMPT, pt.WRITE_PROMPT):
            return json.dumps({"messages": fake_session(json.loads(messages[1]["content"].split("\nYour last")[0]))})
        if first == pd.PARAPHRASE_PROMPT:
            return json.dumps({"questions": json.loads(messages[1]["content"])["questions"]})
        if first == pd.NULL_JUDGE_PROMPT:
            return json.dumps({"answers": self.bend.get("null_judge_finds", False), "which": []})
        if first.startswith('Your task is to label an answer to a question as "CORRECT"'):
            real = first.split("real question:", 1)[1]
            gold = re.search(r"Gold answer: (.*)\n\nGenerated answer: ", real, re.S)[1]
            answer = re.search(r"Generated answer: (.*)\n\nFirst, provide", real, re.S)[1]
            ok = self.bend.get("j", lambda gold, answer: gold == answer)(gold, answer)
            return json.dumps({"label": "CORRECT" if ok else "WRONG"})
        assert first == pd.PICKER_SYSTEM
        return json.dumps(self.answer(messages[1]["content"], model))

    def answer(self, user, model):
        work = pt.WORK_ASK in user
        user = user.split("\n\n" + pt.WORK_ASK)[0]
        question = re.search(r"^Question: (.*)$", user, re.M)[1]
        hits = json.loads(user.split("\nHits:\n", 1)[1])
        q, facts = self.plans[question]
        evidence = []
        for x in q["support"]:
            words = facts[x]["words"].lower()
            for h in hits:
                i = h["text"].lower().find(words)
                if i >= 0:
                    evidence.append({"id": h["id"], "turn": h["turn"], "quote": h["text"][i : i + len(words)]})
        answer = q["answers"]["anchored"] if evidence else None
        reply = {"answer": answer, "evidence": evidence if answer else []}
        if work:
            refs = "; ".join(f"turn {e['turn']} of {e['id'][3:13]}" for e in evidence)
            reply = {"work": (refs + " -> the answer") if evidence else "no hit says it", **reply}
        who = "checker" if model == pt.CHECKER[1] else "teacher"
        return self.bend.get(who, lambda q, hits, reply: reply)(q, hits, reply)


def run_row(q_pick, fake, null=False, plan_turns=None):
    plan, turns, qs = plan_turns or bank()
    q = next(x for x in qs if q_pick(x))
    with mock.patch.object(pd, "chat", fake):
        ledgers = pt.Ledgers(tempfile.mkdtemp() + "/t", 10, {})
        return pt.teacher_row(ledgers, pt.TEACHERS["hf"], plan, turns, q, q["template"], null)


def is_kind(kind, sub=None):
    return lambda q: q["kind"] == kind and (sub is None or q["sub"] == sub)


class Plan(unittest.TestCase):
    def test_run1_plans_unchanged(self):
        # make_plan's output before the extend hook was added (sha256 of these 24 plans, measured on that code)
        plans = [pd.make_plan(s, b, n) for s in (1, 3, 9001) for b in range(4) for n in ("train", "dev")]
        self.assertEqual(hashlib.sha256(json.dumps(plans).encode()).hexdigest()[:16], "a5ecd82d76ab9232")

    def test_new_kinds(self):
        for b in range(12):
            plan = pt.make_teacher_plan(SEED, b)
            facts = {f["id"]: f for f in plan["facts"]}
            new = [q for q in plan["questions"] if q["kind"] in pt.NEW_KINDS]
            kinds = Counter(q["kind"] for q in new)
            self.assertEqual(kinds["inference"], pt.TRAITS_PER_BANK * pt.QUESTIONS_PER_TRAIT)
            self.assertGreaterEqual(kinds["multihop"], 3)
            self.assertEqual(sum(q["null"] for q in new), pt.NULLS_PER_BANK)
            for q in new:
                sup, dec = [facts[x] for x in q["support"]], [facts[x] for x in q["decoys"]]
                self.assertTrue(all(f["speaker"] == q["about"] for f in sup))
                sessions = [f["session"] for f in sup + dec]
                if q["sub"] != "after":
                    self.assertEqual(len(set(sessions)), len(sessions), q["template"])
                if q["kind"] == "inference":
                    self.assertIn(len(sup), (2, 3))
                    self.assertEqual([f["speaker"] for f in dec], [pd._other(q["about"])])
                if q["sub"] == "after":
                    y, z = sup
                    (before,) = dec
                    self.assertLess(before["session"], y["session"])
                    self.assertLess(y["session"], z["session"])

    def test_new_facts_stay_apart(self):
        for b in range(30):
            plan = pt.make_teacher_plan(SEED, b)
            facts = plan["facts"]
            self.assertEqual(sum(q["kind"] not in pt.NEW_KINDS for q in plan["questions"]), pt.RUN1_PER_BANK)
            used = {x for q in plan["questions"] for x in q["support"] + q["decoys"]}
            self.assertEqual(used, {f["id"] for f in facts})  # run 1's facts of dropped questions are gone
            self.assertEqual(len({f["id"] for f in facts}), len(facts))
            for f in facts:
                self.assertIn("turn", f)
                for g in facts:
                    if f is not g and (f["id"][0] == "n" or g["id"][0] == "n"):
                        self.assertNotIn(f["key"].lower(), g["words"].lower(), (f, g))

    def test_trait_never_meets_its_clash(self):
        seen = 0
        for b in range(60):
            plan = pt.make_teacher_plan(SEED, b)
            facts = {f["id"]: f for f in plan["facts"]}
            for q in plan["questions"]:
                if q["kind"] == "inference":
                    clash = set(next(t for t in pt.TRAITS if t["name"] == q["sub"])["clash"])
                    seen += bool(clash)
                    mine = {f["key"] for f in facts.values() if f["speaker"] == q["about"]}
                    self.assertFalse(mine & clash, q["template"])
        self.assertGreater(seen, 0)

    def test_planned_words_are_clean(self):
        words = [w for t in pt.TRAITS for w, _ in t["support"]] + [i[0] for s in pt.MH_SETS for i in s["items"]]
        words += [c[k][0] for c in pt.CAUSES for k in ("event", "reason")] + [y[0] for y in pt.AFTER_Y]
        words += [z[0] for z in pt.AFTER_Z]
        for w in words:
            self.assertIsNone(pd.TIME_WORDS.search(w) or pd.CALENDAR.search(w), w)
            self.assertFalse(re.search(r"\d", w), w)

    def test_long_messages_asked(self):
        self.assertNotEqual(pt.WRITE_PROMPT, pd.WRITE_PROMPT)
        self.assertIn("over 250 characters", pt.WRITE_PROMPT)

    def test_long_messages_named(self):
        plan = pt.make_teacher_plan(SEED, 0)
        self.assertNotIn("long_messages", pd.session_request(plan, 0))  # run 1's requests are unchanged
        sizes = [pd.session_request(plan, s, pt.LONG_SHARE) for s in range(len(plan["sessions"]))]
        for req in sizes:
            self.assertEqual(len(req["long_messages"]), round(pt.LONG_SHARE * req["messages"]))
            self.assertTrue(all(1 <= m <= req["messages"] for m in req["long_messages"]))
        self.assertIn("long_messages", pt.WRITE_PROMPT)
        self.assertEqual(pt.TeacherBuild.long_share, pt.LONG_SHARE)

    def test_long_message_hit_is_cut_with_ellipsis(self):
        long = "So much happened. " * 8 + "I never learned to swim, honestly. " + "More small talk here. " * 8
        hit = pd.fact_window(long, "I never learned to swim")
        self.assertTrue(hit.startswith("…") and hit.endswith("…"))
        self.assertLessEqual(len(hit), 200)
        self.assertIn("I never learned to swim", hit)


class Rows(unittest.TestCase):
    def assert_kept(self, row, why):
        self.assertIsNone(why)
        self.assertEqual(validate_row(row), [])
        self.assertEqual(pd.work_faults(row), [])
        target = json.loads(row["prompt"][-1]["content"])
        self.assertEqual(list(target), ["work", "answer", "evidence"])
        self.assertEqual(row["prompt"][0]["content"], pd.PICKER_SYSTEM)
        self.assertNotIn(pt.WORK_ASK, row["prompt"][1]["content"])

    def test_each_kind_kept(self):
        for pick in (is_kind("inference"), is_kind("multihop", "cause"), is_kind("multihop", "after")):
            row, why = run_row(pick, FakeLLM())
            self.assert_kept(row, why)
            self.assertEqual(row["meta"]["work_by"], "teacher")
        row, why = run_row(lambda q: q["kind"] == "multihop" and q["sub"] in ("relax", "gifts", "injuries"), FakeLLM())
        self.assert_kept(row, why)
        row, why = run_row(is_kind("relative"), FakeLLM())
        self.assert_kept(row, why)
        self.assertEqual(row["meta"]["work_by"], "code")
        self.assertEqual(row["gold"]["work"], pd.work_line(row))

    def test_null_twin(self):
        fake = FakeLLM()
        row, why = run_row(lambda q: q["kind"] in pt.NEW_KINDS and q["null"], fake, null=True)
        self.assert_kept(row, why)
        self.assertIsNone(row["gold"]["answer"])
        self.assertEqual(fake.calls["dialog null judge"], 1)

    def test_null_twin_answered_is_dropped(self):
        def answers(q, hits, reply):
            return reply | {"answer": "Likely yes."}

        row, why = run_row(lambda q: q["kind"] in pt.NEW_KINDS and q["null"], FakeLLM(teacher=answers), null=True)
        self.assertIsNone(row)
        self.assertIn("answers a null twin", why)

    def test_null_judge_drops(self):
        row, why = run_row(
            lambda q: q["kind"] in pt.NEW_KINDS and q["null"], FakeLLM(null_judge_finds=True), null=True
        )
        self.assertIsNone(row)
        self.assertIn("null judge", why)

    def test_quote_not_verbatim(self):
        def bend(q, hits, reply):
            ev = [dict(reply["evidence"][0], quote=reply["evidence"][0]["quote"] + " indeed"), *reply["evidence"][1:]]
            return reply | {"evidence": ev}

        row, why = run_row(is_kind("inference"), FakeLLM(teacher=bend))
        self.assertIsNone(row)
        self.assertIn("word for word", why)

    def test_cites_outside_plan(self):
        def bend(q, hits, reply):
            cited = {(e["id"], e["turn"]) for e in reply["evidence"]}
            h = next(h for h in hits if (h["id"], h["turn"]) not in cited and "guess what" in h["text"])  # the decoy
            return reply | {
                "evidence": [*reply["evidence"], {"id": h["id"], "turn": h["turn"], "quote": "guess what"}]
            }

        row, why = run_row(is_kind("inference"), FakeLLM(teacher=bend))
        self.assertIsNone(row)
        self.assertIn("outside the plan", why)

    def test_inference_needs_two_planned_turns(self):
        def bend(q, hits, reply):
            ev = reply["evidence"][:1]
            work = f"turn {ev[0]['turn']} of {ev[0]['id'][3:13]} -> the answer"
            return reply | {"evidence": ev, "work": work}

        row, why = run_row(is_kind("inference"), FakeLLM(teacher=bend))
        self.assertIsNone(row)
        self.assertIn("planned turns", why)

    def test_multihop_needs_every_planned_turn(self):
        def bend(q, hits, reply):
            ev = reply["evidence"][:-1]
            work = f"turn {ev[0]['turn']} of {ev[0]['id'][3:13]} -> the answer"
            return reply | {"evidence": ev, "work": work}

        row, why = run_row(is_kind("multihop", "cause"), FakeLLM(teacher=bend))
        self.assertIsNone(row)
        self.assertIn("planned turns", why)

    def test_wrong_leaning(self):
        def flip(q, hits, reply):
            return reply | {"answer": "Likely not." if q["check"] == "yes" else "Yes, likely."}

        for leaning in ("yes", "no"):
            row, why = run_row(
                lambda q, w=leaning: q["kind"] == "inference" and q["check"] == w, FakeLLM(teacher=flip)
            )
            self.assertIsNone(row)
            self.assertIn("does not lean", why)

    def test_bad_work_line_drops(self):
        def bend(q, hits, reply):
            return reply | {"work": "turn 99 of 2001-01-01 -> the answer"}

        row, why = run_row(is_kind("multihop", "cause"), FakeLLM(teacher=bend))
        self.assertIsNone(row)
        self.assertIn("which is no hit", why)

    def test_missing_part_and_decoy_value(self):
        def drop_part(q, hits, reply):
            return reply | {"answer": "Something else entirely."}

        row, why = run_row(is_kind("multihop", "after"), FakeLLM(teacher=drop_part))
        self.assertIn("misses a planned key", why)

        def add_decoy(q, hits, reply):
            return reply | {"answer": reply["answer"] + " " + q["stale"][0].split("|")[0]}

        row, why = run_row(is_kind("multihop", "after"), FakeLLM(teacher=add_decoy))
        self.assertIn("decoy's value", why)

    def test_j_drops(self):
        row, why = run_row(is_kind("multihop", "cause"), FakeLLM(j=lambda gold, answer: False))
        self.assertIsNone(row)
        self.assertIn("J:", why)

    def test_check_model_drops(self):
        def other(q, hits, reply):
            return reply | {"answer": "Hard to say, maybe."}

        fake = FakeLLM(checker=other)
        row, why = run_row(is_kind("inference"), fake)
        self.assertIsNone(row)
        self.assertIn("check model disagrees", why)
        self.assertEqual(fake.calls["teacher J"], 2)
        row, why = run_row(is_kind("inference"), FakeLLM(checker=lambda q, hits, reply: reply | {"answer": None}))
        self.assertIn("check model answers null", why)

    def test_check_model_agreeing_in_its_own_words(self):
        def own(q, hits, reply):
            if isinstance(q["check"], list):
                return reply
            return reply | {"answer": {"yes": "Yes, likely.", "no": "Probably not."}[q["check"]]}

        row, why = run_row(is_kind("inference"), FakeLLM(checker=own))
        self.assert_kept(row, why)


class WorkLine(unittest.TestCase):
    def setUp(self):
        self.row, why = run_row(is_kind("inference"), FakeLLM())
        self.assertIsNone(why)

    def faults(self, work):
        row = json.loads(json.dumps(self.row))
        target = json.loads(row["prompt"][-1]["content"]) | {"work": work}
        row["prompt"][-1]["content"] = json.dumps(target)
        row["gold"]["work"] = work
        return pd.work_faults(row)

    def ref(self, i=0):
        e = self.row["gold"]["evidence"][i]
        return f"turn {e['turn']} of {e['id'][3:13]}"

    def test_good_line(self):
        self.assertEqual(self.faults(f"{self.ref()} and {self.ref(1)}: both say it -> likely"), [])

    def test_names_no_hit(self):
        self.assertTrue(any("which is no hit" in f for f in self.faults("turn 99 of 2001-01-01 -> yes")))

    def test_answered_row_names_a_hit(self):
        self.assertTrue(any("names no hit" in f for f in self.faults("both chats say so -> likely")))

    def test_dates_and_numbers_found(self):
        self.assertTrue(any("date 1999-02-03" in f for f in self.faults(f"{self.ref()} -> since 1999-02-03")))
        self.assertTrue(any("number 7" in f for f in self.faults(f"{self.ref()} -> 7 times")))
        today_year = self.row["date"][:4]
        self.assertEqual(self.faults(f"{self.ref()} -> still true in {today_year}"), [])

    def test_number_as_word(self):
        row = json.loads(json.dumps(self.row))
        row["question"] += " (two of them)"
        target = json.loads(row["prompt"][-1]["content"]) | {"work": f"{self.ref()} -> 2 of them"}
        row["prompt"][-1]["content"] = json.dumps(target)
        row["gold"]["work"] = target["work"]
        self.assertEqual(pd.work_faults(row), [])

    def test_name_outside_hits(self):
        names = " ".join(h["text"] for h in self.row["hits"]) + self.row["question"]
        stranger = next(n for n in pd.NAMES["train"] if n not in names)
        self.assertTrue(any(stranger in f for f in self.faults(f"{self.ref()}, {stranger} agrees -> likely")))

    def test_quoted_words_found(self):
        h = next(h for h in self.row["hits"] if len(h["text"].split()) > 4)
        said = " ".join(h["text"].split()[:3])
        self.assertEqual(self.faults(f"{self.ref()}: \"{said}\" and '{said}' -> likely"), [])
        self.assertTrue(any("in no hit" in f for f in self.faults(f'{self.ref()}: "she adores llamas" -> likely')))
        self.assertTrue(any("in no hit" in f for f in self.faults(f"{self.ref()}: 'she adores llamas' -> likely")))
        self.assertEqual(self.faults(f"{self.ref()}: {self.row['meta']['about']}'s dog -> likely"), [])

    def test_too_long(self):
        self.assertTrue(self.faults(self.ref() + " word" * 40))

    def test_code_lines_keep_run1_rules(self):
        row = json.loads(json.dumps(self.row))
        row["meta"]["work_by"] = "code"
        target = json.loads(row["prompt"][-1]["content"]) | {"work": "2023 - 7 = 2016"}
        row["prompt"][-1]["content"] = json.dumps(target)
        row["gold"]["work"] = target["work"]
        self.assertEqual(pd.work_faults(row), [])


class Build(unittest.TestCase):
    def _run(self, tmp, fake, budget=5.0, caps=(), n=20, banks=4):
        locomo = Path(tmp) / "locomo10.json"
        locomo.write_text(json.dumps(LOCOMO))
        out = str(Path(tmp) / "rows.jsonl")
        argv = ["build", "--banks", str(banks), "--n", str(n), "--seed", str(SEED), "--locomo", str(locomo)]
        argv += ["--out", out, "--ledger-stem", str(Path(tmp) / "pilot"), "--budget", str(budget)]
        for c in caps:
            argv += ["--cap", c]
        with mock.patch.object(pd, "chat", fake):
            pt.main(argv)
        return [json.loads(x) for x in Path(out).read_text().splitlines()] if Path(out).exists() else []

    def test_rows(self):
        fake = FakeLLM()
        with tempfile.TemporaryDirectory() as tmp:
            rows = self._run(tmp, fake)
            self.assertEqual(Counter(pt.TeacherBuild.bucket(None, r["meta"]["kind"]) for r in rows), pt.quotas(20))
            self.assertEqual(len({r["id"] for r in rows}), len(rows))
            for r in rows:
                self.assertEqual((validate_row(r), pd.work_faults(r)), ([], []), r["id"])
                self.assertEqual(r["meta"]["layout"], "arm")
                self.assertTrue(r["id"].startswith(f"pt-tr-{SEED}-"))
                if r["meta"]["kind"] == "null":
                    self.assertIn(r["meta"]["null_of"], pt.NEW_KINDS)
            files = sorted(p.name for p in Path(tmp).glob("*ledger*"))
            self.assertEqual(
                files, ["pilot.baseten.ledger.jsonl", "pilot.hf.ledger.jsonl", "pilot.openai.ledger.jsonl"]
            )
            calls = sum(fake.calls.values())
            again = self._run(tmp, fake)  # a rerun resumes: nothing new to write, ask or judge
            self.assertEqual(sum(fake.calls.values()), calls)
            self.assertEqual(again, rows)

    def test_provider_cap(self):
        fake = FakeLLM()
        with tempfile.TemporaryDirectory() as tmp:
            self._run(tmp, fake, caps=["openai=0.003"])
            spent = pd.prior_spend(str(Path(tmp) / "pilot.openai.ledger.jsonl"))
            self.assertLess(spent, 0.003 + 4 * 0.00086)  # at most one call a worker past the cap
            calls = sum(fake.calls.values())
            self._run(tmp, fake, caps=["openai=0.003"])  # the cap counts the earlier run's spend
            self.assertEqual(sum(fake.calls.values()), calls)

    def test_total_cap(self):
        fake = FakeLLM()
        with tempfile.TemporaryDirectory() as tmp:
            self._run(tmp, fake, budget=0.02, caps=["baseten=1", "hf=1", "openai=1"])
            spent = {p.name: pd.prior_spend(str(p)) for p in Path(tmp).glob("*.ledger.jsonl")}
            self.assertLess(sum(spent.values()), 0.02 + 4 * 0.00086)  # at most one call a worker past the cap

    def test_used_seed_refused(self):
        with self.assertRaises(SystemExit):
            pt.main(["build", "--banks", "1", "--n", "1", "--seed", "3", "--locomo", "x", "--out", "x"]
                    + ["--ledger-stem", "x", "--budget", "1"])  # fmt: skip

    def test_stem_without_ledger(self):
        with self.assertRaises(ValueError):
            pt.Ledgers("/tmp/x.ledger", 1, {})


class Audit(unittest.TestCase):
    def test_audit(self):
        fake = FakeLLM()
        with tempfile.TemporaryDirectory() as tmp:
            rows = Build()._run(tmp, fake)
            src = Path(tmp) / "run1.jsonl"
            src.write_text("".join(json.dumps(r) + "\n" for r in rows))
            out = str(Path(tmp) / "audit.jsonl")

            def wrong_on_relative(q, hits, reply):
                return reply | {"answer": "Some other day."} if q["kind"] == "relative" else reply

            fake = FakeLLM(teacher=wrong_on_relative)
            argv = ["audit", str(src), out, "--ledger-stem", str(Path(tmp) / "audit"), "--budget", "1"]
            with mock.patch.object(pd, "chat", fake):
                pt.main(argv)
            recs = {r["id"]: r for r in pd._read_jsonl(out)}
            self.assertEqual(set(recs), {r["id"] for r in rows})
            for r in rows:
                rec = recs[r["id"]]
                self.assertEqual(rec["agree"], r["meta"]["kind"] != "relative", rec)
            disagree = pd._read_jsonl(out + ".disagree.jsonl")
            self.assertEqual({d["id"] for d in disagree}, {r["id"] for r in rows if r["meta"]["kind"] == "relative"})
            self.assertTrue(all(d["how"] == "J" for d in disagree))
            self.assertEqual(src.read_text(), "".join(json.dumps(r) + "\n" for r in rows))  # never relabelled
            calls = sum(fake.calls.values())
            with mock.patch.object(pd, "chat", fake):
                pt.main(argv)  # a rerun skips the rows already audited
            self.assertEqual(sum(fake.calls.values()), calls)


if __name__ == "__main__":
    unittest.main()
