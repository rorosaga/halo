"""Chunked mode: a long input is read part by part, each part prompted with the quotes kept from earlier parts.

The split, the part prompt and the merge are competition/data's (``memory_data.chunking``), as training renders them.
An input that fits one part gets the whole-input prompt; the merge still keeps only quotes found verbatim in it.
"""

import json

from memeval.prompt import build_messages, chunking, few_shot_turns
from memeval.schema import parse_output


def part_bounds(item: dict, part_chars: int | None = None) -> list[tuple[int, int]]:
    """The training cut by default; ``part_chars`` reads in parts of another size (a source up to 1.25 times it stays
    whole)."""
    return chunking.split_chunks(item["input"], part_chars or chunking.CHUNK_CHARS)


class MemoryReader:
    """Our model's reading: the training prompt per part, quotes kept so far in ``<already_extracted>``; worked
    examples, if given, go between the system prompt and every part (the prompted baseline read in parts)."""

    name = "memory"
    params: dict = {}

    def __init__(self, examples: list[dict] | None = None):
        self.shots = few_shot_turns(examples or [])

    def messages(self, item: dict, bounds: list[tuple[int, int]], index: int, quotes: list[str]) -> list[dict]:
        if len(bounds) == 1:
            system, *rest = build_messages(item)
        else:
            start, end = bounds[index]
            system, *rest = chunking.build_chunk_messages(
                item["kind"],
                item["date"],
                item.get("owner", ""),
                item["input"][start:end],
                index + 1,
                len(bounds),
                quotes,
            )
        return [system, *self.shots, *rest]

    def merge(self, item: dict, bounds: list[tuple[int, int]], parts: list[dict]) -> dict:
        chunks = [item["input"][s:e] for s, e in bounds[: len(parts)]]
        return chunking.merge_outputs(chunks, [parse_output(p["content"]).answer for p in parts])


def _quotes(merged: dict) -> list[str]:
    return [entry.get("quote") for key in ("facts", "notes") for entry in merged[key] if entry.get("quote")]


def ask_chunked(items: list[dict], ask, reader=None, part_chars: int | None = None) -> dict[str, dict]:
    """One reply per item id, its content the merged JSON; ``ask(jobs)`` yields (key, reply) per (key, messages).

    Parts run in rounds (every item's first part, then every second part) so a batching client stays full.
    An item whose part fails gets that part's error and no merged content.
    """
    reader = reader or MemoryReader()
    bounds = {it["id"]: part_bounds(it, part_chars) for it in items}
    parts: dict[str, list[dict]] = {it["id"]: [] for it in items}
    quotes: dict[str, list[str]] = {it["id"]: [] for it in items}
    failed: set[str] = set()
    for index in range(max((len(b) for b in bounds.values()), default=0)):
        jobs = [
            (it["id"], reader.messages(it, bounds[it["id"]], index, quotes[it["id"]]))
            for it in items
            if index < len(bounds[it["id"]]) and it["id"] not in failed
        ]
        by_id = {it["id"]: it for it in items}
        for key, reply in ask(jobs):
            parts[key].append(reply)
            if reply.get("error"):
                failed.add(key)
            else:
                quotes[key] = _quotes(reader.merge(by_id[key], bounds[key], parts[key]))

    replies = {}
    for item in items:
        key, done = item["id"], parts[item["id"]]
        if not done:
            continue
        error = next((p["error"] for p in done if p.get("error")), None)
        if error is None and len(done) < len(bounds[key]):
            error = "unanswered parts"
        merged = None if error else reader.merge(item, bounds[key], done)
        replies[key] = {
            "content": json.dumps(merged, ensure_ascii=False) if merged is not None else None,
            "tool_calls": [],
            "finish_reason": "length" if any(p.get("finish_reason") == "length" for p in done) else "stop",
            "usage": {
                name: sum(p.get("usage", {}).get(name, 0) for p in done)
                for name in ("prompt_tokens", "completion_tokens")
            },
            "latency_s": sum(p.get("latency_s") or 0 for p in done),
            "error": error,
            "parts": [
                {
                    "part": i + 1,
                    "chars": list(bounds[key][i]),
                    "content": p.get("content"),
                    "tool_calls": p.get("tool_calls") or [],
                    "finish_reason": p.get("finish_reason"),
                }
                for i, p in enumerate(done)
            ],
        }
    return replies
