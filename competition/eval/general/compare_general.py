"""Base against a tuned model on the general check, item by item, with the pass rule of GENERAL_CHECK.md.

usage: python competition/eval/general/compare_general.py RUN_DIR   (RUN_DIR holds model0/, the base, and model1/, the
tuned model, as modal_eval.py::general writes them); writes RUN_DIR/compare_general.json and exits 1 when the model fails.
"""

import json
import random
import sys
from pathlib import Path

RESAMPLES = 2000
HALO_PARTS = {
    "mmlu_pro": "knowledge (MMLU-Pro)",
    "gsm8k": "math (GSM8K)",
    "gsm8k_tools": "tool use b (GSM8K with tools)",
}


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _episodes(path: Path) -> list[dict]:
    return [{"id": row["id"], **row["samples"][0]} for row in json.loads(path.read_text())]


def load_parts(model_dir: Path) -> tuple[dict, dict]:
    """Per-item scores for each part, and per-item cut-off flags for IFEval and the tool episodes."""
    scores = {"instruction following (IFEval prompt strict)": {}}
    for g in _jsonl(model_dir / "ifeval_scores.jsonl"):
        scores["instruction following (IFEval prompt strict)"][g["id"]] = float(g["prompt_strict"])
    for name, label in HALO_PARTS.items():
        scores[label] = {e["id"]: float(bool(e.get("success"))) for e in _episodes(model_dir / f"{name}.json")}
    scores["tool use a (function calls)"] = {
        g["id"]: float(g["correct"]) for g in _jsonl(model_dir / "toolcall_scores.jsonl")
    }
    if (model_dir / "mcp_scores.jsonl").exists():
        scores["tool use c (MCP probe)"] = {
            g["id"]: float(g["correct"]) for g in _jsonl(model_dir / "mcp_scores.jsonl")
        }
    cutoffs = {
        "IFEval replies": {
            r["id"]: float(r["finish_reason"] == "length") for r in _jsonl(model_dir / "ifeval_replies.jsonl")
        },
        "GSM8K-with-tools episodes": {
            e["id"]: float(e["stats"]["length_capped"]) for e in _episodes(model_dir / "gsm8k_tools.json")
        },
    }
    return scores, cutoffs


def paired(base: dict, tuned: dict, rng: random.Random) -> dict:
    """Shares in percent, their difference and its paired bootstrap 95% interval over the items both models have."""
    keys = sorted(set(base) & set(tuned))
    if not keys:
        raise ValueError("the two models share no items: compare runs of the same sets")
    diffs = [tuned[k] - base[k] for k in keys]
    boots = sorted(sum(rng.choice(diffs) for _ in keys) / len(keys) for _ in range(RESAMPLES))
    a, b = sum(base[k] for k in keys) / len(keys), sum(tuned[k] for k in keys) / len(keys)
    return {
        "n": len(keys),
        "base": round(100 * a, 1),
        "tuned": round(100 * b, 1),
        "diff": round(100 * (b - a), 1),
        "low": round(100 * boots[int(0.025 * RESAMPLES)], 1),
        "high": round(100 * boots[int(0.975 * RESAMPLES) - 1], 1),
    }


def compare(run: Path) -> dict:
    base_scores, base_cut = load_parts(run / "model0")
    tuned_scores, tuned_cut = load_parts(run / "model1")
    rng = random.Random(0)
    if base_scores.keys() != tuned_scores.keys():
        raise ValueError(f"the runs measured different parts: {sorted(base_scores.keys() ^ tuned_scores.keys())}")
    parts = {label: paired(base_scores[label], tuned_scores[label], rng) for label in base_scores}
    for row in parts.values():
        row["verdict"] = "CLEAR DROP" if row["high"] < 0 else ("clear gain" if row["low"] > 0 else "no clear change")
    cutoffs = {label: paired(base_cut[label], tuned_cut[label], rng) for label in base_cut}
    for row in cutoffs.values():
        row["verdict"] = "CLEARLY MORE" if row["low"] > 0 else "not clearly more"
    passed = all(r["verdict"] != "CLEAR DROP" for r in parts.values()) and all(
        r["verdict"] != "CLEARLY MORE" for r in cutoffs.values()
    )
    return {"parts": parts, "cutoffs": cutoffs, "passes": passed}


def main() -> int:
    run = Path(sys.argv[1])
    result = compare(run)
    (run / "compare_general.json").write_text(json.dumps(result, indent=1) + "\n")
    for title, rows in (("score", result["parts"]), ("cut off", result["cutoffs"])):
        for label, r in rows.items():
            print(  # noqa: T201
                f"{title:8} {label:46} n={r['n']:4}  base {r['base']:5.1f}  tuned {r['tuned']:5.1f}  "
                f"diff {r['diff']:+5.1f}  95% [{r['low']:+5.1f}, {r['high']:+5.1f}]  {r['verdict']}"
            )
    print("PASSES the general-ability rule" if result["passes"] else "FAILS the general-ability rule")  # noqa: T201
    return 0 if result["passes"] else 1


if __name__ == "__main__":
    sys.exit(main())
