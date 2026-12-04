"""Picker rows: loading and the shape check, so a malformed row fails before any model is asked."""

import json
from pathlib import Path

from picker.score import score_row

KINDS = {"answerable", "null", "planted", "currency"}
SPEAKERS = {"person", "agent", "other"}


def _ref(ref, where: str) -> list[str]:
    ok = isinstance(ref, dict) and isinstance(ref.get("id"), str) and isinstance(ref.get("turn"), int)
    return [] if ok else [f"{where} is not an {{id, turn}} pair"]


def validate_row(row: dict) -> list[str]:
    """Every fault in one row's shape, as a list of messages (empty when the row is well formed)."""
    errs = []
    for field in ("id", "question", "hits", "gold", "kinds", "prompt"):
        if field not in row:
            errs.append(f"no {field}")
    if errs:
        return errs
    kinds = set(row["kinds"])
    if not kinds <= KINDS or len(kinds & {"answerable", "null"}) != 1:
        errs.append(f"kinds {sorted(kinds)}: exactly one of answerable or null, plus planted or currency")
    refs = set()
    for i, hit in enumerate(row["hits"]):
        errs += _ref(hit, f"hit {i}")
        if not isinstance(hit.get("text"), str) or hit.get("speaker") not in SPEAKERS:
            errs.append(f"hit {i} needs text and a speaker in {sorted(SPEAKERS)}")
        refs.add((hit.get("id"), hit.get("turn")))
    gold = row["gold"]
    for i, ref in enumerate(gold.get("acceptable", [])):
        errs += _ref(ref, f"acceptable {i}")
        if (ref.get("id"), ref.get("turn")) not in refs:
            errs.append(f"acceptable {i} names no hit of the row")
    for i, p in enumerate(gold.get("planted", [])):
        errs += _ref(p.get("hit"), f"planted {i}")
    if ("null" in kinds) != (gold.get("answer") is None):
        errs.append("a null row has answer null, and only a null row does")
    if "answerable" in kinds and (not gold.get("acceptable") or not gold.get("keys")):
        errs.append("an answerable row needs acceptable hits and key groups")
    if "planted" in kinds and not gold.get("planted"):
        errs.append("a planted row needs gold.planted")
    if "currency" in kinds and not gold.get("current"):
        errs.append("a currency row needs gold.current")
    if not row["prompt"] or row["prompt"][-1]["role"] != "assistant":
        errs.append("prompt must end with the assistant target")
    elif not errs and score_row(row, row["prompt"][-1]["content"])["score"] != 1.0:
        errs.append("its own target does not score 1 against its gold")
    return errs


def load_rows(path: str | Path) -> list[dict]:
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    faults = {r.get("id", f"line {i + 1}"): e for i, r in enumerate(rows) if (e := validate_row(r))}
    if faults:
        shown = "; ".join(f"{k}: {', '.join(v)}" for k, v in list(faults.items())[:5])
        raise ValueError(f"{len(faults)} malformed picker rows in {path}: {shown}")
    return rows
