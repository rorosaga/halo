"""Tests for the Ask-loop data: gen.ask_sim (the tool simulator), gen.ask_loop (the loop driver), gen.ask_script
(script-built trajectories), gen.ask_teacher's keep rule and rows, and gen.lme_split.

Cicada's own output is in tests/fixtures/ask_cicada (Cicada dev 230c13114, 8 Dec 2026, made-up or public text): the
tool results and user messages are rebuilt here byte for byte.

Run from competition/data: python3 -m pytest -q tests
"""

import hashlib
import json
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gen import ask_loop, ask_script, ask_sim, ask_teacher, lme_split  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "ask_cicada"
SHARE = Path(__file__).resolve().parents[1] / "gen" / "cicada_share"
BLOCK = re.compile(r'<result n="(\d+)" tool="([^"]+)" args=("(?:[^"\\]|\\.)*")>\n(.*?)\n</result>', re.S)


def fixture_bank():
    doc = json.loads((FIX / "episodes.json").read_text())
    eps = [
        ask_sim.Episode(
            e["id"], e["date"], e["title"], [ask_sim.Turn(k, who, text, day) for k, who, text, day in e["turns"]]
        )
        for e in doc["episodes"]
    ]
    return ask_sim.Bank(eps)


def parse_user(text):
    """(question, today, [(tool, args, text)]) from a loop user message."""
    today = re.match(r"Today is (\d{4}-\d{2}-\d{2}) ", text).group(1)
    question = re.search(r"\n\nMessage: (.*)\n", text).group(1)
    results = [(m.group(2), json.loads(json.loads(m.group(3))), m.group(4)) for m in BLOCK.finditer(text)]
    return question, today, results


class SharedFiles(unittest.TestCase):
    def test_prompt_shas_match_the_rule(self):
        want = {
            "ask-loop-system-prompt.txt": "9b755084d4cf",
            "ask-loop-tool-schemas.json": "5c33f317bfa2",
            "ask-single-prompt-system.txt": "e92b3067799e",
        }
        for name, prefix in want.items():
            self.assertEqual(hashlib.sha256((SHARE / name).read_bytes()).hexdigest()[:12], prefix, name)

    def test_single_system_is_sent_without_its_newline(self):
        self.assertEqual(ask_loop.SINGLE_SYSTEM + "\n", (SHARE / "ask-single-prompt-system.txt").read_text())


class ToolResults(unittest.TestCase):
    """Cicada's real cicada_sources and search results on a public bank, as the loop shows them."""

    def test_calls_rebuild_byte_for_byte(self):
        bank = fixture_bank()
        names = sorted(p.name[: -len(".json")] for p in (FIX / "calls").glob("*.json"))
        self.assertGreaterEqual(len(names), 10)
        for name in names:
            j = json.loads((FIX / "calls" / f"{name}.json").read_text())
            real = (FIX / "calls" / f"{name}.loop.txt").read_text()
            mine = ask_loop.result_block(1, j["tool"], j["args"], ask_loop.clip(bank.run(j["tool"], j["args"])))
            self.assertEqual(mine, real, name)

    def test_search_line_layout(self):
        out = ask_sim.format_search([("ep_2026-11-02_001", 3, "2026-11-02", "import", "person", "hello")])
        self.assertEqual(
            out,
            "1 turn(s), best first.\n- ep_2026-11-02_001 · turn 3 · 2026-11-02 · import · person: hello\n"
            + ask_sim.HINT,
        )

    def test_excerpt_is_at_most_200_characters(self):
        long = " ".join(f"word{i}" for i in range(400)) + " needle " + " ".join(f"tail{i}" for i in range(100))
        ex = ask_sim.excerpt(long, "needle")
        self.assertLessEqual(len(ex), 200)
        self.assertIn("needle", ex)
        self.assertTrue(ex.startswith("…") and ex.endswith("…"))
        self.assertEqual(ask_sim.excerpt("short text", "x"), "short text")

    def test_search_filters_and_misses(self):
        bank = fixture_bank()
        self.assertEqual(bank.run("cicada_search_conversations", {"query": "zzqx"}), ask_sim.NO_HITS)
        self.assertEqual(
            bank.run("cicada_search_conversations", {"query": "weathering", "since": "2030-01-01"}),
            ask_sim.NO_HITS_FILTERED,
        )
        out = bank.run("cicada_search_conversations", {"query": "weathering", "speaker": "agent", "limit": 2})
        self.assertTrue(out.startswith("2 turn(s), best first."))
        self.assertNotIn(" · person: ", out)

    def test_page_tools_say_no_pages(self):
        bank = fixture_bank()
        self.assertEqual(bank.run("cicada_recall", {"query": "x"}), ask_sim.NO_PAGES)
        self.assertEqual(bank.run("cicada_ask", {"query": "x"}), ask_sim.NO_ASK)
        self.assertIn("no pages yet", bank.run("cicada_recall_detail", {"entity_id": "x"}))


class LoopMessages(unittest.TestCase):
    """The loop's user messages, rebuilt from their parts, equal Cicada's raw ones."""

    def rebuild(self, name, stop=None):
        raw = (FIX / name).read_text()
        question, today, results = parse_user(raw)
        return raw, ask_loop.user_message(question, today, results, stop)

    def test_calls_spent(self):
        raw, mine = self.rebuild("ask-loop-user-calls-spent.txt", ask_loop.WHY_CALLS.format(n=10))
        self.assertEqual(mine, raw)

    def test_last_step(self):
        raw, mine = self.rebuild("ask-loop-user-last-step.txt", ask_loop.WHY_STEPS)
        self.assertEqual(mine, raw)

    def test_time_up(self):
        raw, mine = self.rebuild("ask-loop-user-time-up.txt", ask_loop.WHY_TIME)
        self.assertEqual(mine, raw)

    def test_retry_is_appended(self):
        raw = (FIX / "ask-loop-user-retry.txt").read_text()
        question, today, results = parse_user(raw)
        self.assertEqual(ask_loop.user_message(question, today, results) + "\n\n" + ask_loop.RETRY, raw)

    def test_clip_marker(self):
        raw = (FIX / "ask-loop-result-over-6000.txt").read_text()
        text = BLOCK.search(raw).group(4)
        self.assertTrue(text.endswith("\n[... 4,127 more characters]"))
        body = text[: text.rindex("\n[... ")]
        pad = " " * (6000 - len(body))  # the clip strips trailing space before its marker
        self.assertEqual(ask_loop.clip(body + pad + "x" * (10127 - 6000)), text)

    def test_example_trajectory_layout(self):
        ex = json.loads((SHARE / "ask-loop-example-trajectory.json").read_text())
        for step in ex["steps"]:
            question, today, results = parse_user(step["user"])
            self.assertEqual(ask_loop.user_message(question, today, results), step["user"])


class Loop(unittest.TestCase):
    def tools(self, tool, args):
        return f"result of {tool}"

    def test_limits_and_stop_lines(self):
        calls = json.dumps(
            {"calls": [{"tool": "cicada_search_conversations", "args": {"query": f"q{i}"}} for i in range(4)]}
        )
        seen = []

        def model(messages):
            seen.append(messages[1]["content"])
            return calls

        trace = ask_loop.run_loop("q?", "2026-12-08", model, self.tools)
        self.assertEqual(trace["status"], "no_answer")
        self.assertEqual(trace["tool_calls"], 10)  # 3 + 3 + 3 + 1, the 4th of each reply dropped
        self.assertTrue(seen[-1].endswith(ask_loop.NO_MORE.format(why=ask_loop.WHY_CALLS.format(n=10))))

    def test_last_step_and_answer(self):
        replies = iter(
            [json.dumps({"calls": [{"tool": "cicada_recall", "args": {"query": "x"}}]})] * 5
            + [
                json.dumps(
                    {"answer": "A", "confidence": 0.5, "used_entities": [], "used_conversations": [], "gaps": []}
                )
            ]
        )
        users = []

        def model(messages):
            users.append(messages[1]["content"])
            return next(replies)

        trace = ask_loop.run_loop("q?", "2026-12-08", model, self.tools)
        self.assertEqual(trace["status"], "answer")
        self.assertTrue(users[-1].endswith(ask_loop.NO_MORE.format(why=ask_loop.WHY_STEPS)))

    def test_retry_then_fallback(self):
        users = []

        def model(messages):
            self.assertEqual(len(messages), 2)
            users.append(messages[1]["content"])
            return "not json"

        trace = ask_loop.run_loop("q?", "2026-12-08", model, self.tools)
        self.assertEqual(trace["status"], "fallback")
        self.assertEqual(users[1], users[0] + "\n\n" + ask_loop.RETRY)

    def test_mixed_runs_calls_and_drops_answer(self):
        mixed = json.dumps({"calls": [{"tool": "cicada_ask", "args": {"query": "x"}}], "answer": "guess"})
        final = json.dumps(
            {"answer": "B", "confidence": 0.5, "used_entities": [], "used_conversations": [], "gaps": []}
        )
        replies = iter([mixed, final])
        trace = ask_loop.run_loop("q?", "2026-12-08", lambda m: next(replies), self.tools)
        self.assertEqual((trace["mixed"], trace["tool_calls"], trace["answer"]["answer"]), (1, 1, "B"))

    def test_parse(self):
        self.assertEqual(ask_loop.parse_reply('{"answer": null}')[1], "bad")
        self.assertEqual(ask_loop.parse_reply('```json\n{"answer": "x"}\n```')[1], "answer")
        self.assertFalse(ask_loop.strict_one_object('```json\n{"answer": "x"}\n```'))
        self.assertFalse(ask_loop.strict_one_object('{"answer": "x"} {"answer": "y"}'))
        self.assertTrue(ask_loop.strict_one_object(' {"calls": []} '))


def toy_question(null=False):
    turns = [
        ask_sim.Turn(1, "person", "what should we name the boat"),
        ask_sim.Turn(2, "agent", "some ideas for the boat name: Heron, Kestrel"),
        ask_sim.Turn(3, "person", "I decided the sailboat is called Kestrel, final answer"),
    ]
    other = [ask_sim.Turn(1, "person", "the garden needs water and the boat trailer needs tyres")]
    if null:
        turns = turns[:2]
    eps = [
        ask_sim.Episode("ep_2026-11-02_001", "2026-11-02", "Naming the boat", turns),
        ask_sim.Episode("ep_2026-11-05_001", "2026-11-05", "Chat · 2026-11-05", other),
    ]
    return {
        "qid": "toy-null" if null else "toy",
        "source": "dialog",
        "bank_id": "toy",
        "question": "what is my boat called?",
        "today": "2026-12-07",
        "answer": None if null else "Kestrel",
        "gold_text": "Kestrel",
        "null": null,
        "kind": "plain",
        "evidence": [] if null else [("ep_2026-11-02_001", 3)],
        "names": [],
        "bank": ask_sim.Bank(eps),
    }


class Script(unittest.TestCase):
    def test_answerable(self):
        q = toy_question()
        trace, _ = ask_script.build(q)
        self.assertIsNotNone(trace)
        self.assertEqual(trace["answer"]["answer"], "Kestrel")
        self.assertEqual(trace["answer"]["used_conversations"], ["ep_2026-11-02_001"])
        self.assertEqual(ask_teacher.faults(trace, "right"), [])
        tools = [t for t, _, _ in trace["results"]]
        self.assertIn("cicada_sources", tools)

    def test_null_searches_at_least_three_times_and_opens_one(self):
        q = toy_question(null=True)
        trace, _ = ask_script.build(q)
        self.assertIsNotNone(trace)
        self.assertGreaterEqual(len(set(ask_teacher.searches(trace))), 3)
        self.assertGreaterEqual(ask_teacher.opened(trace), 1)
        self.assertEqual(ask_teacher.faults(trace, "correct_refusal"), [])

    def test_queries_are_distinct(self):
        qs = ask_script.queries(toy_question())
        self.assertEqual(len(qs), len(set(qs)))
        self.assertIn("boat called", qs)


KAYAK = "which colour did I paint the old wooden kayak paddle for the boat last summer?"


def null_traces(n=48, question=KAYAK):
    """Script-built null traces for `n` question ids on the toy bank (their shapes and sentences differ by id)."""
    out = []
    for i in range(n):
        q = toy_question(null=True) | {"qid": f"toy-null-{i}", "question": question}
        trace, _ = ask_script.build(q)
        if trace is not None:
            out.append((q, trace))
    return out


def mention_claims(answer):
    """The quoted words of a "doesn't mention" sentence ([] for other sentences)."""
    quoted = re.findall(r"\u201c([^\u201d]+)\u201d", answer)
    return quoted if re.search(r"mention|nothing about|talks about", answer) else []


class ScriptRefusals(unittest.TestCase):
    def test_no_false_doesnt_mention_claim(self):
        traces = null_traces()
        claims = 0
        for _, trace in traces:
            seen = " ".join(text for _, _, text in trace["results"]).lower()
            for word in mention_claims(trace["answer"]["answer"]):
                claims += 1
                self.assertIsNone(re.search(r"\b" + re.escape(word.lower()), seen), trace["answer"]["answer"])
        self.assertGreater(claims, 0)  # the toy question has words the bank lacks, so some sentences name them

    def test_a_word_in_the_results_is_never_named_as_absent(self):
        q = toy_question(null=True) | {"question": KAYAK}
        for i in range(60):
            qi = q | {"qid": f"toy-null-{i}"}
            text = ask_script.refusal_text(
                qi, ["kayak paddle", "colour"], ["- ep_x · turn 1 · the kayak paddle, colour"]
            )
            self.assertFalse({"kayak", "paddle", "colour", "paint"} & set(mention_claims(text)), text)
        self.assertEqual(ask_script.absent_topic(q, ["she painted it"]), ["colour", "wooden"])
        self.assertEqual(ask_script.absent_topic(q, ["paint the colour and the wooden kayak, a paddle; summer"]), [])

    def test_searched_sentences_claim_no_absence(self):
        for t in ask_script.SEARCHED:
            self.assertIsNone(re.search(r"mention|nothing about|talks about", t), t)
        self.assertEqual(len(ask_script.REFUSALS), 14)

    def test_search_count_before_a_refusal_varies(self):
        traces = null_traces()
        counts = [len(set(ask_teacher.searches(t))) for _, t in traces]
        self.assertEqual(set(counts), {3, 4, 5, 6})
        self.assertLess(max(counts.count(k) for k in set(counts)) / len(counts), 0.5)
        for q, t in traces:
            self.assertEqual(ask_teacher.faults(t, "correct_refusal"), [])
            self.assertLessEqual(t["model_calls"], ask_loop.LIMITS.model_calls)
            self.assertEqual(len(set(ask_teacher.searches(t))), sum(ask_script.null_shape(q, 99)[0]))

    def test_answers_speak_to_the_person(self):
        q = {"source": "lme", "kind": "temporal-reasoning", "answer": "I started taking ukulele lessons with Rachel."}
        self.assertEqual(ask_script.answer_text(q), "You started taking ukulele lessons with Rachel.")
        self.assertEqual(ask_script.answer_text(q | {"answer": "under my bed"}), "under your bed")
        mine = q | {"kind": "single-session-assistant", "answer": "I suggested 'Heron'."}
        self.assertEqual(ask_script.answer_text(mine), "I suggested 'Heron'.")
        self.assertEqual(ask_script.second_person("First, I'm in. Then my turn."), "First, you're in. Then your turn.")


class Keep(unittest.TestCase):
    def trace(self, answer, results=(), steps=None):
        steps = steps or [{"user": "u", "reply": json.dumps(answer), "how": "answer"}]
        return {
            "status": "answer",
            "answer": answer,
            "steps": steps,
            "results": list(results),
            "result_steps": [1] * len(results),
            "mixed": 0,
            "bad": 0,
        }

    def test_unshown_id_and_page_id(self):
        a = {"answer": "x", "used_entities": [], "used_conversations": ["ep_2026-01-01_001"]}
        self.assertIn("cites_unshown", ask_teacher.faults(self.trace(a), "right"))
        b = {"answer": "x", "used_entities": ["kestrel"], "used_conversations": []}
        self.assertIn("cites_unshown", ask_teacher.faults(self.trace(b), "right"))

    def test_early_refusal(self):
        a = {"answer": "The memory does not hold it.", "used_entities": [], "used_conversations": []}
        res = [("cicada_search_conversations", {"query": "a"}, "x")] * 3
        self.assertIn("early_refusal", ask_teacher.faults(self.trace(a, res), "correct_refusal"))

    def test_fenced_reply_is_not_kept(self):
        a = {"answer": "x", "used_entities": [], "used_conversations": []}
        steps = [{"user": "u", "reply": "```json\n" + json.dumps(a) + "\n```", "how": "answer"}]
        self.assertIn("not_one_object", ask_teacher.faults(self.trace(a, steps=steps), "right"))

    def test_weight(self):
        r1 = ("cicada_search_conversations", {"query": "a"}, "0 turn(s)")
        r2 = ("cicada_search_conversations", {"query": "b"}, "- ep_2026-11-02_001 · turn 3 · 2026-11-02 · import · x")
        t = {"results": [r1, r2], "result_steps": [1, 2]}
        self.assertEqual(ask_teacher.weight(t, [("ep_2026-11-02_001", 3)]), 2)
        t = {"results": [r2, r1], "result_steps": [1, 2]}
        self.assertEqual(ask_teacher.weight(t, [("ep_2026-11-02_001", 3)]), 1)

    def test_loop_rows_canonical(self):
        q = toy_question()
        trace, _ = ask_script.build(q)
        rec = ask_teacher.record(q, trace, "script", "right", None)
        rows = ask_teacher.loop_rows(rec)
        self.assertEqual(len(rows), trace["model_calls"])
        for r in rows:
            self.assertEqual([m["role"] for m in r["messages"]], ["system", "user", "assistant"])
            self.assertEqual(r["messages"][0]["content"], ask_loop.LOOP_SYSTEM)
            self.assertTrue(ask_loop.strict_one_object(r["messages"][2]["content"]))
        single = ask_teacher.single_row(rec, q | {"owner": None, "friend": None})
        self.assertTrue(single["messages"][1]["content"].startswith("QUESTION:\nwhat is my boat called?\n\n"))
        self.assertIn(ask_loop.OTHER_HEADER, single["messages"][1]["content"])


class Rows(unittest.TestCase):
    def test_a_trace_with_a_long_row_is_dropped_whole(self):
        short = {"messages": [{"role": "user", "content": "x"}]}
        long = {"messages": [{"role": "user", "content": "x" * (ask_teacher.MAX_ROW_CHARS + 1)}]}
        self.assertFalse(ask_teacher.too_long([short, short]))
        self.assertTrue(ask_teacher.too_long([short, long]))

    def test_drop_list(self):
        import tempfile  # noqa: PLC0415

        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "drop.json"
            p.write_text(json.dumps({"leak_question_ids": ["a", "b_abs"], "false_refusal_trace_ids": ["script-c"]}))
            self.assertEqual(ask_teacher.drop_list(p), {"a", "b_abs"})
            p.write_text(json.dumps(["x"]))
            self.assertEqual(ask_teacher.drop_list(p), {"x"})
        self.assertEqual(ask_teacher.drop_list(None), set())


class Split(unittest.TestCase):
    def test_seeded_split(self):
        ids = [f"q{i:03d}" for i in range(500)]
        train, held = lme_split.split(ids)
        self.assertEqual((len(train), len(held)), (400, 100))
        self.assertFalse(set(train) & set(held))
        self.assertEqual(lme_split.split(list(reversed(ids))), (train, held))


if __name__ == "__main__":
    unittest.main()
