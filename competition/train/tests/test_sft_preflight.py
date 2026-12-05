"""sft_preflight.py's check of evidence-picker rows before they join an SFT run."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sft_preflight import PICKER_PROMPT, PICKER_SYSTEM, picker_errors  # noqa: E402

HITS = [
    {"id": "ep_a", "turn": 3, "date": "2026-09-01", "source": "claude", "speaker": "person",
     "text": "We moved the reunion to Lisbon, it is on 12 March now."},
    {"id": "ep_c", "turn": 1, "date": "2026-07-01", "source": "slack", "speaker": "person",
     "text": "The reunion will be in Madrid on 2 March."},
]  # fmt: skip


def row(system=PICKER_PROMPT, cite=("ep_a", 3, "moved the reunion to Lisbon, it is on 12 March"), roles=True):
    target = json.dumps(
        {"answer": "Lisbon, on 12 March.", "evidence": [dict(zip(("id", "turn", "quote"), cite, strict=True))]}
    )
    messages = [{"role": "user", "content": "q"}, {"role": "assistant", "content": target}]
    return {
        "id": "pk-1",
        "question": "Where is the reunion?",
        "hits": HITS,
        "gold": {"answer": "The reunion is in Lisbon on 12 March.", "keys": ["Lisbon", "12 March|March 12"],
                 "acceptable": [{"id": "ep_a", "turn": 3}], "planted": [], "current": None, "stale_keys": []},
        "kinds": ["answerable"],
        "prompt": ([{"role": "system", "content": system}] if roles else []) + messages,
    }  # fmt: skip


class PickerRowTests(unittest.TestCase):
    def test_a_row_under_the_frozen_prompt_whose_target_scores_one_passes(self):
        self.assertEqual(picker_errors(row()), [])

    def test_a_row_under_the_locomo_arms_prompt_passes(self):
        self.assertEqual(picker_errors(row(system=PICKER_SYSTEM)), [])

    def test_another_system_prompt_is_refused(self):
        refused = ["pk-1: the system prompt is neither the frozen PICKER_PROMPT nor the arm's PICKER_SYSTEM"]
        for system in ("s", PICKER_PROMPT + " ", PICKER_SYSTEM.replace("null", "None"), ""):
            self.assertEqual(picker_errors(row(system=system)), refused, system[:30])

    def test_a_target_citing_a_hit_outside_the_gold_is_refused(self):
        errors = picker_errors(row(cite=("ep_c", 1, "The reunion will be in Madrid")))
        self.assertIn("pk-1: its own target does not score 1 against its gold", errors)

    def test_a_work_line_first_on_an_arm_row_passes_and_elsewhere_is_refused(self):
        def with_work(r, target_keys=("work", "answer", "evidence"), work="turn 3 of 2026-09-01: Lisbon, 12 March"):
            target = json.loads(r["prompt"][-1]["content"]) | {"work": work}
            r["prompt"][-1]["content"] = json.dumps({k: target[k] for k in target_keys})
            r["gold"] = {"work": work, **r["gold"]}
            return r

        self.assertEqual(picker_errors(with_work(row(system=PICKER_SYSTEM))), [])
        self.assertEqual(
            picker_errors(with_work(row())), ["pk-1: a work line on a row that is not in the arm's layout"]
        )
        late = with_work(row(system=PICKER_SYSTEM), ("answer", "evidence", "work"))
        self.assertEqual(picker_errors(late), ["pk-1: work is not the first key of the target and of the gold"])
        self.assertTrue(picker_errors(with_work(row(system=PICKER_SYSTEM), work="word " * 41)))

    def test_a_row_without_its_system_turn_is_refused(self):
        self.assertEqual(picker_errors(row(roles=False)), ["pk-1: picker roles"])


if __name__ == "__main__":
    unittest.main()
