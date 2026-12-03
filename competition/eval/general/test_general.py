"""Hand-made cases for every IFEval-lite checker, the strict/loose grading, the tool-call grader and the prep helpers.
Run: python3 -m unittest discover -s general -p 'test_*.py'"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import ifeval_lite as ife  # noqa: E402
import prep_halo_sets as prep  # noqa: E402
import toolcall_check as tc  # noqa: E402

# (instruction id, kwargs, passing response, failing response)
CHECKER_CASES = [
    ("punctuation:no_comma", {}, "No commas here.", "One, two."),
    ("length_constraints:number_words", {"num_words": 3, "relation": "at least"}, "one two three", "one two"),
    ("length_constraints:number_words", {"num_words": 3, "relation": "less than"}, "one two", "one two three"),
    (
        "length_constraints:number_sentences",
        {"num_sentences": 2, "relation": "less than"},
        "Dr. Smith arrived at 3.5 p.m. today.",
        "First. Second. Third.",
    ),
    (
        "length_constraints:number_sentences",
        {"num_sentences": 3, "relation": "at least"},
        "One. Two? Three!",
        "One. Two.",
    ),
    (
        "length_constraints:number_paragraphs",
        {"num_paragraphs": 2},
        "First part.\n***\nSecond part.",
        "First part.\n***\n***\nSecond part.",
    ),
    (
        "length_constraints:nth_paragraph_first_word",
        {"num_paragraphs": 2, "nth_paragraph": 2, "first_word": "then"},
        'Intro here.\n\n"Then, the end.',
        "Intro here.\n\nAfter that, the end.",
    ),
    ("detectable_format:number_bullet_lists", {"num_bullets": 2}, "* apple\n- pear", "* apple\n* pear\n* fig"),
    ("detectable_format:title", {}, "<<My Poem>>\nRoses.", "<< >>\nRoses."),
    ("detectable_format:json_format", {}, '```json\n{"a": 1}\n```', '{"a": 1'),
    ("detectable_format:number_highlighted_sections", {"num_highlights": 2}, "*one* and **two**", "*one* and * *"),
    ("detectable_format:constrained_response", {}, "Sure. My answer is maybe.", "My answer is perhaps."),
    (
        "detectable_format:multiple_sections",
        {"section_spliter": "Section", "num_sections": 2},
        "Section 1\nfoo\nSection 2\nbar",
        "Section 1\nfoo",
    ),
    ("change_case:english_lowercase", {}, "all lower case here.", "Not all lower."),
    ("change_case:english_capital", {}, "ALL CAPS, 100%.", "ALL CAPS but one."),
    (
        "change_case:capital_word_frequency",
        {"capital_frequency": 2, "capital_relation": "at least"},
        "The NASA and ESA teams.",
        "Only NASA here.",
    ),
    (
        "change_case:capital_word_frequency",
        {"capital_frequency": 2, "capital_relation": "less than"},
        "Only NASA here.",
        "The NASA and ESA teams.",
    ),
    (
        "startend:end_checker",
        {"end_phrase": "Any other questions?"},
        'Done. any other questions?"',
        "Any other questions? Bye.",
    ),
    ("startend:quotation", {}, '  "Quoted reply."  ', '"Half quoted.'),
    ("keywords:existence", {"keywords": ["moon", "tide"]}, "The Moon pulls the TIDE.", "The moon pulls water."),
    ("keywords:frequency", {"keyword": "cat", "frequency": 2, "relation": "at least"}, "Cat and cat.", "One cat."),
    ("keywords:frequency", {"keyword": "cat", "frequency": 2, "relation": "less than"}, "One cat.", "Cat and cat."),
    ("keywords:forbidden_words", {"forbidden_words": ["red", "blue"]}, "A reddish sky.", "A Red sky."),
    ("keywords:letter_frequency", {"letter": "z", "let_frequency": 2, "let_relation": "at least"}, "Zig zag", "Zig"),
    ("keywords:letter_frequency", {"letter": "z", "let_frequency": 2, "let_relation": "less than"}, "Zig", "Zig zag"),
    ("detectable_content:postscript", {"postscript_marker": "P.S."}, "Hi.\n\nP.S. see you", "Hi.\nPS see you"),
    ("detectable_content:postscript", {"postscript_marker": "P.P.S"}, "Hi.\np.p.s. later", "Hi.\nP.S. later"),
    (
        "detectable_content:number_placeholders",
        {"num_placeholders": 2},
        "Dear [name], at [address].",
        "Dear [name], at address.",
    ),
    ("combination:repeat_prompt", {"prompt_to_repeat": "Say hi."}, "say hi. Hi!", "Hi! Say hi."),
    ("combination:two_responses", {}, "Answer A.\n******\nAnswer B.", "Same.\n******\nSame."),
]


class CheckerTest(unittest.TestCase):
    def test_every_checker_has_a_case(self):
        self.assertEqual({c[0] for c in CHECKER_CASES}, set(ife.CHECKERS))

    def test_pass_and_fail(self):
        for instruction_id, kwargs, good, bad in CHECKER_CASES:
            with self.subTest(instruction_id, kwargs=kwargs):
                self.assertTrue(ife.CHECKERS[instruction_id](good, **kwargs), good)
                self.assertFalse(ife.CHECKERS[instruction_id](bad, **kwargs), bad)

    def test_unknown_relation_raises(self):
        with self.assertRaises(ValueError):
            ife.number_words("a b", num_words=1, relation="at most")

    def test_sentence_splitter_protects_abbreviations(self):
        self.assertEqual(
            ife.split_into_sentences("Mr. Lee paid $3.50 at e.g. U.S.A. stores. Then left."),
            ["Mr. Lee paid $3.50 at e.g. U.S.A. stores.", "Then left."],
        )


def _row(ids, kwargs, key=1, prompt="p"):
    return {"key": key, "prompt": prompt, "instruction_id_list": ids, "kwargs": kwargs}


class GradeTest(unittest.TestCase):
    def test_loose_forgives_a_preamble_and_asterisks(self):
        row = _row(["startend:quotation", "detectable_format:title"], [{}, {}])
        graded = ife.grade(row, 'Sure! Here it is:\n"<<Title>> body"')
        self.assertEqual(graded["strict"], [False, True])
        self.assertEqual(graded["loose"], [True, True])
        self.assertFalse(graded["prompt_strict"])
        self.assertTrue(graded["prompt_loose"])

    def test_empty_response_follows_nothing(self):
        graded = ife.grade(_row(["punctuation:no_comma"], [{}]), None)
        self.assertEqual((graded["strict"], graded["loose"]), ([False], [False]))

    def test_none_kwargs_are_dropped(self):
        row = _row(["detectable_content:number_placeholders"], [{"num_placeholders": 1, "relation": None}])
        self.assertTrue(ife.grade(row, "[x]")["prompt_strict"])

    def test_aggregate(self):
        graded = [
            ife.grade(_row(["punctuation:no_comma"], [{}]), "ok"),
            ife.grade(_row(["punctuation:no_comma", "startend:quotation"], [{}, {}]), "a, b"),
        ]
        agg = ife.aggregate(graded)
        self.assertEqual((agg["prompt_strict"], agg["instruction_strict"]), (0.5, 1 / 3))

    def test_load_rows_counts_skipped_and_rejects_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rows.jsonl"
            rows = [
                _row(["punctuation:no_comma"], [{}], key=1),
                _row(["language:response_language"], [{"language": "fr"}], key=2),
            ]
            path.write_text("".join(json.dumps(r) + "\n" for r in rows))
            loaded = ife.load_rows(path)
            self.assertEqual([ife.is_gradable(r) for r in loaded], [True, False])
            path.write_text(json.dumps(_row(["made:up"], [{}])) + "\n")
            with self.assertRaises(ValueError):
                ife.load_rows(path)
            path.write_text(json.dumps(_row(["punctuation:no_comma"], [])) + "\n")
            with self.assertRaises(ValueError):
                ife.load_rows(path)


def _call(name, arguments):
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"id": "c1", "type": "function", "function": {"name": name, "arguments": raw}}


CASES = {c["id"]: c for c in tc.CASES}


class ToolCallTest(unittest.TestCase):
    def test_case_set_is_well_formed(self):
        self.assertGreaterEqual(len(tc.CASES), 40)
        self.assertEqual(len(CASES), len(tc.CASES))
        for case in tc.CASES:
            with self.subTest(case["id"]):
                self.assertTrue(1 <= len(case["tools"]) <= 4)
                tc.build_request(case)
                expected = case["expected"]
                if expected:
                    self.assertIn(expected["name"], case["tools"])
                    params = tc.TOOLS[expected["name"]]["function"]["parameters"]
                    self.assertLessEqual(set(params["required"]), set(expected["arguments"]))
                    self.assertLessEqual(set(expected["arguments"]), set(params["properties"]))

    def test_correct_call_with_folded_strings_and_numeric_equality(self):
        case = CASES["currency_basic"]
        graded = tc.grade(
            case, [_call("convert_currency", {"amount": 250.0, "from_currency": " usd", "to_currency": "EUR"})]
        )
        self.assertEqual((graded["correct"], graded["parseable"]), (True, True))

    def test_alternatives_accept_any_listed_value(self):
        call = _call("convert_units", {"value": 42, "from_unit": "Kilometers", "to_unit": "mi"})
        self.assertTrue(tc.grade(CASES["units_basic"], [call])["correct"])

    def test_wrong_value_wrong_name_missing_and_undeclared(self):
        case = CASES["timer_label"]
        for calls, reason in [
            ([_call("set_timer", {"minutes": 8, "label": "eggs"})], "minutes=8"),
            ([_call("play_music", {"query": "eggs"})], "wrong function play_music"),
            ([_call("set_timer", {"minutes": 7})], "missing label"),
            ([_call("set_timer", {"minutes": 7, "label": "eggs", "sound": "bell"})], "undeclared arguments ['sound']"),
            ([_call("set_timer", {"minutes": "7", "label": "eggs"})], "minutes='7'"),
            ([_call("set_timer", {"minutes": 7, "label": "eggs"})] * 2, "more than one call"),
            ([], "no call"),
        ]:
            with self.subTest(reason):
                graded = tc.grade(case, calls)
                self.assertFalse(graded["correct"])
                self.assertEqual(graded["reason"], reason)

    def test_unparseable_arguments(self):
        graded = tc.grade(CASES["timer_basic"], [_call("set_timer", '{"minutes": 12')])
        self.assertEqual(
            (graded["correct"], graded["parseable"], graded["reason"]), (False, False, "unparseable call")
        )

    def test_no_call_expected(self):
        case = CASES["none_math"]
        self.assertTrue(tc.grade(case, [])["correct"])
        graded = tc.grade(case, [_call("get_weather", {"city": "Paris"})])
        self.assertEqual((graded["correct"], graded["reason"]), (False, "called a tool"))

    def test_trailing_punctuation_is_folded(self):
        self.assertTrue(tc.values_match("water the plants", "Water the plants."))
        self.assertFalse(tc.values_match("water the plants", "water the plant"))

    def test_bool_is_not_a_number(self):
        self.assertFalse(tc.values_match(1, True))
        self.assertTrue(tc.values_match(True, True))

    def test_aggregate_parseable_rate_over_call_cases(self):
        graded = [
            tc.grade(CASES["timer_basic"], [_call("set_timer", {"minutes": 12})]),
            tc.grade(CASES["stock_basic"], []),
            tc.grade(CASES["none_math"], []),
        ]
        agg = tc.aggregate(graded)
        self.assertEqual((agg["accuracy"], agg["parseable_rate"], agg["no_call_accuracy"]), (2 / 3, 0.5, 1.0))


class PrepTest(unittest.TestCase):
    def test_final_number(self):
        self.assertEqual(prep.final_number("2 + 2 = 4\n#### 1,234"), "1234")
        with self.assertRaises(ValueError):
            prep.final_number("no marker 4")

    def test_mmlu_pro_row(self):
        row = {
            "question_id": 7,
            "question": "q",
            "options": ["a", "b", "c"],
            "answer": "C",
            "answer_index": 2,
            "category": "law",
        }
        self.assertEqual(
            prep.mmlu_pro_row(row),
            {"id": "mmlu-pro-7", "question": "q", "choices": ["a", "b", "c"], "answer": "C", "category": "law"},
        )
        with self.assertRaises(ValueError):
            prep.mmlu_pro_row({**row, "answer": "B"})


if __name__ == "__main__":
    unittest.main()
