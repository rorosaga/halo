"""The date and counting Ask rows: gen.timeline_plan's answers against gen.timeline_check, which works every number out
again; the check against tampered answers; and gen.ask_timeline's chat rules, banks and rows on chats written here."""

import contextlib
import datetime as dt
import io
import json
import re
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gen import ask_timeline, timeline_plan  # noqa: E402
from gen.timeline_check import answer_faults, day_meant  # noqa: E402
from gen.timeline_plan import Plan, resolve_day  # noqa: E402

KINDS = {"between", "ago", "order", "on_day", "count", "sum", "null_one_of_two", "null_other"}
ASSISTANT = "That sounds like a good plan, and here is how I would go about it: " + "start small, keep it simple, " * 6


def chats_of(plan, skip=()):
    """Every planned chat of `plan`, one fact a message, with none of `skip`'s."""
    out = {}
    for s, session in enumerate(plan.sessions):
        facts = [plan.facts[f] for f in session["facts"] if f not in skip]
        if facts:
            person = [timeline_plan.cap(f["words"]) + ". Any advice?" for f in facts] + ["Thanks, that helps a lot."]
            out[f"{plan.id}/{s}"] = [m for p in person for m in (p, ASSISTANT)]
    return out


class PlanTest(unittest.TestCase):
    def test_every_number_of_every_answer_is_worked_out_again(self):
        kinds = set()
        for n in range(150):
            plan = Plan(1, n)
            for q in plan.questions:
                kinds.add(q["kind"])
                self.assertEqual(answer_faults(plan, q, q["answer"]), [], q["answer"])
        self.assertEqual(kinds, KINDS)

    def test_the_check_sees_any_one_changed_number_or_date(self):
        tried = 0
        for n in range(24):
            plan = Plan(1, n)
            for q in plan.questions:
                answer = q["answer"]
                for m in re.finditer(r"\d{4}-\d{2}-\d{2}|(?<![\d-])\d+(?![\d-])", answer):
                    if "-" in m[0]:
                        other = (dt.date.fromisoformat(m[0]) + dt.timedelta(days=1)).isoformat()
                    else:
                        other = str(int(m[0]) + 1)
                    changed = answer[: m.start()] + other + answer[m.end() :]
                    tried += 1
                    self.assertTrue(answer_faults(plan, q, changed), f"{answer!r} -> {changed!r}")
        self.assertGreater(tried, 900)

    def test_the_check_sees_a_wrong_count_word_and_swapped_items(self):
        for n in range(24):
            plan = Plan(1, n)
            q = next(q for q in plan.questions if q["kind"] == "count")
            word = re.search(r"That makes (\w+)", q["answer"])[1]
            changed = q["answer"].replace(f"That makes {word}", "That makes nine")
            self.assertTrue(answer_faults(plan, q, changed), changed)
            a, b = re.findall(r"\d{4}-\d{2}-\d{2}", q["answer"])[:2]
            names = [re.escape(d) for d in (a, b)]
            first = re.search(rf"^You (?:put together|[a-z]+) (.+?) \({names[0]}\)", q["answer"])[1]
            second = re.search(rf"{names[0]}\)(?:,| and) (?:and )?(.+?) \({names[1]}\)", q["answer"])[1]
            swapped = q["answer"].replace(first, "\0").replace(second, first).replace("\0", second)
            self.assertTrue(answer_faults(plan, q, swapped), swapped)

    def test_days_said_in_words(self):
        friday = dt.date(2023, 3, 3)
        for phrase, want in (
            ("today", "2023-03-03"),
            ("yesterday", "2023-03-02"),
            ("four days ago", "2023-02-27"),
            ("last Friday", "2023-02-24"),
            ("last Monday", "2023-02-27"),
            ("on February 20", "2023-02-20"),
            ("on December 30", "2022-12-30"),
        ):
            with self.subTest(phrase):
                self.assertEqual(day_meant(phrase, friday).isoformat(), want)
                self.assertEqual(resolve_day(phrase, friday).isoformat(), want)

    def test_a_plan_is_the_same_every_time_and_its_banks_differ(self):
        self.assertEqual(Plan(1, 5).questions, Plan(1, 5).questions)
        self.assertNotEqual(Plan(1, 5).questions, Plan(1, 11).questions)


class ChatTest(unittest.TestCase):
    FACT = {"id": "f00", "words": "I planted a lemon tree yesterday"}
    GOOD = ("I planted a lemon tree yesterday. How much water?", ASSISTANT, "Thanks, will do.", ASSISTANT)

    def faults(self, *messages, marks=()):
        return ask_timeline.chat_faults(list(messages), [self.FACT], marks)

    def test_keeps_a_good_chat(self):
        self.assertEqual(self.faults(*self.GOOD), [])

    def test_refuses_what_would_make_an_answer_wrong(self):
        lost, _, end, reply = self.GOOD
        cases = {
            "must contain exactly": ("I planted a lime tree. How much water?", ASSISTANT, end, reply),
            "'last week'": (lost, ASSISTANT, "I also went out last week.", reply),
            "further item": (lost + " And another one.", ASSISTANT, end, reply),
            "answer is too short": (lost, "Water it.", end, reply),
            "at least": (lost, ASSISTANT),
        }
        for want, messages in cases.items():
            with self.subTest(want):
                self.assertIn(want, "; ".join(self.faults(*messages)))
        self.assertIn(
            "'lemon'", "; ".join(self.faults(*self.GOOD[:2], "My lemon is fine.", reply, marks=[r"\blemon\b"]))
        )


class RowsTest(unittest.TestCase):
    def build(self, chats, banks=2):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        lines = [json.dumps({"key": k, "messages": m}) + "\n" for k, m in chats.items()]
        Path(tmp.name, "chats.jsonl").write_text("".join(lines))
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            ask_timeline.rows(Namespace(out=tmp.name, banks=banks))
        rows = [json.loads(x) for x in Path(tmp.name, "timeline_rows.jsonl").read_text().splitlines()]
        return rows, json.loads(printed.getvalue())

    def test_rows_play_the_loop_and_end_in_the_checked_answer(self):
        plans = [Plan(ask_timeline.SEED, n) for n in range(2)]
        rows, report = self.build(chats_of(plans[0]) | chats_of(plans[1]))
        answers = {q["qid"]: q for p in plans for q in p.questions}
        self.assertEqual(report["answers checked"], len(answers))
        last = {}
        for r in rows:
            self.assertEqual((r["data"], r["source"], r["task"]), ("timeline", "script", "ask_loop"))
            self.assertEqual([m["role"] for m in r["messages"]], ["system", "user", "assistant"])
            last[r["question_id"]] = r
        self.assertEqual(set(last), set(answers))
        for qid, r in last.items():
            reply = json.loads(r["messages"][-1]["content"])
            self.assertEqual(r["null"], answers[qid]["null"])
            self.assertEqual(bool(reply["gaps"]), r["null"])
            self.assertEqual(reply["confidence"] < 0.5, r["null"])
            for conversation in reply["used_conversations"]:  # cited only once the searches have shown it
                self.assertIn(conversation, r["messages"][1]["content"])

    def test_the_steps_of_a_trace_do_not_tell_an_answer_from_a_refusal(self):
        chats = {}
        for n in range(60):
            chats |= chats_of(Plan(ask_timeline.SEED, n))
        rows, _ = self.build(chats, banks=60)
        steps = {}
        for r in rows:
            steps.setdefault((r["trace_id"], r["null"]), []).append(r["step"])
        share = {}
        for null in (False, True):
            lengths = [len(v) for (_, is_null), v in steps.items() if is_null is null]
            self.assertEqual(set(lengths), {2, 3, 4})
            share[null] = [lengths.count(n) / len(lengths) for n in (2, 3, 4)]
        for answered, refused in zip(share[False], share[True], strict=True):
            self.assertLess(abs(answered - refused), 0.15, share)

    def test_every_refusal_has_searched_three_times(self):
        rows, _ = self.build(chats_of(Plan(ask_timeline.SEED, 0)) | chats_of(Plan(ask_timeline.SEED, 1)))
        for r in rows:
            reply = json.loads(r["messages"][-1]["content"])
            if r["null"] and "answer" in reply:
                self.assertGreaterEqual(len(set(re.findall(r"“[^”]+”", reply["answer"].split("searched for")[1]))), 3)

    def test_a_question_whose_fact_no_chat_holds_is_left_out(self):
        plan = Plan(ask_timeline.SEED, 0)
        gone = next(q for q in plan.questions if q["kind"] == "ago")
        rows, _ = self.build(chats_of(plan, skip=gone["support"]), banks=1)
        self.assertNotIn(gone["qid"], {r["question_id"] for r in rows})
        self.assertIn(gone["qid"].replace("-ago", "-sum"), {r["question_id"] for r in rows})

    def test_a_wrong_answer_stops_the_build(self):
        plan = Plan(ask_timeline.SEED, 0)
        real = ask_timeline.Plan

        def off_by_one(seed, number):
            p = real(seed, number)
            q = next(q for q in p.questions if q["kind"] == "sum")
            q["answer"] = re.sub(r"= (\$?)(\d+)", lambda m: f"= {m[1]}{int(m[2]) + 1}", q["answer"])
            return p

        ask_timeline.Plan = off_by_one
        self.addCleanup(setattr, ask_timeline, "Plan", real)
        with self.assertRaisesRegex(SystemExit, "the sum is"):
            self.build(chats_of(plan), banks=1)


if __name__ == "__main__":
    unittest.main()
