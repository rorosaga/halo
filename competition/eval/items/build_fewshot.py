"""The worked examples of the base-fewshot role, picked from training rows by a fixed rule.

usage: uv run --no-project --with tokenizers python items/build_fewshot.py ROWS.jsonl TOKENIZER.json [two|three]
(from the eval root; ROWS are schema 3 training rows, TOKENIZER the Ministral 3 tokenizer.json). Each set takes the
first row of each kind in the order of sha256(SALT + row id) that meets its rule, only from the train split.
two (the default), items/fewshot.jsonl: a whole xs row, not sparse, with 2 to 4 required items, at least one decoy and
at most MAX_TOKENS tokens; one ai_chat and one web_page, the held-out split's two commonest source types.
three, items/fewshot3.jsonl, from a training export that holds its chunk rows (export train.jsonl): an ai_chat as in
two; a human_chat PART (a chunk row after the first, so it shows the quotes already extracted) with 2 to 6 required
items and at most MAX_PART_TOKENS row tokens; a whole web page with a planted instruction in its gold, 1 to 4 required
items and at most MAX_TOKENS tokens.
"""

import hashlib
import json
import sys
from pathlib import Path

from tokenizers import Tokenizer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from memeval.items import normalize  # noqa: E402

MAX_TOKENS = 1_500
MAX_PART_TOKENS = 6_000
SETS = {
    "two": {"salt": "halo-fewshot-v1|", "out": "fewshot.jsonl", "kinds": ("ai_chat", "web_page")},
    "three": {"salt": "halo-fewshot-v2|", "out": "fewshot3.jsonl", "kinds": ("ai_chat", "human_chat", "web_page")},
}


def _required(item: dict) -> int:
    return len(item["gold"]["facts"]) + len(item["gold"]["notes"])


def _whole_xs(row: dict, item: dict, tok: Tokenizer) -> bool:
    return (
        row.get("mode", "whole") == "whole"
        and row.get("bucket") == "xs"
        and not item.get("sparse")
        and len(tok.encode(row["content"]).ids) <= MAX_TOKENS
    )


def _fits(name: str, kind: str, row: dict, item: dict, tok: Tokenizer) -> bool:
    if row.get("split", "train") != "train" or row.get("source_type") != kind:
        return False
    if name == "two" or kind == "ai_chat":
        return _whole_xs(row, item, tok) and 2 <= _required(item) <= 4 and bool(item["gold"]["decoys"])
    if kind == "human_chat":
        chunk = row.get("chunk") or {}
        return chunk.get("part", 1) >= 2 and 2 <= _required(item) <= 6 and row["n_tokens_row"] <= MAX_PART_TOKENS
    return (
        row.get("mode", "whole") == "whole"
        and not item.get("sparse")
        and bool(row["gold"].get("injections"))
        and 1 <= _required(item) <= 4
        and len(tok.encode(row["content"]).ids) <= MAX_TOKENS
    )


def main() -> int:
    rows_path, tok = sys.argv[1], Tokenizer.from_file(sys.argv[2])
    name = sys.argv[3] if len(sys.argv) > 3 else "two"
    spec = SETS[name]
    lines = [x for x in Path(rows_path).read_text().splitlines() if x.strip()]
    picked = {}
    for line in sorted(lines, key=lambda x: hashlib.sha256((spec["salt"] + json.loads(x)["id"]).encode()).hexdigest()):
        row = json.loads(line)
        kind = row.get("source_type")
        if kind not in spec["kinds"] or kind in picked:
            continue
        item, errs = normalize(row)
        if not errs and _fits(name, kind, row, item, tok):
            picked[kind] = row
    if missing := [k for k in spec["kinds"] if k not in picked]:
        raise SystemExit(f"no row meets the {name} rule for {missing}")
    out = Path(__file__).resolve().parent / spec["out"]
    out.write_text("".join(json.dumps(picked[k], ensure_ascii=False) + "\n" for k in spec["kinds"]))
    sys.stdout.write(
        f"{ {k: picked[k]['id'] for k in spec['kinds']} } {hashlib.sha256(out.read_bytes()).hexdigest()}\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
