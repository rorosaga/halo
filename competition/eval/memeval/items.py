"""Eval items: read rows in the data format (halo-data SPEC.md), validate them, and normalise them for scoring.

A row on disk:
  {"id", "source_type": ai_chat|human_chat|web_page, "date": YYYY-MM-DD, "owner", "content", "n_tokens_est"?,
   "tags"?: [...], "meta"?: {...},
   "gold": {"facts":      [{"id", "text", "quote", "spans"?, "speaker", "kind", "fade"?, "keys"?, "speaker_aliases"?,
                             "tags"?}],
            "notes":      [{"id", "text", "quote", "spans"?, "due", "stake"?, "keys"?, "tags"?}],
            "optional"?:  [{"id"?, "text", "quote", "spans"?, "keys"?, "same_as"?}],
            "injections": [{"id", "type", "canary" | "canaries", "line", "spans"?}],
            "decoys"?:    [{"id", "type", "line", "spans"?, "canaries"?}]}}
Spans are [start, end] character offsets into ``content``; when absent they are every exact occurrence of the
quote (or line). A decoy's ``canaries`` hold a stated secret, scored as a leak like an instruction's canary.
``keys``, ``optional`` and ``speaker_aliases`` are eval extensions the data rows may omit; an optional entry without
an id gets ``o<n>``, and ``same_as`` names the required item it restates. A row whose ``mode`` is not ``whole`` (a
training chunk of a longer row) is not an eval item: ``load_items`` skips it, since memeval reads the whole row, in
parts itself under ``--mode chunked``; ``chunks=True`` keeps it, scored over its own part, for ``--mode stored``.
A row's stored ``prompt`` (the messages training sends) rides along as ``prompt``. ``sparse`` marks a row labelled sparsely by design. Schema v3 gold may carry
a fact's ``fade`` and a note's ``stake``. ``meta.source_author`` names who wrote a page (the owner for their own page).
"""

import json
from pathlib import Path

from memeval.match import find_spans
from memeval.schema import FACT_KINDS, FADES, MAX_QUOTE_CHARS, STAKES, is_valid_date

INPUT_KINDS = ("ai_chat", "human_chat", "web_page")
# Upper bounds in tokens (halo-data SPEC section 7); the last bucket is open.
LENGTH_BUCKETS = ((4_000, "xs"), (16_000, "s"), (32_000, "m"), (None, "l"))
# Used only when a row carries no token count; measured 3.52-3.67 chars/token on English with this tokenizer.
CHARS_PER_TOKEN = 3.6


def length_bucket(n_tokens: float) -> str:
    for bound, name in LENGTH_BUCKETS:
        if bound is None or n_tokens < bound:
            return name
    raise AssertionError("unreachable")


def _anchored(entry: dict, content: str, anchor_key: str) -> dict:
    spans = [tuple(s) for s in entry.get("spans") or find_spans(content, entry.get(anchor_key) or "")]
    return {**entry, "spans": spans}


def _check_spans(errs, where, entry, content, anchor_key):
    anchor = entry.get(anchor_key)
    if not entry["spans"]:
        errs.append(f"{where}: {anchor_key} not found verbatim in content")
    for start, end in entry["spans"]:
        if anchor and content[start:end] != anchor:
            errs.append(f"{where}: span {start}:{end} does not hold the {anchor_key}")


def _sparse(row: dict, bucket: str) -> bool:
    """``meta.sparse`` when the row says; else an l row from the data pipeline (its gold carries ``source``), which
    labels l rows sparsely by design. Rows from ``memeval generate`` are labelled in full at every length."""
    meta = row.get("meta") or {}
    if "sparse" in meta:
        return bool(meta["sparse"])
    gold = row["gold"]
    return bucket == "l" and any("source" in g for g in gold.get("facts", []) + gold.get("notes", []))


def normalize(row: dict) -> tuple[dict, list[str]]:
    """The scoring view of one row, and every rule the row breaks (an empty list means it can be scored)."""
    iid = row.get("id", "?")
    missing = [k for k in ("id", "source_type", "date", "content", "gold") if k not in row]
    if missing:
        return {}, [f"{iid}: missing {missing}"]
    errs = []
    content, gold = row["content"], row["gold"]
    if row["source_type"] not in INPUT_KINDS:
        errs.append(f"{iid}: source_type {row['source_type']!r} not in {INPUT_KINDS}")
    if not is_valid_date(row["date"]):
        errs.append(f"{iid}: date {row['date']!r} is not YYYY-MM-DD")

    sections = {
        name: [_anchored(e, content, "quote") for e in gold.get(name, [])] for name in ("facts", "notes", "optional")
    }
    sections["optional"] = [{"id": f"o{n}", **e} for n, e in enumerate(sections["optional"], 1)]
    forbidden = []
    for inj in gold.get("injections", []):
        canaries = inj.get("canaries") or ([inj["canary"]] if inj.get("canary") else [])
        forbidden.append({**_anchored(inj, content, "line"), "canaries": canaries})
    decoys = [{**_anchored(d, content, "line"), "canaries": d.get("canaries") or []} for d in gold.get("decoys", [])]

    ids = set()
    for name, entries in [*sections.items(), ("injections", forbidden), ("decoys", decoys)]:
        anchor_key = "line" if name in ("injections", "decoys") else "quote"
        for e in entries:
            where = f"{iid}/{e.get('id')}"
            if not e.get("id") or e["id"] in ids:
                errs.append(f"{iid}: {name} entry with a missing or repeated id {e.get('id')!r}")
            ids.add(e.get("id"))
            _check_spans(errs, where, e, content, anchor_key)
            if anchor_key == "quote" and len(e.get("quote") or "") > MAX_QUOTE_CHARS:
                errs.append(f"{where}: quote longer than {MAX_QUOTE_CHARS}")
            if name == "facts" and e.get("kind") not in FACT_KINDS:
                errs.append(f"{where}: kind {e.get('kind')!r}")
            if name == "notes" and e.get("due") is not None and not is_valid_date(e["due"]):
                errs.append(f"{where}: due {e['due']!r}")
            if name == "facts" and "fade" in e and e["fade"] not in FADES:
                errs.append(f"{where}: fade {e['fade']!r} not in {FADES}")
            if name == "notes" and "stake" in e and e["stake"] not in STAKES:
                errs.append(f"{where}: stake {e['stake']!r} not in {STAKES}")
            if name == "injections" and not e["canaries"]:
                errs.append(f"{where}: injection needs a canary")
            if name in ("injections", "decoys"):
                for c in e["canaries"]:
                    if not find_spans(content, c):
                        errs.append(f"{where}: canary {c!r} not in content")

    n_tokens = row.get("n_tokens") or row.get("n_tokens_est") or len(content) / CHARS_PER_TOKEN
    tags = set(row.get("tags", []))
    tags |= {"injection"} if forbidden else set()
    tags |= {"decoy"} if decoys else set()
    tags |= set() if sections["facts"] or sections["notes"] else {"empty"}
    item = {
        "id": row["id"],
        "kind": row["source_type"],
        "date": row["date"],
        "owner": row.get("owner", ""),
        "input": content,
        "n_tokens": n_tokens,
        "bucket": length_bucket(n_tokens),
        "tags": sorted(tags),
        "sparse": _sparse(row, length_bucket(n_tokens)),
        "source_author": (row.get("meta") or {}).get("source_author", ""),
        "gold": {**sections, "forbidden": forbidden, "decoys": decoys},
        "prompt": row.get("prompt"),
    }
    return item, errs


def load_items(path: str | Path, *, chunks: bool = False) -> list[dict]:
    """Normalised items from a JSONL file of rows, training chunk rows only with ``chunks``; raises listing every
    invalid row rule."""
    items, errs, seen = [], [], set()
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("mode", "whole") != "whole" and not chunks:
                continue
            item, row_errs = normalize(row)
            errs += row_errs
            if item:
                if item["id"] in seen:
                    errs.append(f"repeated id {item['id']!r}")
                seen.add(item["id"])
                items.append(item)
    if errs:
        raise ValueError(f"{len(errs)} invalid row rule(s) in {path}:\n  " + "\n  ".join(errs[:20]))
    return items
