"""Paired comparison of two per-question correctness files over identical question ids.

Reports right counts, difference, a seeded bootstrap 95% paired interval and an exact two-sided McNemar p-value.
Refuses mismatched, duplicate, empty or non-binary id sets.

    python3 competition/eval/paired.py FILE_A FILE_B [--seed 0] [--resamples 2000] [--out OUT.json]
"""

import argparse
import hashlib
import json
import math
import random
import sys
from pathlib import Path

DEFAULT_RESAMPLES = 2000
DEFAULT_SEED = 0


def _to_bool(value: object, qid: str, path: Path) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    raise ValueError(f"{path}: {qid!r} has non-binary correctness value {value!r}")


def _extract_value(entry: object, qid: str, path: Path) -> bool:
    if isinstance(entry, dict):
        for key in ("right", "correct"):
            if key in entry:
                return _to_bool(entry[key], qid, path)
        raise ValueError(f"{path}: {qid!r} missing 'right'/'correct' field")
    return _to_bool(entry, qid, path)


def load_correctness(path: str | Path) -> dict[str, bool]:
    """Load {id: bool} from a JSON mapping or a JSONL file of per-question records."""
    file_path = Path(path)
    text = file_path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"{file_path}: empty file")
    if file_path.suffix == ".jsonl" or ("\n" in text and text.lstrip().startswith("{") and not _is_json_doc(text)):
        out: dict[str, bool] = {}
        for line_no, raw in enumerate(text.splitlines(), start=1):
            if not raw.strip():
                continue
            row = json.loads(raw)
            if not isinstance(row, dict):
                raise ValueError(f"{file_path}:{line_no}: expected JSON object")
            qid = row.get("qid") if "qid" in row else row.get("id")
            if not isinstance(qid, str) or not qid:
                raise ValueError(f"{file_path}:{line_no}: missing non-empty 'qid' or 'id'")
            if qid in out:
                raise ValueError(f"{file_path}:{line_no}: duplicate id {qid!r}")
            out[qid] = _extract_value(row, qid, file_path)
        if not out:
            raise ValueError(f"{file_path}: no records found")
        return out
    doc = json.loads(text)
    if not isinstance(doc, dict) or not doc:
        raise ValueError(f"{file_path}: expected non-empty JSON object")
    return {str(qid): _extract_value(val, str(qid), file_path) for qid, val in doc.items()}


def _is_json_doc(text: str) -> bool:
    try:
        json.loads(text)
    except json.JSONDecodeError:
        return False
    return True


def exact_mcnemar(only_a: int, only_b: int) -> float:
    """Exact two-sided McNemar p-value from discordant pair counts."""
    n = only_a + only_b
    if n == 0:
        return 1.0
    k = min(only_a, only_b)
    tail = sum(math.comb(n, i) for i in range(k + 1)) / (1 << n)
    return min(1.0, 2.0 * tail)


def score_paired(
    a: dict[str, bool],
    b: dict[str, bool],
    *,
    resamples: int = DEFAULT_RESAMPLES,
    seed: int = DEFAULT_SEED,
) -> dict[str, object]:
    """Paired counts, difference, seeded bootstrap 95% CI, and exact McNemar p-value.

    Raises ValueError when ``a`` and ``b`` do not cover the exact same non-empty set of ids.
    """
    if resamples <= 0:
        raise ValueError(f"resamples must be positive, got {resamples}")
    keys_a, keys_b = set(a), set(b)
    if keys_a != keys_b:
        only_in_a = sorted(keys_a - keys_b)
        only_in_b = sorted(keys_b - keys_a)
        raise ValueError(
            f"mismatched id sets: {len(only_in_a)} only in A (e.g. {only_in_a[:3]}), "
            f"{len(only_in_b)} only in B (e.g. {only_in_b[:3]})"
        )
    if not keys_a:
        raise ValueError("empty id set")
    ids = sorted(keys_a)
    n = len(ids)
    diffs = [int(a[i]) - int(b[i]) for i in ids]
    right_a = sum(int(a[i]) for i in ids)
    right_b = sum(int(b[i]) for i in ids)
    only_a = diffs.count(1)
    only_b = diffs.count(-1)
    both = sum(1 for i in ids if a[i] and b[i])
    neither = sum(1 for i in ids if not a[i] and not b[i])
    rng = random.Random(seed)
    boot = sorted(sum(diffs[rng.randrange(n)] for _ in range(n)) for _ in range(resamples))
    lo = boot[int(0.025 * resamples)]
    hi = boot[max(0, int(0.975 * resamples) - 1)]
    diff = right_a - right_b
    return {
        "n": n,
        "right_a": right_a,
        "right_b": right_b,
        "rate_a": round(right_a / n, 6),
        "rate_b": round(right_b / n, 6),
        "diff": diff,
        "rate_diff": round(diff / n, 6),
        "ci_95": [lo, hi],
        "rate_ci_95": [round(lo / n, 6), round(hi / n, 6)],
        "both": both,
        "neither": neither,
        "only_a": only_a,
        "only_b": only_b,
        "mcnemar_p": exact_mcnemar(only_a, only_b),
        "seed": seed,
        "resamples": resamples,
    }


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Paired scorer for two per-question correctness files.")
    parser.add_argument("file_a", type=Path, help="Candidate correctness file (JSON or JSONL)")
    parser.add_argument("file_b", type=Path, help="Baseline correctness file (JSON or JSONL)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--resamples", type=int, default=DEFAULT_RESAMPLES)
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON output path")
    args = parser.parse_args(argv)

    result = score_paired(
        load_correctness(args.file_a),
        load_correctness(args.file_b),
        resamples=args.resamples,
        seed=args.seed,
    )
    payload = {
        "file_a": str(args.file_a),
        "file_a_sha256": _file_sha(args.file_a),
        "file_b": str(args.file_b),
        "file_b_sha256": _file_sha(args.file_b),
        **result,
    }
    text = json.dumps(payload, indent=2) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
