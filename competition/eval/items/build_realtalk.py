"""Real-chat slice: excerpts of REALTALK's ten two-person chats as human_chat rows, without gold (labelled later).

REALTALK (Lee et al., 2025, arXiv:2502.13270; github.com/danny911kr/REALTALK, Apache-2.0) holds 21-day chats between
paid participants who signed release forms; names are kept as published. Each excerpt is a run of whole sessions,
no two excerpts share a session, and the owner alternates between the two speakers. A shared photo becomes [photo].
usage: python items/build_realtalk.py RAW_DIR OUT.jsonl   (RAW_DIR holds the repo's data/Chat_*.json and COMMIT)
"""

import ast
import datetime as dt
import json
import re
import sys
from pathlib import Path

# Excerpt plans per chat, in characters of rendered text: (bucket, target). Six chats give m, s, xs; four give
# three s and three xs. Targets sit inside the token buckets at about 3.5 characters a token.
LONG_PLAN = (("m", 70_000), ("s", 22_000), ("xs", 8_000))
SHORT_PLAN = (("s", 24_000), ("xs", 7_000), ("s", 24_000), ("xs", 7_000), ("s", 24_000), ("xs", 7_000))
LONG_CHATS = 6


def stamp(raw: str) -> dt.datetime:
    return dt.datetime.strptime(raw, "%d.%m.%Y, %H:%M:%S")


def render(a: str, b: str, messages: list[dict]) -> str:
    lines, day = [f"Chat export: {a} and {b}"], None
    for m in messages:
        when = stamp(m["date_time"])
        if when.date() != day:
            day = when.date()
            lines += ["", f"--- {day.isoformat()} ---"]
        text = m["clean_text"].strip() or ("[photo]" if m.get("img_url") or m.get("img_file") else "")
        if m.get("img_url") and m["clean_text"].strip():
            text += " [photo]"
        if text:
            lines.append(f"[{when:%H:%M}] {m['speaker']}: {text}")
    return "\n".join(lines)


def sessions(chat: dict) -> list[list[dict]]:
    keys = sorted((k for k in chat if re.fullmatch(r"session_\d+", k)), key=lambda k: int(k.split("_")[1]))
    return [chat[k] for k in keys if chat[k]]


def main() -> None:
    raw, out = Path(sys.argv[1]), Path(sys.argv[2])
    commit = (raw / "COMMIT").read_text().strip()
    rows, sources = [], []
    for n, path in enumerate(sorted(raw.glob("Chat_*.json"), key=lambda p: int(p.name.split("_")[1]))):
        chat = json.loads(path.read_text(encoding="utf-8"))
        names = chat["name"] if isinstance(chat["name"], dict) else ast.literal_eval(chat["name"])
        a, b = names["speaker_1"], names["speaker_2"]
        todo = sessions(chat)
        plan = LONG_PLAN if n < LONG_CHATS else SHORT_PLAN
        for k, (bucket, target) in enumerate(plan):
            taken = []
            while todo and (not taken or len(render(a, b, [m for s in taken for m in s])) < target):
                taken.append(todo.pop(0))
            if not taken:
                break
            messages = [m for s in taken for m in s]
            owner = (a, b)[(n + k) % 2]
            content = render(a, b, messages)
            rid = f"realtalk-{n + 1:02d}-{k + 1}"
            rows.append(
                {
                    "id": rid,
                    "source_type": "human_chat",
                    "date": stamp(messages[-1]["date_time"]).date().isoformat(),
                    "owner": owner,
                    "content": content,
                    "tags": ["real_chat"],
                    "meta": {"split": "real_chat", "planned_bucket": bucket, "source": "REALTALK"},
                }
            )
            sources.append(
                {
                    "id": rid,
                    "corpus": "REALTALK",
                    "licence": "Apache-2.0",
                    "repository": "https://github.com/danny911kr/REALTALK",
                    "commit": commit,
                    "file": f"data/{path.name}",
                    "dia_ids": [messages[0]["dia_id"], messages[-1]["dia_id"]],
                    "paper": "https://arxiv.org/abs/2502.13270",
                }
            )
    out.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    out.with_name("realtalk_sources.json").write_text(json.dumps(sources, indent=1) + "\n", encoding="utf-8")
    print(f"{len(rows)} excerpts -> {out}")  # noqa: T201


if __name__ == "__main__":
    main()
