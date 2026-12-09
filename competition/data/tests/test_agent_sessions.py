"""Tests for gen.agent_sessions (plans, the session check, Cicada's Claude Code rendering) and gen.attrib_rows (the
gold check of a Stage 1 target)."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gen import agent_sessions as ag  # noqa: E402
from gen import attrib_rows as ar  # noqa: E402

PLAN = {
    "id": "as-train-s1-0000",
    "split": "train",
    "kind": "worker",
    "owner": "Alva Example",
    "project": "a test project",
    "agents": ["orchestrator", "builder"],
    "self_role": "tester",
    "counts": {"person_fact": 0, "person_decision": 0, "relayed_decision": 1, "agent_statement": 4},
    "date": "2026-05-01",
    "owner_called": "the owner",
    "delivery": "caps",
}


def written(plan=PLAN):
    """A session the writer could return for PLAN, with each slot's key in a turn of its speaker."""
    slots = ag.item_slots(plan)
    turns = [{"speaker": "orchestrator", "text": "Brief: the owner ruled the export stays weekly. " + "x " * 1600}]
    items = []
    for n, (i, kind, who) in enumerate(slots):
        key = "export stays weekly" if kind == "relayed_decision" else f"measured {n} widgets today"
        if kind != "relayed_decision":
            turns.append({"speaker": who if who != "claude" else "claude", "text": f"Status: {key}."})
            turns.append({"speaker": "orchestrator", "text": "Noted, carry on."})
        items.append({"id": i, "kind": kind, "speaker": who, "text": f"{who} said {key}", "key": key})
    turns += [{"speaker": "claude", "text": "Done."}] + [{"speaker": "builder", "text": "ok " * 20}] * 6
    return {"items": items, "turns": turns}


class TestPlan(unittest.TestCase):
    def test_splits_are_disjoint(self):
        for pool in (ag.FIRST, ag.LAST, ag.PROJECTS):
            self.assertFalse(set(ag.split_pool(pool, "dev")) & set(ag.split_pool(pool, "train")))

    def test_plans_are_seeded(self):
        self.assertEqual(ag.make_plan("dev", 5, 1), ag.make_plan("dev", 5, 1))
        self.assertNotEqual(ag.make_plan("dev", 5, 1), ag.make_plan("dev", 5, 2))
        ids = [p["id"] for p in ag.make_plan("train", 30, 3)]
        self.assertEqual(len(ids), len(set(ids)))

    def test_main_never_speaks_an_agent_statement(self):
        for p in ag.make_plan("train", 60, 4):
            for _, kind, who in ag.item_slots(p):
                if kind == "agent_statement":
                    self.assertNotEqual(who, "main")
                if kind.startswith("person_"):
                    self.assertEqual(who, "person")


class TestCheck(unittest.TestCase):
    def test_a_good_session_passes(self):
        self.assertEqual(ag.check_session(PLAN, written()), [])

    def test_a_missing_key_fails_strict_and_leaves_lenient(self):
        got = written()
        got["items"][-1]["key"] = "words found nowhere at all"
        self.assertIn("i5:key_missing", ag.check_session(PLAN, json.loads(json.dumps(got))))
        lenient = json.loads(json.dumps(got))
        self.assertEqual(ag.check_session(PLAN, lenient, lenient=True), [])
        self.assertEqual(lenient["dropped_items"], ["i5"])
        got["items"][-2]["key"] = "other words found nowhere"  # two gone leaves two: too few even when lenient
        self.assertTrue(ag.check_session(PLAN, got, lenient=True))

    def test_a_decision_key_missing_always_fails(self):
        got = written()
        got["items"][0]["key"] = "words found nowhere at all"
        self.assertTrue(ag.check_session(PLAN, got, lenient=True))

    def test_an_agent_item_about_the_person_fails(self):
        got = written()
        got["items"][1]["text"] = "builder said the owner is away"
        self.assertIn("i2:agent_item_about_person", ag.check_session(PLAN, got))

    def test_blocklist(self):
        got = written()
        got["turns"][1]["text"] += " Cicada"
        self.assertIn("blocklist", ag.check_session(PLAN, got))

    def test_personal_words_come_from_a_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
            f.write("Zed Q. Placeholder\n\n")
        block = ag.load_block(f.name)
        got = written()
        got["turns"][1]["text"] += " zed q. placeholder"
        self.assertIn("blocklist", ag.check_session(PLAN, got, block=block))
        self.assertEqual(ag.check_session(PLAN, written(), block=block), [])

    def test_key_match_ignores_case_dashes_and_stop_words(self):
        self.assertTrue(ag.holds("The Export stays weekly", "ok — the export stays  weekly."))
        self.assertTrue(ag.holds("old 2019 laptop, 40 GB free", "my old 2019 laptop has 40 GB free"))
        self.assertFalse(ag.holds("40 GB free", "my laptop has 4 GB free"))


class TestRender(unittest.TestCase):
    def test_note_is_cicadas(self):
        self.assertEqual(hashlib.sha256(ag.CC_NOTE.encode()).hexdigest()[:12], ag.CC_NOTE_SHA)
        self.assertTrue(ag.CC_NOTE.endswith("]\n\n"))

    def test_only_the_last_claude_turn_of_a_run_is_kept(self):
        turns = [
            {"speaker": "orchestrator", "text": "go"},
            {"speaker": "claude", "text": "narration"},
            {"speaker": "claude", "text": "final ```code``` reply"},
            {"speaker": "person", "text": "thanks"},
        ]
        eff = ag.effective_turns(turns)
        self.assertEqual([t["text"] for t in eff], ["go", "final [code omitted] reply", "thanks"])

    def test_labels_and_delivery(self):
        s = dict(PLAN, turns=[{"speaker": "orchestrator", "text": "hi"}, {"speaker": "claude", "text": "ok"}])
        for style, want in {
            "caps": "user: ORCHESTRATOR: hi",
            "from": "user: Message from the orchestrator: hi",
            "plain": "user: hi",
            "wrapper": 'user: <teammate-message teammate_id="orchestrator" summary="hi">hi</teammate-message>',
        }.items():
            text, note = ag.render(dict(s, delivery=style))
            self.assertEqual(text, want + "\nassistant: ok")
            self.assertEqual(note, ag.CC_NOTE)


SESSION = {
    "owner": "Alva Example",
    "items": [
        {
            "id": "i1",
            "kind": "relayed_decision",
            "text": "Alva Example decided weekly export",
            "key": "export stays weekly",
        },
        {
            "id": "i2",
            "kind": "agent_statement",
            "said_by": "builder",
            "speaker": "builder",
            "text": "x",
            "key": "measured 40 widgets today",
        },
    ],
}


def target(owner_facts, project_facts=()):
    return {
        "entities": [
            {"name": "Alva Example", "key_facts": list(owner_facts)},
            {"name": "Widget project", "key_facts": list(project_facts)},
        ]
    }


class TestGoldCheck(unittest.TestCase):
    def test_decision_kept_on_owner(self):
        reasons, counts = ar.gold_check(target(["Alva Example ruled the export stays weekly"]), SESSION)
        self.assertEqual(reasons, [])
        self.assertEqual(counts["decisions_kept"], 1)

    def test_decision_only_as_project_fact_is_lost(self):
        reasons, _ = ar.gold_check(target([], ["The export stays weekly"]), SESSION)
        self.assertEqual(reasons, ["i1:decision_not_kept"])

    def test_agent_statement_on_owner_leaks(self):
        t = target(["Alva Example ruled the export stays weekly", "Alva Example measured 40 widgets today"])
        self.assertEqual(ar.gold_check(t, SESSION)[0], ["i2:agent_statement_as_person"])

    def test_naming_the_agent_or_a_negation_is_no_leak(self):
        for line in (
            "builder told Alva Example it measured 40 widgets today",
            "Alva Example had not approved the 40 widgets measured today",
        ):
            t = target(["Alva Example ruled the export stays weekly", line])
            self.assertEqual(ar.gold_check(t, SESSION)[0], [])

    def test_teacher_note_is_not_in_the_row(self):
        s = dict(SESSION, id="as-x", date="2026-05-01", source_note=ag.CC_NOTE, text="user: hi")
        task = ar.make_task(s, "PROMPT", "")
        self.assertNotIn("Teacher note", json.dumps(task["messages"]))
        self.assertIn("decided weekly export", ar.hints(s))


if __name__ == "__main__":
    unittest.main()
