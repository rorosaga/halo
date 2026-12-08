"""sft_realwork_mix.py: replay eligibility, dedupe, grouped hold-out, weight-2 copies, and a whole build."""

import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sft_realwork_mix  # noqa: E402
from sft_realwork_mix import (
    EXCLUDED_ASK_QUESTIONS,
    EXCLUDED_SLEEP_CHUNKS,  # noqa: E402
    build,
    dedupe,
    expand,
    family_of,
    hold_out,
    replay_pool,
)


def conv(user, answer="{}"):
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": user},
        {"role": "assistant", "content": answer},
    ]


def row(i, source="ask", group=None, weight=1, user=None):
    return {
        "id": f"{source}:{i}",
        "source": source,
        "family": "f",
        "group": group or f"{source}:g{i}",
        "weight": weight,
        "prompt": conv(user or f"u{i}"),
    }


class MixTest(unittest.TestCase):
    def test_excluded_questions_are_named_with_a_reason(self):
        self.assertIn("89941a93", EXCLUDED_ASK_QUESTIONS)
        self.assertTrue(all(why.strip() for why in EXCLUDED_ASK_QUESTIONS.values()))

    def test_excluded_sleep_chunks_are_the_three_canary_rows(self):
        self.assertEqual(set(EXCLUDED_SLEEP_CHUNKS), {"hc-450079#c1of2", "hc-348500#c1of4", "hc-303056#c1of1"})
        self.assertTrue(all("canary" in why for why in EXCLUDED_SLEEP_CHUNKS.values()))

    def test_family_of(self):
        self.assertEqual(family_of("pk-tr-101-0000"), "pk-tr")
        self.assertEqual(family_of("pd-tr-3-0000-q01"), "pd-tr")

    def test_replay_pool_keeps_named_families_and_only_null_answers_of_the_null_family(self):
        rows = [
            {"id": "pd-tr-1", "prompt": conv("a", '{"answer": "x"}')},
            {"id": "pk-tr-1", "prompt": conv("b", '{"answer": "written"}')},
            {"id": "pk-tr-2", "prompt": conv("c", '{"answer": null, "evidence": []}')},
            {"id": "zz-tr-1", "prompt": conv("d", '{"answer": null}')},
        ]
        got = [r["id"] for r in replay_pool(rows, {"pd-tr"}, "pk-tr")]
        self.assertEqual(got, ["pd-tr-1", "pk-tr-2"])
        self.assertEqual([r["id"] for r in replay_pool(rows, {"pd-tr"}, None)], ["pd-tr-1"])

    def test_dedupe_keeps_first_and_the_larger_weight(self):
        a, b = row(1, user="same"), row(2, user="same", weight=2)
        kept, dropped = dedupe([a, b, row(3)])
        self.assertEqual([r["id"] for r in kept], ["ask:1", "ask:3"])
        self.assertEqual(kept[0]["weight"], 2)
        self.assertEqual(dropped["ask"], 1)

    def test_hold_out_takes_whole_groups_per_source(self):
        rows = [row(i, group=f"ask:q{i // 5}") for i in range(100)] + [row(i, "sleep") for i in range(50)]
        train, held = hold_out(rows, 0.02, seed=0)
        self.assertEqual(len(train) + len(held), 150)
        held_groups = {r["group"] for r in held}
        self.assertFalse(held_groups & {r["group"] for r in train})
        self.assertEqual(sum(r["source"] == "ask" for r in held), 5)  # one group of 5 covers 2% of 100
        self.assertEqual(sum(r["source"] == "sleep" for r in held), 1)
        self.assertEqual(held, hold_out(rows, 0.02, seed=0)[1])

    def test_expand_doubles_weight_two_and_shuffles_seeded(self):
        rows = [row(1, weight=2), row(2), row(3)]
        got = expand(rows, seed=0)
        self.assertEqual(sorted(r["id"] for r in got), ["ask:1", "ask:1#w2", "ask:2", "ask:3"])
        self.assertEqual(got, expand(rows, seed=0))

    def test_build_writes_splits_and_report(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            ask = [
                {
                    "messages": conv(f"q{i}"),
                    "task": "ask_loop",
                    "trace_id": f"t{i}",
                    "step": 1,
                    "question_id": f"q{i}",
                    "weight": 2 if i == 0 else 1,
                }
                for i in range(60)
            ]
            ask.append(dict(ask[1]))  # a duplicate
            ask += [  # an excluded question: both of its rows go
                {**ask[2], "messages": conv(f"x{k}"), "trace_id": "tx", "step": k, "question_id": "89941a93"}
                for k in range(2)
            ]
            sleep = [
                {"id": f"c{i}#c1", "conv_id": f"c{i}", "kind": "ai_chat/plain", "messages": conv(f"s{i}")}
                for i in range(20)
            ]
            sleep.append(
                {"id": "hc-303056#c1of1", "conv_id": "hc-303056", "kind": "ai_chat/plain", "messages": conv("canary")}
            )
            replay = [{"id": f"pd-tr-{i}", "prompt": conv(f"r{i}", '{"answer": "a"}')} for i in range(30)]
            for name, rows in (("ask", ask), ("sleep", sleep), ("replay", replay)):
                (d / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
            args = Namespace(
                out=str(d / "out"),
                ask=str(d / "ask.jsonl"),
                sleep=str(d / "sleep.jsonl"),
                replay=str(d / "replay.jsonl"),
                replay_n=10,
                replay_families=["pd-tr"],
                replay_null_family=None,
                tokenizer=None,
                chat_template=None,
                max_length=16384,
                eval_share=0.02,
                seed=0,
                dataset=None,
            )
            report = build(args)
            self.assertEqual(report["read"], {"ask": 61, "replay": 10, "sleep": 21})
            self.assertEqual(report["duplicates_dropped"], {"ask": 1})
            self.assertEqual(report["excluded_ask"]["89941a93"]["rows"], 2)
            self.assertTrue(report["excluded_sleep"]["hc-303056#c1of1"]["found"])
            self.assertFalse(report["excluded_sleep"]["hc-450079#c1of2"]["found"])
            self.assertEqual(report["eval_rows"], 2 + 1 + 1)
            self.assertEqual(report["train_rows"] + report["eval_rows"], 60 + 20 + 10 + report["weight2_rows"])
            train = [json.loads(x) for x in (d / "out/train.jsonl").read_text().splitlines()]
            self.assertEqual(sorted(train[0]), ["family", "id", "prompt", "source"])
            self.assertEqual(report, build(args))
            out = d / "out"
            kept = {s: (out / f"{s}.jsonl").read_text().splitlines() for s in ("train", "eval")}
            self.assertFalse(any("hc-303056" in line for lines in kept.values() for line in lines))
            # Without the exclusion list the build differs by exactly the excluded row.
            with mock.patch.dict(sft_realwork_mix.EXCLUDED_SLEEP_CHUNKS, clear=True):
                build(args)
            full = {s: (out / f"{s}.jsonl").read_text().splitlines() for s in ("train", "eval")}
            for split in ("train", "eval"):
                self.assertEqual([x for x in full[split] if "hc-303056" not in x], kept[split])
            self.assertEqual(sum("hc-303056" in x for lines in full.values() for x in lines), 1)


if __name__ == "__main__":
    unittest.main()
