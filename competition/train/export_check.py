"""Check a merged model folder before it is evaluated or submitted: whole weights, and the base's tokenizer files.

The weights are whole when every shard the index names is there (a bucket that is full drops writes without an error,
leaving a folder with neither shards nor index). A temp file left beside them only draws a warning: the bucket mount
can leave one next to whole shards.

Halo's merge re-saves the tokenizer without tekken.json and without the base's special-token marks, so a server reads
no tool calls and adds the template's default system prompt. modal_app.merge_adapter and hf_jobs.sh copy the base's
files back; this check fails when any of them is missing or differs from the base's by sha256. Exit 0 when all is well.

  python competition/train/export_check.py MERGED_DIR BASE_TOKENIZER_DIR
      (BASE_TOKENIZER_DIR: the files from `hf download mistralai/Ministral-3-8B-Instruct-2512-BF16 <files> --local-dir`)
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path

BASE_TOKENIZER_FILES = (
    "tokenizer.json",
    "tokenizer_config.json",
    "special_tokens_map.json",
    "tekken.json",
    "chat_template.jinja",
    "SYSTEM_PROMPT.txt",
    "processor_config.json",
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _weight_errors(merged: Path) -> list[str]:
    index = merged / "model.safetensors.index.json"
    errors = []
    if index.is_file():
        shards = sorted(set(json.loads(index.read_text())["weight_map"].values()))
        errors = [f"{s} is named by the index and missing: merge again" for s in shards if not (merged / s).is_file()]
        if not shards:
            errors = [f"{index.name} names no shard: merge again"]
    elif not (merged / "model.safetensors").is_file():
        errors = [f"no weights: neither {index.name} nor model.safetensors: merge again"]
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("merged_dir")
    parser.add_argument("base_dir")
    args = parser.parse_args()
    merged, base = Path(args.merged_dir), Path(args.base_dir)
    errors = _weight_errors(merged)
    for name in BASE_TOKENIZER_FILES:
        if not (base / name).is_file():
            errors.append(f"{name} is not in the base folder {base}: download it first")
        elif not (merged / name).is_file():
            errors.append(f"{name} is missing: copy the base's over the merged folder")
        elif _sha(merged / name) != _sha(base / name):
            errors.append(f"{name} differs from the base's: copy the base's over the merged folder")
    for temp in sorted(p.relative_to(merged) for p in merged.rglob(".tmp*")):
        sys.stderr.write(
            f"WARNING {merged.name}: {temp} is a leftover temp file, safe to delete once the check passes\n"
        )
    for error in errors:
        sys.stderr.write(f"FAIL {merged.name}: {error}\n")
    if errors:
        sys.exit(1)
    sys.stdout.write(f"OK {merged.name}: the base's {len(BASE_TOKENIZER_FILES)} tokenizer files, sha256-equal\n")


if __name__ == "__main__":
    main()
