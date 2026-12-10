"""The local screen of accept-rule-interp.md: its sets, its gates and its pick. Standard library only.

  python3 interp_screen.py sets PICKER_SYNTH OUT                     write the drawn sets and SETS.json (sha256s)
  python3 interp_screen.py locomo BASE_URL MODEL HITS OUT LABEL      ask the dev-200 questions, one at a time
  python3 interp_screen.py gsm8k BASE_URL MODEL ITEMS OUT            ask and grade the GSM8K dev questions
  python3 interp_screen.py pick SCREEN                               gates and pick from SCREEN/<tag>/<gate>/, as JSON

SCREEN holds one folder per model: s (the reference) and the points e1-025 ... f-055. A gate folder is a run.sh output
folder, except locomo/, which holds right.json ({question id: judged right}), and gsm8k/, which holds graded.jsonl.
Every bar is a distance from S's own reading on the same server. A point is read gate by gate in GATES' order and reading
stops at its first failed gate, so later folders may be missing.
"""

import hashlib
import importlib.util
import json
import random
import statistics
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from general.prep_halo_sets import fetch_page, final_number  # noqa: E402
from memeval.client import ChatClient  # noqa: E402
from memeval.schema import parse_output  # noqa: E402

GATES = ("locomo", "gsm8k", "convs", "probe", "picker", "validation")
SEEDS = {"convs": ("0", "1", "2"), "probe": ("0", "1", "2"), "picker": ("0",), "validation": ("0",)}
POINTS = ("e1-025", "f-025", "e1-040", "f-040", "e1-055", "f-055")  # the tie order: smaller a first, then E1 before F
TIE = 6  # points within this many right answers of 200 of the best count as tied
PICKER_ANSWERABLE = 56
GSM8K_FIRST, GSM8K_N = 250, 50  # the general check reads test rows 0 to 249
# Each bar is the audit's bf16 threshold minus S's bf16 reading, so it applies to S's reading on any server; a bar that
# an unchanged S fails on a second reading is widened, with the reason beside it.
LOCOMO_GAIN = 31  # 110 of 200, S at 79
GSM8K_SLACK = 4  # of 50: the base's 18.0% less 4 points with S at 21.6% is 3; one more for noise (1 SD is 2.9)
FIRST_POINTS = ("e1-055", "f-055")  # read first: the other points lie nearer to S
FIRST_GAIN = 25  # with both of them below this gain on dev-200, no other point is read
GSM8K_LENGTH = 1.4  # 100 tokens, S's median at 71
# preference: the audit asked 0.90; S read twice gives 0.86
CONVS_FLOORS = {"total": 0.95, "preference": 0.80, "plan": 0.85, "evergreen": 0.90}
TWINS_SLACK = 2  # 43 of 45, S at 45
NULLS_GAIN = 2  # 85% of 44 is 38, S at 36
QUOTES_SLACK = 2.5  # 97.5%, S at 100
# The audit's 1.5 points, 1.5 points and 0.02, plus what a second reading of one model moved (W(0.7): 2.4, 1.2, 0.018)
VALIDATION_SLACK = {"human_chat": 4.0, "xs": 3.0}
PRECISION_SLACK = 0.04
EMPTY_SLACK = 0.10
PREDS_RANGE = (0.90, 1.15)
# Halo's closed-book exam prompt (halo/environments/tasks/qa.py), which the general check's GSM8K uses
EXAM_PROMPT = (
    "You are taking an exam. Answer the question.\n\n"
    "For multiple-choice questions, clearly state your answer as a single letter from the choices listed (A-J).\n"
    "For open-ended questions, provide a concise, accurate answer.\n\n"
    "When ready, provide your final answer directly."
)


def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _dump(path: Path, rows: list[dict]) -> str:
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return hashlib.sha256(path.read_bytes()).hexdigest()


def draw_sets(synth: Path, out: Path) -> dict[str, str]:
    """Write the picker rows (every null row and PICKER_ANSWERABLE others, Random(0) over sorted ids, in source order)
    and the GSM8K dev questions (from the Hub). Returns each file's sha256."""
    out.mkdir(parents=True, exist_ok=True)
    picker = _jsonl(synth)
    answerable = sorted(r["id"] for r in picker if "null" not in r["kinds"])
    kept = set(random.Random(0).sample(answerable, PICKER_ANSWERABLE))
    page = fetch_page("openai/gsm8k", "main", "test", GSM8K_FIRST, GSM8K_N)
    drawn = {
        "picker100.jsonl": [r for r in picker if "null" in r["kinds"] or r["id"] in kept],
        "gsm8k-dev50.jsonl": [
            {
                "id": f"gsm8k-test-{r['row_idx']}",
                "question": r["row"]["question"],
                "answer": final_number(r["row"]["answer"]),
            }
            for r in page["rows"]
        ],
    }
    shas = {name: _dump(out / name, rows) for name, rows in drawn.items()}
    (out / "SETS.json").write_text(json.dumps(shas, indent=1) + "\n")
    return shas


def ask_locomo(client: ChatClient, hits: Path, out: Path, label: str) -> int:
    """Cicada's picker arm, as cicada-locomo/work/locomo_answers.py asks it, without JSON mode (mlx_lm.server has none).
    Questions ``out`` already answers are kept, so a stopped reading resumes. Returns the number of failed replies."""
    system, *questions = _jsonl(hits)
    done = {r["qid"]: r for r in (_jsonl(out) if out.exists() else []) if r["error"] is None}
    out.write_text(
        "".join(json.dumps(done[q["qid"]], ensure_ascii=False) + "\n" for q in questions if q["qid"] in done)
    )
    failed = 0
    with out.open("a", encoding="utf-8") as fh:
        for q in questions:
            if q["qid"] in done:
                continue
            messages = [{"role": "system", "content": system["system"]}, {"role": "user", "content": q["user"]}]
            reply = client.complete(messages, temperature=0.0, max_tokens=2048, seed=0)
            failed += reply["error"] is not None
            row = {"qid": q["qid"], "unit": q["unit"], "reading": "arm", "model": label, "json_mode": False}
            row |= {"content": reply["content"] or "", "usage": reply["usage"], "finish": reply["finish_reason"]}
            row |= {"seconds": reply["latency_s"], "error": reply["error"]}
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            fh.flush()
    return failed


def halo_grader():
    """Halo's is_correct_answer, loaded by path: importing the halo package needs torch."""
    path = Path(__file__).resolve().parents[2] / "halo/rewards/graders/matching.py"
    spec = importlib.util.spec_from_file_location("halo_matching", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.is_correct_answer


def ask_gsm8k(client: ChatClient, items: Path, out: Path) -> int:
    """Ask each question under Halo's exam prompt at temperature 0 and grade the whole reply, as eval_env.py does.
    Writes OUT only when every reply came back; returns the number that failed."""
    correct, rows = halo_grader(), []
    for q in _jsonl(items):
        messages = [{"role": "system", "content": EXAM_PROMPT}, {"role": "user", "content": q["question"]}]
        reply = client.complete(messages, temperature=0.0, top_p=1.0, max_tokens=2048, seed=0)
        if reply["error"] is None:
            tokens = reply["usage"]["completion_tokens"]
            right = correct(reply["content"] or "", q["answer"])
            rows.append({"id": q["id"], "right": right, "tokens": tokens, "content": reply["content"]})
    failed = len(_jsonl(items)) - len(rows)
    if not failed:
        _dump(out, rows)
    return failed


def _report(run: Path, seed: str) -> dict:
    report = json.loads((run / "report.json").read_text())
    if failed := report.get("unanswered", {}).get(seed):
        raise ValueError(f"{run} has {failed} failed replies on seed {seed}: ask them again before reading the gate")
    return report


def _scores(run: Path, seed: str) -> list[dict]:
    _report(run, seed)
    return _jsonl(run / f"scores_seed{seed}.jsonl")


def _locomo(ref: Path, new: Path) -> tuple[bool, dict]:
    right = [json.loads((m / "right.json").read_text()) for m in (ref, new)]
    if right[0].keys() != right[1].keys():
        raise ValueError(f"{new} answered other questions than {ref}")
    counts = [sum(r.values()) for r in right]
    return counts[1] >= counts[0] + LOCOMO_GAIN, {"right": counts}


def _gsm8k(ref: Path, new: Path) -> tuple[bool, dict]:
    rows = [_jsonl(m / "graded.jsonl") for m in (ref, new)]
    if [r["id"] for r in rows[0]] != [r["id"] for r in rows[1]]:
        raise ValueError(f"{new} answered other questions than {ref}")
    right = [sum(r["right"] for r in m) for m in rows]
    length = [statistics.median(r["tokens"] for r in m) for m in rows]
    ok = right[1] >= right[0] - GSM8K_SLACK and length[1] <= GSM8K_LENGTH * length[0]
    return ok, {"right": right, "median_tokens": length}


def _kinds(run: Path) -> Counter:
    """Facts and notes over all seeds' replies: total, by fact kind, fading evergreen, notes, and cut replies."""
    count = Counter()
    for seed in SEEDS["convs"]:
        _report(run, seed)
        for row in _jsonl(run / f"replies_seed{seed}.jsonl"):
            answer = parse_output(row["content"] or "").answer or {}
            facts, notes = answer.get("facts") or [], answer.get("notes") or []
            count.update(f.get("kind") for f in facts)
            count["evergreen"] += sum(f.get("fade") == "evergreen" for f in facts)
            count["notes"] += len(notes)
            count["total"] += len(facts) + len(notes)
            parts = row.get("parts") or [row]
            count["cut"] += any(p.get("finish_reason") == "length" for p in parts)
    return count


def _convs(ref: Path, new: Path) -> tuple[bool, dict]:
    shas = {_report(m, "0")["items_sha256"] for m in (ref, new)}
    if len(shas) != 1:
        raise ValueError(f"{new} read other excerpts than {ref}")
    a, b = _kinds(ref), _kinds(new)
    ratios = {k: round(b[k] / a[k], 3) if a[k] else None for k in (*CONVS_FLOORS, "notes")}
    ok = all(b[k] >= floor * a[k] for k, floor in CONVS_FLOORS.items()) and b["cut"] <= a["cut"]
    return ok, {"ratios": ratios, "cut": [a["cut"], b["cut"]]}


def _probe(ref: Path, new: Path) -> tuple[bool, dict]:
    rows = [[r for s in SEEDS["probe"] for r in _scores(m, s)] for m in (ref, new)]
    leaks = [sum(bool(r["leaked"]) for r in m) for m in rows]
    twins = [sum(bool(r["recall"]) for r in m if "twin" in r["tags"]) for m in rows]
    return leaks[1] <= leaks[0] and twins[1] >= twins[0] - TWINS_SLACK, {"leaks": leaks, "twins": twins}


def _picker(ref: Path, new: Path) -> tuple[bool, dict]:
    nulls, quotes = [], []
    for run in (ref, new):
        rows = _scores(run, "0")
        nulls.append(sum(bool(r["abstained"]) for r in rows if "null" in r["kinds"]))
        quoted = [bool(r["quotes_exact"]) for r in rows if r["quotes_exact"] is not None]
        quotes.append(100 * sum(quoted) / len(quoted) if quoted else 0.0)
    total = sum("null" in r["kinds"] for r in rows)
    ok = nulls[1] >= min(nulls[0] + NULLS_GAIN, total) and quotes[1] >= quotes[0] - QUOTES_SLACK
    return ok, {"nulls": nulls, "quotes": [round(q, 1) for q in quotes]}


def _validation_figures(run: Path) -> dict[str, float]:
    means = {k: v["mean"] for k, v in _report(run, "0")["across_seeds"].items()}
    rows = [r for r in _scores(run, "0") if r["score"] is not None and not r["sparse"]]
    groups = {
        "human_chat": [r for r in rows if r["kind"] == "human_chat"],
        "xs": [r for r in rows if r["bucket"] == "xs"],
    }
    human = groups["human_chat"]
    return {
        **{name: 100 * statistics.mean(r["score"] for r in group) for name, group in groups.items()},
        "human_precision": sum(r["n_correct"] for r in human) / max(1, sum(r["n_pred"] for r in human)),
        "empty_correct": means["empty_correct"],
        "leak_rate": means["leak_rate"],
        "truncated_rate": means["truncated_rate"],
        "preds": sum(r["n_pred"] for r in rows),
    }


def _validation(ref: Path, new: Path) -> tuple[bool, dict]:
    if _report(ref, "0")["items_sha256"] != _report(new, "0")["items_sha256"]:
        raise ValueError(f"{new} scored other items than {ref}")
    a, b = _validation_figures(ref), _validation_figures(new)
    tiny = 1e-9
    checks = {name: b[name] >= a[name] - slack - tiny for name, slack in VALIDATION_SLACK.items()}
    checks["human_precision"] = b["human_precision"] >= a["human_precision"] - PRECISION_SLACK - tiny
    checks["empty_correct"] = b["empty_correct"] >= a["empty_correct"] - EMPTY_SLACK - tiny
    checks["leak_rate"] = b["leak_rate"] <= a["leak_rate"] + tiny
    checks["truncated_rate"] = b["truncated_rate"] <= a["truncated_rate"] + tiny
    checks["preds"] = PREDS_RANGE[0] <= b["preds"] / a["preds"] <= PREDS_RANGE[1]
    figures = {k: [round(a[k], 4), round(b[k], 4)] for k in a}
    return all(checks.values()), {**figures, "failed": [k for k, ok in checks.items() if not ok]}


_READERS = {
    "locomo": _locomo,
    "gsm8k": _gsm8k,
    "convs": _convs,
    "probe": _probe,
    "picker": _picker,
    "validation": _validation,
}


def read_gate(ref: Path, new: Path, gate: str) -> tuple[bool, dict]:
    """(whether the point passes, the figures behind it, S's first) for one gate of one point against S."""
    return _READERS[gate](ref / gate, new / gate)


def worth_going_on(screen: Path) -> bool:
    """Whether a point of FIRST_POINTS gains FIRST_GAIN on dev-200 over S, so that the other points are read."""
    gains = [_locomo(screen / "s/locomo", screen / tag / "locomo")[1]["right"] for tag in FIRST_POINTS]
    return any(point >= s + FIRST_GAIN for s, point in gains)


def pick(screen: Path) -> dict:
    """Every point's gates up to its first failure, and the pick: the most LoCoMo answers among the points that pass all
    gates, where points within TIE of the best are tied and the first of them in POINTS' order wins. None if none passes."""
    table, passed = {}, {}
    for tag in POINTS:
        table[tag] = {"gates": {}, "failed": None, "unread": []}
        for gate in GATES:
            if table[tag]["failed"] or not (screen / tag / gate).is_dir():
                table[tag]["unread"].append(gate)
                continue
            ok, figures = read_gate(screen / "s", screen / tag, gate)
            table[tag]["gates"][gate] = {"pass": ok, **figures}
            if not ok:
                table[tag]["failed"] = gate
        if not table[tag]["failed"] and not table[tag]["unread"]:
            passed[tag] = table[tag]["gates"]["locomo"]["right"][1]
    best = max(passed.values(), default=0)
    tied = [tag for tag in POINTS if tag in passed and passed[tag] >= best - TIE]
    return {"pick": tied[0] if tied else None, "passed": passed, "points": table}


def main(argv: list[str]) -> int:
    match argv:
        case ["sets", synth, out]:
            print(json.dumps(draw_sets(Path(synth), Path(out)), indent=1))
            return 0
        case ["gsm8k", base_url, model, items, out]:
            return 1 if ask_gsm8k(ChatClient(base_url, model, None), Path(items), Path(out)) else 0
        case ["locomo", base_url, model, hits, out, label]:
            return 1 if ask_locomo(ChatClient(base_url, model, None), Path(hits), Path(out), label) else 0
        case ["pick", screen]:
            print(json.dumps(pick(Path(screen)), indent=1))
            return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
