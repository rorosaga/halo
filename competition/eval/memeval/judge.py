"""A content judge: which reference memories a list of extracted texts states, and which texts state a reference.

It ignores quotes, so it compares models that write none (MemReader, Hy-Memory) with ours on content alone. The judge
model is named on the command line and recorded in every report with the prompt's hash; keep it fixed across models.
"""

import hashlib
import json
import re

JUDGE_PROMPT = """You compare memories a model extracted from a source with a list of reference memories.
A reference counts as covered when at least one extracted memory states its main point (wording may differ; extra
detail is fine). It is not covered when the memory names a different person, flips the meaning, or gives a different
date, even one day off. An extracted memory counts as matched when it states the main
point of at least one reference. Return only JSON: {"covered": [reference numbers], "matched": [extracted numbers]}."""
JUDGE_PROMPT_SHA = hashlib.sha256(JUDGE_PROMPT.encode()).hexdigest()[:16]


def with_due(entry: dict) -> str:
    """An entry's text, with its due date when it has one, so the judge compares dates too."""
    due = entry.get("due")
    return f"{entry['text'].strip()} (due {due})" if isinstance(due, str) and due else entry["text"].strip()


def answer_texts(answer: dict | None) -> list[str]:
    """Every non-empty ``text`` in an answer's facts and notes, read leniently (a missing quote is fine here)."""
    out = []
    for key in ("facts", "notes"):
        entries = (answer or {}).get(key)
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and isinstance(entry.get("text"), str) and entry["text"].strip():
                out.append(with_due(entry))
    return out


def judge_match(client, references: list[str], extracted: list[str]) -> tuple[set[int], set[int], dict]:
    """(covered reference indices, matched extracted indices, usage); one call, nothing when either list is empty."""
    if not references or not extracted:
        return set(), set(), {}
    lines = ["References:"] + [f"{i}. {t}" for i, t in enumerate(references)]
    lines += ["", "Extracted:"] + [f"{i}. {t}" for i, t in enumerate(extracted)]
    messages = [{"role": "system", "content": JUDGE_PROMPT}, {"role": "user", "content": "\n".join(lines)}]
    reply = client.complete(messages, temperature=0, max_tokens=2048)
    if reply.get("error"):
        raise RuntimeError(f"the judge call failed: {reply['error']}")
    found = re.search(r"\{.*\}", reply.get("content") or "", re.DOTALL)
    try:
        obj = json.loads(found.group()) if found else None
    except json.JSONDecodeError:
        obj = None
    if not isinstance(obj, dict):
        raise RuntimeError(f"the judge returned no JSON object: {str(reply.get('content'))[:200]!r}")
    covered = {i for i in obj.get("covered") or [] if isinstance(i, int) and 0 <= i < len(references)}
    matched = {i for i in obj.get("matched") or [] if isinstance(i, int) and 0 <= i < len(extracted)}
    return covered, matched, reply.get("usage") or {}
