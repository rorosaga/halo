"""Parse and validate a model's memory output (format v0): strict and lenient JSON, field rules."""

import datetime as dt
import json
import re
from dataclasses import dataclass, field

FACT_KINDS = ("fact", "preference", "decision", "plan", "event")
# Schema v3: how long a fact stays true, and whether something rests on a note. Scored in their own columns only.
FADES = ("evergreen", "durable", "active", "volatile")
STAKES = ("high", "normal")
MAX_QUOTE_CHARS = 240

THINK_BLOCK = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL)


@dataclass
class ParsedOutput:
    strict_json: bool = False  # the whole reply is one JSON object with "facts" or "notes"
    lenient_json: bool = False  # such an object was recovered from fences or surrounding prose
    answer: dict | None = None  # the recovered object, as parsed
    schema_errors: list[str] = field(default_factory=list)
    facts: list[dict] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)

    @property
    def schema_valid(self) -> bool:
        return self.lenient_json and not self.schema_errors

    @property
    def items(self) -> list[dict]:
        """Every usable prediction, each tagged with its section in ``_type``."""
        return [{**f, "_type": "fact"} for f in self.facts] + [{**n, "_type": "note"} for n in self.notes]


def _is_answer(obj) -> bool:
    return isinstance(obj, dict) and ("facts" in obj or "notes" in obj)


def _recover_object(text: str) -> dict | None:
    """The last top-level JSON object with a "facts" or "notes" key, outside any think block."""
    text = THINK_BLOCK.sub("", text)
    decoder, found, i = json.JSONDecoder(), None, 0
    while (i := text.find("{", i)) != -1:
        try:
            obj, end = decoder.raw_decode(text, i)
        except json.JSONDecodeError:
            i += 1
            continue
        if _is_answer(obj):
            found = obj
        i = end
    return found


def is_valid_date(value: str) -> bool:
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        return False
    return re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is not None


def _check_entry(entry, section: str, idx: int, errors: list[str]) -> dict | None:
    """Return the entry if text and quote are usable strings; record every rule it breaks."""
    where = f"{section}[{idx}]"
    if not isinstance(entry, dict):
        errors.append(f"{where}: not an object")
        return None
    text, quote = entry.get("text"), entry.get("quote")
    if not isinstance(text, str) or not text.strip():
        errors.append(f"{where}.text: missing or empty")
        return None
    if not isinstance(quote, str) or not quote.strip():
        errors.append(f"{where}.quote: missing or empty")
        return None
    if len(quote) > MAX_QUOTE_CHARS:
        errors.append(f"{where}.quote: {len(quote)} chars > {MAX_QUOTE_CHARS}")
    if section == "facts":
        if not isinstance(entry.get("speaker"), str):
            errors.append(f"{where}.speaker: missing")
        if entry.get("kind") not in FACT_KINDS:
            errors.append(f"{where}.kind: {entry.get('kind')!r} not in {FACT_KINDS}")
    else:
        due = entry.get("due", "absent")
        if due == "absent":
            errors.append(f"{where}.due: missing")
        elif due is not None and not (isinstance(due, str) and is_valid_date(due)):
            errors.append(f"{where}.due: {due!r} is not YYYY-MM-DD or null")
    return entry


def parse_output(content: str | None) -> ParsedOutput:
    out = ParsedOutput()
    if not content:
        return out
    try:
        obj = json.loads(content)
        out.strict_json = _is_answer(obj)
    except json.JSONDecodeError:
        obj = None
    if not out.strict_json:
        obj = _recover_object(content)
    if obj is None:
        return out
    out.lenient_json, out.answer = True, obj
    extra = set(obj) - {"facts", "notes"}
    if extra:
        out.schema_errors.append(f"unexpected top-level keys: {sorted(extra)}")
    for section, target in (("facts", out.facts), ("notes", out.notes)):
        entries = obj.get(section)
        if entries is None:
            out.schema_errors.append(f"{section}: missing")
            continue
        if not isinstance(entries, list):
            out.schema_errors.append(f"{section}: not a list")
            continue
        for idx, entry in enumerate(entries):
            kept = _check_entry(entry, section, idx, out.schema_errors)
            if kept is not None:
                target.append(kept)
    return out
