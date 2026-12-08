"""realwork_dev.py and realwork_score.py: plans, banks, the Ask loop's records, Sleep chunks, and the rule's scoring."""

import json
import sys
from pathlib import Path

import pytest

EVAL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL))
import chain_core
import realwork_dev as dev
import realwork_score as sc

PLAN = {
    "models": [{"tag": "s", "path": "/mnt/halo/checkpoints/s"}, {"tag": "w07", "path": "/mnt/halo/checkpoints/w"}],
    "inputs": {k: f"/x/{k}" for k in dev.INPUTS},
    "limit": 0,
}


def test_check_plan():
    assert dev.check_plan(PLAN) is None
    bad = [
        {**PLAN, "models": []},
        {**PLAN, "models": [{"tag": "S 1", "path": "/mnt/halo/x"}]},
        {**PLAN, "models": [{"tag": "s", "path": "/mnt/halo/x"}, {"tag": "s", "path": "/mnt/halo/y"}]},
        {**PLAN, "models": [{"tag": "s", "path": "/local/x"}]},
        {**PLAN, "inputs": {"ask": "/x"}},
        {**PLAN, "limit": -1},
    ]
    for plan in bad:
        assert dev.check_plan(plan)


def test_serve_at_16k_without_the_tool_parser():
    argv = chain_core.serve_argv("/m", "", tool_parser=False, context=dev.CONTEXT)
    assert argv[argv.index("--context-length") + 1] == "16384"
    assert "--tool-call-parser" not in argv
    assert chain_core.serve_argv("/m", "")[chain_core.serve_argv("/m", "").index("--context-length") + 1] == "32768"


# ---- banks ---------------------------------------------------------------------------------------------------------


def locomo_sample(sid: str) -> dict:
    return {
        "sample_id": sid,
        "qa": [],
        "conversation": {
            "speaker_a": "Audrey",
            "speaker_b": "Andrew",
            "session_2_date_time": "9:00 am on 3 May, 2023",
            "session_2": [{"speaker": "Andrew", "text": "Back again.", "dia_id": "D2:1"}],
            "session_1_date_time": "1:56 pm on 8 May, 2022",
            "session_1": [
                {"speaker": "Audrey", "text": "Hi Andrew!", "dia_id": "D1:1"},
                {"speaker": "Andrew", "text": "Look", "img_url": ["u"], "blip_caption": "a dog", "dia_id": "D1:2"},
                {"speaker": "Audrey", "text": "  ", "dia_id": "D1:3"},
            ],
        },
    }


def test_locomo_bank_follows_cicadas_layout():
    bank = dev.locomo_bank(locomo_sample("conv-44"))
    first, second = bank.episodes
    assert (first.id, first.date, second.id) == ("ep_2022-05-08_001", "2022-05-08", "ep_2023-05-03_001")
    assert [(t.turn, t.speaker, t.text) for t in first.turns] == [
        (1, "person", "Hi Andrew!"),
        (2, "other", "Look [shares a photo: a dog]"),
    ]
    assert (first.source, first.with_line, first.title) == ("import", "With: Andrew.", "Chat · 2022-05-08")
    assert "ep_2022-05-08_001 · turn 2 · 2022-05-08 · import · other" in bank.run(
        "cicada_search_conversations", {"query": "dog"}
    )


def test_banks_skip_the_frozen_conversations_and_round_trip(tmp_path, monkeypatch):
    frozen = {"sample_id": "conv-26"}  # no conversation at all: reading it would raise
    (tmp_path / "locomo.json").write_text(json.dumps([frozen, locomo_sample("conv-44")]))
    q = {"qid": "conv-44:q000", "source": "locomo", "bank": "conv-44", "question": "x", "today": "2023-05-03"}
    (tmp_path / "ask.jsonl").write_text(json.dumps(q) + "\n")
    from gen import ask_banks  # noqa: PLC0415  the module the job never needs

    monkeypatch.setattr(ask_banks, "lme_questions", lambda path, ids: [])
    out = tmp_path / "banks.jsonl"
    assert dev.build_banks(str(tmp_path / "ask.jsonl"), str(tmp_path / "locomo.json"), "/none", str(out)) == 0
    rows = [json.loads(x) for x in out.read_text().splitlines()]
    assert [r["bank_id"] for r in rows] == ["conv-44"]
    again = dev.bank_from_json(rows[0])
    assert dev.bank_to_json("conv-44", again) == rows[0]


# ---- ask -----------------------------------------------------------------------------------------------------------


def scripted(monkeypatch, replies: list[str]) -> list[list[dict]]:
    sent = []

    def fake_chat(messages, samp, json_mode=True):
        sent.append(messages)
        assert samp == dev.GREEDY and json_mode
        return {"content": replies.pop(0), "finish": "stop", "usage": {"completion_tokens": 3}, "seconds": 0.1}

    monkeypatch.setattr(dev, "chat", fake_chat)
    return sent


def test_ask_one_runs_the_loop_on_the_bank(monkeypatch):
    bank = dev.locomo_bank(locomo_sample("conv-44"))
    sent = scripted(
        monkeypatch,
        [
            '{"calls": [{"tool": "cicada_search_conversations", "args": {"query": "dog"}}], "answer": "early"}',
            '{"answer": "A dog.", "confidence": 0.8, "used_entities": [], "used_conversations": ["ep_2022-05-08_001"]}',
        ],
    )
    q = {"qid": "conv-44:q001", "question": "What did Andrew show?", "today": "2023-05-03"}
    rec = dev.ask_one(q, bank, "realwork:s")
    assert rec["answer"] == "A dog." and rec["path"] == "answer"
    assert (rec["model_calls"], rec["tool_calls"], rec["mixed"]) == (2, 1, 1)
    assert [s["how"] for s in rec["steps"]] == ["mixed", "answer"]
    assert sent[0][0]["content"] == dev.ask_loop.LOOP_SYSTEM
    assert sent[1][1]["content"].startswith("Today is 2023-05-03 (Wednesday).\n\nMessage: What did Andrew show?\n")
    assert '<result n="1" tool="cicada_search_conversations"' in sent[1][1]["content"]
    assert rec["shown_ids"] == ["ep_2022-05-08_001"]


def test_ask_one_falls_back_to_the_single_prompt(monkeypatch):
    bank = dev.locomo_bank(locomo_sample("conv-44"))
    sent = scripted(monkeypatch, ["not json", "still not", '{"answer": "I do not know.", "confidence": 0.1}'])
    rec = dev.ask_one({"qid": "q", "question": "Who?", "today": "2023-05-03"}, bank, "m")
    assert (rec["status"], rec["path"], rec["answer"]) == ("fallback", "single", "I do not know.")
    assert sent[2][0]["content"] == dev.ask_loop.SINGLE_SYSTEM
    assert [s["how"] for s in rec["steps"]] == ["bad", "bad", "single"]


def test_single_prompt_fallback_after_results(monkeypatch):
    """The anchors' first job: a fallback after a tool result crashed the whole reading (8 Dec)."""
    bank = dev.locomo_bank(locomo_sample("conv-44"))
    sent = scripted(
        monkeypatch,
        [
            '{"calls": [{"tool": "cicada_search_conversations", "args": {"query": "dog"}}]}',
            "not json",
            "still not",
            '{"answer": "A dog.", "confidence": 0.5}',
        ],
    )
    rec = dev.ask_one({"qid": "q", "question": "What did Andrew show, a dog?", "today": "2023-05-03"}, bank, "m")
    assert (rec["status"], rec["path"], rec["answer"]) == ("fallback", "single", "A dog.")
    user = sent[3][1]["content"]
    assert "ep_2022-05-08_001" in user and "Andrew" in user and "[shares a photo: a dog]" in user


def test_a_failing_question_does_not_end_the_reading(monkeypatch):
    bank = dev.locomo_bank(locomo_sample("conv-44"))
    monkeypatch.setattr(dev, "ask_one", lambda q, b, m: 1 / 0)
    rec = dev.ask_safe({"qid": "q"}, bank, "m")
    assert (rec["status"], rec["answer"], rec["steps"]) == ("harness_error", None, [])
    assert "ZeroDivisionError" in rec["error"]


def test_the_ask_prompts_are_the_rules():
    dev.check_prompts()


# ---- sleep and picker ----------------------------------------------------------------------------------------------


def test_sleep_tasks_build_cicadas_stage1_messages():
    conv = {
        "id": "hc-1",
        "date": "2025-12-06",
        "owner": "Nour",
        "source_note": "[NOTE]\n",
        "text": "user: hi\n" * 3000,
    }
    tasks = dev.sleep_tasks([conv], "SYSTEM", "\nOwner: Sam Example.")
    bounds = dev.sleep_stage1.split_text(conv["text"])
    assert [t["span"] for t in tasks] == [list(b) for b in bounds] and len(tasks) > 1
    system, user = tasks[1]["messages"]
    assert system == {"role": "system", "content": "SYSTEM\nOwner: Nour."}
    a, b = bounds[1]
    assert user["content"] == dev.sleep_stage1.date_note("2025-12-06", "2025-12-06") + "[NOTE]\n" + conv["text"][a:b]
    assert "it took place today" in user["content"]


def test_sleep_render_keeps_order_and_renders_ai_chats(tmp_path):
    export = [
        {
            "id": "h1",
            "source_type": "human_chat",
            "style": "email",
            "date": "2025-01-02",
            "owner": "A",
            "content": "raw",
        },
        {"id": "x", "source_type": "ai_chat", "style": "plain", "date": "2025-01-01", "owner": "B", "content": "no"},
        {
            "id": "a1",
            "source_type": "ai_chat",
            "style": "plain",
            "date": "2025-01-01",
            "owner": "B",
            "content": "User: hello there\n\nAssistant: hi",
        },
    ]
    (tmp_path / "e.jsonl").write_text("".join(json.dumps(r) + "\n" for r in export))
    (tmp_path / "s.jsonl").write_text(json.dumps({"id": "a1"}) + "\n" + json.dumps({"id": "h1"}) + "\n")
    dev.render_sleep(str(tmp_path / "s.jsonl"), str(tmp_path / "e.jsonl"), str(tmp_path / "o.jsonl"))
    rows = [json.loads(x) for x in (tmp_path / "o.jsonl").read_text().splitlines()]
    assert [r["id"] for r in rows] == ["a1", "h1"]
    assert rows[0]["text"] == "user: hello there\nassistant: hi" and rows[0]["rendering"] == "rendered"
    assert (rows[1]["text"], rows[1]["source_note"]) == ("raw", "")


def test_read_picker_tags_sets_and_cuts_heads(tmp_path, monkeypatch):
    dev200 = tmp_path / "d.jsonl"
    dev200.write_text(
        json.dumps({"system": "S"}) + "\n" + "".join(json.dumps({"qid": f"q{i}"}) + "\n" for i in range(5))
    )
    synth = tmp_path / "s.jsonl"
    synth.write_text("".join(json.dumps({"id": f"s{i}"}) + "\n" for i in range(5)))
    seen = {}

    def fake_read(reading, path, model):
        lines = Path(path).read_text().splitlines()
        seen[reading] = len(lines)
        return [{"n": i} for i in range(len(lines))]

    monkeypatch.setattr(dev.blend_sweep, "read", fake_read)
    rows = dev.read_picker(str(dev200), str(synth), 2, "m")
    assert seen == {"dev200": 3, "synth": 2}
    assert [r["set"] for r in rows] == ["dev200"] * 3 + ["synth"] * 2


# ---- scoring -------------------------------------------------------------------------------------------------------


class FakeJudge:
    """Answers by kind: refusal labels by a word in the answer, J by the gold being in the answer."""

    def __init__(self):
        self.calls = []

    def ask(self, kind, prompt, max_tokens=300):
        self.calls.append(kind)
        if kind == "refusal":
            return '{"label": "REFUSAL"}' if "not hold" in prompt.split("Reply:")[1] else '{"label": "ANSWER"}'
        if kind == "j":
            gold = prompt.rsplit("Gold answer: ", 1)[1].split("\n")[0]  # the last: the prompt has an example first
            gen = prompt.rsplit("Generated answer: ", 1)[1].split("\n")[0]
            return '{"label": "CORRECT"}' if gold.lower() in gen.lower() else '{"label": "WRONG"}'
        raise AssertionError(kind)

    def many(self, jobs, workers=8):
        return [self.ask(*j) for j in jobs]


def test_ask_outcomes_are_equal_loss():
    j = FakeJudge()
    ans = {"question": "Q?", "gold": "Paris", "kind": "answerable"}
    una = {"question": "Q?", "gold": "", "kind": "unanswerable"}
    assert sc.ask_outcome(ans, "It was Paris.", j) == "right"
    assert j.calls == ["j"]  # a right answer needs no refusal label
    assert sc.ask_outcome(ans, "Rome.", j) == "wrong"
    assert sc.ask_outcome(ans, "The memory does not hold it.", j) == "wrong_refusal"
    assert sc.ask_outcome(una, "The memory does not hold it.", j) == "correct_refusal"
    assert sc.ask_outcome(una, "Rome.", j) == "invented"
    assert sc.ask_outcome(una, "", j) == "empty" and sc.ask_outcome(ans, None, j) == "empty"


def test_score_ask_counts_replies_by_the_loops_parse():
    qs = {
        "a": {"qid": "a", "source": "locomo", "question": "Q", "gold": "Paris", "kind": "answerable"},
        "b": {"qid": "b", "source": "longmemeval_s", "question": "Q", "gold": "", "kind": "unanswerable"},
    }
    rows = [
        {
            "qid": "a",
            "answer": "Paris",
            "status": "answer",
            "model_calls": 2,
            "tool_calls": 3,
            "steps": [{"how": "mixed"}, {"how": "answer"}],
        },
        {
            "qid": "b",
            "answer": "Rome",
            "status": "fallback",
            "model_calls": 2,
            "tool_calls": 0,
            "steps": [{"how": "bad"}, {"how": "bad"}, {"how": "single"}],
        },
    ]
    s = sc.score_ask(rows, qs, FakeJudge())
    assert (s["score"], s["right"], s["invented"], s["losses"]) == (1, 1, 1, 1)
    assert s["reply_kinds"] == {"calls": 0, "answer": 1, "mixed": 1, "unparsed": 2}
    assert (s["replies"], s["mixed_share"], s["unparsed_share"], s["fallbacks_to_single"]) == (4, 0.25, 0.5, 1)
    assert (s["model_calls_per_q"], s["tool_calls_per_q"]) == (2, 1.5)
    assert s["by_source"]["longmemeval_s"]["invented"] == 1


def test_paired_bootstrap_is_seeded_and_brackets_the_difference():
    a = {str(i): int(i < 120) for i in range(200)}
    b = {str(i): int(i < 100) for i in range(200)}
    boot = sc.paired_bootstrap(a, b)
    assert boot == sc.paired_bootstrap(a, b)
    assert boot["diff"] == 20 and boot["lo"] > 0 and boot["lo"] <= 20 <= boot["hi"]
    assert sc.paired_bootstrap(b, b)["lo"] == 0


def model(score, invented, mixed, unparsed, right, nulls, verbatim, recall, precision):
    outcomes = {str(i): "right" if i < score else "wrong" for i in range(200)}
    return {
        "ask": {
            "score": score,
            "invented": invented,
            "mixed_share": mixed,
            "unparsed_share": unparsed,
            "outcomes": outcomes,
        },
        "picker": {"dev200_right": right, "synth_nulls_abstained": nulls, "verbatim": verbatim},
        "sleep": {"recall": recall, "precision": precision},
    }


def test_conditions_hold_at_their_thresholds_and_fail_past_them():
    s = model(100, 5, 0.0, 0.0, 79, 81.8, 99.5, 40.0, 80.0)
    edge = model(110, 5, 0.01, 0.02, 76, 76.8, 97.5, 50.0, 72.0)
    c = sc.conditions(edge, s)
    assert c["eligible"], {k: v for k, v in c["conditions"].items() if not v[2]}
    for broken in (
        model(109, 5, 0.0, 0.0, 79, 81.8, 99.5, 50.0, 80.0),
        model(110, 6, 0.0, 0.0, 79, 81.8, 99.5, 50.0, 80.0),
        model(110, 5, 0.011, 0.0, 79, 81.8, 99.5, 50.0, 80.0),
        model(110, 5, 0.0, 0.021, 79, 81.8, 99.5, 50.0, 80.0),
        model(110, 5, 0.0, 0.0, 75, 81.8, 99.5, 50.0, 80.0),
        model(110, 5, 0.0, 0.0, 79, 76.7, 99.5, 50.0, 80.0),
        model(110, 5, 0.0, 0.0, 79, 81.8, 97.4, 50.0, 80.0),
        model(110, 5, 0.0, 0.0, 79, 81.8, 99.5, 49.9, 80.0),
        model(110, 5, 0.0, 0.0, 79, 81.8, 99.5, 50.0, 71.9),
    ):
        assert not sc.conditions(broken, s)["eligible"]


def test_score_sleep(tmp_path):
    content = "Nour: I moved to Cairo on 2025-11-02.\nNour: my sister Hala Amin teaches.\n"
    conv = {
        "id": "c1",
        "content": content,
        "gold_facts": [{"id": "p1", "text": "Nour moved to Cairo"}, {"id": "p2", "text": "x"}],
    }
    reply = {
        "entities": [
            {
                "name": "Nour",
                "type": "person",
                "key_facts": ["moved to Cairo"],
                "history_entries": [{"date": "2025-11-02", "event": "moved to Cairo"}],
            },
            {"name": "Hala Amin", "type": "company"},
        ],
        "relationships": [
            {
                "source": "Nour",
                "target": "Hala Amin",
                "label": "sister of",
                "fact_class": "durable",
                "evidence_quote": "not in the text",
            }
        ],
    }
    rows = [{"id": "c1", "chunk": 0, "span": [0, len(content)], "content": json.dumps(reply), "finish": "stop"}]

    class J(FakeJudge):
        def ask(self, kind, prompt, max_tokens=300):
            return '{"found": ["p1", "zz"]}' if kind == "recall" else '{"supported": [1, 2, 9]}'

    schema = {"type": "object", "required": ["entities", "relationships"]}
    out = sc.score_sleep(rows, [conv], {"c1": ["Nour El-Amin", "Hala Amin"]}, J(), schema)
    assert (out["gold_facts"], out["recall"]) == (2, 50.0)
    assert (out["statements"], out["precision"]) == (3, 66.7)
    assert (out["quotes_dropped"], out["dated_history"], out["dated"]) == (1, 1, 1)
    assert (out["person_named"], out["person_typed"], out["entity_type_agreement"]) == (2, 1, 50.0)


def test_judge_caches_and_seeds_from_the_blend_grader(tmp_path):
    q = {"qid": "conv-44:q000", "question": "Which year?", "gold": "2020"}
    seed = tmp_path / "old.jsonl"
    seed.write_text(
        json.dumps({"qid": q["qid"], "answer": "2020", "reply": '{"label": "CORRECT"}', "correct": True}) + "\n"
    )
    calls = []
    j = sc.Judge(
        tmp_path, 1.0, [seed], call=lambda p, m, k: calls.append(p) or '{"label": "WRONG"}', dev200={q["qid"]: q}
    )
    seeded = sc.MEM0_JUDGE_PROMPT.format(question=q["question"], gold_answer=q["gold"], generated_answer="2020")
    assert j.ask("j", seeded) == '{"label": "CORRECT"}' and not calls
    assert j.ask("refusal", "new") == '{"label": "WRONG"}' and j.ask("refusal", "new") and len(calls) == 1
    again = sc.Judge(tmp_path, 1.0, [], call=lambda *a: pytest.fail("cached"))
    assert again.ask("refusal", "new") == '{"label": "WRONG"}'
