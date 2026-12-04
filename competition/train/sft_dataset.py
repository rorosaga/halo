"""Build the SFT dataset folder: halo-data's train split to train on, whole validation sources for the eval loss.

The test split holds every row of each validation source it takes (a source's chunk rows `<id>-c<N>` travel with
it), drawn in a seeded order until it has at least --eval_rows rows, so no eval row shares a source, or a persona,
with a training row. Halo reads the folder's own test split when the config sets no test_size. --max_whole_tokens
drops whole train rows longer than that and keeps their chunk rows (the eval reads long sources in parts). --replay
adds replay/sample_base.py's rows (the base's own answers) to train, for an export made without them; --no_replay
drops the export's replay rows (the ablation). --picker adds evidence-picker rows to train and --picker_eval to the
eval split (checked first by sft_preflight.py --picker). Every row names its `source` (memory, replay or picker), a
replay row its prompt `family`, and every row carries the `tools` column. stats.json counts train rows and export
tokens by group.

Usage (needs `datasets`, the image's version):
  uv run --no-project --with datasets==5.0.1 python competition/train/sft_dataset.py EXPORT_DIR OUT_DIR [--eval_rows 40]
      [--max_whole_tokens 16000] [--replay ROWS.jsonl | --no_replay] [--picker ROWS.jsonl] [--picker_eval ROWS.jsonl]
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


def _write_stats(out_dir: Path, train: list[dict], meta: dict[str, dict], max_whole_tokens: int | None) -> None:
    """stats.json beside the splits: the train rows and their export token counts by group (memory whole or chunk,
    replay by family), so a count of what trains needs no cut typed again. Tokens are null for rows the export lacks."""
    groups: dict[str, dict] = {}
    for row in train:
        if row["source"] == "memory":
            key = f"memory {meta[row['id']]['mode']}"
        else:
            key = f"replay {row['family']}" if row["source"] == "replay" else row["source"]
        group = groups.setdefault(key, {"rows": 0, "n_tokens_row": 0})
        group["rows"] += 1
        tokens = meta.get(row["id"], {}).get("n_tokens_row")
        group["n_tokens_row"] = (
            None if tokens is None or group["n_tokens_row"] is None else group["n_tokens_row"] + tokens
        )
    stats = {"max_whole_tokens": max_whole_tokens, "train_rows": len(train), "groups": dict(sorted(groups.items()))}
    (out_dir / "stats.json").write_text(json.dumps(stats, indent=1) + "\n", encoding="utf-8")


def _picker(path: str | None) -> list[dict]:
    """Picker rows as trained: the stored [system, user, assistant] prompt, no tools."""
    rows = _read(Path(path)) if path else []
    return [{"id": r["id"], "source": "picker", "family": None, "prompt": r["prompt"], "tools": None} for r in rows]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("export_dir")
    parser.add_argument("out_dir")
    parser.add_argument("--eval_rows", type=int, default=40)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--max_whole_tokens", type=int)
    parser.add_argument("--replay")
    parser.add_argument("--no_replay", action="store_true")
    parser.add_argument("--picker", help="evidence-picker rows to train on")
    parser.add_argument("--picker_eval", help="evidence-picker rows for the eval split")
    args = parser.parse_args()
    export = Path(args.export_dir)
    train = _read(export / "train.sft.jsonl")
    meta = {r["id"]: r for r in _read(export / "train.jsonl")}
    if args.max_whole_tokens:
        long_whole = {i for i, r in meta.items() if r["mode"] == "whole" and r["n_tokens_row"] > args.max_whole_tokens}
        train = [r for r in train if r["id"] not in long_whole]
    if args.no_replay:
        train = [r for r in train if r.get("source") != "replay"]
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
    if args.replay and any(r.get("source") == "replay" for r in train):
        sys.exit("the export already carries replay rows (gen.export --replay): drop --replay, or they train twice")
    replay = [
        {"id": r["id"], "source": r["source"], "family": r["family"], "prompt": r["prompt"], "tools": r["tools"]}
        for r in (_read(Path(args.replay)) if args.replay else [])
    ]
    memory = {"source": "memory", "family": None, "tools": None}
    train = [{**memory, **r} for r in train] + replay + _picker(args.picker)
    test = [{**memory, **r} for r in test] + _picker(args.picker_eval)
    ids = [r["id"] for r in train + test]
    if len(ids) != len(set(ids)):
        sys.exit("a row id appears twice across the export, --replay and the picker files")
    tokens = {r["id"]: r["n_tokens_row"] for r in _read(export / "validation.jsonl")}
    # One schema for both splits: Halo refuses a conversation column typed differently across them, and only the
    # train split's replay rows carry tool calls.
    train_split = Dataset.from_list(train)
    test_split = Dataset.from_list(test, features=train_split.features)
    DatasetDict({"train": train_split, "test": test_split}).save_to_disk(args.out_dir)
    _write_stats(Path(args.out_dir), train, meta, args.max_whole_tokens)
    sys.stdout.write(
        f"train {len(train)} rows ({sum(r['source'] == 'replay' for r in train)} replay); test {len(test)} rows from {len(taken)} validation sources, "
        f"{sum(tokens.get(r['id'], 0) for r in test):,} export tokens, "
        f"{sum(r['source'] == 'picker' for r in train)} picker train rows, "
        f"{sum(r['source'] == 'picker' for r in test)} picker eval rows -> {args.out_dir}\n"
    )


if __name__ == "__main__":
    main()
