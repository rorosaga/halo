"""Turn halo-data's DPO pairs into Halo preference rows: {"id", "prompt", "chosen", "rejected"}, each a message list.

A pair is kept only when its chosen reply is bare JSON whose every quote is an exact substring of the user turn
(decision D2), its rejected reply is non-empty and differs, and prompt + the longer reply fits --max_length tokens:
DPO truncates the concatenated sequence keep_start, so an over-long pair would train on a cut reply.
Token counts use the Ministral tokenizer when --tokenizer names its tokenizer.json (needs `tokenizers`),
else characters / 3.5 (measured English range 3.52-3.67 characters per token).

Usage: python build_pairs.py PAIRS.jsonl OUT.jsonl [--max_length 16384] [--tokenizer tokenizer.json]
"""

import argparse
import json
import sys
from collections import Counter

TEMPLATE_SLACK = 64  # system/INST markers and the closing </s>, rounded up


def token_counter(path):
    if not path:
        return lambda text: round(len(text) / 3.5)
    from tokenizers import Tokenizer  # noqa: PLC0415  optional; present only under `uv run --with tokenizers`

    tok = Tokenizer.from_file(path)
    return lambda text: len(tok.encode(text, add_special_tokens=False).ids)


def _messages(value, role):
    if isinstance(value, str):
        return [{"role": role, "content": value}]
    return list(value)


def _reply(value):
    msgs = _messages(value, "assistant")
    if len(msgs) != 1 or msgs[0]["role"] != "assistant":
        raise ValueError("a reply must be one assistant message")
    return msgs


def _quotes(reply_text):
    """Return every quote of a bare-JSON reply, or None when the reply is not one bare JSON object."""
    text = reply_text.strip()
    if not (text.startswith("{") and text.endswith("}")):
        return None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict) or not isinstance(obj.get("facts"), list) or not isinstance(obj.get("notes"), list):
        return None
    return [item.get("quote", "") for item in obj["facts"] + obj["notes"] if isinstance(item, dict)]


def build(row, count, max_length):
    """Return (pair row, None) or (None, reason it was dropped)."""
    prompt = _messages(row["prompt"], "user")
    if prompt and prompt[-1]["role"] == "assistant":
        prompt = prompt[:-1]
    if [m["role"] for m in prompt] != ["system", "user"]:
        return None, "prompt is not [system, user]"
    chosen, rejected = _reply(row["chosen"]), _reply(row["rejected"])
    quotes = _quotes(chosen[0]["content"])
    if quotes is None:
        return None, "chosen is not bare memory JSON"
    if any(not q or q not in prompt[1]["content"] for q in quotes):
        return None, "chosen quote not in the input"
    if not rejected[0]["content"].strip() or rejected[0]["content"].strip() == chosen[0]["content"].strip():
        return None, "rejected empty or equal to chosen"
    longest = max(count(chosen[0]["content"]), count(rejected[0]["content"]))
    if sum(count(m["content"]) for m in prompt) + longest + TEMPLATE_SLACK > max_length:
        return None, "over max_length"
    return {"id": row.get("id"), "prompt": prompt, "chosen": chosen, "rejected": rejected}, None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("src")
    parser.add_argument("dst")
    parser.add_argument("--max_length", type=int, default=16384)
    parser.add_argument("--tokenizer")
    args = parser.parse_args()
    count = token_counter(args.tokenizer)
    dropped = Counter()
    kept = 0
    with open(args.src, encoding="utf-8") as src, open(args.dst, "w", encoding="utf-8") as out:
        for line in src:
            pair, reason = build(json.loads(line), count, args.max_length)
            if pair is None:
                dropped[reason] += 1
                continue
            out.write(json.dumps(pair, ensure_ascii=False) + "\n")
            kept += 1
    sys.stdout.write(f"kept {kept} pairs; dropped {dict(dropped)}\n")


if __name__ == "__main__":
    main()
