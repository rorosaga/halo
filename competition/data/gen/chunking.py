"""Chunked mode for long sources: split at turn boundaries, prompt each part with the quotes already taken, merge by code.

Training rows, the eval runner and the completion labellers all use these functions, so every chunk boundary and
merge rule is the same everywhere.
"""

import json

from .prompt import SYSTEM_PROMPT, build_user_message

# About 10k Ministral tokens at the measured 3.5 characters per token; sources up to 1.25x this stay whole.
CHUNK_CHARS = 36000


def split_chunks(content, max_chars=CHUNK_CHARS):
    """(start, end) character offsets covering `content`, cut after a blank line, else after a newline."""
    if len(content) <= max_chars * 1.25:
        return [(0, len(content))]
    bounds, start = [], 0
    while len(content) - start > max_chars * 1.25:
        limit = start + max_chars
        floor = start + int(max_chars * 0.6)
        cut = content.rfind("\n\n", floor, limit)
        cut = cut + 2 if cut >= 0 else content.rfind("\n", floor, limit) + 1
        if cut <= floor:
            cut = limit
        bounds.append((start, cut))
        start = cut
    bounds.append((start, len(content)))
    return bounds


def build_chunk_messages(source_type, date, owner, chunk, part, parts, prior_quotes):
    """Messages for part `part` (1-based) of `parts`; `prior_quotes` are the quotes earlier parts produced."""
    user = build_user_message(source_type, date, owner, chunk, part=f"{part}/{parts}")
    user += "\n<already_extracted>\n" + json.dumps(prior_quotes, ensure_ascii=False) + "\n</already_extracted>"
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def merge_outputs(chunks, outputs):
    """One output from per-chunk outputs: keep items whose quote is in their chunk, drop repeated quotes."""
    merged, seen = {"facts": [], "notes": []}, set()
    for chunk, out in zip(chunks, outputs, strict=True):
        for key in ("facts", "notes"):
            for item in (out or {}).get(key) or []:
                quote = item.get("quote") if isinstance(item, dict) else None
                if isinstance(quote, str) and quote and quote in chunk and quote not in seen:
                    seen.add(quote)
                    merged[key].append(item)
    return merged
