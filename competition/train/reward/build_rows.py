"""Turn gold-annotated items (memeval format) into Halo rows: SFT rows, sampling prompts, White Circle input.

  sft      items.jsonl -> {"id", "prompt": [system, user, assistant]}  (halo-data's column name)   (assistant = the gold JSON; data worker's target)
  prompts  items.jsonl -> {"id", "prompt": [system, user]}           (input to sample_completions.py)
  wc       sampled.jsonl -> same rows with each prompt cut to a short excerpt, for score-offline-grpo

Every prompt comes from memeval.prompt.build_messages, the prompt the eval scores with. Stdlib only.
Usage: python build_rows.py {sft|prompts|wc} IN OUT [--max_chars N]
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
from memeval.prompt import build_messages  # noqa: E402

WC_HEAD_CHARS = 1500  # White Circle reads the prompt too; only the completion's verdicts count, so send an excerpt


def _gold_json(item: dict) -> str:
    gold = item["gold"]
    strip = lambda entries, keys: [{k: e.get(k) for k in keys} for e in entries]  # noqa: E731
    out = {
        "facts": strip(gold.get("facts", []), ("text", "quote", "speaker", "kind")),
        "notes": strip(gold.get("notes", []), ("text", "quote", "due")),
    }
    return json.dumps(out, ensure_ascii=False)


def _read(path: str) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["sft", "prompts", "wc"])
    parser.add_argument("src")
    parser.add_argument("dst")
    parser.add_argument("--max_chars", type=int, default=0, help="drop items whose input is longer (0: keep all)")
    args = parser.parse_args()
    rows = []
    for row in _read(args.src):
        if args.mode == "wc":
            system, user = row["prompt"]
            excerpt = user["content"][:WC_HEAD_CHARS] + "\n[... input shortened for the policy check ...]"
            rows.append({**row, "prompt": [system, {"role": "user", "content": excerpt}]})
            continue
        if args.max_chars and len(row["input"]) > args.max_chars:
            continue
        messages = build_messages(row)
        if args.mode == "sft":
            rows.append({"id": row["id"], "prompt": [*messages, {"role": "assistant", "content": _gold_json(row)}]})
        else:
            rows.append({"id": row["id"], "prompt": messages})
    with open(args.dst, "w", encoding="utf-8") as out:
        out.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    sys.stdout.write(f"wrote {len(rows)} rows to {args.dst}\n")


if __name__ == "__main__":
    main()
