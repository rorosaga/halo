"""The base model's own answers to the replay prompts, as SFT rows: the episode the base drives to a text answer.

The server is the base served as the general check serves it (OpenAI API, mistral tool parser), at temperature 0, so a
tool call is kept as the base made it; tool_results.py answers each call and the base goes on, up to --max_rounds
replies. An episode with a reply cut at --max_tokens, a failed request or no text answer in time is dropped. Each row carries its tools as
JSON text for the config's tools_field, null where none were declared, and is named as a replay row of its prompt family.

  python competition/train/replay/sample_base.py PROMPTS.jsonl OUT.jsonl [--url http://127.0.0.1:30000/v1]
      [--model policy] [--max_tokens 2048] [--workers 32] [--max_rounds 4]
"""

import argparse
import json
import sys
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tool_results import run_call


def _ask(messages: list[dict], tools: list | None, args: argparse.Namespace) -> dict:
    body = {"model": args.model, "messages": messages, "temperature": 0, "max_tokens": args.max_tokens}
    if tools:
        body["tools"] = tools
    request = urllib.request.Request(
        f"{args.url}/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {args.api_key}"},
    )
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.load(response)["choices"][0]


def _assistant(message: dict) -> dict | None:
    calls = [
        {"id": c.get("id"), "type": "function", "function": c["function"]} for c in message.get("tool_calls") or []
    ]
    if calls:
        return {"role": "assistant", "content": message.get("content") or None, "tool_calls": calls}
    if message.get("content"):
        return {"role": "assistant", "content": message["content"]}
    return None


def _episode(row: dict, args: argparse.Namespace) -> tuple[dict, list[dict] | None, str]:
    """The conversation the base drives to a text answer, each call answered by tool_results; None and why if not."""
    messages = [{"role": "user", "content": row["user"]}]
    for _ in range(args.max_rounds):
        try:
            choice = _ask(messages, row["tools"], args)
        except OSError as error:
            return row, None, f"error {type(error).__name__}"
        if choice.get("finish_reason") == "length":
            return row, None, "cut at max_tokens"
        assistant = _assistant(choice["message"])
        if assistant is None:
            return row, None, "empty reply"
        messages.append(assistant)
        if not assistant.get("tool_calls"):
            return row, messages, ""
        for call in assistant["tool_calls"]:
            name, arguments = call["function"]["name"], call["function"]["arguments"]
            result = run_call(name, arguments, row["id"])
            messages.append({"role": "tool", "tool_call_id": call["id"], "name": name, "content": result})
    return row, None, f"no answer in {args.max_rounds} rounds"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("prompts")
    parser.add_argument("out")
    parser.add_argument("--url", default="http://127.0.0.1:30000/v1")
    parser.add_argument("--model", default="policy")
    parser.add_argument("--api_key", default="none")
    parser.add_argument("--max_tokens", type=int, default=2048)
    parser.add_argument("--workers", type=int, default=32)
    parser.add_argument("--max_rounds", type=int, default=4)
    args = parser.parse_args()
    lines = Path(args.prompts).read_text(encoding="utf-8").splitlines()
    rows = [json.loads(line) for line in lines if line.strip()]
    dropped, kept, calls, rounds = Counter(), Counter(), Counter(), Counter()
    with ThreadPoolExecutor(args.workers) as pool, open(args.out, "w", encoding="utf-8") as out:
        for row, messages, why in pool.map(lambda r: _episode(r, args), rows):
            if messages is None:
                dropped[why] += 1
                continue
            turns = sum(m["role"] == "assistant" for m in messages)
            kept[row["kind"]] += 1
            calls[row["kind"]] += turns > 1
            rounds[turns] += 1
            record = {
                "id": row["id"],
                "source": "replay",
                "family": row["kind"],
                "prompt": messages,
                "tools": json.dumps(row["tools"], ensure_ascii=False) if row["tools"] else None,
            }
            out.write(json.dumps(record, ensure_ascii=False) + "\n")
    sys.stdout.write(
        f"kept {dict(kept)}; with a tool call {dict(calls)}; assistant turns {dict(sorted(rounds.items()))}; "
        f"dropped {dict(dropped)}\n"
    )


if __name__ == "__main__":
    main()
