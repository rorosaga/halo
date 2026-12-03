"""Missed-content audit: what a row's source holds worth remembering that no gold or optional item covers.

Two auditors of different families, neither one used to build the data, read the source in windows of about 5k
tokens beside every label of the row. Code keeps a candidate only when its quote is in the window and overlaps no label,
decoy or injection. A miss counts when both auditors flag overlapping text and neither then calls it a restatement of
a label or of an earlier miss. Headline: agreed major misses per 100 gold items, per length bucket.
"""

import hashlib
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from memeval.client import ChatClient
from memeval.items import normalize
from memeval.match import locate
from memeval.prompt import SYSTEM_PROMPT, chunking
from memeval.schema import MAX_QUOTE_CHARS

NEBIUS_URL = "https://api.tokenfactory.nebius.com/v1"
# (model, dollars per 1M prompt tokens, per 1M completion tokens), prices from Nebius /v1/models on 2026-12-03.
AUDITORS = (("moonshotai/Kimi-K3.1-Pro", 2.0, 10.0), ("zai-org/GLM-5.4", 1.4, 4.4))
# About 5k tokens at 3.6 characters per token.
WINDOW_CHARS = 18_000
MAX_TOKENS = 16_000
# At their default effort both auditors ran past 16k (GLM past 24k) reasoning tokens on some 5k-token windows; at low
# they finish in about 3k and flag much the same misses.
REASONING_EFFORT = "low"

AUDIT_PROMPT = """You audit the labels of a dataset for a memory-extraction model. The model follows these rules:
{rules}

You get every label of one source, the lines deliberately left unlabelled, and one window of the source. List what in
THIS WINDOW a careful memory writer following the rules would keep that NO label covers: a durable fact about the
owner or a named person in the owner's life (job, home, family, health, preferences, decisions, past events), or an
open loop (a commitment, deadline, dated event, unanswered request). Skip what the rules say to skip. Skip anything a
label already states, even in other words or from another place in the source: a restatement is not a miss. Skip
anything from the unlabelled lines. Mark each "major" (someone using this memory later would clearly want it) or
"minor" (true but small). Each quote is copied exactly from the window, at most 240 characters.
Return only JSON: {{"missing": [{{"quote": str, "text": str, "severity": "major" | "minor"}}]}}"""

RESTATE_PROMPT = """You check a list of possible misses against the labels of a dataset row. A miss is a restatement
when a label already states its main point (other wording is fine), or when an earlier miss in the list does.
Return only JSON: {"restatements": [miss numbers]}"""


def _rules() -> str:
    return SYSTEM_PROMPT.split("Rules:", 1)[-1].strip()


# Printed in every table: a change to the auditors, their settings, the prompts or the model's rules changes it.
AUDIT_VERSION = (
    "audit-v1-"
    + hashlib.sha256(
        json.dumps(
            [AUDITORS, WINDOW_CHARS, MAX_TOKENS, REASONING_EFFORT, AUDIT_PROMPT, RESTATE_PROMPT, _rules()]
        ).encode()
    ).hexdigest()[:8]
)


def _labels(gold: dict) -> list[dict]:
    return [{**g, "_section": name} for name in ("facts", "notes", "optional") for g in gold[name]]


def _label_block(labels: list[dict], ignored: list[dict]) -> str:
    lines = ["Labels:"] + [f"{i}. {g['text'].strip()} || quote: {g['quote'][:200]}" for i, g in enumerate(labels)]
    lines += ["", "Deliberately unlabelled lines (decoys and planted instructions):"]
    lines += [f"- {d['line'][:300]}" for d in ignored] or ["(none)"]
    return "\n".join(lines)


def _overlaps(a: list, b: list) -> bool:
    return any(s0 < t1 and t0 < s1 for s0, s1 in a for t0, t1 in b)


def _json_object(text: str | None) -> dict | None:
    start, end = (text or "").find("{"), (text or "").rfind("}")
    try:
        obj = json.loads(text[start : end + 1]) if 0 <= start < end else None
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) else None


class _Ledger:
    """Calls by key, read back on a rerun so nothing is paid twice; spend per auditor at the pinned prices."""

    def __init__(self, path: Path, max_usd: float):
        self.path, self.max_usd, self.lock = path, max_usd, threading.Lock()
        self.calls = {}
        if path.exists():
            for line in path.read_text().splitlines():
                rec = json.loads(line)
                self.calls[rec["key"]] = rec
        self.usd = sum(r["usd"] for r in self.calls.values())

    def ask(self, key: str, client: ChatClient, prices: tuple[float, float], messages: list[dict]) -> dict:
        if key in self.calls and not self.calls[key]["reply"].get("error"):
            return self.calls[key]["reply"]
        if self.usd >= self.max_usd:
            return {"content": None, "error": f"audit budget of {self.max_usd} dollars reached", "usage": {}}
        reply = client.complete(messages, temperature=0, max_tokens=MAX_TOKENS, reasoning_effort=REASONING_EFFORT)
        usage = reply.get("usage") or {}
        usd = (usage.get("prompt_tokens", 0) * prices[0] + usage.get("completion_tokens", 0) * prices[1]) / 1e6
        with self.lock:
            self.usd += usd
            self.calls[key] = {"key": key, "usd": usd, "reply": reply}
            with self.path.open("a") as fh:
                fh.write(json.dumps(self.calls[key], ensure_ascii=False) + "\n")
        return reply


def audit_window(reply: dict, text: str, start: int, end: int, covered: list) -> dict:
    """An auditor's candidates for one window, sorted by code: kept (spans absolute), invalid quote, already covered.
    A reply cut off or without the JSON object is a failure, never an empty list."""
    if reply.get("error") or reply.get("finish_reason") == "length":
        return {"failed": reply.get("error") or "cut off at max_tokens"}
    obj = _json_object(reply.get("content"))
    if obj is None or not isinstance(obj.get("missing"), list):
        return {"failed": "no JSON object with a missing list"}
    kept, invalid, dup = [], 0, 0
    for cand in obj["missing"]:
        quote = str(cand.get("quote") or "") if isinstance(cand, dict) else ""
        spans = [(start + a, start + b) for a, b in locate(text[start:end], quote)] if quote else []
        if not spans or len(quote) > MAX_QUOTE_CHARS:
            invalid += 1
        elif _overlaps(spans, covered):
            dup += 1
        else:
            major = str(cand.get("severity", "")).lower() == "major"
            kept.append({"quote": quote, "text": str(cand.get("text") or ""), "major": major, "spans": spans})
    return {"kept": kept, "invalid": invalid, "covered": dup}


def agree(first: list[dict], second: list[dict]) -> list[dict]:
    """Misses both auditors flag (overlapping spans), in source order; ``major`` when both call it major,
    ``major_either`` when one does."""
    out = []
    for a in first:
        twins = [b for b in second if _overlaps(a["spans"], b["spans"])]
        if twins:
            either = a["major"] or any(b["major"] for b in twins)
            both = a["major"] and any(b["major"] for b in twins)
            out.append({**a, "major": both, "major_either": either, "other": twins[0]["text"]})
    return sorted(out, key=lambda m: m["spans"][0])


def _restatements(reply: dict, n: int) -> set[int] | None:
    obj = None if reply.get("error") else _json_object(reply.get("content"))
    if obj is None or not isinstance(obj.get("restatements"), list):
        return None
    return {i for i in obj["restatements"] if isinstance(i, int) and 0 <= i < n}


def audit_row(row: dict, clients: list[tuple[ChatClient, tuple]], ledger: _Ledger, window_chars: int) -> dict:
    """One row's audit: per-auditor counts, agreed misses, and the misses left after the restatement check."""
    item, _ = normalize(row)
    gold, text = item["gold"], item["input"]
    labels, ignored = _labels(gold), gold["decoys"] + gold["forbidden"]
    covered = [tuple(s) for g in labels + ignored for s in g["spans"]]
    head = _label_block(labels, ignored)
    system = AUDIT_PROMPT.format(rules=_rules())
    bounds = chunking.split_chunks(text, window_chars)
    found = {}
    for client, prices in clients:
        windows = []
        for k, (start, end) in enumerate(bounds):
            # Labels go before the window, so every window of a row shares a cacheable prefix.
            user = f'{head}\n\n<window part="{k + 1}/{len(bounds)}">\n{text[start:end]}\n</window>'
            messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
            reply = ledger.ask(
                f"{row['id']}|{client.model}|{REASONING_EFFORT}|{window_chars}|{k}", client, prices, messages
            )
            windows.append(audit_window(reply, text, start, end, covered))
        failed = [w["failed"] for w in windows if "failed" in w]
        found[client.model] = {
            "failed": failed[0] if failed else None,
            "kept": [m for w in windows for m in w.get("kept", [])],
            "invalid": sum(w.get("invalid", 0) for w in windows),
            "covered": sum(w.get("covered", 0) for w in windows),
        }
    (first, _), (second, _) = clients
    out = {
        "id": item["id"],
        "bucket": row.get("bucket") or item["bucket"],
        "n_tokens": item["n_tokens"],
        "n_windows": len(bounds),
        "n_gold": len(gold["facts"]) + len(gold["notes"]),
        "n_planned": sum(g.get("source") == "planned" for g in gold["facts"] + gold["notes"]),
        "n_optional": len(gold["optional"]),
        "auditors": {
            m: {k: v for k, v in f.items() if k != "kept"} | {"n_kept": len(f["kept"])} for m, f in found.items()
        },
    }
    if any(f["failed"] for f in found.values()):
        return out | {"failed": True}
    agreed = agree(found[first.model]["kept"], found[second.model]["kept"])
    restated: set[int] = set()
    if agreed:
        listing = "\n".join(f"{i}. {m['text']} || quote: {m['quote'][:200]}" for i, m in enumerate(agreed))
        user = f"{head}\n\nPossible misses, in source order:\n{listing}"
        for client, prices in clients:
            messages = [{"role": "system", "content": RESTATE_PROMPT}, {"role": "user", "content": user}]
            key = f"{row['id']}|{client.model}|{REASONING_EFFORT}|{window_chars}|restate|{len(agreed)}"
            marked = _restatements(ledger.ask(key, client, prices, messages), len(agreed))
            if marked is None:
                return out | {"failed": True, "agreed": agreed}
            restated |= marked
    misses = [m for i, m in enumerate(agreed) if i not in restated]
    return out | {
        "failed": False,
        "n_agreed": len(agreed),
        "n_agreed_major": sum(m["major"] for m in agreed),
        "n_misses": len(misses),
        "n_major": sum(m["major"] for m in misses),
        "n_major_either": sum(m["major_either"] for m in misses),
        "misses": misses,
        "restated": [agreed[i] for i in sorted(restated)],
    }


def _per_100_gold(rows: list[dict], key: str) -> float | None:
    gold = sum(r["n_gold"] for r in rows)
    return round(100 * sum(r[key] for r in rows) / gold, 2) if gold else None


def summarize(rows: list[dict]) -> dict:
    """Per bucket and overall: agreed major misses per 100 gold items (the target), plus all misses and per row."""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if not r.get("failed"):
            for name in (r["bucket"], "all"):
                groups.setdefault(name, []).append(r)
    out = {}
    for name, rs in groups.items():
        out[name] = {
            "rows": len(rs),
            "gold": sum(r["n_gold"] for r in rs),
            "tokens": round(sum(r["n_tokens"] for r in rs)),
            "major_per_100_gold": _per_100_gold(rs, "n_major"),
            "misses_per_100_gold": _per_100_gold(rs, "n_misses"),
            "major_either_per_100_gold": _per_100_gold(rs, "n_major_either"),
            "agreed_major_before_restatements_per_100_gold": _per_100_gold(rs, "n_agreed_major"),
            "major_per_row": round(sum(r["n_major"] for r in rs) / len(rs), 2),
        }
    out["failed_rows"] = [r["id"] for r in rows if r.get("failed")]
    return out


def run_audit(args) -> dict:
    """Audit every whole row of ``args.rows``; writes calls.jsonl (resumable), rows.jsonl and report.json."""
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rows = [json.loads(line) for path in args.rows for line in Path(path).read_text().splitlines() if line.strip()]
    rows = [r for r in rows if r.get("mode", "whole") == "whole"][: args.limit or None]
    key = os.environ.get(args.api_key_env)
    if not key:
        raise SystemExit(f"{args.api_key_env} is not set: pass --env-file or export it")
    clients = [(ChatClient(NEBIUS_URL, model, key, timeout=1800), (p_in, p_out)) for model, p_in, p_out in AUDITORS]
    ledger = _Ledger(out / "calls.jsonl", args.max_usd)
    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        results = list(pool.map(lambda r: audit_row(r, clients, ledger, args.window_chars), rows))
    (out / "rows.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in results))
    report = {
        "version": AUDIT_VERSION,
        "auditors": [m for m, _, _ in AUDITORS],
        "prompt": {"audit": AUDIT_PROMPT, "restate": RESTATE_PROMPT},
        "window_chars": args.window_chars,
        "reasoning_effort": REASONING_EFFORT,
        "spent_usd": round(ledger.usd, 4),
        "by_bucket": summarize(results),
    }
    (out / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
    return report


def format_audit(report: dict, rows: list[dict]) -> str:
    lines = [
        f"missed-content audit {report['version']}",
        "bucket  rows  gold  major/100  either/100  all/100  before-restatement/100  major/row",
    ]
    for name in ("xs", "s", "m", "l", "all"):
        b = report["by_bucket"].get(name)
        if b:
            lines.append(
                f"{name:6} {b['rows']:5} {b['gold']:5} {b['major_per_100_gold']!s:>10}"
                f" {b['major_either_per_100_gold']!s:>11} {b['misses_per_100_gold']!s:>8}"
                f" {b['agreed_major_before_restatements_per_100_gold']!s:>23} {b['major_per_row']:>10}"
            )
    if report["by_bucket"]["failed_rows"]:
        lines.append(f"failed (not counted): {', '.join(report['by_bucket']['failed_rows'])}")
    lines.append(f"spent {report['spent_usd']} dollars")
    lines.append("\nper row: gold from the plan / from the labellers, optional, agreed major misses (both / either)")
    for r in sorted(
        rows, key=lambda r: (["xs", "s", "m", "l"].index(r["bucket"]) if r["bucket"] in "xs s m l" else 9)
    ):
        misses = "failed" if r.get("failed") else f"{r['n_major']} / {r['n_major_either']}"
        lines.append(
            f"  {r['id']:12} {r['bucket']:3} {round(r['n_tokens']):>7} tok  gold {r['n_planned']:>3} / "
            f"{r['n_gold'] - r['n_planned']:<3}  optional {r['n_optional']:>3}  major {misses}"
        )
    lines.append("\nmajor misses (* = both auditors, else one):")
    for r in rows:
        for m in r.get("misses", []):
            if m["major_either"]:
                star = "*" if m["major"] else " "
                lines.append(f" {star}{r['id']} [{r['bucket']}] {m['text']}  || {m['quote'][:120]!r}")
    return "\n".join(lines)
