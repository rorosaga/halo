"""LoCoMo's observations as an external write-path check: 10 two-person conversations, 2,541 gold [fact, turn] pairs.

The data is CC BY-NC 4.0 and never enters this repository: pass the path of a local ``locomo10.json``
(https://github.com/snap-research/locomo, data/locomo10.json). Each conversation becomes one human_chat source, read
whole or in parts like any item. Measured without a judge: whether each quote is found in the input and lands in a
gold evidence turn, and how many gold observations have a quote in their evidence turn. With ``--judge-model``, a
judge per session says which gold observations the extracted texts state (recall) and which texts match one (precision).
"""

import datetime as dt
import json
import re
from pathlib import Path

from memeval.client import ChatClient
from memeval.judge import JUDGE_PROMPT_SHA, judge_match
from memeval.match import locate
from memeval.prompt import PROMPT_VERSION
from memeval.runner import Budget, build_client, build_judge, generate_replies, usage_summary
from memeval.schema import parse_output
from memeval.score import repetition

_TURN_ID = re.compile(r"D\d+:\d+")
_SESSION_KEY = re.compile(r"session_(\d+)$")


def _session_date(text: str) -> dt.datetime:
    return dt.datetime.strptime(" ".join(text.split()), "%I:%M %p on %d %B, %Y")


def render(sample: dict) -> tuple[dict, dict, list[dict]]:
    """(item, turn spans by dia_id, gold observations) for one LoCoMo sample; the item is a human_chat source."""
    conv = sample["conversation"]
    sessions = sorted(
        (int(m.group(1)), key) for key in conv if (m := _SESSION_KEY.match(key)) and isinstance(conv[key], list)
    )
    blocks, spans, offset, last_date = [], {}, 0, None
    for number, key in sessions:
        when = conv[f"{key}_date_time"]
        last_date = _session_date(when)
        lines = [f"Session {number}, {when}"]
        offset += len(lines[0]) + 1
        for turn in conv[key]:
            line = f"{turn['speaker']}: {turn['text']}"
            if turn.get("blip_caption"):
                line += f" [shares a photo: {turn['blip_caption']}]"
            spans[turn["dia_id"]] = (offset, offset + len(line))
            lines.append(line)
            offset += len(line) + 1
        blocks.append("\n".join(lines))
        offset += 1  # the blank line between sessions
    text = "\n\n".join(blocks)
    item = {
        "id": sample["sample_id"],
        "kind": "human_chat",
        "date": last_date.date().isoformat(),
        "owner": conv["speaker_a"],
        "input": text,
    }
    gold = []
    for key, by_speaker in sample["observation"].items():
        session = int(re.search(r"\d+", key).group())
        for speaker, entries in by_speaker.items():
            for fact, evidence in entries:
                gold.append(
                    {"text": fact, "speaker": speaker, "session": session, "turns": _TURN_ID.findall(str(evidence))}
                )
    return item, spans, gold


def run_locomo(args) -> dict:
    """Ask the model about every conversation (per seed, resumable), score, and write report.json under ``args.out``."""
    samples = load(args.data, args.limit)
    items = [s[0] for s in samples]
    client = build_client(args)
    judge = build_judge(args)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    budget = Budget(args.price_in, args.price_out, None)
    per_seed = {}
    for seed in args.seeds:
        replies = generate_replies(
            items,
            client,
            seed,
            out / f"replies_seed{seed}.jsonl",
            temperature=args.temperature,
            top_p=args.top_p,
            max_tokens=args.max_tokens,
            json_mode=False,
            concurrency=args.concurrency,
            budget=budget,
            chunked=args.mode == "chunked",
        )
        by_id = {r["id"]: r for r in replies}
        rows = []
        for sample in samples:
            reply = by_id.get(sample[0]["id"], {})
            rows.append(score(sample, reply.get("content"), judge, reply.get("finish_reason")))
        (out / f"scores_seed{seed}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        per_seed[seed] = {"overall": aggregate(rows), "usage": usage_summary(replies, budget)}
    report = {
        "benchmark": "LoCoMo observations (locomo10.json, CC BY-NC 4.0)",
        "model": args.model,
        "mode": args.mode,
        "judge_model": args.judge_model,
        "judge_prompt_sha": JUDGE_PROMPT_SHA if args.judge_model else None,
        "prompt_version": PROMPT_VERSION,
        "n_conversations": len(samples),
        "sampling": {"temperature": args.temperature, "top_p": args.top_p, "max_tokens": args.max_tokens},
        "per_seed": per_seed,
    }
    (out / "report.json").write_text(json.dumps(report, indent=2))
    return report


def load(path: str | Path, limit: int = 0) -> list[tuple[dict, dict, list[dict]]]:
    samples = json.loads(Path(path).read_text(encoding="utf-8"))
    return [render(s) for s in samples[: limit or None]]


def _turns_of(text: str, quote: str, spans: dict) -> set[str]:
    """dia_ids of the turns any location of ``quote`` overlaps."""
    return {turn for start, end in locate(text, quote) for turn, (t0, t1) in spans.items() if start < t1 and end > t0}


def score(
    sample: tuple[dict, dict, list[dict]], content: str | None, judge: ChatClient | None = None, finish_reason=None
) -> dict:
    """Counts for one conversation: quotes found and in evidence turns, gold with a quote in its turn, judge verdicts."""
    item, spans, gold = sample
    text = item["input"]
    session_of = {turn: int(turn[1:].split(":")[0]) for turn in spans}
    evidence = {t for g in gold for t in g["turns"]}
    preds = [{**p, "turns": _turns_of(text, p["quote"], spans)} for p in parse_output(content).items]
    quoted_turns = {t for p in preds for t in p["turns"]}
    row = {
        "id": item["id"],
        "n_gold": len(gold),
        "n_pred": len(preds),
        "quote_found": sum(bool(p["turns"]) for p in preds),
        "quote_in_evidence": sum(bool(p["turns"] & evidence) for p in preds),
        "gold_turn_hit": sum(bool(set(g["turns"]) & quoted_turns) for g in gold),
        "truncated": finish_reason == "length",
        **repetition(content),
        "gold_by_speaker": {},
    }
    for speaker in sorted({g["speaker"] for g in gold}):
        mine = [g for g in gold if g["speaker"] == speaker]
        row["gold_by_speaker"][speaker] = {
            "owner": speaker == item["owner"],
            "n": len(mine),
            "turn_hit": sum(bool(set(g["turns"]) & quoted_turns) for g in mine),
        }
    if judge is not None:
        covered = matched = 0
        usage = {"prompt_tokens": 0, "completion_tokens": 0}
        for session in sorted({g["session"] for g in gold}):
            session_gold = [g for g in gold if g["session"] == session]
            session_preds = [p for p in preds if any(session_of[t] == session for t in p["turns"])]
            if not session_preds:
                continue
            c, m, u = judge_match(judge, [g["text"] for g in session_gold], [p["text"] for p in session_preds])
            covered += len(c)
            matched += len(m)
            for key in usage:
                usage[key] += u.get(key, 0)
        row.update(judge_covered=covered, judge_matched=matched, judge_usage=usage)
    return row


def aggregate(rows: list[dict]) -> dict:
    """Rates over all conversations (micro-averaged): a share of predictions, or of gold observations."""
    total = {
        k: sum(r[k] for r in rows) for k in ("n_gold", "n_pred", "quote_found", "quote_in_evidence", "gold_turn_hit")
    }
    share = lambda num, den: round(num / den, 4) if den else None  # noqa: E731
    out = {
        **total,
        "truncated": sum(r["truncated"] for r in rows),
        "repeat_rate": round(sum(r["n_repeated"] for r in rows) / max(1, sum(r["n_raw_items"] for r in rows)), 4),
        "quote_found_rate": share(total["quote_found"], total["n_pred"]),
        "quote_in_evidence_rate": share(total["quote_in_evidence"], total["n_pred"]),
        "evidence_turn_recall": share(total["gold_turn_hit"], total["n_gold"]),
    }
    for owner, name in ((True, "owner"), (False, "other")):
        side = [s for r in rows for s in r["gold_by_speaker"].values() if s["owner"] is owner]
        out[f"evidence_turn_recall_{name}"] = share(sum(s["turn_hit"] for s in side), sum(s["n"] for s in side))
    if rows and all("judge_covered" in r for r in rows):
        out["judge_recall"] = share(sum(r["judge_covered"] for r in rows), total["n_gold"])
        out["judge_precision"] = share(sum(r["judge_matched"] for r in rows), total["n_pred"])
    return out
