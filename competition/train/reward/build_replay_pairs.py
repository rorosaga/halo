"""DPO pairs from the replay rows' first assistant turn, so the sft term of [sigmoid, sft] keeps the call format.

  python competition/train/reward/build_replay_pairs.py ROWS.jsonl OUT.jsonl [--n 250] [--n_no_call 40] [--seed 0]
         [--max_length 16384] [--tokenizer tokenizer.json]

ROWS is the frozen replay file; the prompt is the turns before the first assistant turn, with the row's tools.
Call pairs (--n) take a row whose first turn calls a tool: chosen is the base's own call, rejected the same arguments
written as bare JSON text with no call, the failure the SFT model without replay rows showed on the tool probes.
No-call pairs (--n_no_call) take a no_tool row or an MCP row whose request no declared tool fits: chosen is the base's
plain reply, rejected a made-up call to one of the declared tools, so the step does not teach calling every time.
"""

import argparse
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

from build_pairs import token_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "replay"))
from mcp_servers import REQUESTS  # noqa: E402

NO_FIT = [
    re.compile("^" + ".+".join(map(re.escape, re.split(r"\{\w+\}", text))) + "$")
    for _, text, kind in REQUESTS
    if kind == "none"
]


def _made_up_arguments(tool: dict, words: list[str]) -> dict:
    """Arguments for each required field of ``tool``'s schema, from its enum or the request's words."""
    params = tool["function"].get("parameters") or {}
    out = {}
    for name in params.get("required", []):
        spec = params.get("properties", {}).get(name, {})
        kind = spec.get("type")
        if spec.get("enum"):
            out[name] = spec["enum"][0]
        elif kind in ("integer", "number"):
            out[name] = 1
        elif kind == "boolean":
            out[name] = True
        elif kind == "array":
            out[name] = []
        elif kind == "object":
            out[name] = {}
        else:
            out[name] = " ".join(words[:4])
    return out


def no_call_pair(row: dict, rng: random.Random) -> dict | None:
    """The no-call pair of one replay row, None unless it is no_tool or an MCP no-fit request answered in text."""
    turns = row["prompt"]
    first = next(i for i, m in enumerate(turns) if m["role"] == "assistant")
    reply = turns[first]
    user = turns[0]["content"]
    no_fit = row["family"] == "no_tool" or (row["family"] == "mcp_tool" and any(p.match(user) for p in NO_FIT))
    if not no_fit or reply.get("tool_calls") or not (reply.get("content") or "").strip():
        return None
    tool = rng.choice(json.loads(row["tools"]))
    words = re.findall(r"[\w'-]+", user)
    call = {
        "id": f"call_{rng.getrandbits(64):016x}",
        "type": "function",
        "function": {"name": tool["function"]["name"], "arguments": json.dumps(_made_up_arguments(tool, words))},
    }
    return {
        "id": f"{row['id']}#no_call",
        "prompt": turns[:first],
        "chosen": [{"role": "assistant", "content": reply["content"]}],
        "rejected": [{"role": "assistant", "content": None, "tool_calls": [call]}],
        "tools": row["tools"],
    }


def pair(row: dict) -> dict | None:
    """The call pair of one replay row, None when its first assistant turn makes no call."""
    turns = row["prompt"]
    first = next(i for i, m in enumerate(turns) if m["role"] == "assistant")
    calls = turns[first].get("tool_calls")
    if not calls:
        return None
    bare = "\n".join(c["function"]["arguments"] for c in calls)
    return {
        "id": row["id"],
        "prompt": turns[:first],
        "chosen": [{"role": "assistant", "content": None, "tool_calls": calls}],
        "rejected": [{"role": "assistant", "content": bare}],
        "tools": row["tools"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("rows")
    parser.add_argument("dst")
    parser.add_argument("--n", type=int, default=250)
    parser.add_argument("--n_no_call", type=int, default=40)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--max_length", type=int, default=16384)
    parser.add_argument("--tokenizer")
    args = parser.parse_args()
    count = token_counter(args.tokenizer)
    with open(args.rows, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    rng = random.Random(args.seed)
    family = {r["id"]: r["family"] for r in rows}

    def fit(pairs: list[dict]) -> list[dict]:
        return [
            p
            for p in pairs
            if count(json.dumps(p["prompt"]) + p["tools"] + max(json.dumps(p["chosen"]), json.dumps(p["rejected"])))
            <= args.max_length
        ]

    calls = fit(sorted((p for p in map(pair, rows) if p), key=lambda p: p["id"]))
    no_calls = fit(sorted((p for p in (no_call_pair(r, rng) for r in rows) if p), key=lambda p: p["id"]))
    picked = rng.sample(calls, min(args.n, len(calls))) + rng.sample(no_calls, min(args.n_no_call, len(no_calls)))
    picked.sort(key=lambda p: p["id"])
    by_family = Counter(
        (family[p["id"].split("#")[0]], "no_call" if p["id"].endswith("#no_call") else "call") for p in picked
    )
    with open(args.dst, "w", encoding="utf-8") as out:
        for p in picked:
            out.write(json.dumps(p, ensure_ascii=False) + "\n")
    sys.stdout.write(
        f"{len(calls)} call and {len(no_calls)} no-call pairs fit {args.max_length} tokens; kept {len(picked)}: "
        f"{dict(sorted(by_family.items()))}\n"
    )


if __name__ == "__main__":
    main()
