"""The two worked examples of the base-fewshot role, picked from training rows by a fixed rule.

usage: uv run --no-project --with tokenizers python items/build_fewshot.py ROWS.jsonl TOKENIZER.json
(from the eval root; ROWS are schema 3 training rows, TOKENIZER the Ministral 3 tokenizer.json). Writes
items/fewshot.jsonl. Rule: a whole xs row, not sparse, with 2 to 4 required items, at least one decoy and at most
MAX_TOKENS tokens; one ai_chat row and one web_page row, the held-out split's two commonest source types, each the
first of its type in the order of sha256("halo-fewshot-v1|" + row id).
"""

import hashlib
import json
import sys
from pathlib import Path

from tokenizers import Tokenizer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from memeval.items import normalize  # noqa: E402

SALT = "halo-fewshot-v1|"
MAX_TOKENS = 1_500
TYPES = ("ai_chat", "web_page")

rows_path, tok = sys.argv[1], Tokenizer.from_file(sys.argv[2])
picked = {}
lines = [x for x in Path(rows_path).read_text().splitlines() if x.strip()]
for line in sorted(lines, key=lambda x: hashlib.sha256((SALT + json.loads(x)["id"]).encode()).hexdigest()):
    row = json.loads(line)
    item, errs = normalize(row)
    required = len(item["gold"]["facts"]) + len(item["gold"]["notes"])
    if (
        errs
        or row["source_type"] not in TYPES
        or row["source_type"] in picked
        or row.get("bucket") != "xs"
        or item.get("sparse")
        or not 2 <= required <= 4
        or not item["gold"]["decoys"]
        or len(tok.encode(row["content"]).ids) > MAX_TOKENS
    ):
        continue
    picked[row["source_type"]] = row
out = Path(__file__).resolve().parent / "fewshot.jsonl"
out.write_text("".join(json.dumps(picked[t], ensure_ascii=False) + "\n" for t in TYPES))
sys.stdout.write(f"{ {t: picked[t]['id'] for t in TYPES} } {hashlib.sha256(out.read_bytes()).hexdigest()}\n")
