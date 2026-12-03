"""Check an exported SFT split and estimate the B200 run, before upload.

Usage (from the repo root): python3 competition/train/sft_preflight.py EXPORT_DIR [--split train]
Reads EXPORT_DIR/<split>.sft.jsonl (what Halo trains on) and EXPORT_DIR/<split>.jsonl (token counts from gen.export).
Checks: every row is [system, user, assistant]; every target is schema 3 in the frozen key order; every row fits
the SFT config's max_length. Then prints rows, tokens, optimizer steps, wall time and dollars at three rates.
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
# tok/s on one B200: H100-class floor (6,100, long DPO pair), SFT pilot average (8,321), DPO loss test (9,300)
RATES = {"slow": 6100, "measured SFT": 8321, "fast": 9300}
LOAD_S = 117 + 25  # pilot: halo command minus training time, plus the container start the bill adds


def _say(*parts):
    sys.stdout.write(" ".join(str(x) for x in parts) + "\n")


def _config_value(text, key, cast):
    m = re.search(rf"^{key}:\s*([^\s#]+)", text, re.MULTILINE)
    if not m:
        sys.exit(f"{key} not found in {CONFIG}")
    return cast(m.group(1))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("export_dir")
    ap.add_argument("--split", default="train")
    args = ap.parse_args()
    cfg = CONFIG.read_text()
    max_length = _config_value(cfg, "max_length", int)
    epochs = _config_value(cfg, "num_train_epochs", float)
    accum = _config_value(cfg, "gradient_accumulation_steps", int)
    test_size = _config_value(cfg, "test_size", float)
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
    steps = math.ceil(train_rows / accum) * math.ceil(epochs)
    _say(
        f"{args.split}.sft.jsonl: {n} rows ({whole} whole, {n - whole} chunk), {total:,} tokens, "
        f"mean {total / max(n, 1):,.0f}, max {max((t for t, _, _ in counted), default=0):,} "
        f"({counted[0][2] if counted else '?'})"
    )
    _say(f"config: {epochs:g} epochs, {accum} rows per step, test_size {test_size}, max_length {max_length}")
    _say(
        f"~{train_rows} training rows, {steps} optimizer steps, eval every {eval_steps}, "
        f"{train_tokens * epochs / 1e6:.1f}M training tokens"
    )
    for name, rate in RATES.items():
        evals = steps // eval_steps + 1
        eval_s = evals * total * test_size / (3 * rate)  # forward only, about a third of a training step
        wall = train_tokens * epochs / rate + LOAD_S + eval_s
        _say(
            f"  {name:>12} {rate:,} tok/s: {wall / 60:5.1f} min, {wall / 3600 * B200_PER_HOUR:5.2f} dollars (ESTIMATE)"
        )
    _say("CHECKS:", "FAILED" if errors else "pass")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
