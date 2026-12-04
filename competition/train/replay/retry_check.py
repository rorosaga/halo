"""Keep a sampled retry episode (mcp_servers.RETRY_REQUESTS) only where the base makes the corrected call: a tool
result with isError is followed by a call that succeeds, and the episode ends in a text answer. Episodes that never
hit an error, or stop at one, are dropped, since they do not show the retry these rows are for; so are answers with
a link no tool gave and shipments whose postcode is not the user's.

  python competition/train/replay/retry_check.py ROWS.jsonl KEPT.jsonl
"""

import argparse
import json
import re
import sys
from collections import Counter

from mcp_servers import RETRY_SERVERS, RETRY_SERVERS_2

RETRY_TOOLS = {t["function"]["name"] for tools in (*RETRY_SERVERS.values(), *RETRY_SERVERS_2.values()) for t in tools}


def _verdict(messages: list[dict]) -> str:
    errors = [
        i
        for i, m in enumerate(messages)
        if m["role"] == "tool" and m["name"] in RETRY_TOOLS and json.loads(m["content"]).get("isError")
    ]
    if not errors:
        return "no error"
    recovered = any(
        m["role"] == "tool" and m["name"] in RETRY_TOOLS and not json.loads(m["content"]).get("isError")
        for m in messages[errors[0] + 1 :]
    )
    if not recovered:
        return "stopped at the error"
    if messages[-1]["role"] != "assistant" or messages[-1].get("tool_calls"):
        return "no answer"
    if re.search(r"https?://|www\.", messages[-1]["content"] or ""):
        return "invented link"
    request = messages[0]["content"]
    for m in messages:
        for call in m.get("tool_calls") or []:
            if call["function"]["name"] == "parcels__create_shipment":
                address = json.loads(call["function"]["arguments"]).get("recipient", {}).get("address", {})
                if str(address.get("postcode") or "") not in request:
                    return "postcode changed"
    return "corrected"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("rows")
    parser.add_argument("kept")
    args = parser.parse_args()
    verdicts = Counter()
    with open(args.rows, encoding="utf-8") as rows, open(args.kept, "w", encoding="utf-8") as kept:
        for line in rows:
            if not line.strip():
                continue
            verdict = _verdict(json.loads(line)["prompt"])
            verdicts[verdict] += 1
            if verdict == "corrected":
                kept.write(line)
    sys.stdout.write(f"{dict(verdicts)}; kept {verdicts['corrected']}\n")


if __name__ == "__main__":
    main()
