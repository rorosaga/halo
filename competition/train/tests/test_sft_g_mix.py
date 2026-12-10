"""sft_g_mix.py on small made-up sources: what may train G, the counts and null shares, whole traces, rows removed for
overlap; and that a banned source or a drifted count stops the build."""

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sft_g_mix  # noqa: E402
from sft_g_mix import check, draw_traces, extraction_fault, main, without_twins  # noqa: E402

ROWS = {"extraction": 20, "ask": 30, "timeline": 25, "picker": 10, "general": 10}
SHORT = 6
REFUSALS = {"ask": {2: 1, 4: 1}, "timeline": {2: 1, 3: 1}}  # with 4 answered traces each: 30 and 25 rows
ITEM = '{"facts": [{"text": "x"}], "notes": []}'
EMPTY = '{"facts": [], "notes": []}'
DEEPSEEK = "deepseek-ai/DeepSeek-V4.1-Flash-1017"


def conv(user, answer="{}"):
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": user},
        {"role": "assistant", "content": answer},
    ]


def export_row(i, **kw):
    """(train.sft.jsonl row, train.jsonl row) of an extraction row."""
    item = {"text": "x", "source": kw.get("origin", "labellers")}
    meta = {"renderer": kw.get("renderer", DEEPSEEK), "planner": kw.get("planner", DEEPSEEK)}
    meta |= {"sparse": kw.get("sparse", False), "judge_checks": {"texts_changed": i % 2}}
    row = {"id": f"hc-{i}", "prompt": conv(f"source {i}", EMPTY if i % 10 == 0 else ITEM)}
    full = {**row, "mode": "whole", "bucket": "s", "n_tokens_row": kw.get("tokens", 900)}
    full["source_type"] = "human_chat" if i % 3 == 0 else "ai_chat"
    return row, full | {"gold": {"facts": [item], "notes": []}, "meta": meta}


def ask_rows(data, traces, steps=3, null_every=2):
    """`traces` traces of 2 to `steps` + 1 rows, every `null_every`th a refusal."""
    return [
        {"trace_id": f"{data}-t{t}", "question_id": f"{data}-q{t}", "bank_id": f"b{t % 9}", "step": s, "data": data}
        | {"task": "ask_loop", "null": t % null_every == 0, "messages": conv(f"{data} {t} {s}")}
        for t in range(traces)
        for s in range(2 + t // null_every % steps)
    ]


class MixTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        for name, value in (("ROWS", ROWS), ("SHORT_WANTED", SHORT), ("REFUSALS", REFUSALS)):
            patch = mock.patch.object(sft_g_mix, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        bad = ({"renderer": "gpt-4.1-mini"}, {"sparse": True}, {"tokens": 16001}, {"origin": "hand a3"})
        bad += ({"planner": "openai/gpt-oss-120b", "origin": "planned"},)
        pairs = [export_row(i) for i in range(40)] + [export_row(100 + i, **kw) for i, kw in enumerate(bad)]
        self.bad = {f"extraction:hc-{100 + i}" for i in range(len(bad))}
        general = [
            {"id": f"replay-{i}", "source": "replay", "family": "tool" if i % 2 else "general", "tools": None}
            | {"prompt": [{"role": "user", "content": f"q{i}"}, {"role": "assistant", "content": "a" * (i * 100)}]}
            for i in range(30)
        ]
        shorts = [export_row(200 + i)[1] for i in range(4)] + [
            export_row(210, planner="openai/gpt-oss-120b", origin="planned")[1]
        ]
        pairs += [({k: r[k] for k in ("id", "prompt")}, r | {"mode": "whole"}) for r in shorts]
        answers = ('{"answer": "x"}', '{"answer": null}')
        picker = [{"id": f"{f}-{i}", "prompt": conv(f"{f}{i}", answers[i % 2])} for f in ("pd-tr", "pt-tr", "pk-tr")
                  for i in range(20)]  # fmt: skip
        self.ask = ask_rows("dialog", 60) + ask_rows("lme", 12)
        self.put("export/train.sft.jsonl", [p[0] for p in pairs] + general)
        self.put("export/train.jsonl", [p[1] for p in pairs])
        self.put("short.jsonl", shorts)
        self.put("ask.jsonl", self.ask)
        self.put("timeline.jsonl", ask_rows("timeline", 60))
        self.put("picker.jsonl", picker)

    def put(self, name, rows):
        path = self.tmp / name
        path.parent.mkdir(exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))

    def build(self, *more):
        argv = [
            "sft_g_mix.py",
            str(self.tmp / "out"),
            "--export",
            str(self.tmp / "export"),
            "--eval_share",
            "0.1",
            *more,
        ]
        for flag in ("short", "ask", "timeline", "picker"):
            argv += [f"--{flag}", str(self.tmp / f"{flag}.jsonl")]
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(io.StringIO()):
            main()
        read = [
            json.loads(x) for s in ("train", "eval") for x in (self.tmp / f"out/{s}.jsonl").read_text().splitlines()
        ]
        return read, json.loads((self.tmp / "out/mix.json").read_text())

    def test_counts_null_shares_and_what_is_left_out(self):
        rows, report = self.build()
        have = Counter(r["source"] for r in rows)
        self.assertEqual(have, {**ROWS, "short": 4, "extraction": 22})  # extraction fills the 2 short rows that fail
        self.assertEqual(report["rows"], len(rows))
        for source in ("ask", "timeline"):
            self.assertEqual(report["by_source"][source]["null_share"], 0.2)
        ids = {r["id"] for r in rows}
        self.assertEqual(len(ids), len(rows))
        self.assertFalse(ids & self.bad)
        self.assertNotIn("short:hc-210", ids)
        self.assertFalse({i for i in ids if "lme" in i or i.startswith("picker:pk-tr")})
        chars = [len(r["prompt"][-1]["content"]) for r in rows if r["source"] == "general"]
        self.assertLessEqual(max(chars), 1200)
        self.assertEqual(report["by_source"]["extraction"]["rows"], 22)
        self.assertEqual(
            report["extraction_mix"]["empty_target_share"], round(3 / 22, 4)
        )  # 7 of the 49 rows short enough
        self.assertEqual(set(rows[0]), {"id", "source", "family", "prompt", "tools"})

    def test_the_length_of_a_trace_says_nothing_about_a_refusal(self):
        rows, report = self.build()
        for source, data, pool in (("ask", "dialog", self.ask), ("timeline", "timeline", ask_rows("timeline", 60))):
            null = {f"{source}:{r['trace_id']}": r["null"] for r in pool if r["data"] == data}
            ends = {}
            for trace, n in Counter(r["id"].rsplit(":s", 1)[0] for r in rows if r["source"] == source).items():
                ends.setdefault(n, []).append(null[trace])
            self.assertEqual({n: (sum(x), len(x)) for n, x in ends.items()}, dict.fromkeys(REFUSALS[source], (1, 5)))
            self.assertEqual(report["null_by_steps"][source], {str(n): [1, 5] for n in REFUSALS[source]})

    def test_human_chats_hold_their_share_of_the_rows_with_items(self):
        for share in (0.2, 0.5):
            rows, report = self.build("--human_share", str(share))
            ids = [int(r["id"].split("-")[1]) for r in rows if r["source"] == "extraction"]
            items = [i for i in ids if i % 10]
            got = sum(i % 3 == 0 for i in items) / len(items)
            self.assertGreaterEqual(got, share)
            self.assertLess(got, share + 0.06)
            self.assertEqual(
                report["extraction_mix"]["human_chat_token_share"], round(sum(i % 3 == 0 for i in ids) / 22, 4)
            )
        with self.assertRaisesRegex(SystemExit, "out of reach"):
            self.build("--human_share", "0.9")

    def test_gpt_oss_plans_come_in_only_when_asked_and_bring_the_short_row_back(self):
        _, strict = self.build()
        rows, open_ = self.build("--gpt_oss_plans")
        self.assertIn("short:hc-210", {r["id"] for r in rows})
        self.assertEqual((strict["by_source"]["short"]["rows"], open_["by_source"]["short"]["rows"]), (4, 5))
        self.assertFalse({r["id"] for r in rows} & self.bad - {"extraction:hc-104"})
        self.assertIn("no target", strict["provenance"]["extraction"]["planned_items"])
        self.assertIn("gpt-oss-120b", open_["provenance"]["short"]["planned_items"])
        self.assertIn("in targets", open_["provenance"]["short"]["planned_items"])

    def test_mix_json_says_who_reworded_the_targets(self):
        rows, report = self.build()
        for source in ("extraction", "short"):
            ids = [int(r["id"].split("-")[1]) for r in rows if r["source"] == source]
            said = report["provenance"][source]
            items = [i for i in ids if i % 10]
            self.assertEqual(
                said["item_texts_rewritten"], f"{sum(i % 2 for i in items)} of {len(items)} rows with items"
            )
            self.assertIn("gpt-5-mini", said["target_text"])
            self.assertIn("MiniMax Community Licence", said["target_items"])

    def test_every_trace_is_whole_and_no_group_is_in_both_splits(self):
        rows, _ = self.build()
        want = Counter(f"ask:{r['trace_id']}" for r in self.ask)
        got = Counter(r["id"].rsplit(":s", 1)[0] for r in rows if r["source"] == "ask")
        self.assertEqual(got, {t: want[t] for t in got})
        held = {r["id"] for r in map(json.loads, (self.tmp / "out/eval.jsonl").read_text().splitlines())}
        bank = {f"timeline:{r['trace_id']}": r["bank_id"] for r in ask_rows("timeline", 60)}
        sides = {True: set(), False: set()}
        for r in rows:
            if r["source"] == "timeline":
                sides[r["id"] in held].add(bank[r["id"].rsplit(":s", 1)[0]])
        self.assertTrue(sides[True] and sides[False])
        self.assertFalse(sides[True] & sides[False])

    def test_the_same_inputs_give_the_same_files(self):
        _, first = self.build()
        _, again = self.build()
        _, other = self.build("--seed", "1")
        self.assertEqual(first["sha256_12"], again["sha256_12"])
        self.assertNotEqual(first["sha256_12"], other["sha256_12"])

    def test_a_removed_row_leaves_and_the_counts_hold(self):
        rows, _ = self.build()
        gone = [next(r["id"] for r in rows if r["source"] == s) for s in (*ROWS, "short")]
        (self.tmp / "remove.txt").write_text("\n".join(gone))
        after, report = self.build("--remove", str(self.tmp / "remove.txt"))
        self.assertFalse({r["id"] for r in after} & set(gone))
        trace = next(i for i in gone if i.startswith("ask:")).rsplit(":s", 1)[0] + ":"
        self.assertFalse([r["id"] for r in after if r["id"].startswith(trace)], "a step left its trace")
        self.assertEqual(len(after), len(rows))
        self.assertEqual(report["removed_for_overlap"], sorted(gone))

    def test_a_banned_or_unknown_bank_stops_the_build(self):
        for name, data in (("timeline", "lme"), ("timeline", "dialog"), ("ask", "locomo"), ("ask", "sleep")):
            with self.subTest(file=name, data=data):
                self.setUp()
                rows = [json.loads(x) for x in (self.tmp / f"{name}.jsonl").read_text().splitlines()]
                self.put(f"{name}.jsonl", [*rows, {**rows[0], "data": data}])
                with self.assertRaisesRegex(SystemExit, data):
                    self.build()

    def test_a_bank_too_small_for_the_null_share_stops_the_build(self):
        self.put("timeline.jsonl", ask_rows("timeline", 40, null_every=41))
        with self.assertRaisesRegex(SystemExit, "no set of whole traces"):
            self.build()

    def test_check_stops_on_another_source_a_count_and_a_null_share(self):
        have = {**ROWS, "short": SHORT}
        rows = [{"id": f"{s}-{i}:s1", "source": s, "null": i % 5 == 0} for s, n in have.items() for i in range(n)]
        check(rows)
        for label, bad in (
            ("sources", [*rows, {"id": "x", "source": "sleep", "null": False}]),
            ("rows", rows[1:]),
            ("traces of 1 steps", [{**r, "id": "timeline-0:s2"} if r["id"] == "timeline-5:s1" else r for r in rows]),
            ("null share", [{**r, "null": r["null"] or r["id"] == "ask-1:s1"} for r in rows]),
        ):
            with self.subTest(label), self.assertRaisesRegex(SystemExit, label):
                check(bad)

    def test_the_real_counts_are_the_plan_s(self):
        mock.patch.stopall()
        self.assertEqual(sum(sft_g_mix.ROWS.values()) + sft_g_mix.SHORT_WANTED, 5300)
        self.assertEqual(sft_g_mix.NULL_SHARE, 0.20)
        for source, traces in sft_g_mix.REFUSALS.items():
            refusals = sum(steps * n for steps, n in traces.items())
            self.assertEqual(refusals / sft_g_mix.NULL_SHARE, sft_g_mix.ROWS[source], source)

    def test_a_gpt_oss_plan_is_fine_when_none_of_its_sentences_is_in_the_target(self):
        row = export_row(1, planner="openai/gpt-oss-120b")[1]
        self.assertIsNone(extraction_fault(row))
        row["gold"]["notes"] = [{"text": "y", "source": "planned"}]
        self.assertIn("gpt-oss", extraction_fault(row))

    def test_a_trace_that_repeats_a_step_leaves_whole(self):
        rows = ask_rows("dialog", 12)
        twin = [
            {**r, "trace_id": "z", "messages": conv(f"z{r['step']}")} for r in rows if r["trace_id"] == "dialog-t4"
        ]
        twin[0]["messages"] = rows[0]["messages"]
        self.assertEqual(without_twins([*rows, *twin]), rows)

    def test_draw_traces_hits_the_total_with_whole_traces(self):
        got = draw_traces(ask_rows("dialog", 12), 17, "s")
        self.assertEqual(len(got), 17)
        with self.assertRaises(SystemExit):
            draw_traces([{"trace_id": t, "step": s} for t in range(3) for s in range(2)], 5, "s")


if __name__ == "__main__":
    unittest.main()
