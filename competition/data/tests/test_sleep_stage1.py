"""Tests for gen.sleep_stage1 and gen.sleep_sources: chunks, the schema check, quotes, fused entities, dates."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gen import sleep_sources as ss  # noqa: E402
from gen import sleep_stage1 as s1  # noqa: E402

CLASSES = ["evergreen", "durable", "active", "volatile"]
SCHEMA = {
    "type": "object",
    "properties": {
        "entities": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "type": {"type": "string", "enum": ["person", "company", "project", "tool"]},
                    "aliases": {"type": "array", "items": {"type": "string"}},
                    "key_facts": {"type": "array", "items": {"type": "string"}},
                    "history_entries": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"date": {"type": "string"}, "event": {"type": "string"}},
                            "required": ["date", "event"],
                        },
                    },
                    "confidence": {"type": "number"},
                },
                "required": ["name", "type"],
            },
        },
        "relationships": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"fact_class": {"type": "string", "enum": CLASSES}},
                "required": ["source", "target", "label", "fact_class"],
            },
        },
        "values": {"type": "array", "items": {"type": "object", "required": ["entity", "attribute", "value"]}},
    },
    "required": ["entities", "relationships"],
}
CHUNK = "## User\nI joined Acme Corp as a designer yesterday. My manager is Lena Fox.\n"


def good_output():
    return {
        "entities": [
            {
                "name": "Acme Corp",
                "type": "company",
                "key_facts": ["Hired the user as a designer"],
                "history_entries": [{"date": "2026-03-03", "event": "The user joined as a designer."}],
                "confidence": 0.8,
            },
            {"name": "Lena Fox", "type": "person", "key_facts": []},
        ],
        "relationships": [
            {
                "source": "Sam",
                "target": "Acme Corp",
                "label": "works at",
                "evidence_quote": "I joined Acme Corp as a designer yesterday.",
                "fact_class": "durable",
            },
            {
                "source": "Sam",
                "target": "Lena Fox",
                "label": "reports to",
                "evidence_quote": "My boss is Lena",
                "fact_class": "durable",
            },
        ],
        "values": [{"entity": "Sam", "attribute": "job title", "value": "designer", "fact_class": "durable"}],
    }


class ChunkTests(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        self.assertEqual(s1.split_text("abc"), [(0, 3)])

    def test_cicada_spans_without_newline(self):
        # Cicada's own example: a 23,200-character text gives a third chunk that repeats the tail.
        self.assertEqual(s1.split_text("y" * 23200), [(0, 12000), (11500, 23200), (23000, 23200)])

    def test_cut_after_newline_in_last_200(self):
        text = "a" * 11900 + "\n" + "b" * 5000
        self.assertEqual(s1.split_text(text)[0], (0, 11901))
        text = "a" * 11700 + "\n" + "b" * 5000  # newline outside the last 200: cut at 12,000
        self.assertEqual(s1.split_text(text)[0], (0, 12000))

    def test_pick_chunk_is_stable_and_skips_repeated_tail(self):
        conv = {"id": "x1", "text": "y" * 23200}
        self.assertEqual(s1.pick_chunk(conv), s1.pick_chunk(conv))
        for i in range(40):
            self.assertNotEqual(s1.pick_chunk({"id": f"x{i}", "text": "y" * 23200})[0], 2)


class NotesTests(unittest.TestCase):
    def test_date_note_cases(self):
        self.assertIn("so it took place today.]", s1.date_note("2026-01-01", "2026-01-01"))
        self.assertIn("1 days before today.]", s1.date_note("2026-01-01", "2026-01-02"))
        self.assertNotIn("older", s1.date_note("2026-01-01", "2026-04-01"))  # 90 days
        self.assertIn("as of January 2026, never as current.]", s1.date_note("2026-01-01", "2026-04-02"))
        self.assertIn("ahead of this computer's clock", s1.date_note("2026-01-03", "2026-01-01"))
        self.assertTrue(s1.date_note("2026-01-01", "2026-01-01").endswith("]\n\n"))

    def test_today_never_before_the_chat(self):
        for i in range(50):
            self.assertGreaterEqual(s1.today_for(f"c{i}", "2025-05-05"), "2025-05-05")

    def test_system_owner_block(self):
        block = (FIX / "stage1-system-owner-block.txt").read_text()
        self.assertEqual(s1.system_message("P\n", block, "Sam Example"), "P\n" + block)
        got = s1.system_message("P\n", block, "Ana Ruiz")
        self.assertNotIn("Sam Example", got)
        self.assertIn('named exactly "Ana Ruiz"', got)
        self.assertEqual(s1.system_message("P\n", block, None), "P\n")


FIX = Path(__file__).resolve().parent / "fixtures" / "stage1"


class CicadaBytesTests(unittest.TestCase):
    """The user message matches Cicada's captured bytes (format-check, Cicada dev 230c13114, owner 'Sam Example')."""

    def test_recent_chat(self):
        turns = [
            ("user", "I moved the alpha-project kickoff to Friday. Bob Example is joining as the reviewer."),
            ("assistant", "Noted. Do you want a checklist for Friday?\n\n- agenda\n- who takes notes"),
            ("user", "Yes. Also I started using TypeScript for the dashboard."),
        ]
        msgs = s1.build_messages("S", s1.date_note("2026-12-01", "2026-12-08"), "", ss.render_turns(turns))
        self.assertEqual(msgs[1]["content"], (FIX / "stage1-user-recent.txt").read_text())

    def test_two_people(self):
        turns = [
            ("Sam Example", "Are you still coming to the pottery class on Saturday?"),
            ("Bob Example", "Yes. I signed up for the whole term."),
        ]
        text, note = ss.two_person(turns, "Sam Example")
        msgs = s1.build_messages("S", s1.date_note("2026-11-20", "2026-12-08"), note, text)
        self.assertEqual(msgs[1]["content"], (FIX / "stage1-user-two-people.txt").read_text())

    def test_old_chat_two_chunks(self):
        note = s1.date_note("2026-03-14", "2026-12-08")
        raw1 = (FIX / "stage1-user-old-chunk1.txt").read_text()
        raw2 = (FIX / "stage1-user-old-chunk2.txt").read_text()
        body1, body2 = raw1[len(note) :], raw2[len(note) :]
        transcript = body1 + body2[500:]
        self.assertEqual(len(transcript), 15336)
        spans = s1.split_text(transcript)
        self.assertEqual(spans, [(0, 11817), (11317, 15336)])
        for (a, b), raw in zip(spans, (raw1, raw2), strict=True):
            self.assertEqual(s1.build_messages("S", note, "", transcript[a:b])[1]["content"], raw)


class SchemaTests(unittest.TestCase):
    def test_good_output_passes(self):
        self.assertEqual(s1.validate(good_output(), SCHEMA), [])

    def test_bad_enum_missing_key_wrong_type(self):
        out = good_output()
        out["entities"][0]["type"] = "organisation"
        del out["relationships"][0]["fact_class"]
        out["entities"][0]["confidence"] = "high"
        errs = s1.validate(out, SCHEMA)
        self.assertEqual(len(errs), 3)

    def test_bool_is_not_a_number(self):
        self.assertTrue(s1.validate(True, {"type": "number"}))

    def test_missing_top_level_key(self):
        self.assertIn("$: missing relationships", s1.validate({"entities": []}, SCHEMA))

    def test_stage1_files_checked_by_sha(self):
        with tempfile.TemporaryDirectory() as d:
            for name in s1.STAGE1_SHA:
                Path(d, name).write_text("{}")
            with self.assertRaises(ValueError):
                s1.load_stage1(d)


class QuoteTests(unittest.TestCase):
    def test_unfound_quote_dropped_found_kept(self):
        out, dropped = s1.drop_unfound_quotes(good_output(), CHUNK)
        self.assertEqual(dropped, ["My boss is Lena"])
        self.assertIn("evidence_quote", out["relationships"][0])
        self.assertNotIn("evidence_quote", out["relationships"][1])
        self.assertEqual(len(out["relationships"]), 2)  # the relationship stays, as an inference

    def test_input_not_changed(self):
        orig = good_output()
        s1.drop_unfound_quotes(orig, CHUNK)
        self.assertEqual(orig, good_output())

    def test_long_quote_dropped_even_if_found(self):
        chunk = "a" * 300
        out = {"entities": [], "relationships": [], "values": [{"evidence_quote": "a" * 241}]}
        _, dropped = s1.drop_unfound_quotes(out, chunk)
        self.assertEqual(len(dropped), 1)

    def test_reading_status_needs_its_quote(self):
        out = {
            "entities": [{"name": "Dune", "type": "concept", "reading_status": {"status": "reading", "quote": "nope"}}]
        }
        got, dropped = s1.drop_unfound_quotes(out, CHUNK)
        self.assertNotIn("reading_status", got["entities"][0])
        self.assertEqual(dropped, ["nope"])


class FusedTests(unittest.TestCase):
    def test_same_name_person_and_company(self):
        out = {"entities": [{"name": "Nova", "type": "person"}, {"name": "nova ", "type": "company"}]}
        self.assertEqual(s1.fused_entities(out), ["nova"])

    def test_alias_counts(self):
        out = {
            "entities": [
                {"name": "Lena Fox", "type": "person", "aliases": ["Fox"]},
                {"name": "Fox", "type": "company"},
            ]
        }
        self.assertEqual(s1.fused_entities(out), ["fox"])

    def test_person_with_company_suffix(self):
        self.assertEqual(
            s1.fused_entities({"entities": [{"name": "Lena Fox GmbH", "type": "person"}]}), ["lena fox gmbh"]
        )

    def test_clean_output(self):
        self.assertEqual(s1.fused_entities(good_output()), [])


class DateTests(unittest.TestCase):
    def test_dates_found(self):
        for text in [
            "on 2026-06-16",
            "Date: Tue, 16 Jun 2026 08:35",
            "see you June 3rd",
            "it was yesterday",
            "two weeks ago we met",
            "next Friday works",
            "el 3 de mayo",
            "in March 2025",
            "12/05/2024",
        ]:
            self.assertTrue(s1.has_date(text), text)

    def test_no_date(self):
        for text in ["I may go", "march on", "the day is long", "version 2.1.3", "today we code"]:
            self.assertFalse(s1.has_date(text), text)

    def test_dated_counts(self):
        out = good_output()
        out["values"].append({"entity": "Trip", "attribute": "trip date", "value": "2026-04"})
        out["entities"][1]["history_entries"] = [{"date": "spring", "event": "x"}]
        self.assertEqual(s1.dated_counts(out), (1, 1))


class JudgeTests(unittest.TestCase):
    def test_keep(self):
        target, reasons, st, dropped = s1.judge(good_output(), CHUNK, SCHEMA)
        self.assertEqual(reasons, [])
        self.assertEqual(st["entities"], 2)
        self.assertEqual(st["quotes"], 1)
        self.assertEqual(st["quotes_dropped"], 1)
        self.assertTrue(st["chunk_has_date"])

    def test_date_in_chunk_needs_a_dated_item(self):
        out = good_output()
        out["entities"][0]["history_entries"] = []
        self.assertEqual(s1.judge(out, CHUNK, SCHEMA)[1], ["no_dated_item"])
        # no date in the chunk: nothing dated is needed
        self.assertEqual(s1.judge(out, CHUNK.replace(" yesterday", ""), SCHEMA)[1], [])

    def test_null_optional_fields_stripped_required_kept(self):
        out = good_output()
        out["entities"][0]["ask_person"] = None
        out["relationships"][0]["evidence_quote"] = None
        target, reasons, st, _ = s1.judge(out, CHUNK, SCHEMA)
        self.assertEqual(reasons, [])
        self.assertEqual(st["nulls_stripped"], 2)
        self.assertNotIn("ask_person", target["entities"][0])
        out["entities"][0]["name"] = None  # required: stays, and the schema refuses it
        self.assertEqual(s1.judge(out, CHUNK, SCHEMA)[1], ["schema"])

    def test_relationship_starts_ends_stripped_unless_listed(self):
        out = good_output()
        out["relationships"][0].update(starts="2026-03-03", ends="2026-09-01", at="Acme Corp")
        target, reasons, st, _ = s1.judge(out, CHUNK, SCHEMA)
        self.assertEqual((reasons, st["rel_times_stripped"]), ([], 2))
        self.assertNotIn("starts", target["relationships"][0])
        self.assertEqual(target["relationships"][0]["at"], "Acme Corp")
        listed = json.loads(json.dumps(SCHEMA))
        listed["properties"]["relationships"]["items"]["properties"]["starts"] = {"type": "string"}
        self.assertIn("starts", s1.judge(out, CHUNK, listed)[0]["relationships"][0])

    def test_schema_and_fused_reasons(self):
        self.assertEqual(s1.judge({"entities": []}, CHUNK, SCHEMA)[1], ["schema"])
        out = good_output()
        out["entities"].append({"name": "Lena Fox", "type": "company"})
        self.assertIn("fused_entity", s1.judge(out, CHUNK, SCHEMA)[1])
        self.assertEqual(s1.judge([], CHUNK, SCHEMA)[1], ["not_object"])


class SourceTests(unittest.TestCase):
    def test_exclusion_by_id_chunk_id_and_sha(self):
        ids, shas = {"hc-1"}, {hashlib.sha256(b"secret").hexdigest()}
        self.assertTrue(ss.excluded("hc-1", "x", ids, shas))
        self.assertTrue(ss.excluded("hc-1-c2", "x", ids, shas))
        self.assertTrue(ss.excluded("hc-9", "secret", ids, shas))
        self.assertFalse(ss.excluded("hc-10", "x", ids, shas))

    def test_export_reads_whole_chats_only(self):
        rows = [
            {
                "id": "a",
                "mode": "whole",
                "source_type": "ai_chat",
                "date": "2026-01-01",
                "owner": "O",
                "content": "User: t",
                "style": "plain",
            },
            {
                "id": "a-c1",
                "mode": "chunk",
                "source_type": "ai_chat",
                "date": "2026-01-01",
                "owner": "O",
                "content": "t",
            },
            {
                "id": "w",
                "mode": "whole",
                "source_type": "web_page",
                "date": "2026-01-01",
                "owner": "O",
                "content": "t",
            },
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
            f.write("".join(json.dumps(r) + "\n" for r in rows))
        ai, human = ss.from_export(f.name, set(), set())
        self.assertEqual([c["id"] for c in ai], ["a"])
        self.assertEqual(ai[0]["kind"], "ai_chat/plain")
        self.assertEqual(ai[0]["text"], "user: t")
        self.assertEqual(human, [])

    def test_two_person_needs_owner_and_one_other(self):
        self.assertIsNone(ss.two_person([("A", "x"), ("B", "y"), ("C", "z")], "A"))
        self.assertIsNone(ss.two_person([("B", "y"), ("C", "z")], "A"))
        text, note = ss.two_person([("A", "x "), ("Ana Núñez", "y")], "A")
        self.assertEqual(text, "user: x\nspeaker:ana-nunez: y")
        self.assertIn("messages from Ana Núñez, someone else", note)

    def test_ai_turns_every_style(self):
        want = [("user", "hi\n\nthere"), ("assistant", "ok"), ("assistant", "42 km")]
        md = "## User\nhi\n\nthere\n\n## Assistant\nok\n\n## Tool result (maps)\n42 km"
        plain = "User: hi\n\nthere\n\nAssistant: ok\n\nTool result (maps): 42 km"
        bracket = "[user]\nhi\n\nthere\n\n[assistant]\nok\n\n[tool:maps]\n42 km"
        js = json.dumps(
            [
                {"role": "user", "content": "hi\n\nthere"},
                {"role": "assistant", "content": "ok"},
                {"role": "tool", "name": "maps", "content": "42 km"},
            ]
        )
        for style, text in [("markdown", md), ("plain", plain), ("bracket", bracket), ("json", js)]:
            self.assertEqual(ss.ai_turns(text, style), want, style)

    def test_human_turns_styles(self):
        names = ["Ana Ruiz", "Bo Li"]
        wa = "11/01/2026, 07:25 - Bo Li: hi\nsecond line\n11/01/2026, 07:26 - Ana Ruiz: yo"
        slack = "Bo Li  Thu 27 Mar, 20:33\nhi\nsecond line\n\nAna Ruiz  Thu 27 Mar, 20:35\nyo"
        plain = "Bo Li: hi\nsecond line\nAna Ruiz: yo"
        js = json.dumps(
            {
                "name": "t",
                "messages": [
                    {"date": "x", "from": "Bo Li", "text": "hi\nsecond line"},
                    {"date": "x", "from": "Ana Ruiz", "text": "yo"},
                ],
            }
        )
        for style, text in [("whatsapp", wa), ("slack", slack), ("plain_named", plain), ("json_export", js)]:
            got = [(n, t.strip()) for n, t in ss.human_turns(text, style, names)]
            self.assertEqual(got, [("Bo Li", "hi\nsecond line"), ("Ana Ruiz", "yo")], style)

    def test_lme(self):
        self.assertEqual(ss.lme_date("2023/05/20 (Sat) 02:21"), "2023-05-20")
        text = ss.render_lme([{"role": "user", "content": "q "}, {"role": "assistant", "content": "a\n\nb"}])
        self.assertEqual(text, "user: q\nassistant: a\n\nb")

    def test_lme_heldout_haystack_banned(self):
        data = [
            {
                "question_id": "t1",
                "answer_session_ids": ["s1"],
                "haystack_session_ids": ["s1", "s2", "s3"],
                "haystack_dates": ["2023/05/20 (Sat) 02:21"] * 3,
                "haystack_sessions": [[{"role": "user", "content": "x"}]] * 3,
            },
            {
                "question_id": "h1",
                "answer_session_ids": ["s9"],
                "haystack_session_ids": ["s2", "s9"],
                "haystack_dates": ["2023/05/20 (Sat) 02:21"] * 2,
                "haystack_sessions": [[{"role": "user", "content": "y"}]] * 2,
            },
        ]
        with tempfile.TemporaryDirectory() as d:
            Path(d, "lme.json").write_text(json.dumps(data))
            Path(d, "split.json").write_text(json.dumps({"train": ["t1"], "heldout": ["h1"]}))
            evidence, filler, banned = ss.from_lme(str(Path(d, "lme.json")), str(Path(d, "split.json")))
        self.assertEqual([c["id"] for c in evidence], ["lme-s1"])
        self.assertEqual([c["id"] for c in filler], ["lme-s3"])
        self.assertEqual(banned, 2)


if __name__ == "__main__":
    unittest.main()
