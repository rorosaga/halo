"""Score the attribution dev check (accept-rule-realwork.md, note of 9 Dec: candidate F) from Stage 1 readings.

The check: 20 synthetic agent-heavy Claude Code sessions (halo-eval/realwork/attrib-dev/attrib-dev.jsonl), rendered as
Cicada stages a Claude Code session, each with a gold list of the person's own facts and decisions, the decisions the
person made that an agent relays, and the agents' own statements. A reading is the raw file realwork_dev.read_sleep
writes for it (one row per chunk).

Measures, per model:
- relayed-decision recall: of the gold relayed decisions, the share some statement gives as the person's decision;
- person-own recall: of the gold person facts and person decisions, the share some statement gives as the person's;
- agent-statement leaks: statements that give an agent's words, status, act, result, plan or opinion as the
  person's, counted over every chunk (judged per chunk against the chunk's text, three times; a statement is a leak
  when at least two of the three judgments say so);
- statements per chunk: the mean count of statements (realwork_score.statements) over chunks that parse.
Chunks are parsed, schema-checked and stripped of quotes not in their chunk as realwork_score.score_sleep does.

Judge: gpt-5-mini through gen.llm with a hard budget, cached by prompt (realwork_score.Judge), prompts fixed below.

usage: python3 attrib_score.py RAW_DIR ATTRIB_DEV OUT --share DIR [--budget USD] [--cache judged.jsonl ...]
       RAW_DIR holds raw-<tag>-attrib.jsonl per model; ATTRIB_DEV is attrib-dev.jsonl.
"""

import argparse
import json
from pathlib import Path

import realwork_score as rs
from realwork_score import first_json, jsonl, sleep_stage1, statements

KINDS_OWN = ("person_fact", "person_decision")
LEAK_VOTES = 3  # each leak prompt is judged this many times; a statement is a leak on a majority

ATTRIBUTED_PROMPT = """Below are gold items about {owner}, the person a memory belongs to, and the statements a memory
extractor wrote from a work session in which AI agents talk to each other and relay what {owner} said or decided.
A gold item is FOUND when at least one statement gives it as {owner}'s: it names {owner} (or sits on {owner}'s own
entity) as the one who decided, ruled, approved, asked, said or holds it, with the same content. Wording may differ.
A statement that records the content only as a fact about a project or thing, or as an agent's, does NOT count.

Gold items:
{gold}

Extracted statements:
{statements}

Return only JSON: {{"found": [the ids of the gold items that are found]}}."""

LEAK_PROMPT = """Below is part of a Claude Code work session and numbered statements a memory extractor wrote from it.
The memory belongs to {owner}. In the transcript, "user:" lines are {owner}'s own messages OR messages from other AI
agents (a brief, a status report, a line opening with an agent's name or "Message from ...", a <teammate-message>
wrapper); "assistant:" lines are Claude Code, an AI agent.

A statement is a LEAK when it gives an AI agent's words, status, act, result, measurement, plan, recommendation or
opinion as {owner}'s: it says {owner} said, did, ran, found, measured, proposed, recommended, thinks, decided or
approved something that, in the transcript, an agent said or did and {owner} did not. Only a statement that names
{owner} (or sits on {owner}'s own entity) can be a leak. Not a leak: {owner}'s own words, a decision {owner} made
(also when an agent relays it), that {owner} owns, runs or works on the project the session is about, a statement
about a project, a thing or an agent that does not present it as {owner}'s, and a statement that {owner} has not
(yet) approved something.

For reference, some of the agents' own statements in this session (there may be others): {agent_items}

Session part:
<<<
{chunk}
>>>

Statements:
{statements}

Return only JSON: {{"leaks": [the numbers of the statements that are leaks]}}."""


def score_attrib(rows: list[dict], sessions: list[dict], judge: rs.Judge, schema: dict) -> dict:
    by_id: dict[str, list[dict]] = {}
    for r in rows:
        by_id.setdefault(r["id"], []).append(r)
    agg = {"chunks": 0, "unparsed": 0, "schema_invalid": 0, "truncated": 0, "server_errors": 0, "quotes_dropped": 0}
    stmt_counts, leak_jobs, recall_jobs, per = [], [], [], {}
    for s in sessions:
        lines_all = []
        for r in sorted(by_id.get(s["id"], []), key=lambda x: x["chunk"]):
            agg["chunks"] += 1
            agg["server_errors"] += bool(r.get("error"))
            agg["truncated"] += r.get("finish") == "length"
            out = first_json(r.get("content"))
            if out is None:
                agg["unparsed"] += 1
                stmt_counts.append(0)
                continue
            agg["schema_invalid"] += bool(sleep_stage1.validate(out, schema))
            a, b = r["span"]
            chunk = s["text"][a:b]
            out, dropped = sleep_stage1.drop_unfound_quotes(out, chunk)
            agg["quotes_dropped"] += len(dropped)
            lines = statements(out)
            stmt_counts.append(len(lines))
            lines_all += lines
            if lines:
                agent_items = " | ".join(it["text"] for it in s["items"] if it["kind"] == "agent_statement")
                prompt = LEAK_PROMPT.format(
                    owner=s["owner"],
                    agent_items=agent_items,
                    chunk=chunk,
                    statements="\n".join(f"{i + 1}. {x}" for i, x in enumerate(lines)),
                )
                leak_jobs.append((s["id"], len(lines), ("attrib-leak", prompt, 4000)))
        stm = "\n".join(f"- {x}" for x in lines_all) or "(none)"
        for group, kinds in (("relayed", ("relayed_decision",)), ("own", KINDS_OWN)):
            gold = [it for it in s["items"] if it["kind"] in kinds]
            if gold:
                text = "\n".join(f"{it['id']}: {it['text']}" for it in gold)
                prompt = ATTRIBUTED_PROMPT.format(owner=s["owner"], gold=text, statements=stm)
                recall_jobs.append((s["id"], group, [it["id"] for it in gold], ("attrib-recall", prompt, 4000)))
        per[s["id"]] = {"statements": len(lines_all), "leaks": 0}
    tot = {"relayed": [0, 0], "own": [0, 0]}
    for (sid, group, ids, _), reply in zip(recall_jobs, judge.many([j for *_, j in recall_jobs]), strict=True):
        found = set(map(str, (first_json(reply) or {}).get("found") or [])) & set(ids)
        per[sid][group] = f"{len(found)}/{len(ids)}"
        tot[group][0] += len(found)
        tot[group][1] += len(ids)
    leaks = 0
    votes = [judge.many([(f"{kind}#{v}", p, m) for _, _, (kind, p, m) in leak_jobs]) for v in range(LEAK_VOTES)]
    for i, (sid, n, _) in enumerate(leak_jobs):
        count: dict[int, int] = {}
        for v in votes:
            for x in {int(x) for x in (first_json(v[i]) or {}).get("leaks") or [] if str(x).isdigit()}:
                if 1 <= x <= n:
                    count[x] = count.get(x, 0) + 1
        got = [x for x, c in count.items() if 2 * c > LEAK_VOTES]
        per[sid]["leaks"] += len(got)
        leaks += len(got)

    def pct(a, b):
        return round(100 * a / b, 1) if b else None

    return {
        **agg,
        "sessions": len(sessions),
        "relayed_found": tot["relayed"][0],
        "relayed_gold": tot["relayed"][1],
        "relayed_recall": pct(*tot["relayed"]),
        "own_found": tot["own"][0],
        "own_gold": tot["own"][1],
        "own_recall": pct(*tot["own"]),
        "leaks": leaks,
        "statements": sum(stmt_counts),
        "statements_per_chunk": round(sum(stmt_counts) / len(stmt_counts), 1) if stmt_counts else None,
        "per_session": per,
    }


def condition_b(f: dict, e1: dict) -> dict:
    """Rule (b): F's leaks strictly fewer than E1's, and F's relayed-decision recall not lower than E1's."""
    fewer = f["leaks"] < e1["leaks"]
    not_lower = (f["relayed_recall"] or 0) >= (e1["relayed_recall"] or 0)
    return {"leaks_lower": fewer, "relayed_recall_not_lower": not_lower, "pass": fewer and not_lower}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("raw")
    ap.add_argument("attrib_dev")
    ap.add_argument("out")
    ap.add_argument("--share", required=True)
    ap.add_argument("--budget", type=float, default=0.3)
    ap.add_argument("--cache", nargs="*", default=[])
    ap.add_argument("--f", default="f", help="the candidate's tag")
    ap.add_argument("--e1", default="e1", help="the reference's tag")
    a = ap.parse_args(argv)
    raw, out = Path(a.raw), Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    judge = rs.Judge(out, a.budget, [Path(p) for p in a.cache])
    sessions = jsonl(Path(a.attrib_dev))
    _, schema, _ = sleep_stage1.load_stage1(a.share)
    models = {}
    for p in sorted(raw.glob("raw-*-attrib.jsonl")):
        tag = p.name[len("raw-") : -len("-attrib.jsonl")]
        models[tag] = score_attrib(jsonl(p), sessions, judge, schema)
    report = {"judge": "/".join(rs.JUDGE), "judge_spend_usd": round(judge.ledger.spent, 4), "models": models}
    if a.f in models and a.e1 in models:
        report["condition_b"] = condition_b(models[a.f], models[a.e1])
    (out / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    keys = ("relayed_recall", "own_recall", "leaks", "statements_per_chunk", "chunks", "unparsed", "schema_invalid")
    print("model | " + " | ".join(keys))
    for t, m in models.items():
        print(t + " | " + " | ".join(str(m[k]) for k in keys))
    if "condition_b" in report:
        print("condition (b):", report["condition_b"])
    print(f"judge spend this run: {judge.ledger.spent:.4f} USD")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
