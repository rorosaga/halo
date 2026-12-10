"""Tests for competition/eval/overlap_check.py."""

import json
import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL_DIR))

import overlap_check as oc  # noqa: E402


def _words(prefix: str, count: int) -> str:
    return " ".join(f"{prefix}{i}" for i in range(count))


def test_pigeonhole_exact_boundary_all_alignments(tmp_path: Path):
    """Exact N-word overlap must trigger at EVERY alignment 0..N-1; N-1 words must NOT trigger."""
    n = 12
    # Build a 40-word benchmark session
    session_words = [f"tok{i}" for i in range(40)]
    locomo_doc = [
        {
            "sample_id": "conv-1",
            "conversation": {
                "session_1": [{"speaker": "A", "dia_id": "D1:1", "text": " ".join(session_words)}],
            },
            "qa": [{"question": "short q?", "answer": "short a", "evidence": ["D1:1"], "category": 1}],
        }
    ]
    loc_path = tmp_path / "locomo.json"
    loc_path.write_text(json.dumps(locomo_doc))
    qids, units = oc.load_locomo_units(loc_path)

    # Every start offset 0..15 with exact N words must match
    for offset in range(16):
        span = " ".join(session_words[offset : offset + n])
        tr = tmp_path / f"tr_hit_{offset}.jsonl"
        tr.write_text(
            json.dumps({"id": f"r{offset}", "prompt": [{"role": "user", "content": f"pre0 pre1 {span} post0"}]}) + "\n"
        )
        res = oc.check_overlap([("src", tr, [])], qids, units, n)
        assert res["touched_qids"] == ["conv-1:q000"], f"missed alignment offset={offset}"
        assert res["examples"]["conv-1:q000"]["match_words"] == n

    # N - 1 shared words must NEVER match
    near_span = " ".join(session_words[3 : 3 + n - 1])
    tr_miss = tmp_path / "tr_miss.jsonl"
    tr_miss.write_text(
        json.dumps({"id": "miss", "prompt": [{"role": "user", "content": f"alpha {near_span} omega"}]}) + "\n"
    )
    res_miss = oc.check_overlap([("src", tr_miss, [])], qids, units, n)
    assert res_miss["touched_count"] == 0
    assert res_miss["touched_qids"] == []


def test_normalises_case_and_whitespace_only(tmp_path: Path):
    """Case and whitespace differences match; punctuation differences do NOT."""
    n = 6
    phrase = "alpha beta gamma delta epsilon zeta"
    lme_doc = [
        {
            "question_id": "q_case",
            "question_type": "single-session-user",
            "question": phrase,
            "answer": "short",
            "answer_session_ids": [],
            "haystack_session_ids": [],
            "haystack_sessions": [],
        }
    ]
    lme_path = tmp_path / "lme.json"
    lme_path.write_text(json.dumps(lme_doc))
    qids, units = oc.load_lme_units(lme_path)

    # Different case and newlines/tabs -> MUST match
    tr_ws = tmp_path / "ws.jsonl"
    tr_ws.write_text(json.dumps({"id": "r1", "content": "ALPHA\t\nBeta   GAMMA\n delta EPSILON   zeta"}) + "\n")
    res_ws = oc.check_overlap([("ws", tr_ws, [])], qids, units, n)
    assert res_ws["touched_qids"] == ["lme:q_case"]
    assert res_ws["touched_by_field"] == {"question": 1}

    # Punctuation changed on a middle word -> MUST NOT match (whitespace/case only)
    tr_punct = tmp_path / "punct.jsonl"
    tr_punct.write_text(json.dumps({"id": "r2", "content": "alpha beta gamma, delta epsilon zeta"}) + "\n")
    res_punct = oc.check_overlap([("punct", tr_punct, [])], qids, units, n)
    assert res_punct["touched_count"] == 0


def test_lme_all_four_fields_and_exclude_filter(tmp_path: Path):
    """Detects overlaps separately in question, answer, evidence, and haystack, and respects --exclude."""
    n = 8
    lme_doc = [
        {
            "question_id": "q_q",
            "question": _words("qq", n),
            "answer": "no",
            "answer_session_ids": ["s0"],
            "haystack_session_ids": ["s0"],
            "haystack_sessions": [[{"role": "user", "content": "unrelated text"}]],
        },
        {
            "question_id": "q_a",
            "question": "short",
            "answer": _words("aa", n),
            "answer_session_ids": ["s1"],
            "haystack_session_ids": ["s1"],
            "haystack_sessions": [[{"role": "user", "content": "unrelated text"}]],
        },
        {
            "question_id": "q_ev",
            "question": "short",
            "answer": "short",
            "answer_session_ids": ["s_ev"],
            "haystack_session_ids": ["s_ev", "s_hay"],
            "haystack_sessions": [
                [{"role": "user", "content": _words("ev", n)}],
                [{"role": "user", "content": "other words"}],
            ],
        },
        {
            "question_id": "q_hay",
            "question": "short",
            "answer": "short",
            "answer_session_ids": ["s_ev2"],
            "haystack_session_ids": ["s_ev2", "s_hay2"],
            "haystack_sessions": [
                [{"role": "user", "content": "nothing here"}],
                [{"role": "user", "content": _words("hy", n)}],
            ],
        },
    ]
    lme_path = tmp_path / "lme.json"
    lme_path.write_text(json.dumps(lme_doc))

    tr_path = tmp_path / "train.jsonl"
    tr_rows = [
        {"id": "t1", "data": "keep", "content": _words("qq", n)},
        {"id": "t2", "data": "keep", "content": _words("aa", n)},
        {"id": "t3", "data": "keep", "content": _words("ev", n)},
        {"id": "t4", "data": "lme", "content": _words("hy", n)},  # excluded when ?data=lme is active
    ]
    tr_path.write_text("".join(json.dumps(r) + "\n" for r in tr_rows))
    out_path = tmp_path / "report.json"

    assert (
        oc.main(
            ["--lme", str(lme_path), "--lme-n", str(n), "--train", f"mix::{tr_path}?data=lme", "--out", str(out_path)]
        )
        == 0
    )
    rep = json.loads(out_path.read_text())["longmemeval_s"]
    assert rep["touched_qids"] == ["lme:q_a", "lme:q_ev", "lme:q_q"]
    assert rep["touched_by_field"] == {"answer": 1, "evidence": 1, "question": 1}
    assert rep["sources"]["mix"]["rows_checked"] == 3
    assert rep["sources"]["mix"]["rows_excluded"] == 1

    # Without exclusion, q_hay MUST be caught in haystack
    out2 = tmp_path / "report2.json"
    assert oc.main(["--lme", str(lme_path), "--lme-n", str(n), "--train", f"mix::{tr_path}", "--out", str(out2)]) == 0
    rep2 = json.loads(out2.read_text())["longmemeval_s"]
    assert rep2["touched_qids"] == ["lme:q_a", "lme:q_ev", "lme:q_hay", "lme:q_q"]
    assert rep2["touched_by_field"]["haystack"] == 1


def test_refuses_invalid_n_and_missing_file(tmp_path: Path):
    with pytest.raises(ValueError, match="N must be >= 1"):
        oc.check_overlap([], [], [], 0)
    with pytest.raises(SystemExit):
        oc.main(["--lme", str(tmp_path / "none.json"), "--train", str(tmp_path / "missing.jsonl")])
