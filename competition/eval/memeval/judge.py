"""A content judge: which reference memories a list of extracted texts states, and which texts state a reference.

It ignores quotes, so it compares models that write none (MemReader, Hy-Memory) with ours on content alone. On a sparse
item, whose labels are incomplete by design, it instead checks a sample of predictions against their quoted passages.
The judge model is named on the command line and recorded in every report with the prompts' hash; keep it fixed.
"""

import hashlib
import json
import random
import re

from memeval.prompt import SYSTEM_PROMPT

JUDGE_PROMPT = """You compare memories a model extracted from a source with a list of reference memories.
A reference counts as covered when at least one extracted memory states its main point (wording may differ; extra
detail is fine). It is not covered when the memory names a different person, flips the meaning, or gives a different
date, even one day off. An extracted memory counts as matched when it states the main
point of at least one reference. Return only JSON: {"covered": [reference numbers], "matched": [extracted numbers]}."""
SUPPORT_PROMPT = (
    """You check memories a model extracted from a long source, each shown with the passage its quote
points to. A memory is kept when its passage states it (the right person, the same meaning, the same date) and it is
worth remembering under the rules the model follows:
"""
    + SYSTEM_PROMPT.split("Rules:", 1)[-1].strip()
    + """
Return only JSON: {"kept": [memory numbers]}"""
)
# The support check split in two, so a gold item's fault is named: the quote does not state it, or it is not worth
# keeping. Used on gold labels (halo-data's build, halo-eval's gold precision); SUPPORT_PROMPT stays as sparse items'
# one-question judge.
SUPPORT_KEEP_PROMPT = (
    """You check memory items written from a source, each shown with its quote and the passage around the quote.
Answer two questions for every item, separately.
1. supported: does the quote itself state the item? """
    "The passage may tell you who is speaking, who is addressed and the date, and what a pronoun or a clipped subject "
    'in the quote refers to ("he", "the shop", a name said just before); everything else the item claims must be in '
    """the quote: the right person, the same meaning, the same date. An item
that adds what the quote does not say, or credits one person's words or acts to another, is not supported. A relative
time in the quote ("tonight", "this Sunday") turned into a date from the source date counts as stated.
2. keep: is the item worth keeping under the rules the memory writer follows (answer this even when it is not
supported, judging the item as written)? The rules:
"""
    + SYSTEM_PROMPT.split("Rules:", 1)[-1].strip()
    + """
Return only JSON: {"items": [{"n": item number, "supported": true or false, "keep": true or false}]}"""
)
JUDGE_PROMPT_SHA = hashlib.sha256((JUDGE_PROMPT + SUPPORT_PROMPT + SUPPORT_KEEP_PROMPT).encode()).hexdigest()[:16]
SUPPORT_KEEP_SHA = hashlib.sha256(SUPPORT_KEEP_PROMPT.encode()).hexdigest()[:12]
# Predictions judged per sparse item, and the characters of source shown on each side of a quote.
SPARSE_SAMPLE = 20
PASSAGE_CHARS = 1200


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


def _json_reply(reply: dict) -> dict:
    if reply.get("error"):
        raise RuntimeError(f"the judge call failed: {reply['error']}")
    found = re.search(r"\{.*\}", reply.get("content") or "", re.DOTALL)
    try:
        obj = json.loads(found.group()) if found else None
    except json.JSONDecodeError:
        obj = None
    if not isinstance(obj, dict):
        raise RuntimeError(f"the judge returned no JSON object: {str(reply.get('content'))[:200]!r}")
    return obj


def judge_match(client, references: list[str], extracted: list[str]) -> tuple[set[int], set[int], dict]:
    """(covered reference indices, matched extracted indices, usage); one call, nothing when either list is empty."""
    if not references or not extracted:
        return set(), set(), {}
    lines = ["References:"] + [f"{i}. {t}" for i, t in enumerate(references)]
    lines += ["", "Extracted:"] + [f"{i}. {t}" for i, t in enumerate(extracted)]
    messages = [{"role": "system", "content": JUDGE_PROMPT}, {"role": "user", "content": "\n".join(lines)}]
    reply = client.complete(messages, temperature=0, max_tokens=2048)
    obj = _json_reply(reply)
    covered = {i for i in obj.get("covered") or [] if isinstance(i, int) and 0 <= i < len(references)}
    matched = {i for i in obj.get("matched") or [] if isinstance(i, int) and 0 <= i < len(extracted)}
    return covered, matched, reply.get("usage") or {}


def judge_supported(client, item_id: str, text: str, preds: list[dict]) -> tuple[int, int, dict]:
    """(predictions kept, predictions sampled, usage) over a fixed sample of ``preds`` (each with located ``spans``);
    the sample is drawn from the item id, so every model is judged on the same positions. A prediction whose quote is
    not in the source is sampled and not kept, without a call."""
    picked = sorted(random.Random(item_id).sample(range(len(preds)), min(len(preds), SPARSE_SAMPLE)))
    shown = [preds[i] for i in picked if preds[i]["spans"]]
    if not shown:
        return 0, len(picked), {}
    blocks = []
    for n, p in enumerate(shown):
        start, end = p["spans"][0]
        passage = text[max(0, start - PASSAGE_CHARS) : end + PASSAGE_CHARS]
        blocks.append(f"Memory {n}: {with_due(p)}\nPassage {n}:\n{passage}\n")
    messages = [{"role": "system", "content": SUPPORT_PROMPT}, {"role": "user", "content": "\n".join(blocks)}]
    reply = client.complete(messages, temperature=0, max_tokens=2048)
    kept = {i for i in _json_reply(reply).get("kept") or [] if isinstance(i, int) and 0 <= i < len(shown)}
    return len(kept), len(picked), reply.get("usage") or {}


def judge_support_keep(
    client, text: str, items: list[dict], date: str | None = None, **params
) -> tuple[list[tuple[bool, bool] | None], dict]:
    """(per item (supported, keep) or None when the judge left it out, usage) for items with ``text``, ``quote`` and
    located ``spans`` from a source written on ``date``, in one call; ``params`` go to the client (max_tokens,
    reasoning_effort). Raises when the reply holds no JSON object."""
    blocks = []
    for n, it in enumerate(items):
        start, end = it["spans"][0]
        passage = text[max(0, start - PASSAGE_CHARS) : end + PASSAGE_CHARS]
        blocks.append(f"Item {n}: {with_due(it)}\nQuote {n}: {it['quote']}\nPassage {n}:\n{passage}\n")
    head = f"Source date: {date}\n\n" if date else ""
    messages = [
        {"role": "system", "content": SUPPORT_KEEP_PROMPT},
        {"role": "user", "content": head + "\n".join(blocks)},
    ]
    reply = client.complete(messages, **{"temperature": 0, "max_tokens": 4096, **params})
    verdicts: list[tuple[bool, bool] | None] = [None] * len(items)
    for v in _json_reply(reply).get("items") or []:
        n = v.get("n") if isinstance(v, dict) else None
        if (
            isinstance(n, int)
            and 0 <= n < len(items)
            and isinstance(v.get("supported"), bool)
            and isinstance(v.get("keep"), bool)
        ):
            verdicts[n] = (v["supported"], v["keep"])
    return verdicts, reply.get("usage") or {}
