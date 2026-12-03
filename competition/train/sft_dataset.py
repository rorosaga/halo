"""Build the SFT dataset folder: halo-data's train split to train on, whole validation sources for the eval loss.

The test split holds every row of each validation source it takes (a source's chunk rows `<id>-c<N>` travel with
it), drawn in a seeded order until it has at least --eval_rows rows, so no eval row shares a source, or a persona,
with a training row. Halo reads the folder's own test split when the config sets no test_size. --max_whole_tokens
drops whole train rows longer than that and keeps their chunk rows (the eval reads long sources in parts).

Usage (needs `datasets`, the image's version):
  uv run --no-project --with datasets==5.0.1 python competition/train/sft_dataset.py EXPORT_DIR OUT_DIR [--eval_rows 40]
      [--max_whole_tokens 16000]
"""

import argparse
import json
import random
import re
import sys
from pathlib import Path

from datasets import Dataset, DatasetDict

CHUNK_SUFFIX = re.compile(r"-c\d+$")


def _read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("export_dir")
    parser.add_argument("out_dir")
    parser.add_argument("--eval_rows", type=int, default=40)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--max_whole_tokens", type=int)
    args = parser.parse_args()
    export = Path(args.export_dir)
    train = _read(export / "train.sft.jsonl")
    if args.max_whole_tokens:
        long_whole = {
            r["id"]
            for r in _read(export / "train.jsonl")
            if r["mode"] == "whole" and r["n_tokens_row"] > args.max_whole_tokens
        }
        train = [r for r in train if r["id"] not in long_whole]
    sources: dict[str, list[dict]] = {}
    for row in _read(export / "validation.sft.jsonl"):
        sources.setdefault(CHUNK_SUFFIX.sub("", row["id"]), []).append(row)
    order = sorted(sources)
    random.Random(args.seed).shuffle(order)
    test, taken = [], []
    for source in order:
        if len(test) >= args.eval_rows:
            break
        test += sources[source]
        taken.append(source)
    if len(test) < args.eval_rows:
        sys.exit(f"validation has {len(test)} rows, fewer than --eval_rows {args.eval_rows}")
    train_sources = {CHUNK_SUFFIX.sub("", r["id"]) for r in train}
    if train_sources & set(taken):
        sys.exit(f"sources in both splits: {sorted(train_sources & set(taken))[:5]}")
    tokens = {r["id"]: r["n_tokens_row"] for r in _read(export / "validation.jsonl")}
    DatasetDict({"train": Dataset.from_list(train), "test": Dataset.from_list(test)}).save_to_disk(args.out_dir)
    sys.stdout.write(
        f"train {len(train)} rows; test {len(test)} rows from {len(taken)} validation sources, "
        f"{sum(tokens[r['id']] for r in test):,} tokens -> {args.out_dir}\n"
    )


if __name__ == "__main__":
    main()
