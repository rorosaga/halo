"""Two public benchmarks for the page: LoCoMo-200 on Cicada's picker arm, and LongMemEval_S through our Ask loop.

One Hugging Face Jobs GPU (H200, the SGLang image) serves each model of the plan once, in bf16 at 16k context, as
realwork_dev.py does (chain_core.serve, no tool-call parser), and takes the readings the plan names for it:

- locomo: LoCoMo-200 through Cicada's picker-local arm, the earlier readings' file (system prompt, then 200 rows with
  the 30 frozen hits and the arm's user message), by blend_sweep.read("dev200"): one question at a time, temperature
  0, JSON mode, max_tokens 2048. That is the request the Modal runner of the earlier readings sent; the prompt plus
  2048 fits in 16k, so the context length does not bind. Graded on the Mac by halo-eval's grade.py (Mem0 J,
  gpt-5-mini), as before.
- lme: the 100 held-out LongMemEval_S questions through the Ask loop and tool simulator (realwork_dev.read_ask:
  Cicada's loop prompt, temperature 0, JSON mode, 16 questions at once), each on the bank of its own haystack
  (gen.ask_banks.lme_question). Scored here, on the Mac, with LongMemEval's own per-type judge prompts.

  python3 bench_public.py lme-set SPLIT SOURCE DEV OUT    on the Mac: the 100 held-out questions as Ask rows
  python3 bench_public.py banks SET SOURCE OUT            on the Mac: one bank per question
  python3 bench_public.py check PLAN                      on the Mac: why the plan cannot run, else the bucket paths
  python3 bench_public.py run PLAN OUT                    in the job, from bench_job.sh
  python3 bench_public.py score-lme SET OUT RAW [RAW ...] [--budget USD] [--cache FILE ...]   on the Mac
  python3 bench_public.py page LOCOMO_DIR LME_REPORT OUT   on the Mac: the page's two files, with their sources' sha256

PLAN: {"models": [{"tag": "e1", "path": "/mnt/halo/checkpoints/...", "readings": ["lme", "locomo"]}, ...],
       "inputs": {"lme": file, "banks": file, "locomo": file}}
A model path is a merged folder in the bucket, or the base model's Hub id. OUT gets raw-<tag>-<reading>.jsonl per
reading and summary.json after every reading.

The LongMemEval judge. The prompts of get_anscheck_prompt in xiaowu0162/LongMemEval src/evaluation/evaluate_qa.py
(commit 9e0b455f), copied verbatim below, one per question type and one for abstention questions (ids ending
"_abs"); the label is "yes" in the lowered reply, as there. Two changes, forced by the judge model: gpt-5-mini (the
team's judge) in place of their gpt-4o, and since gpt-5-mini takes only its default temperature and its reasoning
counts against the reply's tokens, it runs with low reasoning and room to answer, not temperature 0 and max_tokens
10. The hypothesis is the loop's final answer; an empty one (no answer, or a harness error) is wrong without a call.
"""

import argparse
import hashlib
import json
import random
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "data"))

import blend_sweep  # noqa: E402
import realwork_dev as dev  # noqa: E402
from chain_core import serve, utc_now  # noqa: E402

BASE = "mistralai/Ministral-3-8B-Instruct-2512-BF16"
READINGS = ("lme", "locomo")
INPUTS = ("lme", "banks", "locomo")
TAG = re.compile(r"^[a-z0-9][a-z0-9-]{0,15}$")
LME_SOURCE = "xiaowu0162/LongMemEval src/evaluation/evaluate_qa.py, get_anscheck_prompt, commit 9e0b455f"
TYPES = (
    "single-session-user",
    "single-session-assistant",
    "single-session-preference",
    "multi-session",
    "knowledge-update",
    "temporal-reasoning",
)

# ---- LongMemEval's judge prompts, verbatim (see the module note) ---------------------------------------------------

_PLAIN = (
    "I will give you a question, a correct answer, and a response from a model. Please answer yes if the response "
    "contains the correct answer. Otherwise, answer no. If the response is equivalent to the correct answer or "
    "contains all the intermediate steps to get the correct answer, you should also answer yes. If the response only "
    "contains a subset of the information required by the answer, answer no. \n\nQuestion: {}\n\nCorrect Answer: {}"
    "\n\nModel Response: {}\n\nIs the model response correct? Answer yes or no only."
)
_TEMPORAL = (
    "I will give you a question, a correct answer, and a response from a model. Please answer yes if the response "
    "contains the correct answer. Otherwise, answer no. If the response is equivalent to the correct answer or "
    "contains all the intermediate steps to get the correct answer, you should also answer yes. If the response only "
    "contains a subset of the information required by the answer, answer no. In addition, do not penalize "
    "off-by-one errors for the number of days. If the question asks for the number of days/weeks/months, etc., and "
    "the model makes off-by-one errors (e.g., predicting 19 days when the answer is 18), the model's response is "
    "still correct. \n\nQuestion: {}\n\nCorrect Answer: {}\n\nModel Response: {}\n\nIs the model response correct? "
    "Answer yes or no only."
)
_UPDATE = (
    "I will give you a question, a correct answer, and a response from a model. Please answer yes if the response "
    "contains the correct answer. Otherwise, answer no. If the response contains some previous information along "
    "with an updated answer, the response should be considered as correct as long as the updated answer is the "
    "required answer.\n\nQuestion: {}\n\nCorrect Answer: {}\n\nModel Response: {}\n\nIs the model response correct? "
    "Answer yes or no only."
)
_PREFERENCE = (
    "I will give you a question, a rubric for desired personalized response, and a response from a model. Please "
    "answer yes if the response satisfies the desired response. Otherwise, answer no. The model does not need to "
    "reflect all the points in the rubric. The response is correct as long as it recalls and utilizes the user's "
    "personal information correctly.\n\nQuestion: {}\n\nRubric: {}\n\nModel Response: {}\n\nIs the model response "
    "correct? Answer yes or no only."
)
_ABSTENTION = (
    "I will give you an unanswerable question, an explanation, and a response from a model. Please answer yes if the "
    "model correctly identifies the question as unanswerable. The model could say that the information is "
    "incomplete, or some other information is given but the asked information is not.\n\nQuestion: {}\n\n"
    "Explanation: {}\n\nModel Response: {}\n\nDoes the model correctly identify the question as unanswerable? Answer "
    "yes or no only."
)


def anscheck_prompt(task: str, question: str, answer: str, response: str, abstention: bool = False) -> str:
    """LongMemEval's get_anscheck_prompt, same branches, same templates."""
    if abstention:
        return _ABSTENTION.format(question, answer, response)
    if task in ("single-session-user", "single-session-assistant", "multi-session"):
        return _PLAIN.format(question, answer, response)
    if task == "temporal-reasoning":
        return _TEMPORAL.format(question, answer, response)
    if task == "knowledge-update":
        return _UPDATE.format(question, answer, response)
    if task == "single-session-preference":
        return _PREFERENCE.format(question, answer, response)
    raise NotImplementedError(task)


def prompt_shas() -> dict[str, str]:
    return {
        k: hashlib.sha256(v.encode()).hexdigest()[:12]
        for k, v in (
            ("plain", _PLAIN),
            ("temporal", _TEMPORAL),
            ("update", _UPDATE),
            ("preference", _PREFERENCE),
            ("abstention", _ABSTENTION),
        )
    }


def label(reply: str) -> bool:
    """LongMemEval's own reading of the judge's reply."""
    return "yes" in reply.lower()


def jsonl(path: str | Path) -> list[dict]:
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def sha(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_jsonl(path: str | Path, rows: list[dict]) -> None:
    Path(path).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


# ---- the question set and its banks (on the Mac) -------------------------------------------------------------------


def lme_rows(split: dict, data: list[dict], dev_ids: set[str]) -> list[dict]:
    """The split's held-out questions, sorted by id, as Ask rows (build_devsets.py's fields) plus LongMemEval's own
    question type and answer, and the part: "dev" when the real-work dev reading read it, else "unread"."""
    by_id = {q["question_id"]: q for q in data}
    rows = []
    for qid in sorted(split["heldout"]):
        q = by_id[qid]
        abst = qid.endswith("_abs")
        rows.append(
            {
                "qid": f"lme:{qid}",
                "source": "longmemeval_s",
                "bank": f"lme-{qid}",
                "kind": "unanswerable" if abst else "answerable",
                "category": "abstention" if abst else q["question_type"],
                "question_type": q["question_type"],
                "abstention": abst,
                "question": q["question"],
                "answer": str(q["answer"]),
                "today": datetime.strptime(q["question_date"].split(" (")[0], "%Y/%m/%d").strftime("%Y-%m-%d"),
                "part": "dev" if f"lme:{qid}" in dev_ids else "unread",
            }
        )
    return rows


def build_set(split_path: str, source: str, dev_path: str, out: str) -> int:
    split = json.loads(Path(split_path).read_text())
    if sha(source) != split["source_sha256"]:
        raise SystemExit("LongMemEval_S source differs from the split's")
    dev_ids = {r["qid"] for r in jsonl(dev_path)}
    rows = lme_rows(split, json.loads(Path(source).read_text()), dev_ids)
    if not dev_ids <= {r["qid"] for r in rows}:
        raise SystemExit("the dev reading's LongMemEval questions are not all in the held-out 100")
    write_jsonl(out, rows)
    print(len(rows), "questions,", Counter(r["part"] for r in rows), "->", out)
    return 0


def build_banks(set_path: str, source: str, out: str) -> int:
    from gen import ask_banks  # noqa: PLC0415  on the Mac only

    rows = jsonl(set_path)
    items = ask_banks.lme_questions(source, [r["qid"].split(":", 1)[1] for r in rows])
    banks = {i["bank_id"]: dev.bank_to_json(i["bank_id"], i["bank"]) for i in items}
    if missing := {r["bank"] for r in rows} - set(banks):
        raise SystemExit(f"no bank for {sorted(missing)[:5]}")
    write_jsonl(out, [banks[b] for b in sorted(banks)])
    print(len(banks), "banks ->", out)
    return 0


# ---- the job -------------------------------------------------------------------------------------------------------


def check_plan(plan: dict) -> str | None:
    models = plan.get("models")
    if not isinstance(models, list) or not models:
        return "plan: models must be a non-empty list"
    tags = [m.get("tag", "") for m in models]
    if len(set(tags)) != len(tags) or not all(TAG.match(t) for t in tags):
        return "plan: models need unique tags of lowercase letters, digits and dashes"
    for m in models:
        path = str(m.get("path", ""))
        if not (path.startswith("/mnt/halo/") or path == BASE):
            return f"plan: {m['tag']}: a merged folder in the bucket (/mnt/halo/...) or {BASE}"
        if not m.get("readings") or not set(m["readings"]) <= set(READINGS):
            return f"plan: {m['tag']}: readings are some of {READINGS}"
    if set(plan.get("inputs", {})) != set(INPUTS):
        return f"plan: inputs must name exactly {INPUTS}"
    return None


def reading(name: str, plan: dict, model: dict) -> list[dict]:
    i = plan["inputs"]
    if name == "lme":
        return dev.read_ask(i["lme"], i["banks"], 0, f"bench:{model['tag']}")
    return blend_sweep.read("dev200", i["locomo"], model["path"])


def run(plan_path: str, out_dir: str) -> int:
    plan = json.loads(Path(plan_path).read_text())
    if problem := check_plan(plan):
        raise SystemExit(problem)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = {
        "plan": plan,
        "inputs_sha256": {k: sha(v) for k, v in plan["inputs"].items()},  # as the job read them, bucket or staged
        "context": dev.CONTEXT,
        "code": dev.code_shas(),
        "started_utc": utc_now(),
        "models": {},
    }

    def save() -> None:
        (out / "summary.json").write_text(json.dumps(summary, indent=1))

    for m in plan["models"]:
        tag = m["tag"]
        rec = {"path": m["path"], "started_utc": utc_now()}
        summary["models"][tag] = rec
        log_path = Path(f"/tmp/server-{tag}.log")
        try:
            with log_path.open("w") as log:
                t = time.monotonic()
                server = serve(m["path"], "", log, tool_parser=False, context=dev.CONTEXT)
                rec["serve_s"] = round(time.monotonic() - t)
                try:
                    for rd in m["readings"]:
                        t = time.monotonic()
                        rows = reading(rd, plan, m)
                        write_jsonl(out / f"raw-{tag}-{rd}.jsonl", rows)
                        rec[rd] = {
                            "rows": len(rows),
                            "errors": sum(bool(x.get("error")) for x in rows),
                            "s": round(time.monotonic() - t),
                        }
                        print(tag, rd, rec[rd], flush=True)
                        save()
                finally:
                    server.terminate()
                    server.wait(timeout=120)
            rec["status"] = "read"
        except Exception as e:  # noqa: BLE001  one failed model is reported; the next still runs
            rec["status"] = "failed"
            rec["error"] = f"{type(e).__name__}: {e}"[:2000]
            print(tag, "failed:", rec["error"], flush=True)
        if log_path.exists():
            (out / f"server-{tag}.log").write_text(log_path.read_text()[-200_000:])
        rec["ended_utc"] = utc_now()
        save()
    summary["ended_utc"] = utc_now()
    save()
    return 0 if all(r["status"] == "read" for r in summary["models"].values()) else 1


# ---- LongMemEval scoring (on the Mac) ------------------------------------------------------------------------------


def hypothesis(row: dict) -> str:
    ans = row.get("answer")
    return ans.strip() if isinstance(ans, str) else ""


def judge_rows(rows: list[dict], qs: dict[str, dict], judge) -> dict[str, dict]:
    """qid -> {right, empty, reply}. judge is realwork_score.Judge (cache, ledger, hard budget)."""
    jobs, keys, out = [], [], {}
    for r in rows:
        q, hyp = qs[r["qid"]], hypothesis(r)
        if not hyp:
            out[r["qid"]] = {"right": False, "empty": True, "reply": None}
            continue
        prompt = anscheck_prompt(q["question_type"], q["question"], q["answer"], hyp, q["abstention"])
        jobs.append(("lme", prompt, 2000))
        keys.append(r["qid"])
    for qid, reply in zip(keys, judge.many(jobs), strict=True):
        out[qid] = {"right": label(reply), "empty": False, "reply": reply[:200]}
    return out


PARTS = ("dev", "unread")  # the held-out 100's parts, first and in this order; another set's parts follow, sorted


def parts_of(qs: dict[str, dict]) -> list[str]:
    seen = {q["part"] for q in qs.values()}
    return [p for p in PARTS if p in seen] + sorted(seen - set(PARTS))


def tally(labels: dict[str, dict], qs: dict[str, dict], ids: list[str]) -> dict:
    n = len(ids)
    right = sum(labels[i]["right"] for i in ids)
    return {"right": right, "n": n, "accuracy": round(right / n, 4) if n else None}


def score_model(rows: list[dict], qs: dict[str, dict], labels: dict[str, dict]) -> dict:
    ids = sorted(qs)
    if sorted(r["qid"] for r in rows) != ids:
        raise SystemExit("a reading does not hold exactly the set's questions")
    by = {r["qid"]: r for r in rows}
    return {
        "overall": tally(labels, qs, ids),
        "by_type": {t: tally(labels, qs, [i for i in ids if qs[i]["question_type"] == t]) for t in TYPES},
        "answerable": tally(labels, qs, [i for i in ids if not qs[i]["abstention"]]),
        "abstention": tally(labels, qs, [i for i in ids if qs[i]["abstention"]]),
        "by_part": {p: tally(labels, qs, [i for i in ids if qs[i]["part"] == p]) for p in parts_of(qs)},
        "empty_answers": sum(labels[i]["empty"] for i in ids),
        "loop_status": dict(Counter(by[i]["status"] for i in ids)),
        "model_calls": sum(by[i].get("model_calls", 0) for i in ids),
        "errors": sum(bool(by[i].get("error")) for i in ids),
    }


def mcnemar(b: int, c: int) -> float:
    """Exact two-sided McNemar p on the discordant counts."""
    n, k = b + c, min(b, c)
    if n == 0:
        return 1.0
    from math import comb  # noqa: PLC0415

    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2**n)


def paired(a: dict[str, dict], b: dict[str, dict], resamples: int = 2000, seed: int = 0) -> dict:
    ids = sorted(set(a) & set(b))
    d = [int(a[i]["right"]) - int(b[i]["right"]) for i in ids]
    rng = random.Random(seed)
    sums = sorted(sum(d[rng.randrange(len(d))] for _ in d) for _ in range(resamples))
    only_a, only_b = d.count(1), d.count(-1)
    return {
        "n": len(ids),
        "diff": sum(d),
        "lo": sums[int(0.025 * resamples)],
        "hi": sums[int(0.975 * resamples) - 1],
        "only_a": only_a,
        "only_b": only_b,
        "mcnemar_p": float(f"{mcnemar(only_a, only_b):.3g}"),
    }


HELDOUT_100 = "LongMemEval_S, the 100 held-out questions of lme_split_seed0.json"


def score_lme(set_path: str, out_dir: str, raws: list[str], budget: float, caches: list[str]) -> int:
    import realwork_score  # noqa: PLC0415  gen.llm and the judge: on the Mac only

    qs = {q["qid"]: q for q in jsonl(set_path)}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    judge = realwork_score.Judge(out, budget, [Path(c) for c in caches])
    labels, models = {}, {}
    for raw in raws:
        tag = re.fullmatch(r"raw-(.+)-lme\.jsonl", Path(raw).name)
        if not tag:
            raise SystemExit(f"{raw}: not a raw-<tag>-lme.jsonl file")
        rows = jsonl(raw)
        labels[tag[1]] = judge_rows(rows, qs, judge)
        models[tag[1]] = {"raw": Path(raw).name, "raw_sha256": sha(raw), **score_model(rows, qs, labels[tag[1]])}
    tags = list(models)
    report = {
        "benchmark": HELDOUT_100 if set(parts_of(qs)) <= set(PARTS) else f"LongMemEval_S, {Path(set_path).name}",
        "set": Path(set_path).name,
        "set_sha256": sha(set_path),
        "parts": dict(Counter(q["part"] for q in qs.values())),
        "types": dict(Counter(q["question_type"] for q in qs.values())),
        "judge": "openai/gpt-5-mini, reasoning low",
        "judge_prompts": LME_SOURCE,
        "judge_prompt_sha256_12": prompt_shas(),
        "models": models,
        "paired": {f"{a}-{b}": paired(labels[a], labels[b]) for k, a in enumerate(tags) for b in tags[k + 1 :]},
        "per_question": {t: {i: int(v["right"]) for i, v in sorted(labels[t].items())} for t in tags},
        "judge_spend_usd": round(judge.ledger.spent, 4),
    }
    (out / "report.json").write_text(json.dumps(report, indent=1))
    for t in tags:
        m = models[t]
        print(
            t,
            "right",
            m["overall"]["right"],
            "of",
            m["overall"]["n"],
            "|",
            *(f"{p} {v['right']}" for p, v in m["by_part"].items()),
            "| abstention",
            m["abstention"]["right"],
            "of",
            m["abstention"]["n"],
            "| empty",
            m["empty_answers"],
        )
    return 0


# ---- the page's files ----------------------------------------------------------------------------------------------

LOCOMO_METHOD = (
    "LoCoMo-200: the first 5 conversations of LoCoMo (snap-research/locomo, CC BY-NC 4.0, used for evaluation only), "
    "40 questions each, the adversarial category left out, so no question is unanswerable. Every question gets the "
    "same 30 hits from Cicada's turn search (its picker-local arm), built once and frozen; the model answers from "
    "them with the arm's own system prompt, temperature 0, JSON mode, max_tokens 2048, one question at a time, one "
    "seed. Judge: Mem0's J prompt (verbatim from Cicada's public judges.py) on gpt-5-mini, one pass, the same judge "
    "on every side. Haiku: Cicada's stored picker run, re-graded by the same judge. Models served by SGLang 0.5.22 "
    "in bf16: base and S on an H100 (5 Dec), E1 and F on an H200 (Hugging Face Jobs, 9 Dec)."
)
LME_METHOD = (
    "LongMemEval_S (xiaowu0162/longmemeval-cleaned, MIT): the 100 questions held out of our training split (sorted "
    "ids, Random(0) shuffle, first 100), never trained on. 60 of them were also read in the real-work dev reading "
    "that chose E1; the other 40 were read for the first time here. Each question's haystack becomes a memory bank, "
    "and the model answers through our Ask loop (Cicada's loop prompt and tools over a simulated search of the "
    "bank), temperature 0, JSON mode, 16k context, one seed, SGLang 0.5.22 in bf16 on one H200. Judge: LongMemEval's "
    "own per-type prompts (evaluate_qa.py, verbatim) on gpt-5-mini in place of gpt-4o, reasoning low; an empty "
    "answer counts as wrong. 2 of the 100 are abstention questions. A different reader setup and a 100-question "
    "subset: not comparable with published LongMemEval scores."
)
LOCOMO_SIDES = (  # page key, graded folder, run name; a side whose folder is missing is left out
    ("base", "graded", "base:arm"),
    ("s", "graded", "sftfinale3:arm"),
    ("e1", "graded-e1", "e1:arm"),
    ("f", "graded-f", "f:arm"),
)
LOCOMO_NEW = ("e1", "f")  # read on 9 Dec: their pairs come from their own graded folder
FIRST_READS = 3  # LoCoMo-200 readings before 9 Dec: graded, graded-locomo2e2, graded-interp-a070


def _src(path: Path, root: Path) -> dict:
    return {"file": str(path.relative_to(root)), "sha256": sha(path)}


def page_locomo(loc: Path) -> dict:
    """LoCoMo-200 per model from the graded reports (the arm prompt), Haiku's stored run beside, and each 9 Dec
    model's pairs from its own report: against Haiku, base, S and the 9 Dec models read before it."""
    models, sources, reports = {}, {}, {}
    for key, folder, run_name in LOCOMO_SIDES:
        path = loc / folder / "report.json"
        if not path.exists():
            continue
        reports[key] = json.loads(path.read_text())
        run = reports[key]["runs"][run_name]
        models[key] = {
            k: run[k] for k in ("questions", "right", "verbatim_share", "abstained", "picks", "picks_exact")
        }
        sources[folder] = _src(path, loc.parent)
    names = {key: run_name for key, _, run_name in LOCOMO_SIDES}
    haiku = reports["e1"]["haiku"]
    models["haiku_stored"] = {"questions": haiku["questions"], "right": haiku["right_gpt5mini_judge"]}
    paired, reads = {}, []
    for k, key in enumerate(m for m in LOCOMO_NEW if m in reports):
        rep, me = reports[key], names[key]
        paired[f"{key}-haiku"] = rep["paired_vs_haiku"][me]
        for other in ("base", "s", *LOCOMO_NEW[:k]):
            paired[f"{key}-{other}"] = _flip(rep["paired_runs"][f"{names[other]} - {me}"])
        folder = next(f for m, f, _ in LOCOMO_SIDES if m == key)
        reads.append({"number": FIRST_READS + 1 + k, "report": folder, "models": [key]})
    return {
        "benchmark": "LoCoMo-200 on Cicada's picker-local arm",
        "method": LOCOMO_METHOD,
        "judge": reports["e1"]["judge"],
        "models": models,
        "paired": paired,
        "reads": reads,
        "sources": sources,
    }


def _flip(p: dict) -> dict:
    """A pair a - b as b - a."""
    return {
        "n": p["n"],
        "a_right": p["b_right"],
        "b_right": p["a_right"],
        "only_a": p["only_b"],
        "only_b": p["only_a"],
        "diff": -p["diff"],
        "low": -p["high"],
        "high": -p["low"],
        "mcnemar_p": p["mcnemar_p"],
    }


def page_lme(report_path: Path, root: Path) -> dict:
    rep = json.loads(report_path.read_text())
    keep = ("overall", "by_type", "answerable", "abstention", "by_part", "empty_answers", "loop_status", "errors")
    return {
        "benchmark": "LongMemEval_S, 100 held-out questions",
        "method": LME_METHOD,
        "judge": rep["judge"],
        "judge_prompts": rep["judge_prompts"],
        "parts": rep["parts"],
        "types": rep["types"],
        "models": {t: {k: m[k] for k in keep} for t, m in rep["models"].items()},
        "paired": rep["paired"],
        "sources": {"report": _src(report_path, root), "set_sha256": rep["set_sha256"]},
    }


def page(loc: str, lme_report: str, out_dir: str) -> int:
    out, loc_p, rep_p = Path(out_dir), Path(loc), Path(lme_report)
    root = loc_p.parent
    for name, data in (("locomo200.json", page_locomo(loc_p)), ("longmemeval_s.json", page_lme(rep_p, root))):
        (out / name).write_text(json.dumps(data, indent=1))
        print(name, sha(out / name)[:12])
    return 0


def main(argv: list[str]) -> int:
    match argv:
        case ["lme-set", split_path, source, dev_path, out]:
            return build_set(split_path, source, dev_path, out)
        case ["banks", set_path, source, out]:
            return build_banks(set_path, source, out)
        case ["run", plan_path, out_dir]:
            return run(plan_path, out_dir)
        case ["check", plan_path]:
            plan = json.loads(Path(plan_path).read_text())
            if problem := check_plan(plan):
                print(problem, file=sys.stderr)
                return 1
            print(*(m["path"] for m in plan["models"] if m["path"] != BASE), sep="\n")
            return 0
        case ["score-lme", *rest]:
            p = argparse.ArgumentParser(prog="bench_public.py score-lme")
            p.add_argument("set")
            p.add_argument("out")
            p.add_argument("raws", nargs="+")
            p.add_argument("--budget", type=float, default=0.5)
            p.add_argument("--cache", nargs="*", default=[])
            a = p.parse_args(rest)
            return score_lme(a.set, a.out, a.raws, a.budget, a.cache)
        case ["page", loc, lme_report, out_dir]:
            return page(loc, lme_report, out_dir)
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
