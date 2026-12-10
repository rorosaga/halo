"""Tests for competition/eval/paired.py."""

import json
import math
import sys
from pathlib import Path

import pytest

EVAL_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(EVAL_DIR))

import paired  # noqa: E402


def test_score_paired_counts_diff_ci_and_mcnemar():
    # 20 items: 6 both right, 2 neither, 10 only A, 2 only B -> A=16, B=8, diff=+8
    a = {f"q{i:02d}": (i < 16) for i in range(20)}
    b = {f"q{i:02d}": (i < 6 or i >= 18) for i in range(20)}
    res = paired.score_paired(a, b, resamples=2000, seed=0)
    assert res["n"] == 20
    assert res["right_a"] == 16
    assert res["right_b"] == 8
    assert res["diff"] == 8
    assert res["both"] == 6
    assert res["neither"] == 2
    assert res["only_a"] == 10
    assert res["only_b"] == 2
    expected_p = 2 * sum(math.comb(12, i) for i in range(3)) / (2**12)
    assert math.isclose(res["mcnemar_p"], expected_p, rel_tol=1e-12)
    lo, hi = res["ci_95"]
    assert 0 < lo <= 8 <= hi <= 16
    # Deterministic across repeated calls with the same seed
    assert paired.score_paired(a, b, resamples=2000, seed=0) == res


def test_exact_mcnemar_edge_cases():
    assert paired.exact_mcnemar(0, 0) == 1.0
    assert paired.exact_mcnemar(5, 5) == 1.0
    assert math.isclose(paired.exact_mcnemar(6, 0), 2 / 64, rel_tol=1e-12)
    assert paired.exact_mcnemar(0, 6) == paired.exact_mcnemar(6, 0)


def test_refuses_mismatched_ids():
    a = {"q1": True, "q2": False}
    b = {"q1": True, "q3": False}
    with pytest.raises(ValueError, match="mismatched id sets"):
        paired.score_paired(a, b)


def test_refuses_subset_or_empty_ids():
    with pytest.raises(ValueError, match="mismatched id sets"):
        paired.score_paired({"q1": True, "q2": False}, {"q1": True})
    with pytest.raises(ValueError, match="empty id set"):
        paired.score_paired({}, {})


def test_load_correctness_formats_and_validation(tmp_path: Path):
    # JSON bool/int map
    p_map = tmp_path / "map.json"
    p_map.write_text(json.dumps({"q1": True, "q2": 0, "q3": 1}))
    assert paired.load_correctness(p_map) == {"q1": True, "q2": False, "q3": True}

    # JSON nested dict map
    p_nested = tmp_path / "nested.json"
    p_nested.write_text(json.dumps({"q1": {"right": 1}, "q2": {"correct": False}}))
    assert paired.load_correctness(p_nested) == {"q1": True, "q2": False}

    # JSONL
    p_jsonl = tmp_path / "rows.jsonl"
    p_jsonl.write_text('{"qid": "q1", "right": true}\n{"id": "q2", "correct": 0}\n')
    assert paired.load_correctness(p_jsonl) == {"q1": True, "q2": False}

    # Duplicate id in JSONL must fail
    p_dup = tmp_path / "dup.jsonl"
    p_dup.write_text('{"qid": "q1", "right": true}\n{"qid": "q1", "right": false}\n')
    with pytest.raises(ValueError, match="duplicate id"):
        paired.load_correctness(p_dup)

    # Null / non-binary value must fail
    p_null = tmp_path / "null.json"
    p_null.write_text(json.dumps({"q1": None}))
    with pytest.raises(ValueError, match="non-binary"):
        paired.load_correctness(p_null)

    p_bad_int = tmp_path / "bad.json"
    p_bad_int.write_text(json.dumps({"q1": 2}))
    with pytest.raises(ValueError, match="non-binary"):
        paired.load_correctness(p_bad_int)


def test_cli_writes_output_and_rejects_mismatch(tmp_path: Path, capsys):
    fa = tmp_path / "a.json"
    fb = tmp_path / "b.jsonl"
    out = tmp_path / "out.json"
    fa.write_text(json.dumps({"q1": 1, "q2": 1, "q3": 0, "q4": 1}))
    fb.write_text(
        '{"qid": "q1", "right": false}\n{"qid": "q2", "right": true}\n{"qid": "q3", "right": false}\n{"qid": "q4", "right": false}\n'
    )
    assert paired.main([str(fa), str(fb), "--seed", "7", "--resamples", "500", "--out", str(out)]) == 0
    written = json.loads(out.read_text())
    printed = json.loads(capsys.readouterr().out)
    assert written == printed
    assert written["right_a"] == 3
    assert written["right_b"] == 1
    assert written["diff"] == 2
    assert len(written["file_a_sha256"]) == 64

    fb_bad = tmp_path / "b_bad.json"
    fb_bad.write_text(json.dumps({"q1": 0, "q2": 1, "q9": 0}))
    with pytest.raises(ValueError, match="mismatched id sets"):
        paired.main([str(fa), str(fb_bad)])
