"""sft_attrib_mix.py: abstention rows, the dev overlap checks, replay draws and the split."""

import json
import sys
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sft_attrib_mix as m  # noqa: E402


def ask(trace, step, answer, null=True):
    content = json.dumps({"answer": answer}) if answer is not None else "{}"
    msgs = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": content},
    ]
    return {"trace_id": trace, "question_id": trace, "step": step, "null": null, "task": "ask_loop", "messages": msgs}


def test_abstain_takes_the_last_step_of_plain_refusals():
    rows = [
        ask("t1", 1, None),
        ask("t1", 2, "Nothing in the stored conversations answers this."),
        ask("t2", 1, "I couldn't find it, but probably 3 times."),
        ask("t3", 1, "She went twice."),
        ask("t4", 1, "No conversation mentions it.", null=False),
    ]
    out, why = m.abstain_rows(rows)
    assert [r["id"] for r in out] == ["abstain:t1:s2"]
    assert why == {"kept": 1, "has_digit": 1, "not_plain_refusal": 1}


def stage1(conv_id, text):
    msgs = [
        {"role": "system", "content": "p"},
        {"role": "user", "content": text},
        {"role": "assistant", "content": "{}"},
    ]
    return {"id": f"{conv_id}#c1of1", "conv_id": conv_id, "kind": "claude_code/worker", "messages": msgs}


def write(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return str(path)


def test_build_drops_dev_overlap_and_draws_replay(tmp_path):
    dev_text = " ".join(f"w{i}" for i in range(30))
    agent = [
        stage1("as-train-1", "fresh words " * 20),
        stage1("as-dev-1", "other words " * 20),
        stage1("as-train-2", "note " + dev_text),
        stage1("as-train-3", "note " + " ".join(f"s{i}" for i in range(30))),
    ]
    replay = [{"id": f"ask:x{i}:s1", "source": "ask", "family": "ask_loop", "prompt": []} for i in range(5)] + [
        {"id": "ask:x0:s1#w2", "source": "ask", "family": "ask_loop", "prompt": []}
    ]
    args = Namespace(
        out=str(tmp_path / "out"),
        agent=write(tmp_path / "a.jsonl", agent),
        ask=write(tmp_path / "ask.jsonl", [ask("t1", 1, "No conversation mentions it.")]),
        replay=write(tmp_path / "r.jsonl", replay),
        attrib_dev=write(tmp_path / "d.jsonl", [{"id": "as-dev-1", "text": dev_text}]),
        sleep_dev=write(tmp_path / "s.jsonl", [{"id": "hc-1", "text": " ".join(f"s{i}" for i in range(30))}]),
        abstain_n=0,
        replay_ask=3,
        replay_picker=0,
        replay_sleep=0,
        eval_share=0.0,
        max_length=16384,
        tokenizer=None,
        chat_template=None,
        dataset=None,
        seed=0,
    )
    rep = m.build(args)
    assert rep["agent_overlap"] == {"clean": 1, "id_in_dev": 1, "12gram_in_attrib_dev": 1, "12gram_in_sleep_dev": 1}
    assert rep["replay_drawn"] == {"replay-ask": 3}
    train = [json.loads(x) for x in (tmp_path / "out" / "train.jsonl").read_text().splitlines()]
    assert not any(r["id"].endswith("#w2") for r in train)
    assert {r["source"] for r in train} == {"agent", "abstain", "replay-ask"}
