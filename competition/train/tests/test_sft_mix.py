"""sft_mix.py's seeded, stratified draws."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sft_mix import allocate, draw_with_share, stratified  # noqa: E402


class MixTest(unittest.TestCase):
    def test_allocate_sums_to_total_and_respects_sizes(self):
        take = allocate({"a": 7, "b": 2, "c": 1}, 5)
        self.assertEqual(sum(take.values()), 5)
        self.assertTrue(all(take[k] <= n for k, n in {"a": 7, "b": 2, "c": 1}.items()))

    def test_stratified_is_seeded_and_keeps_shares(self):
        rows = [{"id": f"r{i}", "k": "x" if i % 4 else "y"} for i in range(100)]
        a = stratified(rows, lambda r: r["k"], 20, seed=1)
        self.assertEqual(a, stratified(rows, lambda r: r["k"], 20, seed=1))
        self.assertNotEqual(a, stratified(rows, lambda r: r["k"], 20, seed=2))
        self.assertEqual(sum(r["k"] == "y" for r in a), 5)  # y is 25 of 100

    def test_draw_with_share_reaches_the_share_and_keeps_the_total(self):
        rows, meta = [], {}
        for i in range(200):
            kind = "human_chat" if i % 4 == 0 else "ai_chat"
            rows.append({"id": f"r{i}"})
            meta[f"r{i}"] = {"source_type": kind, "n_tokens_row": 100, "mode": "whole", "bucket": "s", "meta": {}}
        got = draw_with_share(rows, meta, 40, seed=1, share=0.5)
        self.assertEqual(len(got), 40)
        self.assertEqual(sum(meta[r["id"]]["source_type"] == "human_chat" for r in got), 20)
        self.assertEqual(got, draw_with_share(rows, meta, 40, seed=1, share=0.5))


if __name__ == "__main__":
    unittest.main()
