"""Check an exported SFT split and estimate the B200 run, before upload.

Usage (from the repo root): python3 competition/train/sft_preflight.py EXPORT_DIR [--split train] [--no_replay]
    [--chat_template competition/train/configs/ministral3-train.jinja]   (with `uv run --no-project --with "transformers~=5.24.0" --with jinja2`)
Reads EXPORT_DIR/<split>.sft.jsonl (what Halo trains on) and EXPORT_DIR/<split>.jsonl (token counts from gen.export).
Checks: every row is [system, user, assistant]; its system prompt is the one memeval serves, and a whole row's
prompt is exactly memeval's for that row; every target is schema 3 in the frozen key order; every row fits the SFT
config's max_length. A replay row (source 'replay') is checked as the base's reply instead: a user turn, then text or
calls of its declared tools whose arguments parse, each answered by a tool turn before the next reply. --picker adds
evidence-picker rows: [system, user, assistant] with gen.picker's frozen PICKER_PROMPT or the LoCoMo arm's
PICKER_SYSTEM (gen.picker_dialog), each passing the picker
scorer's row check (its own target scores 1), counted with --tokenizer. With --chat_template, each row is rendered by transformers' chat-template renderer: the served prompt must be
a prefix of the trained text, and the template's dated default system prompt must appear in neither. Then prints rows, tokens, optimizer steps, wall time and dollars at three rates. With no
test_size in the config the eval rows are --eval_rows validation rows (sft_dataset.py), priced at their mean length.
Stdlib, memeval and the picker scorer (transformers for --chat_template, tokenizers for --tokenizer). Exits 1 on any
failed check.
"""

import argparse
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "eval"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "data"))
from gen.picker import PICKER_PROMPT  # noqa: E402
from gen.picker_dialog import PICKER_SYSTEM, work_faults  # noqa: E402
from memeval.items import load_items  # noqa: E402
from memeval.prompt import SYSTEM_PROMPT, build_messages  # noqa: E402
from picker.rows import validate_row  # noqa: E402

CONFIG = Path(__file__).resolve().parent / "configs/sft-ministral3-8b-lora.yaml"
FACT_KEYS = ["quote", "text", "speaker", "kind", "fade"]
NOTE_KEYS = ["quote", "text", "due", "stake"]
TEMPLATE_SLACK = 64  # [SYSTEM_PROMPT], [INST], [/INST], </s> and the BOS: well under this
B200_PER_HOUR = 7.49
# tok/s on one B200: H100-class floor (6,100, long DPO pair), 64k pilot average (8,321), the real-data pilot SFT
# on halo-data's first 449 rows (about 10,500)
RATES = {"slow": 6100, "64k pilot": 8321, "real-data pilot": 10500}
LOAD_S = 117 + 25  # pilot: halo command minus training time, plus the container start the bill adds
DEFAULT_SYSTEM_MARK = "The current date is"  # only in the template's own default system prompt


def _say(*parts):
    sys.stdout.write(" ".join(str(x) for x in parts) + "\n")


def _config_value(text, key, cast, default=None):
    m = re.search(rf"^{key}:\s*([^\s#]+)", text, re.MULTILINE)
    if not m:
        if default is not None:
            return default
        sys.exit(f"{key} not found in {CONFIG}")
    return cast(m.group(1))


def _renderer(path: str):
    """The chat template rendered by transformers' own renderer, the one apply_chat_template calls."""
    # transformers is needed only with --chat_template
    from transformers.utils.chat_template_utils import render_jinja_template  # noqa: PLC0415

    template = Path(path).read_text(encoding="utf-8")

    def render(messages: list[dict], generation: bool, tools: list | None = None) -> str:
        rendered = render_jinja_template(
            [messages],
            tools=tools,
            chat_template=template,
            add_generation_prompt=generation,
            bos_token="<s>",
            eos_token="</s>",
        )
        return (rendered[0] if isinstance(rendered, tuple) else rendered)[0]

    return render


def _target_errors(row: dict) -> list[str]:
    """A memory row's target must be schema 3 in the frozen key order."""
    target = json.loads(row["prompt"][-1]["content"])
    if any(list(f) != FACT_KEYS for f in target["facts"]) or any(list(n) != NOTE_KEYS for n in target["notes"]):
        return [f"{row['id']}: target keys are not schema 3"]
    return []


def _replay_errors(row: dict) -> list[str]:
    """A replay row: a user turn, then the base's replies: text, or calls of declared tools whose arguments parse,
    each answered by a tool turn before the next reply."""
    if sorted(row) != ["family", "id", "prompt", "source", "tools"]:
        return [f"{row['id']}: replay columns {sorted(row)}"]
    messages = row["prompt"]
    if messages[0]["role"] != "user" or messages[-1]["role"] != "assistant":
        return [f"{row['id']}: a replay row runs from a user turn to an assistant turn"]
    declared = {t["function"]["name"] for t in json.loads(row["tools"])} if row["tools"] else set()
    errors, pending = [], 0
    for message in messages[1:]:
        if message["role"] == "tool":
            pending -= 1
            continue
        if message["role"] != "assistant" or pending:
            return [f"{row['id']}: replay turns out of order"]
        calls = message.get("tool_calls") or []
        if not calls and not message.get("content"):
            errors.append(f"{row['id']}: empty replay reply")
        pending = len(calls)
        for c in calls:
            if c["function"]["name"] not in declared:
                errors.append(f"{row['id']}: call of undeclared tool {c['function']['name']}")
            try:
                json.loads(c["function"]["arguments"])
            except json.JSONDecodeError:
                errors.append(f"{row['id']}: call arguments do not parse")
    return errors


def picker_errors(row: dict) -> list[str]:
    """An evidence-picker row: [system, user, assistant] under the frozen picker prompt or the LoCoMo arm's (the
    dialog-bank rows' target layout), and a well-formed row whose own target scores 1 against its gold. An arm-layout
    target may open with a short "work" line (gen.picker_dialog.work_line), first in target and gold alike; an
    ours-layout row has none."""
    if [m["role"] for m in row.get("prompt", [])] != ["system", "user", "assistant"]:
        return [f"{row.get('id')}: picker roles"]
    errors = [f"{row['id']}: {e}" for e in validate_row(row) + work_faults(row)]
    if row["prompt"][0]["content"] not in (PICKER_PROMPT, PICKER_SYSTEM):
        errors.append(
            f"{row['id']}: the system prompt is neither the frozen PICKER_PROMPT nor the arm's PICKER_SYSTEM"
        )
    return errors


def _picker_rows(path: str, tokenizer_path: str | None) -> tuple[list[dict], dict, list[str]]:
    """Picker rows as trained (id, source, prompt), their token counts (messages' tokens plus the template slack)
    and their faults."""
    if not tokenizer_path:
        sys.exit("--picker needs --tokenizer, the model's tokenizer.json, to count the rows")
    # tokenizers is needed only with --picker
    from tokenizers import Tokenizer  # noqa: PLC0415

    tok = Tokenizer.from_file(tokenizer_path)
    rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    errors = [e for r in rows for e in picker_errors(r)]
    counts = {
        r["id"]: (sum(len(tok.encode(m["content"]).ids) for m in r["prompt"]) + TEMPLATE_SLACK, "picker", "tokenizers")
        for r in rows
    }
    return [{"id": r["id"], "source": "picker", "prompt": r["prompt"]} for r in rows], counts, errors


def _served_checks(rows: list[dict], export_rows: Path, template: str | None) -> list[str]:
    """The trained prompt against the one memeval sends: system prompt, whole-row messages, rendered text."""
    errors = []
    memory = [r for r in rows if r.get("source") not in ("replay", "picker")]
    if {r["prompt"][0]["content"] for r in memory} != {SYSTEM_PROMPT}:
        errors.append("the system prompt is not memeval's SYSTEM_PROMPT")
    served = {item["id"]: build_messages(item) for item in load_items(export_rows)}
    errors += [
        f"{r['id']}: prompt differs from memeval's"
        for r in memory
        if r["id"] in served and r["prompt"][:-1] != served[r["id"]]
    ]
    if template:
        render = _renderer(template)
        for r in rows:
            tools = json.loads(r["tools"]) if r.get("tools") else None
            trained, asked = render(r["prompt"], False, tools), render(r["prompt"][:-1], True, tools)
            if not trained.startswith(asked):
                errors.append(f"{r['id']}: the served render is not a prefix of the trained one")
            if DEFAULT_SYSTEM_MARK in trained:
                errors.append(f"{r['id']}: the template's default system prompt is rendered")
    return errors


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("export_dir")
    ap.add_argument("--split", default="train")
    ap.add_argument("--eval_rows", type=int, default=40)
    ap.add_argument("--chat_template", help="the model's chat_template.jinja: render every row as served and trained")
    ap.add_argument(
        "--max_whole_tokens", type=int, help="leave out whole rows longer than this, as sft_dataset.py does"
    )
    ap.add_argument(
        "--no_replay", action="store_true", help="leave out replay rows, as sft_dataset.py does (ablation)"
    )
    ap.add_argument("--picker", help="evidence-picker train rows to add, as sft_dataset.py --picker does")
    ap.add_argument("--tokenizer", help="tokenizer.json, to count the --picker rows")
    ap.add_argument("--config", default=str(CONFIG), help="the SFT config whose max_length, epochs and steps to read")
    args = ap.parse_args()
    cfg = Path(args.config).read_text()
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
            if args.no_replay and r.get("source") == "replay":
                continue
            rows.append(r)
            if r.get("source") == "replay":
                errors += _replay_errors(r)
            elif sorted(r) != ["id", "prompt"]:
                errors.append(f"{r.get('id')}: columns {sorted(r)}")
            elif [m["role"] for m in r["prompt"]] != ["system", "user", "assistant"]:
                errors.append(f"{r['id']}: roles")
            else:
                errors += _target_errors(r)
            if r["id"] not in tokens:
                errors.append(f"{r['id']}: no token count in {args.split}.jsonl")
            elif tokens[r["id"]][0] + TEMPLATE_SLACK > max_length:
                errors.append(f"{r['id']}: {tokens[r['id']][0]} tokens, over max_length {max_length}")
    if args.picker:
        picker, picker_tokens, picker_faults = _picker_rows(args.picker, args.tokenizer)
        duplicates = {r["id"] for r in picker} & {r["id"] for r in rows}
        errors += picker_faults + [f"{i}: id in both the export and --picker" for i in sorted(duplicates)]
        errors += [
            f"{i}: {n} tokens, over max_length {max_length}"
            for i, (n, _, _) in picker_tokens.items()
            if n > max_length
        ]
        rows += picker
        tokens.update(picker_tokens)
    if not errors:
        errors += _served_checks(rows, d / f"{args.split}.jsonl", args.chat_template)
    for e in errors[:20]:
        _say("FAIL", e)
    n = len(rows)
    counted = [tokens[r["id"]] for r in rows if r["id"] in tokens]
    total = sum(t for t, _, _ in counted)
    whole = sum(1 for _, m, _ in counted if m == "whole")
    replay = sum(1 for _, m, _ in counted if m == "replay")
    picked = sum(1 for _, m, _ in counted if m == "picker")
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
        f"{args.split}.sft.jsonl: {n} rows ({whole} whole, {n - whole - replay - picked} chunk, {replay} replay, "
        f"{picked} picker), {total:,} tokens, "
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
