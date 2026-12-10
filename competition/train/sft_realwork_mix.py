"""Mix the real-work SFT (accept-rule-realwork.md): Ask loop and single-prompt rows, Sleep Stage 1 rows and a replay of
the record's picker rows, seeded, so the same inputs give the same files.

Steps, in order:
1. Read the three sources; every row is [system, user, assistant] and its assistant turn is the only loss target.
   Ask rows carry `weight` (1 or 2); Sleep and replay rows weigh 1.
2. Replay: --replay_n rows drawn by family (the id's prefix, e.g. pd-tr) from the replay file's eligible rows,
   --replay_families (default: the code-built dialog rows and the DeepSeek teacher rows) plus, with
   --replay_null_family, that family's rows whose target is the null answer (no model-written words in the target).
3. Dedupe on the whole conversation (role and content of every turn); a duplicate keeps the larger weight.
4. With --tokenizer and --chat_template, render each row as Halo trains it (transformers' chat-template renderer over
   our template) and count its tokens. A row over --max_length tokens is dropped and counted, and so is a row whose
   text holds the control tokens [INST] or [/INST] anywhere but the template's own place (it would open a false
   loss span).
5. Hold out --eval_share of each source for the eval loss, by group (an Ask question's every trace and step, a Sleep
   conversation's every chunk), groups in a seeded order. Eval rows weigh 1.
6. Weight-2 train rows appear twice (the copy's id ends in #w2); the train split is shuffled with --seed.
7. The audit's exclusions: EXCLUDED_ASK_QUESTIONS go before step 3; EXCLUDED_SLEEP_CHUNKS come out last, so the split
   and the order of every other row stay those of the mix built without them.

Writes OUT/train.jsonl and OUT/eval.jsonl ({id, source, family, prompt}: the layout the SFT config reads with
conversation_field: prompt), OUT/mix.json (counts, drops, tokens per source, sha256 prefixes of inputs and outputs)
and, with --dataset DIR, the save_to_disk folder the bucket takes (`hf_jobs.sh data DIR NAME`).

Usage (from the repository root):
  uv run --no-project --with "transformers~=5.24.0" --with jinja2 --with tokenizers --with datasets==5.0.1 \\
    python competition/train/sft_realwork_mix.py OUT --ask ASK.jsonl --sleep SLEEP.jsonl --replay PICKER_TRAIN.jsonl \\
      --tokenizer tokenizer.json --chat_template competition/train/configs/ministral3-train.jinja [--dataset DIR]
  ... sft_realwork_mix.py mask OUT/train.jsonl --tokenizer ... --chat_template ... --n 3   (loss-mask spans by hand)
"""

import argparse
import hashlib
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sft_mix import stratified  # noqa: E402

INST, END_INST = 3, 4  # control token ids of [INST] and [/INST] in the release's tokenizer.json (RUNBOOK section 0)
ROLES = ["system", "user", "assistant"]
DEFAULT_REPLAY = ("pd-tr", "pt-tr")
# Ask questions left out by halo-eval's audit, each with its reason; every row of the question goes (all traces, steps).
EXCLUDED_ASK_QUESTIONS = {
    "89941a93": "its DeepSeek trace's target states the count that is the gold of an Ask-dev question (audit, 8 Dec)",
}
# Sleep chunks left out by halo-eval's audit (mix-audit.md sections 2-3), each with its reason.
_CANARY = "its target stores a planted-instruction canary as a fact about the person (mix audit, 8 Dec)"
EXCLUDED_SLEEP_CHUNKS = {"hc-450079#c1of2": _CANARY, "hc-348500#c1of4": _CANARY, "hc-303056#c1of1": _CANARY}
# Who wrote what in each replay family (gen/picker_dialog.py, gen/picker_teacher.py, the rows' meta), for mix.json.
PROVENANCE = {
    "pd-tr": "code-planned dialog banks: answer and work line built by code; the chat text in the input was written by "
    "gpt-5-mini (input, not target; the target's quotes copy it verbatim)",
    "pt-tr": "code-planned dialog banks: answer and work line by DeepSeek-V4.1-Flash-1017; chat text in the input by "
    "gpt-5-mini (input, not target)",
    "pk-tr": "halo-data picker rows: question and gold answer by gpt-5-mini, so only the null-answer rows are eligible "
    "(target {answer: null, evidence: []})",
}


def read(path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def sha12(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:12]


def write(path: Path, rows: list[dict]) -> str:
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def family_of(row_id: str) -> str:
    """A replay row's family: its id up to the second dash (pk-tr-101-0000 -> pk-tr)."""
    return "-".join(row_id.split("-")[:2])


def _messages(raw: list[dict]) -> list[dict]:
    return [{"role": m["role"], "content": m["content"]} for m in raw]


def ask_row(r: dict) -> dict:
    return {
        "id": f"ask:{r['trace_id']}:s{r['step']}",
        "source": "ask",
        "family": r["task"],
        "group": f"ask:{r['question_id']}",
        "weight": int(r.get("weight", 1)),
        "prompt": _messages(r["messages"]),
    }


def sleep_row(r: dict) -> dict:
    return {
        "id": f"sleep:{r['id']}",
        "source": "sleep",
        "family": f"stage1/{r['kind']}",
        "group": f"sleep:{r['conv_id']}",
        "weight": int(r.get("weight", 1)),
        "prompt": _messages(r["messages"]),
    }


def replay_row(r: dict) -> dict:
    return {
        "id": f"replay:{r['id']}",
        "source": "replay",
        "family": f"picker/{family_of(r['id'])}",
        "group": f"replay:{r['id']}",
        "weight": 1,
        "prompt": _messages(r["prompt"]),
    }


def replay_pool(rows: list[dict], families, null_family: str | None) -> list[dict]:
    """Replay rows whose target holds no OpenAI-written words: the named families, plus `null_family`'s null answers."""

    def null_answer(r):
        return json.loads(r["prompt"][-1]["content"]).get("answer") is None

    return [
        r for r in rows if family_of(r["id"]) in families or (family_of(r["id"]) == null_family and null_answer(r))
    ]


def dedupe(rows: list[dict]) -> tuple[list[dict], Counter]:
    """First of each conversation kept, with the largest weight among its copies; counts the duplicates by source."""
    seen: dict[str, dict] = {}
    dropped: Counter = Counter()
    for r in rows:
        key = hashlib.sha256(json.dumps(r["prompt"], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        if key in seen:
            seen[key]["weight"] = max(seen[key]["weight"], r["weight"])
            dropped[r["source"]] += 1
        else:
            seen[key] = dict(r)
    ids = Counter(r["id"] for r in seen.values())
    clash = [i for i, n in ids.items() if n > 1]
    if clash:
        sys.exit(f"{len(clash)} ids name different conversations, e.g. {clash[:3]}")
    return list(seen.values()), dropped


def hold_out(rows: list[dict], share: float, seed: int) -> tuple[list[dict], list[dict]]:
    """Whole groups go to eval, in a seeded order per source, until each source has at least `share` of its rows."""
    by_source: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for r in rows:
        by_source[r["source"]][r["group"]].append(r)
    eval_groups = set()
    for source in sorted(by_source):
        groups = by_source[source]
        want = share * sum(len(v) for v in groups.values())
        order = sorted(groups)
        random.Random(f"{seed}/eval/{source}").shuffle(order)
        taken = 0
        for g in order:
            if taken >= want:
                break
            eval_groups.add(g)
            taken += len(groups[g])
    train = [r for r in rows if r["group"] not in eval_groups]
    held = [r for r in rows if r["group"] in eval_groups]
    return train, held


def expand(rows: list[dict], seed: int) -> list[dict]:
    """Weight-2 rows twice (the copy's id ends in #w2), then a seeded shuffle."""
    out = []
    for r in rows:
        if r["weight"] not in (1, 2):
            sys.exit(f"{r['id']}: weight {r['weight']} (1 or 2 only)")
        out.append(r)
        if r["weight"] == 2:
            out.append({**r, "id": r["id"] + "#w2"})
    random.Random(seed).shuffle(out)
    return out


def renderer(template_path: str):
    """The chat template rendered by transformers' own renderer, as sft_preflight.py does."""
    from transformers.utils.chat_template_utils import render_jinja_template  # noqa: PLC0415

    template = Path(template_path).read_text(encoding="utf-8")

    def render(messages: list[dict], tools: list | None = None) -> str:
        rendered = render_jinja_template(
            [messages],
            tools=tools,
            chat_template=template,
            add_generation_prompt=False,
            bos_token="<s>",
            eos_token="</s>",
        )
        return (rendered[0] if isinstance(rendered, tuple) else rendered)[0]

    return render


def counter(tokenizer_path: str, template_path: str):
    """row -> (tokens, target tokens, marker fault or None). The target is what follows the first [/INST], of which a
    row holds one per user turn; a row's `tools` (JSON text) are rendered with it."""
    from tokenizers import Tokenizer  # noqa: PLC0415

    tok = Tokenizer.from_file(tokenizer_path)
    render = renderer(template_path)

    def count(row: dict) -> tuple[int, int, str | None]:
        tools = json.loads(row["tools"]) if row.get("tools") else None
        ids = tok.encode(render(row["prompt"], tools), add_special_tokens=False).ids
        n_inst, n_end = ids.count(INST), ids.count(END_INST)
        turns = sum(m["role"] == "user" for m in row["prompt"])
        fault = None if n_inst == n_end == turns else f"[INST] x{n_inst}, [/INST] x{n_end}"
        target = len(ids) - ids.index(END_INST) - 1 if END_INST in ids else 0
        return len(ids), target, fault

    return count, tok, render


def mask_spans(path: str, tokenizer_path: str, template_path: str, n: int, seed: int) -> None:
    """For n rows (one per source first), print the trained span decoded and whether it equals the assistant turn."""
    count, tok, render = counter(tokenizer_path, template_path)
    rows = read(path)
    picks, seen = [], set()
    for r in rows:
        if r["source"] not in seen:
            picks.append(r)
            seen.add(r["source"])
    rest = [r for r in rows if r not in picks]
    random.Random(seed).shuffle(rest)
    for r in (picks + rest)[:n]:
        ids = tok.encode(render(r["prompt"]), add_special_tokens=False).ids
        cut = ids.index(END_INST) + 1
        trained = tok.decode(ids[cut:], skip_special_tokens=False)
        before = tok.decode(ids[cut - 6 : cut], skip_special_tokens=False)
        want = r["prompt"][-1]["content"] + "</s>"
        sys.stdout.write(
            f"== {r['id']} ({r['source']}): {len(ids)} tokens, {len(ids) - cut} trained; [INST] x{ids.count(INST)}, "
            f"[/INST] x{ids.count(END_INST)}; trained span == assistant turn + </s>: {trained == want}\n"
            f"   untrained tail before the span: {before!r}\n   trained head: {trained[:160]!r}\n"
            f"   trained end: {trained[-80:]!r}\n"
        )


def build(args) -> dict:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    ask_all = read(args.ask)
    ask = [ask_row(r) for r in ask_all if r["question_id"] not in EXCLUDED_ASK_QUESTIONS]
    excluded = Counter(r["question_id"] for r in ask_all if r["question_id"] in EXCLUDED_ASK_QUESTIONS)
    sleep_all = read(args.sleep)
    # Excluded Sleep chunks are taken out after the hold-out and the shuffle (below), so the split and the order of
    # every other row are those of the mix without the exclusion.
    sleep = [sleep_row(r) for r in sleep_all]
    excluded_sleep = {r["id"] for r in sleep_all if r["id"] in EXCLUDED_SLEEP_CHUNKS}
    replay_all = read(args.replay) if args.replay else []
    pool = replay_pool(replay_all, set(args.replay_families), args.replay_null_family)
    if args.replay_n > len(pool):
        sys.exit(f"--replay_n {args.replay_n} is more than the {len(pool)} eligible replay rows")
    drawn = stratified(pool, lambda r: family_of(r["id"]), args.replay_n, args.seed)
    replay = [replay_row(r) for r in drawn]
    rows = ask + sleep + replay
    read_counts = Counter(r["source"] for r in rows)
    for r in rows:
        if [m["role"] for m in r["prompt"]] != ROLES:
            sys.exit(f"{r['id']}: roles {[m['role'] for m in r['prompt']]}, not {ROLES}")
    rows, dupes = dedupe(rows)

    drops: dict[str, Counter] = {"over_max_length": Counter(), "marker": Counter()}
    if args.tokenizer:
        count, _, _ = counter(args.tokenizer, args.chat_template)
        kept = []
        for r in rows:
            r["n_tokens"], r["n_target"], fault = count(r)
            if fault:
                drops["marker"][r["source"]] += 1
            elif r["n_tokens"] > args.max_length:
                drops["over_max_length"][r["source"]] += 1
            else:
                kept.append(r)
        rows = kept

    train, held = hold_out(rows, args.eval_share, args.seed)
    train = expand(train, args.seed)
    held = sorted(held, key=lambda r: r["id"])
    gone = {f"sleep:{c}" for c in EXCLUDED_SLEEP_CHUNKS}
    train = [r for r in train if r["id"].removesuffix("#w2") not in gone]
    held = [r for r in held if r["id"] not in gone]

    def public(r):
        return {k: r[k] for k in ("id", "source", "family", "prompt")}

    shas = {"train.jsonl": write(out / "train.jsonl", [public(r) for r in train])}
    shas["eval.jsonl"] = write(out / "eval.jsonl", [public(r) for r in held])

    def tally(split):
        t: dict[str, dict] = {}
        for r in split:
            s = t.setdefault(r["source"], {"rows": 0, "tokens": 0, "target_tokens": 0})
            s["rows"] += 1
            s["tokens"] += r.get("n_tokens", 0)
            s["target_tokens"] += r.get("n_target", 0)
        return dict(sorted(t.items()))

    report = {
        "seed": args.seed,
        "inputs_sha256_12": {
            "ask": sha12(args.ask),
            "sleep": sha12(args.sleep),
            "replay": sha12(args.replay) if args.replay else None,
        },
        "read": dict(sorted(read_counts.items())),
        "excluded_ask": {
            q: {"rows": excluded.get(q, 0), "reason": why} for q, why in sorted(EXCLUDED_ASK_QUESTIONS.items())
        },
        "replay": {
            "eligible": len(pool),
            "families": sorted(args.replay_families),
            "null_family": args.replay_null_family,
            "drawn": dict(sorted(Counter(family_of(r["id"]) for r in drawn).items())),
            "provenance": {f: PROVENANCE.get(f, "unknown") for f in sorted({family_of(r["id"]) for r in drawn})},
            "locomo": "none: LoCoMo is read only as a name and 8-word blocklist by the bank builders",
        },
        "excluded_sleep": {
            c: {"found": c in excluded_sleep, "reason": why} for c, why in sorted(EXCLUDED_SLEEP_CHUNKS.items())
        },
        "duplicates_dropped": dict(sorted(dupes.items())),
        "dropped": {k: dict(sorted(v.items())) for k, v in drops.items()},
        "max_length": args.max_length if args.tokenizer else None,
        "weight2_rows": sum(1 for r in train if r["id"].endswith("#w2")),
        "train": tally(train),
        "eval": tally(held),
        "train_rows": len(train),
        "eval_rows": len(held),
        "train_tokens": sum(r.get("n_tokens", 0) for r in train),
        "token_method": "rendered by the chat template, tokenizers" if args.tokenizer else "not counted",
        "families": dict(sorted(Counter(r["family"] for r in train).items())),
        "sha256_12": shas,
    }
    if args.dataset:
        from datasets import Dataset, DatasetDict  # noqa: PLC0415

        tr = Dataset.from_list([public(r) for r in train])
        ev = Dataset.from_list([public(r) for r in held], features=tr.features)
        DatasetDict({"train": tr, "test": ev}).save_to_disk(args.dataset)
        report["dataset"] = str(args.dataset)
    (out / "mix.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "mask":
        ap = argparse.ArgumentParser(description="loss-mask spans of a few rows, to read by hand")
        ap.add_argument("cmd")
        ap.add_argument("rows")
        ap.add_argument("--tokenizer", required=True)
        ap.add_argument("--chat_template", required=True)
        ap.add_argument("--n", type=int, default=3)
        ap.add_argument("--seed", type=int, default=0)
        a = ap.parse_args()
        mask_spans(a.rows, a.tokenizer, a.chat_template, a.n, a.seed)
        return
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out")
    ap.add_argument("--ask", required=True, help="Ask loop and single-prompt rows")
    ap.add_argument("--sleep", required=True, help="Sleep Stage 1 rows")
    ap.add_argument("--replay", help="the record's picker train rows (locomo4-mix/full/picker_train.jsonl)")
    ap.add_argument("--replay_n", type=int, default=1000)
    ap.add_argument("--replay_families", nargs="*", default=list(DEFAULT_REPLAY))
    ap.add_argument("--replay_null_family", help="also this family's null-answer rows (e.g. pk-tr)")
    ap.add_argument("--tokenizer", help="tokenizer.json; with --chat_template, counts tokens and drops long rows")
    ap.add_argument("--chat_template", default="competition/train/configs/ministral3-train.jinja")
    ap.add_argument("--max_length", type=int, default=16384)
    ap.add_argument("--eval_share", type=float, default=0.02)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--dataset", help="also write the save_to_disk folder here (needs datasets)")
    args = ap.parse_args()
    if not args.replay:
        args.replay_n = 0
    report = build(args)
    sys.stdout.write(json.dumps({k: v for k, v in report.items() if k != "families"}, indent=1) + "\n")


if __name__ == "__main__":
    main()
