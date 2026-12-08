"""Ask-loop training traces: DeepSeek-V4.1-Flash-1017 runs of Cicada's loop over our simulator, script-built runs,
the keep rule, and the training rows.

Sources (accept-rule-realwork.md): LongMemEval_S's training split (gen.lme_split) and our dialog banks' train build.
No LoCoMo, no Claude or OpenAI output as a target (gpt-5-mini only judges; a judgment is never a target).

Keep rule (brief realwork-ask-1208, step 6), for teacher traces:
- every reply is exactly one JSON object holding `calls` or `answer`, never both, never asked again;
- the final answer is right by the team's dev judge (eval/realwork_score.ask_outcome: Mem0's J prompt, and the
  REFUSAL/ANSWER label), or a refusal on an unanswerable question;
- it cites only ep_ ids the results showed, and no page id (the bank has no pages);
- any refusal comes after at least 3 different searches and 1 opened conversation.
A kept answerable trace where an evidence turn first showed in a search made after an earlier search step has
weight 2. Script-built traces (gen.ask_script) meet the rule by construction and are checked by the same code.
Rows: a trace with any row over MAX_ROW_CHARS is left out whole, and so is every trace of a question in --drop-qids
(LongMemEval twins of held-out questions: halo-eval's audit of 8 Dec).

  python3 -m gen.ask_teacher plan  --out DIR [--lme-file F --split F --dialog-rows F --dialog-banks F]
  python3 -m gen.ask_teacher teach --out DIR --n 50 [--budget 12 --judge-budget 1.5 --workers 4 --rpm 12]
  python3 -m gen.ask_teacher script --out DIR [--n N | --rebuild OLD_TRACES]
  python3 -m gen.ask_teacher rows  --out DIR [--single-share 0.15 --drop-qids F]

DIR holds plan.json (which question goes to which source, fixed by seed 0), teacher_traces.jsonl,
script_traces.jsonl, ask_teacher_<host>.ledger.jsonl (one per teacher host), judge.ledger.jsonl and judged.jsonl (gpt-5-mini), and
ask_rows.jsonl. Every run appends and resumes: a question already in its traces file is skipped.
"""

import argparse
import hashlib
import json
import logging
import random
import re
import sys
import threading
from pathlib import Path

from . import ask_banks, ask_loop, ask_script, ask_sim, llm

logger = logging.getLogger(__name__)

# The non-Fast model, thinking on (its default); the '#teacher' name never overflows to another host.
TEACHER_MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1017#teacher"
TEMPERATURE = 0.7
MAX_TOKENS = 6000  # thinking included
MAX_ROW_CHARS = 56000  # about 16k tokens: longer rows are dropped
EVAL = Path(__file__).resolve().parents[2] / "eval"


def _h(text):
    return int(hashlib.sha256(text.encode()).hexdigest()[:12], 16)


def prior_spend(path):
    p = Path(path)
    if not p.exists():
        return 0.0
    with p.open() as f:
        return sum(json.loads(line).get("usd", 0.0) for line in f if line.strip())


def read_jsonl(path):
    p = Path(path)
    if not p.exists():
        return []
    with p.open() as f:
        return [json.loads(line) for line in f if line.strip()]


# ---- the keep rule -----------------------------------------------------------------------------------------------


def searches(trace):
    return [a.get("query", "").strip().lower() for t, a, _ in trace["results"] if t == "cicada_search_conversations"]


def opened(trace):
    return sum(
        1 for t, a, _ in trace["results"] if t == "cicada_sources" and str(a.get("entity_id", "")).startswith("ep_")
    )


def weight(trace, evidence):
    """2 when an evidence turn first showed in a search made by a later model call than the first search."""
    steps = [
        s
        for (t, _, _), s in zip(trace["results"], trace["result_steps"], strict=True)
        if t == "cicada_search_conversations"
    ]
    if not steps or not evidence:
        return 1
    first = min(steps)
    for eid, turn in evidence:
        mark = f"- {eid} · turn {turn} · "
        seen = [
            s
            for (t, _, x), s in zip(trace["results"], trace["result_steps"], strict=True)
            if t == "cicada_search_conversations" and mark in x
        ]
        if seen and min(seen) > first:
            return 2
    return 1


def faults(trace, outcome):
    """Why a trace is not kept: [] when it is."""
    out = []
    if trace.get("error"):
        return ["error"]
    if any(s.get("retry") for s in trace["steps"]) or trace["bad"]:
        out.append("unparsed")
    if trace["mixed"]:
        out.append("mixed")
    if any(not ask_loop.strict_one_object(s["reply"]) for s in trace["steps"]):
        out.append("not_one_object")
    if trace["status"] != "answer" or not trace["answer"]:
        out.append("no_answer")
        return out
    a = trace["answer"]
    shown = ask_loop.shown_ids(trace["results"])
    cited = a.get("used_conversations") or []
    pages = a.get("used_entities") or []
    if not isinstance(cited, list) or not isinstance(pages, list):
        out.append("cites_malformed")
    elif pages or any(c not in shown for c in cited):
        out.append("cites_unshown")
    if outcome not in ("right", "correct_refusal"):
        out.append(outcome or "unjudged")
    if outcome in ("correct_refusal", "wrong_refusal") and (len(set(searches(trace))) < 3 or opened(trace) < 1):
        out.append("early_refusal")
    return out


# ---- the plan: which question goes where ------------------------------------------------------------------------


def load_questions(args):
    split = json.loads(Path(args.split).read_text())
    lme = ask_banks.lme_questions(args.lme_file, split["train"])
    dialog = ask_banks.dialog_questions(args.dialog_rows, args.dialog_banks)
    return {q["qid"]: q for q in lme + dialog}


def make_plan(questions, seed=0, teacher_share=0.5):
    """{qid: "teacher" | "script"}: the order every run walks (shuffled by seed), half of each stratum (data source,
    null or not) to the teacher. LongMemEval's preference questions (their gold is a rubric, not an answer) go to the
    teacher only."""
    order = sorted(questions)
    random.Random(seed).shuffle(order)
    out, seen = {}, {}
    for qid in order:
        q = questions[qid]
        if q["kind"] == "single-session-preference":
            out[qid] = "teacher"
            continue
        key = (q["source"], q["null"])
        seen[key] = seen.get(key, 0) + 1
        out[qid] = "teacher" if (seen[key] % 2 == 1) == (teacher_share >= 0.5) else "script"
    return {"seed": seed, "order": order, "source": out}


def pick(plan, questions, source, n, done, null_share=0.28, lme_share=0.3):
    """The next `n` questions of `source` in plan order, not yet done: about `null_share` nulls and `lme_share`
    LongMemEval questions (as far as each pool lasts; the rest from the dialog banks)."""
    pools = {}
    for qid in plan["order"]:
        if plan["source"].get(qid) != source or qid in done or qid not in questions:
            continue
        q = questions[qid]
        pools.setdefault((q["source"], q["null"]), []).append(qid)
    chosen = []
    n_null = round(n * null_share)
    for null, m in ((True, n_null), (False, n - n_null)):
        lme = pools.get(("lme", null), [])[: round(m * lme_share)]
        chosen += lme + pools.get(("dialog", null), [])[: m - len(lme)]
    keep = set(chosen)
    return [qid for qid in plan["order"] if qid in keep]


# ---- running ------------------------------------------------------------------------------------------------------


def judge_for(out, budget):
    sys.path.insert(0, str(EVAL))
    import realwork_score  # noqa: PLC0415  (eval's module, the dev scorer)

    return realwork_score, realwork_score.Judge(Path(out), budget, [])


def judge_q(q):
    return {"question": q["question"], "kind": "unanswerable" if q["null"] else "answerable", "gold": q["gold_text"]}


def record(q, trace, source, outcome, judge_used):
    ev = [list(e) for e in q["evidence"]]
    fs = faults(trace, outcome)
    return {
        "trace_id": f"{source}-{q['qid']}",
        "source": source,
        "data": q["source"],
        "bank_id": q["bank_id"],
        "qid": q["qid"],
        "question": q["question"],
        "today": q["today"],
        "null": q["null"],
        "kind": q["kind"],
        "gold": q["gold_text"],
        "evidence": ev,
        "status": trace["status"],
        "answer": trace["answer"],
        "steps": trace["steps"],
        "results": trace["results"],
        "result_steps": trace["result_steps"],
        "model_calls": trace["model_calls"],
        "tool_calls": trace["tool_calls"],
        "mixed": trace["mixed"],
        "bad": trace["bad"],
        "searches": len(searches(trace)),
        "opened": opened(trace),
        "outcome": outcome,
        "judged": judge_used,
        "faults": fs,
        "keep": not fs,
        "weight": weight(trace, q["evidence"]) if not q["null"] else 1,
        "error": trace.get("error"),
    }


def teach(args):
    """DeepSeek traces on one or more hosts (--hosts baseten:3,nebius:3 gives each host its worker threads), each host
    with its own ledger and budget (--budget for Baseten, --nebius-budget for Nebius, both counted tax included as
    gen.llm's ledger counts them). A worker whose host's budget is spent stops; the others carry on."""
    out = Path(args.out)
    questions = load_questions(args)
    plan = json.loads((out / "plan.json").read_text())
    path = out / "teacher_traces.jsonl"
    done = {r["qid"] for r in read_jsonl(path)}
    todo = pick(plan, questions, "teacher", args.n, done, args.null_share, args.lme_share)
    hosts = [(h, int(n)) for h, n in (x.split(":") for x in args.hosts.split(","))]
    budgets = {"baseten": args.budget, "nebius": args.nebius_budget}
    ledgers = {}
    for host, _ in hosts:
        lp = out / f"ask_teacher_{host}.ledger.jsonl"
        left = budgets[host] - prior_spend(lp)
        if left <= 0:
            logger.warning("%s budget spent: %.3f of %.2f", host, prior_spend(lp), budgets[host])
            continue
        ledgers[host] = llm.Ledger(left, str(lp))
    if not ledgers:
        raise SystemExit("every host's budget is spent")
    rs, judge = judge_for(out, args.judge_budget - prior_spend(out / "judge.ledger.jsonl"))
    llm.RATE_LIMITS["baseten"] = args.rpm
    lock = threading.Lock()
    queue = list(reversed(todo))
    logger.info("teacher: %d questions on %s", len(todo), {h: round(lg.budget, 3) for h, lg in ledgers.items()})

    def one(host, qid):
        q = questions[qid]
        llm.call_context.row = qid

        def model(messages):
            return llm.chat(
                ledgers[host],
                host,
                TEACHER_MODEL,
                messages,
                max_tokens=MAX_TOKENS,
                temperature=TEMPERATURE,
                purpose="ask-loop",
                response_format={"type": "json_object"},
            )

        try:
            trace = ask_loop.run_loop(q["question"], q["today"], model, q["bank"].run)
        except llm.BudgetExceeded:
            raise
        except Exception as e:  # noqa: BLE001  (a failed call ends this trace, not the run)
            logger.warning("%s: %r", qid, e)
            trace = {
                "status": "error",
                "answer": None,
                "steps": [],
                "results": [],
                "result_steps": [],
                "model_calls": 0,
                "tool_calls": 0,
                "mixed": 0,
                "bad": 0,
                "error": repr(e)[:300],
            }
        outcome = None
        if trace["status"] == "answer" and trace["answer"]:
            try:
                outcome = rs.ask_outcome(judge_q(q), trace["answer"].get("answer"), judge)
            except llm.BudgetExceeded:
                raise
            except Exception as e:  # noqa: BLE001
                logger.warning("judge %s: %r", qid, e)
        rec = record(q, trace, "deepseek", outcome, "gpt-5-mini") | {"host": host}
        with lock, path.open("a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        logger.info("%s %s %s %s keep=%s", host, qid, rec["status"], rec["outcome"], rec["keep"])

    def worker(host):
        while True:
            with lock:
                if not queue:
                    return
                qid = queue.pop()
            try:
                one(host, qid)
            except llm.BudgetExceeded as e:
                logger.warning("%s stops: %s", host, e)
                with lock:
                    queue.append(qid)
                return

    threads = [
        threading.Thread(target=worker, args=(h,), daemon=True) for h, n in hosts if h in ledgers for _ in range(n)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    logger.info(
        "spend (ledger, tax included): %s; judge %.3f",
        {h: round(lg.spent, 3) for h, lg in ledgers.items()},
        judge.ledger.spent,
    )


def script(args):
    out = Path(args.out)
    questions = load_questions(args)
    plan = json.loads((out / "plan.json").read_text())
    path = out / "script_traces.jsonl"
    done = {r["qid"] for r in read_jsonl(path)}
    if args.rebuild:  # the same questions, in the same order, built again by the current code into a fresh file
        if path.exists():
            raise SystemExit(f"{path} exists: move it aside first")
        todo = list(dict.fromkeys(r["qid"] for r in read_jsonl(args.rebuild)))
    elif args.redo_teacher_nulls:  # unanswerable questions the teacher's traces failed: script-built instead
        failed = {r["qid"] for r in read_jsonl(out / "teacher_traces.jsonl") if r["null"] and not r.get("keep")}
        todo = [qid for qid in plan["order"] if qid in failed and qid not in done]
    else:
        todo = pick(plan, questions, "script", args.n, done, args.null_share, args.lme_share)
    with path.open("a") as f:
        for qid in todo:
            q = questions[qid]
            trace, _ = ask_script.build(q)
            if trace is None:
                rec = {
                    "trace_id": f"script-{qid}",
                    "source": "script",
                    "qid": qid,
                    "keep": False,
                    "faults": ["unbuilt"],
                }
                rec |= {"data": q["source"], "null": q["null"], "kind": q["kind"]}
            else:
                outcome = "correct_refusal" if q["null"] else "right"  # gold by construction
                rec = record(q, trace, "script", outcome, None)
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


# ---- rows ---------------------------------------------------------------------------------------------------------


def loop_rows(rec):
    out = []
    for k, s in enumerate(rec["steps"]):
        obj, how = ask_loop.parse_reply(s["reply"])
        reply = ask_loop.canonical(obj, how)
        msgs = [
            {"role": "system", "content": ask_loop.LOOP_SYSTEM},
            {"role": "user", "content": s["user"]},
            {"role": "assistant", "content": reply},
        ]
        out.append(_row(rec, "ask_loop", k + 1, msgs))
    return out


SINGLE_LINES = 16
SINGLE_LINE_CHARS = 600


def single_lines(rec, q):
    """OTHER CONVERSATIONS lines for a single-prompt row: every turn the loop opened with cicada_sources, then the
    top hits of its searches, at most SINGLE_LINES, each turn's text cut around the question's words."""
    bank = q["bank"]
    who = {
        "person": (q["owner"] + ask_loop.OWNER_SUFFIX) if q.get("owner") else "the person" + ask_loop.OWNER_SUFFIX,
        "agent": "the assistant",
        "other": q.get("friend") or "another person",
    }
    picked = []
    for tool, args, text in rec["results"]:
        if tool == "cicada_sources":
            e = bank.episode(args.get("entity_id", ""))
            if e:
                picked += [(e.id, int(k)) for k in re.findall(r"^\[(\d+)\] ", text, re.M)]
    for tool, _, text in rec["results"]:
        if tool == "cicada_search_conversations":
            hits = re.findall(r"^- (ep_\S+) · turn (\d+) · ", text, re.M)[:5]
            picked += [(e, int(k)) for e, k in hits]
    out, seen = [], set()
    for eid, k in picked:
        if (eid, k) in seen or len(out) >= SINGLE_LINES:
            continue
        seen.add((eid, k))
        e = bank.episode(eid)
        t = next((t for t in e.turns if t.turn == k), None) if e else None
        if t:
            text = ask_sim.excerpt(t.text, rec["question"], SINGLE_LINE_CHARS)
            out.append((e.date, eid, who.get(t.speaker, t.speaker), text))
    return out


def single_row(rec, q):
    """The single-prompt row for a kept trace, or None when a conversation its answer cites is not among the lines."""
    lines = single_lines(rec, q)
    a = rec["answer"]
    if not set(a.get("used_conversations") or []) <= {eid for _, eid, _, _ in lines}:
        return None
    user = ask_loop.single_prompt_user(rec["question"], rec["today"], lines)
    reply = json.dumps(
        {
            "answer": a["answer"],
            "confidence": a.get("confidence", 0.5),
            "used_entities": [],
            "used_conversations": a.get("used_conversations") or [],
            "gaps": a.get("gaps") or [],
        },
        ensure_ascii=False,
    )
    msgs = [
        {"role": "system", "content": ask_loop.SINGLE_SYSTEM},
        {"role": "user", "content": user},
        {"role": "assistant", "content": reply},
    ]
    return _row(rec, "ask_single", 0, msgs)


def _row(rec, task, step, msgs):
    return {
        "messages": msgs,
        "task": task,
        "source": rec["source"],
        "data": rec["data"],
        "bank_id": rec["bank_id"],
        "question_id": rec["qid"],
        "trace_id": rec["trace_id"],
        "step": step,
        "null": rec["null"],
        "weight": rec["weight"],
    }


def too_long(rows):
    """Whether any row is over MAX_ROW_CHARS: such a trace is dropped whole, so no trace lacks its final answer row."""
    return any(sum(len(m["content"]) for m in r["messages"]) > MAX_ROW_CHARS for r in rows)


def drop_list(path):
    """Question ids never to make rows from: a JSON list, or an object whose "leak_question_ids" and "extra_question_ids"
    hold them (halo-eval's audit drop file)."""
    if not path:
        return set()
    doc = json.loads(Path(path).read_text())
    if isinstance(doc, list):
        return set(doc)
    return set(doc.get("leak_question_ids", [])) | set(doc.get("extra_question_ids", []))


def rows(args):
    out = Path(args.out)
    questions = load_questions(args)
    drop = drop_list(args.drop_qids)
    kept = [r for p in ("teacher_traces.jsonl", "script_traces.jsonl") for r in read_jsonl(out / p) if r.get("keep")]
    written = long_traces = dropped_q = traces = 0
    with (out / "ask_rows.jsonl").open("w") as f:
        for rec in kept:
            if rec["qid"] in drop:
                dropped_q += 1
                continue
            rs = loop_rows(rec)
            if _h("single|" + rec["trace_id"]) % 1000 < args.single_share * 1000:
                single = single_row(rec, questions[rec["qid"]])
                if single:
                    rs.append(single)
            if too_long(rs):
                long_traces += 1
                continue
            traces += 1
            for r in rs:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
                written += 1
    report = {"kept_traces": len(kept), "traces": traces, "rows": written}
    report |= {"dropped_long_traces": long_traces, "dropped_by_qid": dropped_q}
    sys.stdout.write(json.dumps(report) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["plan", "teach", "script", "rows"])
    ap.add_argument("--out", required=True)
    ap.add_argument("--lme-file")
    ap.add_argument("--split")
    ap.add_argument("--dialog-rows")
    ap.add_argument("--dialog-banks")
    ap.add_argument("--n", type=int, default=50)
    ap.add_argument("--null-share", type=float, default=0.28)
    ap.add_argument("--lme-share", type=float, default=0.3)
    ap.add_argument("--budget", type=float, default=12.0)
    ap.add_argument("--judge-budget", type=float, default=1.5)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--rpm", type=int, default=12, help="Baseten requests a minute (its key allows 15, shared)")
    ap.add_argument("--hosts", default="baseten:4", help="host:workers,... e.g. baseten:3,nebius:3")
    ap.add_argument("--nebius-budget", type=float, default=4.5 * 1.21, help="Nebius stop for new calls, VAT included")
    ap.add_argument("--single-share", type=float, default=0.15)
    ap.add_argument("--rebuild", help="script: build again every question of this traces file, into a new file")
    ap.add_argument(
        "--drop-qids", help="rows: JSON file of question ids to leave out (a list, or the audit's drop file)"
    )
    ap.add_argument("--redo-teacher-nulls", action="store_true", help="script: build the teacher's failed nulls")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if args.cmd == "plan":
        p = make_plan(load_questions(args))
        Path(args.out).mkdir(parents=True, exist_ok=True)
        (Path(args.out) / "plan.json").write_text(json.dumps(p))
        c = {}
        for v in p["source"].values():
            c[v] = c.get(v, 0) + 1
        sys.stdout.write(json.dumps(c) + "\n")
    elif args.cmd == "teach":
        teach(args)
    elif args.cmd == "script":
        script(args)
    else:
        rows(args)


if __name__ == "__main__":
    main()
