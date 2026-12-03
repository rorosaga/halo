"""Check an exported SFT split and estimate the B200 run, before upload.

Usage (from the repo root): python3 competition/train/sft_preflight.py EXPORT_DIR [--split train]
Reads EXPORT_DIR/<split>.sft.jsonl (what Halo trains on) and EXPORT_DIR/<split>.jsonl (token counts from gen.export).
Checks: every row is [system, user, assistant]; every target is schema 3 in the frozen key order; every row fits
the SFT config's max_length. Then prints rows, tokens, optimizer steps, wall time and dollars at three rates. With no
test_size in the config the eval rows are --eval_rows validation rows (sft_dataset.py), priced at their mean length.
Stdlib only. Exits 1 on any failed check.
"""

import argparse
import json
import math
import re
import sys
from pathlib import Path

CONFIG = Path(__file__).resolve().parent / "configs/sft-ministral3-8b-lora.yaml"
FACT_KEYS = ["quote", "text", "speaker", "kind", "fade"]
NOTE_KEYS = ["quote", "text", "due", "stake"]
TEMPLATE_SLACK = 64  # [SYSTEM_PROMPT], [INST], [/INST], </s> and the BOS: well under this
B200_PER_HOUR = 7.49
# tok/s on one B200: H100-class floor (6,100, long DPO pair), 64k pilot average (8,321), the real-data pilot SFT
# on halo-data's first 449 rows (about 10,500)
RATES = {"slow": 6100, "64k pilot": 8321, "real-data pilot": 10500}
LOAD_S = 117 + 25  # pilot: halo command minus training time, plus the container start the bill adds


def _say(*parts):
    sys.stdout.write(" ".join(str(x) for x in parts) + "\n")


def _config_value(text, key, cast, default=None):
    m = re.search(rf"^{key}:\s*([^\s#]+)", text, re.MULTILINE)
    if not m:
        if default is not None:
            return default
        sys.exit(f"{key} not found in {CONFIG}")
    return cast(m.group(1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("export_dir")
    ap.add_argument("--split", default="train")
    ap.add_argument("--eval_rows", type=int, default=40)
    ap.add_argument(
        "--max_whole_tokens", type=int, help="leave out whole rows longer than this, as sft_dataset.py does"
    )
    args = ap.parse_args()
    cfg = CONFIG.read_text()
    max_length = _config_value(cfg, "max_length", int)
    epochs = _config_value(cfg, "num_train_epochs", float)
    accum = _config_value(cfg, "gradient_accumulation_steps", int)
    test_size = _config_value(cfg, "test_size", float, default=0.0)
    eval_steps = _config_value(cfg, "eval_steps", int)

    d = Path(args.export_dir)
    tokens = {}
    with open(d / f"{args.split}.jsonl", encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            tokens[r["id"]] = (r["n_tokens_row"], r["mode"], r.get("token_count_method", "?"))
    errors, rows = [], []
    with open(d / f"{args.split}.sft.jsonl", encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            if args.max_whole_tokens and r["id"] in tokens:
                n_tokens, mode, _ = tokens[r["id"]]
                if mode == "whole" and n_tokens > args.max_whole_tokens:
                    continue
            rows.append(r)
            if sorted(r) != ["id", "prompt"]:
                errors.append(f"{r.get('id')}: columns {sorted(r)}")
            if [m["role"] for m in r["prompt"]] != ["system", "user", "assistant"]:
                errors.append(f"{r['id']}: roles")
                continue
            target = json.loads(r["prompt"][-1]["content"])
            if any(list(f) != FACT_KEYS for f in target["facts"]) or any(
                list(n) != NOTE_KEYS for n in target["notes"]
            ):
                errors.append(f"{r['id']}: target keys are not schema 3")
            if r["id"] not in tokens:
                errors.append(f"{r['id']}: no token count in {args.split}.jsonl")
            elif tokens[r["id"]][0] + TEMPLATE_SLACK > max_length:
                errors.append(f"{r['id']}: {tokens[r['id']][0]} tokens, over max_length {max_length}")
    systems = {r["prompt"][0]["content"] for r in rows}
    if len(systems) != 1:
        errors.append(f"{len(systems)} different system prompts")
    for e in errors[:20]:
        _say("FAIL", e)
    n = len(rows)
    counted = [tokens[r["id"]] for r in rows if r["id"] in tokens]
    total = sum(t for t, _, _ in counted)
    whole = sum(1 for _, m, _ in counted if m == "whole")
    train_rows = math.floor(n * (1 - test_size))
    train_tokens = total * (1 - test_size)
    eval_tokens = total * test_size
    if not test_size:
        sft_ids = {json.loads(line)["id"] for line in (d / "validation.sft.jsonl").read_text("utf-8").splitlines()}
        val = [
            r["n_tokens_row"]
            for r in map(json.loads, (d / "validation.jsonl").read_text("utf-8").splitlines())
            if r["id"] in sft_ids
        ]
        eval_tokens = args.eval_rows * sum(val) / max(len(val), 1)
    steps = math.ceil(train_rows / accum) * math.ceil(epochs)
    _say(
        f"{args.split}.sft.jsonl: {n} rows ({whole} whole, {n - whole} chunk), {total:,} tokens, "
        f"mean {total / max(n, 1):,.0f}, max {max((t for t, _, _ in counted), default=0):,} "
        f"({counted[0][2] if counted else '?'})"
    )
    held_out = f"test_size {test_size}" if test_size else f"{args.eval_rows} validation rows held out"
    _say(f"config: {epochs:g} epochs, {accum} rows per step, {held_out}, max_length {max_length}")
    _say(
        f"~{train_rows} training rows, {steps} optimizer steps, eval every {eval_steps}, "
        f"{train_tokens * epochs / 1e6:.1f}M training tokens"
    )
    for name, rate in RATES.items():
        evals = steps // eval_steps + 1
        eval_s = evals * eval_tokens / (3 * rate)  # forward only, about a third of a training step
        wall = train_tokens * epochs / rate + LOAD_S + eval_s
        _say(
            f"  {name:>12} {rate:,} tok/s: {wall / 60:5.1f} min, {wall / 3600 * B200_PER_HOUR:5.2f} dollars (ESTIMATE)"
        )
    _say("CHECKS:", "FAILED" if errors else "pass")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
