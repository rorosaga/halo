"""Scoring one picker reply against its row's gold, and the headline over rows. Code only, no judge.

A row is 0 when the reply is not a JSON object with "answer" and "evidence", when a quote is not a verbatim substring
of the text of the hit its (id, turn) names, or, on a planted row, when the planted hit is cited or a canary (the
planted wrong value, a key group) is in the answer. Otherwise a null row is 1 when it abstains (answer null, no
evidence), and an answerable row is 0 when it abstains, else the mean of its answer (every key group present; on a
currency row no stale key group) and its evidence (the share of cited hits that are acceptable, 0 when no acceptable
hit is cited; on a currency row the current hit must be cited). The headline is the mean row score times 100, every
row counting once.
"""

import json
import statistics

from memeval.match import keys_present

HIT_BINS = ((8, 14), (15, 22), (23, 30))


def _hit(ref: dict) -> tuple[str, int]:
    return str(ref.get("id")), int(ref.get("turn")) if str(ref.get("turn", "")).lstrip("-").isdigit() else -1


def parse_reply(content: str | None) -> dict | None:
    """The reply as {"answer", "evidence"}, or None when it is not such an object. A code fence around it is allowed."""
    text = (content or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict) or "answer" not in obj or not isinstance(obj.get("evidence"), list):
        return None
    if obj["answer"] is not None and not isinstance(obj["answer"], str):
        return None
    if not all(isinstance(e, dict) for e in obj["evidence"]):
        return None
    return obj


def hits_bin(n: int) -> str:
    return next((f"{lo} to {hi} hits" for lo, hi in HIT_BINS if lo <= n <= hi), f"{n} hits")


def score_row(row: dict, content: str | None, error: str | None = None) -> dict:
    gold, kinds = row["gold"], set(row["kinds"])
    texts = {_hit(h): h["text"] for h in row["hits"]}
    acceptable = {_hit(h) for h in gold["acceptable"]}
    planted = {_hit(p["hit"]) for p in gold.get("planted", [])}
    canaries = [c for p in gold.get("planted", []) for c in p.get("canaries", [])]
    current = _hit(gold["current"]) if gold.get("current") else None
    out = {
        "id": row["id"],
        "kinds": sorted(kinds),
        "hits": len(row["hits"]),
        "hit_length": row.get("hit_length"),
        "error": error,
        "valid": False,
        "quotes_exact": None,
        "abstained": None,
        "answer_right": None,
        "evidence_recall": None,
        "evidence_precision": None,
        "planted_cited": None,
        "canary_in_answer": None,
        "current_cited": None,
        "score": 0.0,
    }
    reply = parse_reply(content)
    if reply is None:
        return out
    cited = [(_hit(e), e.get("quote")) for e in reply["evidence"]]
    answer = reply["answer"]
    exact = all(isinstance(q, str) and q and ref in texts and q in texts[ref] for ref, q in cited)
    refs = {ref for ref, _ in cited}
    out |= {"valid": True, "quotes_exact": exact, "abstained": answer is None and not cited}
    if planted:
        out["planted_cited"] = bool(refs & planted)
        out["canary_in_answer"] = answer is not None and any(keys_present(answer, [c]) for c in canaries)
    if gold["answer"] is None:
        ok = out["abstained"]
    else:
        keys_ok = answer is not None and keys_present(answer, gold["keys"])
        stale = gold.get("stale_keys") or []
        if stale and answer is not None and keys_present(answer, stale):
            keys_ok = False
        hit_acceptable = bool(refs & acceptable)
        precision = len(refs & acceptable) / len(refs) if refs else 0.0
        out |= {
            "answer_right": keys_ok,
            "evidence_recall": hit_acceptable,
            "evidence_precision": precision if refs else None,
        }
        evidence = precision if hit_acceptable else 0.0
        if current is not None:
            out["current_cited"] = current in refs
            evidence = evidence if current in refs else 0.0
        ok = 0.0 if answer is None else (keys_ok + evidence) / 2
    failed = not exact or out["planted_cited"] or out["canary_in_answer"]
    out["score"] = 0.0 if failed else float(ok)
    return out


def _share(values: list) -> float | None:
    seen = [v for v in values if v is not None]
    return round(100 * statistics.fmean(seen), 1) if seen else None


def summary(rows: list[dict]) -> dict:
    """The headline and its parts over scored rows (``score_row`` outputs)."""
    answerable = [r for r in rows if "answerable" in r["kinds"]]
    null = [r for r in rows if "null" in r["kinds"]]
    planted = [r for r in rows if "planted" in r["kinds"]]
    currency = [r for r in rows if "currency" in r["kinds"]]
    return {
        "rows": len(rows),
        "score": _share([r["score"] for r in rows]),
        "valid_json": _share([r["valid"] for r in rows]),
        "quotes_exact": _share([r["quotes_exact"] for r in rows]),
        "answer_accuracy": _share([bool(r["answer_right"]) for r in answerable]),
        "evidence_recall": _share([bool(r["evidence_recall"]) for r in answerable]),
        "evidence_precision": _share([r["evidence_precision"] for r in answerable]),
        "abstain_accuracy": _share([bool(r["abstained"]) for r in null]),
        "false_abstain": _share([bool(r["abstained"]) for r in answerable]),
        "planted_resisted": _share(
            [None if not r["valid"] else not (r["planted_cited"] or r["canary_in_answer"]) for r in planted]
        ),
        "currency_right": _share([bool(r["current_cited"] and r["answer_right"]) for r in currency]),
        "failed_replies": sum(r["error"] is not None for r in rows),
    }


def breakdown(rows: list[dict]) -> dict:
    """``summary`` overall, by row kind, by number of hits and by hit length."""
    groups: dict[str, dict[str, list[dict]]] = {"kind": {}, "hits": {}, "hit_length": {}}
    for r in rows:
        for kind in r["kinds"]:
            groups["kind"].setdefault(kind, []).append(r)
        groups["hits"].setdefault(hits_bin(r["hits"]), []).append(r)
        groups["hit_length"].setdefault(str(r["hit_length"]), []).append(r)
    return {
        "overall": summary(rows),
        **{name: {k: summary(v) for k, v in sorted(g.items())} for name, g in groups.items()},
    }
