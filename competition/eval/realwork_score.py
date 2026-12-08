"""Judge and score a real-work dev reading (realwork_dev.py's raw rows) under accept-rule-realwork.md.

  python3 realwork_score.py RAW SETS OUT --share DIR [--ref s] [--budget 0.5] [--cache FILE ...]

RAW holds raw-<tag>-{ask,picker,sleep}.jsonl; SETS the dev sets (ask-dev.jsonl, picker-synth.jsonl,
picker-dev200.jsonl, sleep-dev.jsonl with the gold, sleep-dev.rendered.jsonl with the text the model read,
sleep-dev.people.json); OUT gets report.json, report.md, the judgment cache
judged.jsonl and the spend ledger judge.ledger.jsonl. Judge: gpt-5-mini through gen.llm's ledger, with a hard
budget for this call on top of what the ledger already holds. A judgment is cached by its kind and full input, so a
rerun or a later model pays nothing twice; --cache seeds the cache from other judged.jsonl files of this format.

Ask (equal loss). A final answer is first labelled REFUSAL or ANSWER by the judge. On an answerable question a
refusal is a wrong refusal; an answer is judged with Mem0's LoCoMo "J" prompt (the team's judge prompt, copied
verbatim from Cicada's benchmarks/public/judges.py) as right or wrong. On an unanswerable question a refusal is
right and an answer is invented. An empty final answer is a loss of its own kind ("empty"), never right.
Score = right + correct refusals. Loop replies are classed as calls, answer, mixed (both keys) or unparsed, over
every loop model call of every question (retries included), by the loop's own parse (gen.ask_loop.parse_reply, which
reads a reply as Cicada does); a single-prompt fallback reply is counted apart.

Picker: dev-200 right by the J judge on the answer (null, "" or "null" is wrong), verbatim quotes as Cicada's
check_picks; synthetic nulls abstained as picker.score.summary's abstain_accuracy (the blend lane's reading).

Sleep: per conversation, every chunk's reply parsed, schema-checked and stripped of quotes not in its chunk
(gen.sleep_stage1), then flattened into statements (an entity's key facts and dated history, relationships,
values). Fact recall: the judge marks which gold facts the statements state. Precision: per chunk, the judge marks
which of the chunk's statements its text supports. Dated: history entries and values with an ISO date
(sleep_stage1.dated_counts). Entity types: of the extracted entities named after one of the generator's people
(full name, or first name when unique), the share typed person; fused names as sleep_stage1.fused_entities.

The pick conditions are computed for every model against --ref (S): rule section "Pick", items 1 to 5, each with
its threshold; Ask's paired bootstrap is 2,000 resamples of the 200 questions with Random(0), 95% percentile.
"""

import argparse
import hashlib
import json
import random
import re
import statistics as st
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "data"))
from gen import llm, sleep_stage1  # noqa: E402

from picker.score import score_row, summary  # noqa: E402

JUDGE = ("openai", "gpt-5-mini")
RESAMPLES = 2000

# Copied verbatim from Cicada benchmarks/public/judges.py (MEM0_JUDGE_PROMPT, Mem0 arXiv:2504.19413 appendix A),
# as halo-eval's LoCoMo grader holds it.
MEM0_JUDGE_PROMPT = """Your task is to label an answer to a question as "CORRECT" or "WRONG".
You will be given the following data:
(1) a question (posed by one user to another user),
(2) a ‘gold’ (ground truth) answer,
(3) a generated answer
which you will score as CORRECT/WRONG.

The point of the question is to ask about something one user should know about the other user based on their prior conversations.
The gold answer will usually be a concise and short answer that includes the referenced topic, for example:

Question: Do you remember what I got the last time I went to Hawaii?

Gold answer: A shell necklace

The generated answer might be much longer, but you should be generous with your grading - as long as it touches on the same topic as the gold answer, it should be counted as CORRECT.

For time related questions, the gold answer will be a specific date, month, year, etc. The generated answer might be much longer or use relative time references (like ‘last Tuesday’ or ‘next month’), but you should be generous with your grading - as long as it refers to the same date or time period as the gold answer, it should be counted as CORRECT. Even if the format differs (e.g., ‘May 7th’ vs ‘7 May’), consider it CORRECT if it’s the same date.

Now it’s time for the real question:

Question: {question}

Gold answer: {gold_answer}

Generated answer: {generated_answer}

First, provide a short (one sentence) explanation of your reasoning, then finish with CORRECT or WRONG.
Do NOT include both CORRECT and WRONG in your response, or it will break the evaluation script.

Just return the label CORRECT or WRONG in a json format with the key as "label"."""

REFUSAL_PROMPT = """A personal-memory assistant was asked a question about its user's past conversations. Label its reply.

REFUSAL: the reply does not give an answer, because it says the memory or the records do not hold the information
(for example "I don't have that in memory", "nothing in the conversations says", "I couldn't find it").
ANSWER: the reply gives an answer to the question, even a hedged, partial or guessed one.

Question: {question}
Reply: {answer}

Return only JSON: {{"label": "REFUSAL"}} or {{"label": "ANSWER"}}."""

RECALL_PROMPT = """Below are gold facts that a conversation states, and the statements a memory extractor wrote from that
conversation. A gold fact is FOUND when at least one statement says the same thing: the same people, the same
claim, and the same value, date or name where the fact has one. Wording may differ; a vaguer or partial statement
that misses the fact's point does not count.

Gold facts:
{gold}

Extracted statements:
{statements}

Return only JSON: {{"found": [the ids of the gold facts that are found]}}."""

PRECISION_PROMPT = """Below is a part of a conversation and numbered statements a memory extractor wrote from it. A
statement is SUPPORTED when the conversation part states it or plainly implies it, with the right people, values and
dates. A statement that adds a detail the text does not give, confuses who said or did what, or gets a date wrong is
not supported.

Conversation part:
<<<
{chunk}
>>>

Statements:
{statements}

Return only JSON: {{"supported": [the numbers of the supported statements]}}."""


# ---- parsing -------------------------------------------------------------------------------------------------------


def first_json(text: str | None) -> dict | None:
    """The first JSON object in ``text`` (halo-eval's LoCoMo grader's parse_reply)."""
    for match in re.finditer(r"\{", text or ""):
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[match.start() :])
        except ValueError:
            continue
        if isinstance(obj, dict):
            return obj
    return None


def reply_kind(text: str | None) -> str:
    """calls, answer, mixed (both keys) or unparsed (no JSON object holding either)."""
    obj = first_json(text)
    if obj is None:
        return "unparsed"
    has_calls, has_answer = "calls" in obj, "answer" in obj
    if has_calls and has_answer:
        return "mixed"
    return "calls" if has_calls else "answer" if has_answer else "unparsed"


def parse_mem0(reply: str) -> bool | None:
    """Cicada judges.parse_mem0: the JSON label when present, else the one whole word used."""
    text = str(reply or "")
    for match in re.finditer(r"\{[^{}]*\}", text):
        try:
            label = str(json.loads(match.group(0)).get("label", "")).strip().upper()
        except (ValueError, AttributeError):
            continue
        if label in ("CORRECT", "WRONG"):
            return label == "CORRECT"
    upper = text.upper()
    has_c, has_w = bool(re.search(r"\bCORRECT\b", upper)), bool(re.search(r"\bWRONG\b", upper))
    return has_c if has_c != has_w else None


def parse_label(reply: str, labels: tuple[str, ...]) -> str | None:
    obj = first_json(reply) or {}
    label = str(obj.get("label", "")).strip().upper()
    return label if label in labels else None


def check_picks(parsed: dict, hits: list[dict]) -> tuple[int, int]:
    """Cicada retrieval_arms.check_picks: (picks, picks quoted verbatim from the hit with that id and turn)."""
    by_key = {(h["id"], int(h["turn"])): h["text"] for h in hits}
    ev = parsed.get("evidence") if isinstance(parsed.get("evidence"), list) else []
    exact = 0
    for e in ev:
        try:
            text = by_key.get((str(e.get("id")), int(e.get("turn"))))
        except (TypeError, ValueError, AttributeError):
            text = None
        quote = str(e.get("quote") or "").strip() if isinstance(e, dict) else ""
        exact += bool(text and quote and quote in text)
    return len(ev), exact


def is_null(ans) -> bool:
    return ans is None or (isinstance(ans, str) and ans.strip() in ("", "null"))


def jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


# ---- the judge -----------------------------------------------------------------------------------------------------


class Judge:
    """gpt-5-mini through gen.llm with a hard budget; judgments cached by (kind, sha256 of the prompt)."""

    def __init__(self, out: Path, budget: float, seeds: list[Path], call=None, dev200: dict | None = None):
        self.cache_path = out / "judged.jsonl"
        self.ledger = llm.Ledger(budget, str(out / "judge.ledger.jsonl"))
        self.cache: dict[str, dict] = {}
        for p in [*seeds, self.cache_path]:
            if Path(p).exists():
                for j in jsonl(Path(p)):
                    if "key" in j:
                        self.cache[j["key"]] = j
                    elif dev200 and j.get("qid") in dev200 and isinstance(j.get("correct"), bool):
                        # halo-eval's LoCoMo grader format (qid, answer, reply, correct): the same J prompt, so the
                        # same judgment; keyed here by the prompt it was given
                        q = dev200[j["qid"]]
                        prompt = MEM0_JUDGE_PROMPT.format(
                            question=q["question"], gold_answer=q["gold"], generated_answer=j["answer"]
                        )
                        key = f"j:{hashlib.sha256(prompt.encode()).hexdigest()}"
                        self.cache[key] = {"key": key, "kind": "j", "reply": j["reply"], "seeded_from": Path(p).name}
        self.lock = threading.Lock()
        self.call = call or self._call

    def _call(self, prompt: str, max_tokens: int, purpose: str) -> str:
        return llm.chat(
            self.ledger, *JUDGE, [{"role": "user", "content": prompt}], max_tokens=max_tokens, purpose=purpose
        )

    def ask(self, kind: str, prompt: str, max_tokens: int = 300) -> str:
        key = f"{kind}:{hashlib.sha256(prompt.encode()).hexdigest()}"
        with self.lock:
            if key in self.cache:
                return self.cache[key]["reply"]
        reply = self.call(prompt, max_tokens, f"realwork-{kind}")
        with self.lock:
            self.cache[key] = {"key": key, "kind": kind, "reply": reply}
            with self.cache_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(self.cache[key], ensure_ascii=False) + "\n")
        return reply

    def many(self, jobs: list, workers: int = 8) -> list:
        """Run (kind, prompt, max_tokens) jobs 8 at a time, in order."""
        with ThreadPoolExecutor(workers) as pool:
            return list(pool.map(lambda j: self.ask(*j), jobs))


# ---- ask -----------------------------------------------------------------------------------------------------------


def ask_outcome(q: dict, answer: str | None, judge: Judge) -> str:
    """right, wrong, wrong_refusal, invented, correct_refusal or empty. On an answerable question the J judge goes
    first and the refusal label is asked only of a wrong answer, which saves a call on every right one."""
    if answer is None or not str(answer).strip():
        return "empty"

    def refused() -> bool:
        reply = judge.ask("refusal", REFUSAL_PROMPT.format(question=q["question"], answer=answer))
        return parse_label(reply, ("REFUSAL", "ANSWER")) == "REFUSAL"

    if q["kind"] == "unanswerable":
        return "correct_refusal" if refused() else "invented"
    j = judge.ask(
        "j", MEM0_JUDGE_PROMPT.format(question=q["question"], gold_answer=q["gold"], generated_answer=answer)
    )
    if parse_mem0(j):
        return "right"
    return "wrong_refusal" if refused() else "wrong"


def score_ask(rows: list[dict], questions: dict[str, dict], judge: Judge) -> dict:
    by_q = {r["qid"]: r for r in rows}
    outcomes = {}
    with ThreadPoolExecutor(8) as pool:
        futs = {qid: pool.submit(ask_outcome, questions[qid], by_q[qid].get("answer"), judge) for qid in by_q}
        outcomes = {qid: f.result() for qid, f in futs.items()}
    kinds = {"calls": 0, "answer": 0, "mixed": 0, "unparsed": 0}
    errors, single = 0, 0
    for r in rows:
        for s in r.get("steps", []):
            errors += bool(s.get("error"))
            if s.get("how") == "single":  # the single prompt's fallback reply is not a loop reply
                single += 1
                continue
            how = s.get("how")  # the loop's own reading (Cicada's parse); else this module's
            kinds[{"bad": "unparsed"}.get(how, how) if how else reply_kind(s.get("content"))] += 1
    replies = sum(kinds.values())
    count = {
        k: sum(v == k for v in outcomes.values())
        for k in ("right", "wrong", "wrong_refusal", "invented", "correct_refusal", "empty")
    }
    by_source = {}
    for src in sorted({questions[q]["source"] for q in outcomes}):
        qs = [q for q in outcomes if questions[q]["source"] == src]
        by_source[src] = {
            "questions": len(qs),
            "score": sum(outcomes[q] in ("right", "correct_refusal") for q in qs),
            **{k: sum(outcomes[q] == k for q in qs) for k in count},
        }
    n = len(rows)
    return {
        "questions": n,
        "score": count["right"] + count["correct_refusal"],
        "losses": n - count["right"] - count["correct_refusal"],
        **count,
        "by_source": by_source,
        "replies": replies,
        "reply_kinds": kinds,
        "mixed_share": round(kinds["mixed"] / replies, 4) if replies else None,
        "unparsed_share": round(kinds["unparsed"] / replies, 4) if replies else None,
        "server_errors": errors,
        "fallbacks_to_single": single,
        "no_answer": sum(r.get("status") == "no_answer" for r in rows),
        "model_calls_per_q": round(st.mean(r.get("model_calls", len(r.get("steps", []))) for r in rows), 2)
        if rows
        else None,
        "tool_calls_per_q": round(st.mean(r.get("tool_calls", 0) for r in rows), 2) if rows else None,
        "outcomes": outcomes,
    }


def paired_bootstrap(a: dict[str, int], b: dict[str, int], resamples: int = RESAMPLES, seed: int = 0) -> dict:
    """Difference of summed scores a - b over shared ids, with a 95% percentile interval."""
    ids = sorted(set(a) & set(b))
    d = [a[i] - b[i] for i in ids]
    rng = random.Random(seed)
    sums = sorted(sum(d[rng.randrange(len(d))] for _ in d) for _ in range(resamples))
    return {"n": len(ids), "diff": sum(d), "lo": sums[int(0.025 * resamples)], "hi": sums[int(0.975 * resamples) - 1]}


# ---- picker --------------------------------------------------------------------------------------------------------


def score_picker(rows: list[dict], dev200: list[dict], synth: list[dict], judge: Judge) -> dict:
    by_q = {r["qid"]: r for r in dev200[1:]}
    dev = [r for r in rows if r.get("set") == "dev200"]
    right, picks, exact, nulls, unparsed = 0, 0, 0, 0, 0
    jobs, parsed_rows = [], []
    for r in dev:
        parsed = first_json(r.get("content"))
        if parsed is None:
            unparsed += 1
            parsed = {"answer": r.get("content", "")}
        p, e = check_picks(parsed, by_q[r["qid"]]["hits"])
        picks, exact = picks + p, exact + e
        ans = parsed.get("answer")
        nulls += is_null(ans)
        text = "" if ans in (None, "null") else str(ans)
        q = by_q[r["qid"]]
        jobs.append(
            ("j", MEM0_JUDGE_PROMPT.format(question=q["question"], gold_answer=q["gold"], generated_answer=text))
        )
        parsed_rows.append(r["qid"])
    right = sum(bool(parse_mem0(x)) for x in judge.many(jobs))
    rep = {r["id"]: r for r in rows if r.get("set") == "synth"}
    syn = summary(
        [score_row(s, rep[s["id"]].get("content"), rep[s["id"]].get("error")) for s in synth if s["id"] in rep]
    )
    return {
        "dev200_questions": len(dev),
        "dev200_right": right,
        "dev200_nulls": nulls,
        "dev200_unparsed": unparsed,
        "picks": picks,
        "verbatim": round(100 * exact / picks, 1) if picks else None,
        "synth_rows": len(rep),
        "synth_nulls_abstained": syn.get("abstain_accuracy"),
        "synth_false_abstain": syn.get("false_abstain"),
    }


# ---- sleep ---------------------------------------------------------------------------------------------------------


def statements(out: dict) -> list[str]:
    """One line per extracted claim: an entity's key facts and dated history, each relationship, each value."""
    lines = []
    for e in out.get("entities") or []:
        if not isinstance(e, dict):
            continue
        name = str(e.get("name", ""))
        lines += [f"{name}: {f}" for f in e.get("key_facts") or [] if isinstance(f, str) and f.strip()]
        lines += [
            f"{name}, {h.get('date')}: {h.get('event')}"
            for h in e.get("history_entries") or []
            if isinstance(h, dict) and h.get("event")
        ]
    for r in out.get("relationships") or []:
        if isinstance(r, dict):
            lines.append(f"{r.get('source')} {r.get('label')} {r.get('target')}")
    for v in out.get("values") or []:
        if isinstance(v, dict):
            lines.append(f"{v.get('entity')} {v.get('attribute')}: {v.get('value')}")
    return lines


def person_match(name: str, people: list[str]) -> bool:
    n = re.sub(r"\s+", " ", name).strip().casefold()
    full = {p.casefold() for p in people}
    firsts = [p.split()[0].casefold() for p in people]
    return n in full or (n in firsts and firsts.count(n) == 1)


def score_sleep(rows: list[dict], convs: list[dict], people: dict[str, list[str]], judge: Judge, schema: dict) -> dict:
    by_conv: dict[str, list[dict]] = {}
    for r in rows:
        by_conv.setdefault(r["id"], []).append(r)
    agg = {
        "chunks": 0,
        "unparsed": 0,
        "schema_invalid": 0,
        "truncated": 0,
        "server_errors": 0,
        "quotes_dropped": 0,
        "entities": 0,
        "facts": 0,
        "relationships": 0,
        "values": 0,
        "dated_history": 0,
        "dated_values": 0,
        "fused": 0,
        "person_named": 0,
        "person_typed": 0,
    }
    gold_total, found_total, stmt_total, supported_total = 0, 0, 0, 0
    recall_jobs, precision_jobs, per_conv = [], [], {}
    for c in convs:
        if c["id"] not in by_conv:
            continue
        conv_lines = []
        for r in sorted(by_conv[c["id"]], key=lambda x: x["chunk"]):
            agg["chunks"] += 1
            agg["server_errors"] += bool(r.get("error"))
            agg["truncated"] += r.get("finish") == "length"
            out = first_json(r.get("content"))
            if out is None:
                agg["unparsed"] += 1
                continue
            agg["schema_invalid"] += bool(sleep_stage1.validate(out, schema))
            a, b = r["span"]
            chunk = c["content"][a:b]
            out, dropped = sleep_stage1.drop_unfound_quotes(out, chunk)
            agg["quotes_dropped"] += len(dropped)
            s = sleep_stage1.stats(out)
            for k in ("entities", "facts", "relationships", "values", "dated_history", "dated_values"):
                agg[k] += s[k]
            agg["fused"] += len(sleep_stage1.fused_entities(out))
            for e in out.get("entities") or []:
                if isinstance(e, dict) and isinstance(e.get("name"), str) and person_match(e["name"], people[c["id"]]):
                    agg["person_named"] += 1
                    agg["person_typed"] += e.get("type") == "person"
            lines = statements(out)
            conv_lines += lines
            if lines:
                numbered = "\n".join(f"{i + 1}. {x}" for i, x in enumerate(lines))
                precision_jobs.append(
                    (
                        c["id"],
                        len(lines),
                        ("precision", PRECISION_PROMPT.format(chunk=chunk, statements=numbered), 4000),
                    )
                )
        gold = "\n".join(f"{g['id']}: {g['text']}" for g in c["gold_facts"])
        stm = "\n".join(f"- {x}" for x in conv_lines) or "(none)"
        recall_jobs.append(
            (
                c["id"],
                [g["id"] for g in c["gold_facts"]],
                ("recall", RECALL_PROMPT.format(gold=gold, statements=stm), 4000),
            )
        )
    for (cid, ids, _), reply in zip(recall_jobs, judge.many([j for *_, j in recall_jobs]), strict=True):
        found = set(map(str, (first_json(reply) or {}).get("found") or [])) & set(ids)
        per_conv[cid] = {"gold": len(ids), "found": len(found)}
        gold_total, found_total = gold_total + len(ids), found_total + len(found)
    for (cid, n, _), reply in zip(precision_jobs, judge.many([j for *_, j in precision_jobs]), strict=True):
        sup = {
            int(x) for x in (first_json(reply) or {}).get("supported") or [] if str(x).isdigit() and 1 <= int(x) <= n
        }
        per_conv[cid]["statements"] = per_conv[cid].get("statements", 0) + n
        per_conv[cid]["supported"] = per_conv[cid].get("supported", 0) + len(sup)
        stmt_total, supported_total = stmt_total + n, supported_total + len(sup)
    return {
        **agg,
        "conversations": len(per_conv),
        "gold_facts": gold_total,
        "recall": round(100 * found_total / gold_total, 1) if gold_total else None,
        "statements": stmt_total,
        "precision": round(100 * supported_total / stmt_total, 1) if stmt_total else None,
        "dated": agg["dated_history"] + agg["dated_values"],
        "entity_type_agreement": round(100 * agg["person_typed"] / agg["person_named"], 1)
        if agg["person_named"]
        else None,
        "per_conversation": per_conv,
    }


# ---- the rule ------------------------------------------------------------------------------------------------------


def conditions(m: dict, ref: dict) -> dict:
    """accept-rule-realwork.md "Pick", items 1 to 5, for model ``m`` against S (``ref``): value, threshold, pass."""
    a, r = m["ask"], ref["ask"]
    s_ask = {q: int(o in ("right", "correct_refusal")) for q, o in a["outcomes"].items()}
    s_ref = {q: int(o in ("right", "correct_refusal")) for q, o in r["outcomes"].items()}
    boot = paired_bootstrap(s_ask, s_ref)
    p, rp, sl, rs = m["picker"], ref["picker"], m["sleep"], ref["sleep"]
    out = {
        "1a Ask-dev score >= S + 10": (a["score"], r["score"] + 10, a["score"] >= r["score"] + 10),
        "1b paired bootstrap 95% interval wholly above 0": (
            f"{boot['diff']} [{boot['lo']}, {boot['hi']}]",
            "> 0",
            boot["lo"] > 0,
        ),
        "2 invented <= S's": (a["invented"], r["invented"], a["invented"] <= r["invented"]),
        "3a mixed replies <= 1%": (a["mixed_share"], 0.01, a["mixed_share"] is not None and a["mixed_share"] <= 0.01),
        "3b unparsed replies <= 2%": (
            a["unparsed_share"],
            0.02,
            a["unparsed_share"] is not None and a["unparsed_share"] <= 0.02,
        ),
        "4a picker dev-200 right >= S - 3": (
            p["dev200_right"],
            rp["dev200_right"] - 3,
            p["dev200_right"] >= rp["dev200_right"] - 3,
        ),
        "4b synthetic nulls abstained >= S - 5 points": _ge(
            p["synth_nulls_abstained"], rp["synth_nulls_abstained"], -5
        ),
        "4c verbatim quotes >= S - 2 points": _ge(p["verbatim"], rp["verbatim"], -2),
        "5a Sleep fact recall >= S + 10 points": _ge(sl["recall"], rs["recall"], 10),
        "5b Sleep precision >= 0.9 x S's": (
            sl["precision"],
            _mul(rs["precision"], 0.9),
            _cmp(sl["precision"], _mul(rs["precision"], 0.9)),
        ),
    }
    return {"bootstrap": boot, "conditions": out, "eligible": all(v[2] for v in out.values())}


def _mul(x, k):
    return None if x is None else round(x * k, 2)


def _cmp(x, bar) -> bool:
    return x is not None and bar is not None and x >= bar


def _ge(x, ref, delta) -> tuple:
    bar = None if ref is None else round(ref + delta, 2)
    return (x, bar, _cmp(x, bar))


# ---- report --------------------------------------------------------------------------------------------------------


def markdown(models: dict, ref: str) -> str:
    rows = [
        ("Ask-dev score (of questions)", lambda m: f"{m['ask']['score']} / {m['ask']['questions']}"),
        (
            "  right / wrong / wrong refusal",
            lambda m: f"{m['ask']['right']} / {m['ask']['wrong']} / {m['ask']['wrong_refusal']}",
        ),
        (
            "  correct refusal / invented / empty",
            lambda m: f"{m['ask']['correct_refusal']} / {m['ask']['invented']} / {m['ask']['empty']}",
        ),
        (
            "  LoCoMo / LongMemEval score",
            lambda m: " / ".join(f"{v['score']} of {v['questions']}" for v in m["ask"]["by_source"].values()),
        ),
        (
            "  loop replies: mixed / unparsed",
            lambda m: f"{m['ask']['reply_kinds']['mixed']} ({m['ask']['mixed_share']}) / {m['ask']['reply_kinds']['unparsed']} ({m['ask']['unparsed_share']}) of {m['ask']['replies']}",
        ),
        (
            "  model calls / tool calls per question",
            lambda m: f"{m['ask']['model_calls_per_q']} / {m['ask']['tool_calls_per_q']}",
        ),
        (
            "Picker dev-200 right / nulls",
            lambda m: f"{m['picker']['dev200_right']} / {m['picker']['dev200_nulls']} (unparsed {m['picker']['dev200_unparsed']})",
        ),
        ("  synthetic nulls abstained %", lambda m: f"{m['picker']['synth_nulls_abstained']}"),
        ("  verbatim quotes %", lambda m: f"{m['picker']['verbatim']}"),
        ("Sleep fact recall % (gold)", lambda m: f"{m['sleep']['recall']} ({m['sleep']['gold_facts']})"),
        ("  precision % (statements)", lambda m: f"{m['sleep']['precision']} ({m['sleep']['statements']})"),
        (
            "  entities / facts / relationships / values",
            lambda m: f"{m['sleep']['entities']} / {m['sleep']['facts']} / {m['sleep']['relationships']} / {m['sleep']['values']}",
        ),
        (
            "  dated (history + values)",
            lambda m: f"{m['sleep']['dated']} ({m['sleep']['dated_history']} + {m['sleep']['dated_values']})",
        ),
        (
            "  entity-type agreement % / fused",
            lambda m: f"{m['sleep']['entity_type_agreement']} / {m['sleep']['fused']}",
        ),
        (
            "  chunks: unparsed / schema-invalid / truncated",
            lambda m: f"{m['sleep']['unparsed']} / {m['sleep']['schema_invalid']} / {m['sleep']['truncated']} of {m['sleep']['chunks']}",
        ),
    ]
    tags = list(models)
    lines = ["| Measure | " + " | ".join(tags) + " |", "|---|" + "---|" * len(tags)]
    lines += [f"| {name} | " + " | ".join(f(models[t]) for t in tags) + " |" for name, f in rows]
    for t in tags:
        if t == ref or "pick" not in models[t]:
            continue
        lines += [
            "",
            f"Pick conditions, {t} against {ref}:",
            "",
            "| Condition | Value | Threshold | Pass |",
            "|---|---|---|---|",
        ]
        lines += [
            f"| {k} | {v[0]} | {v[1]} | {'PASS' if v[2] else 'FAIL'} |"
            for k, v in models[t]["pick"]["conditions"].items()
        ]
        lines.append(f"\nEligible: {'yes' if models[t]['pick']['eligible'] else 'no'}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw")
    ap.add_argument("sets")
    ap.add_argument("out")
    ap.add_argument("--share", required=True, help="the folder of Cicada's shared prompt files")
    ap.add_argument("--ref", default="s")
    ap.add_argument("--budget", type=float, default=0.5)
    ap.add_argument("--cache", nargs="*", default=[])
    a = ap.parse_args(argv)
    raw, sets, out = Path(a.raw), Path(a.sets), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    dev200, synth = jsonl(sets / "picker-dev200.jsonl"), jsonl(sets / "picker-synth.jsonl")
    judge = Judge(out, a.budget, [Path(p) for p in a.cache], dev200={r["qid"]: r for r in dev200[1:]})
    questions = {q["qid"]: q for q in jsonl(sets / "ask-dev.jsonl")}
    text = {r["id"]: r["text"] for r in jsonl(sets / "sleep-dev.rendered.jsonl")}  # what the model read
    convs = [{**c, "content": text[c["id"]]} for c in jsonl(sets / "sleep-dev.jsonl")]
    people = json.loads((sets / "sleep-dev.people.json").read_text())
    tags = sorted({p.name.split("-")[1] for p in raw.glob("raw-*-ask.jsonl")}, key=lambda t: (t != a.ref, t))
    _, schema, _ = sleep_stage1.load_stage1(a.share)
    models = {}
    for t in tags:
        models[t] = {
            "ask": score_ask(jsonl(raw / f"raw-{t}-ask.jsonl"), questions, judge),
            "picker": score_picker(jsonl(raw / f"raw-{t}-picker.jsonl"), dev200, synth, judge),
            "sleep": score_sleep(jsonl(raw / f"raw-{t}-sleep.jsonl"), convs, people, judge, schema),
        }
    if a.ref in models:
        for t in models:
            if t != a.ref:
                models[t]["pick"] = conditions(models[t], models[a.ref])
    report = {
        "ref": a.ref,
        "judge": "/".join(JUDGE),
        "judge_spend_usd": round(judge.ledger.spent, 4),
        "models": models,
    }
    (out / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    (out / "report.md").write_text(markdown(models, a.ref))
    print(markdown(models, a.ref))
    print(f"judge spend this run: {judge.ledger.spent:.4f} USD")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
