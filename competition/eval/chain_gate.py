"""The gate between phases of a chained eval: one run against its reference on one seed, paired item by item.

usage: python competition/eval/chain_gate.py REF_RUN NEW_RUN [SEED]   (run folders holding report.json and
scores_seed<SEED>.jsonl). Prints the difference with its paired bootstrap 95% interval as JSON (general/compare_general's,
in points), over the items the headline scores (sparse ones left out), and "stop": true when the whole interval lies
below zero, so the chain runs no later phase.
"""

import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "general"))
from compare_general import paired  # noqa: E402


def run_scores(run: Path, seed: str) -> tuple[str, dict]:
    """The items file's sha256 and each scored item's score, sparse items left out as the headline leaves them; raises
    on a seed whose report counts failed replies."""
    report = json.loads((run / "report.json").read_text())
    if failed := report.get("unanswered", {}).get(seed):
        raise ValueError(f"{run} has {failed} failed replies on seed {seed}, scored 0: re-ask them before pairing")
    sha = report["items_sha256"]
    rows = [json.loads(line) for line in (run / f"scores_seed{seed}.jsonl").read_text().splitlines() if line.strip()]
    return sha, {r["id"]: r["score"] for r in rows if r["score"] is not None and not r.get("sparse")}


def verdict(ref: str, new: str, seed: str = "0") -> dict:
    sha_ref, ref_scores = run_scores(Path(ref), seed)
    sha_new, new_scores = run_scores(Path(new), seed)
    if sha_ref != sha_new:
        raise ValueError(f"{new} scored other items than {ref} ({sha_new[:12]} against {sha_ref[:12]})")
    result = paired(ref_scores, new_scores, random.Random(0))
    return {"ref": ref, "new": new, "seed": seed, **result, "stop": result["high"] < 0}


if __name__ == "__main__":
    sys.stdout.write(json.dumps(verdict(*sys.argv[1:4])) + "\n")
