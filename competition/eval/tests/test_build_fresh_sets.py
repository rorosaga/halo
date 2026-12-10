"""Tests for competition/eval/build_fresh_sets.py."""

import hashlib
import json
import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL_DIR))

import build_fresh_sets as bfs  # noqa: E402


def _make_lme_source() -> list[dict]:
    return [
        {
            "question_id": "q1",
            "question_type": "multi-session",
            "question": "How many trips?",
            "answer": "3",
            "question_date": "2023/05/01 (Mon) 10:00",
        },
        {
            "question_id": "q2_abs",
            "question_type": "temporal-reasoning",
            "question": "When did I move?",
            "answer": "Not mentioned.",
            "question_date": "2023/06/10 (Sat) 09:00",
        },
        {
            "question_id": "q3",
            "question_type": "single-session-user",
            "question": "What dog?",
            "answer": "Beagle",
            "question_date": "2023/07/02 (Sun) 12:00",
        },
    ]


def test_select_lme400_and_overlap_guards():
    source = _make_lme_source()
    split = {"train": ["q1", "q2_abs"], "heldout": ["q3"]}
    rows = bfs.select_lme400(split, source, dev_ids={"lme:q3"})
    assert [r["qid"] for r in rows] == ["lme:q1", "lme:q2_abs"]
    assert rows[0]["abstention"] is False
    assert rows[0]["today"] == "2023-05-01"
    assert rows[1]["abstention"] is True
    assert rows[1]["category"] == "abstention"
    assert rows[1]["question_type"] == "temporal-reasoning"

    # Must refuse if any selected train question is in dev-60
    with pytest.raises(ValueError, match="overlaps dev-60"):
        bfs.select_lme400(split, source, dev_ids={"lme:q1"})

    # Must refuse if train and heldout share a question
    with pytest.raises(ValueError, match="train/heldout overlap"):
        bfs.select_lme400({"train": ["q1", "q3"], "heldout": ["q3"]}, source, dev_ids=set())


def test_build_lme400_verifies_source_sha(tmp_path: Path):
    src = tmp_path / "lme.json"
    src.write_text(json.dumps(_make_lme_source()))
    src_sha = hashlib.sha256(src.read_bytes()).hexdigest()
    split = tmp_path / "split.json"
    split.write_text(json.dumps({"source_sha256": src_sha, "train": ["q1", "q2_abs"], "heldout": ["q3"]}))
    dev = tmp_path / "dev.jsonl"
    dev.write_text('{"qid": "lme:q3"}\n')
    out_dir = tmp_path / "out"
    res = bfs.build_lme400(split, src, dev, out_dir)
    assert res["n"] == 2
    assert (out_dir / "longmemeval400.jsonl").exists()
    assert src_sha in (out_dir / "MANIFEST.md").read_text()

    # Corrupt split sha -> must fail loud
    split.write_text(json.dumps({"source_sha256": "0" * 64, "train": ["q1"], "heldout": ["q3"]}))
    with pytest.raises(ValueError, match="sha256"):
        bfs.build_lme400(split, src, dev, out_dir)


def test_select_locomo_fresh562_excludes_cat5_and_hits200():
    convs = [
        {
            "sample_id": "conv-26",
            "conversation": {"session_1_date_time": "1:00 pm on 5 May, 2023"},
            "qa": [
                {"question": "Q0", "answer": "A0", "evidence": ["D1:1"], "category": 1},
                {"question": "Q1", "answer": "A1", "evidence": ["D1:2"], "category": 4},
                {
                    "question": "Q2 adv",
                    "answer": "No",
                    "adversarial_answer": "Yes",
                    "evidence": ["D1:3"],
                    "category": 5,
                },
            ],
        },
        {
            "sample_id": "conv-30",
            "conversation": {"session_1_date_time": "2:00 pm on 10 June, 2023"},
            "qa": [
                {"question": "Q3", "answer": "A3", "evidence": ["D2:1"], "category": 2},
            ],
        },
    ]
    hits = [
        {"system": "sys"},
        {"unit": "conv-26", "qid": "conv-26:q000", "question": "Q0", "today": "2023-05-05"},
    ]
    rows, stats = bfs.select_locomo_fresh562(convs, hits, conv_ids=("conv-26", "conv-30"))
    assert [r["qid"] for r in rows] == ["conv-26:q001", "conv-30:q000"]
    assert stats == {"total_answerable_convs_1_to_5": 3, "excluded_locomo200": 1, "fresh_selected": 2}
    assert rows[0]["category"] == "single-hop"
    assert rows[1]["category"] == "temporal"

    # Question text mismatch in hits must fail
    bad_hits = [{"unit": "conv-26", "qid": "conv-26:q000", "question": "WRONG", "today": "2023-05-05"}]
    with pytest.raises(ValueError, match="mismatch"):
        bfs.select_locomo_fresh562(convs, bad_hits, conv_ids=("conv-26", "conv-30"))
