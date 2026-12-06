"""Mix the LoCoMo-fix run's rows (LOCOMO-PLAN section 4): seeded, so the same inputs give the same files.

Per epoch the run trains on the new dialog rows, every picker train row, --memory_n memory rows drawn from the
previous run's training set (stratified by length and kind, keeping its share of empty and sparse sources) plus
every short row, and --replay_n of its tool/replay rows (stratified by family). The eval split is the previous
run's (sft_dataset.py's seeded memory sources and the picker validation rows) plus --dev_n dev rows.

It writes a small export folder OUT/export (train.sft.jsonl, train.jsonl and the validation pair, the layout
sft_dataset.py and sft_preflight.py read), OUT/picker_train.jsonl (picker train rows, then dialog rows, then teacher rows) and
OUT/picker_eval.jsonl (picker validation rows then dev rows), and OUT/mix.json (counts, shas, seeds). The dataset
folder is then built by the existing script, so no split logic lives here:
  sft_dataset.py OUT/export FOLDER --max_whole_tokens 16000 --picker OUT/picker_train.jsonl --picker_eval OUT/picker_eval.jsonl

Usage: python competition/train/sft_mix.py EXPORT_DIR OUT --dialog DIALOG.jsonl --picker PICKER_TRAIN.jsonl
    --picker_eval PICKER_VALIDATION.jsonl --short SHORT.jsonl [--dev DEV.jsonl] [--tokenizer tokenizer.json]
Stdlib (tokenizers only with --tokenizer, for the token estimate of the picker and dialog rows).
"""

import argparse
import hashlib
import json
import random
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

MAX_WHOLE_TOKENS = 16000  # the previous run's cut (sft_dataset.py --max_whole_tokens), applied before sampling
TEMPLATE_SLACK = 64  # as sft_preflight.py


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def write(path: Path, rows: list[dict]) -> str:
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def allocate(sizes: dict, total: int) -> dict:
    """Proportional shares of `total` over the strata, by largest remainder (ties by key), each at most its size."""
    pool = sum(sizes.values())
    if total > pool:
        sys.exit(f"asked for {total} rows from a pool of {pool}")
    exact = {k: total * n / pool for k, n in sizes.items()}
    take = {k: int(v) for k, v in exact.items()}
    order = sorted(sizes, key=lambda k: (-(exact[k] - take[k]), str(k)))
    for k in order[: total - sum(take.values())]:
        take[k] += 1
    return take


def stratified(rows: list[dict], key, total: int, seed: int) -> list[dict]:
    """`total` rows, drawn in seeded order inside each stratum; the result keeps the input order."""
    strata = defaultdict(list)
    for r in rows:
        strata[key(r)].append(r)
    take = allocate({k: len(v) for k, v in strata.items()}, total)
    chosen = set()
    for k in sorted(strata, key=str):
        members = sorted(strata[k], key=lambda r: r["id"])
        random.Random(f"{seed}/{k}").shuffle(members)
        chosen |= {r["id"] for r in members[: take[k]]}
    return [r for r in rows if r["id"] in chosen]


def draw_with_share(rows, meta, total, seed, share):
    """`total` memory rows in which human_chat holds at least `share` of the tokens (the fewest human_chat rows that do).

    Each side is drawn by `memory_key` strata as in a plain draw; the human_chat row count is the smallest that
    reaches the share (found by bisection: its token total grows with the count)."""
    hc = [r for r in rows if meta[r["id"]]["source_type"] == "human_chat"]
    rest = [r for r in rows if meta[r["id"]]["source_type"] != "human_chat"]

    def draw(n_hc):
        return stratified(hc, lambda r: memory_key(meta[r["id"]]), n_hc, seed) + stratified(
            rest, lambda r: memory_key(meta[r["id"]]), total - n_hc, seed
        )

    def hc_share(n_hc):
        got = draw(n_hc)
        tokens = sum(meta[r["id"]]["n_tokens_row"] for r in got)
        in_hc = sum(meta[r["id"]]["n_tokens_row"] for r in got if meta[r["id"]]["source_type"] == "human_chat")
        return in_hc / tokens

    lo, hi = max(0, total - len(rest)), min(total, len(hc))
    if hc_share(hi) < share:
        sys.exit(f"human_chat share {share} is out of reach: {hc_share(hi):.3f} with {hi} rows")
    while lo < hi:
        mid = (lo + hi) // 2
        if hc_share(mid) >= share:
            hi = mid
        else:
            lo = mid + 1
    got = draw(lo)
    order = {r["id"]: i for i, r in enumerate(rows)}
    return sorted(got, key=lambda r: order[r["id"]])


def memory_key(meta: dict):
    """Length (mode and bucket) and kind (source type, empty, sparse) of a memory row."""
    m = meta["meta"]
    return (meta["mode"], meta["bucket"], meta["source_type"], bool(m.get("empty")), bool(m.get("sparse")))


def token_count(rows: list[dict], tokenizer: str | None) -> tuple[int, str]:
    if tokenizer:
        from tokenizers import Tokenizer  # noqa: PLC0415

        tok = Tokenizer.from_file(tokenizer)
        n = sum(sum(len(tok.encode(t).ids) for t in _texts(r)) + TEMPLATE_SLACK for r in rows)
        return n, "tokenizers"
    return sum(len(t) for r in rows for t in _texts(r)) // 4, "chars/4"


def _texts(row: dict) -> list[str]:
    return [m["content"] for m in row["prompt"]]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export_dir", help="the previous run's export (train.sft.jsonl, train.jsonl, validation.*)")
    ap.add_argument("out")
    ap.add_argument("--dialog", required=True, help="the new dialog rows (prompt = [system, user, assistant])")
    ap.add_argument("--picker", required=True, help="picker train rows, all kept")
    ap.add_argument("--picker_eval", required=True, help="picker validation rows, all kept in the eval split")
    ap.add_argument("--short", required=True, help="the short rows' file; their ids are kept whole")
    ap.add_argument("--teacher", help="teacher rows (same layout as the dialog rows), all kept, after the dialog rows")
    ap.add_argument("--dialog_n", type=int, help="sample this many --dialog rows, by kind and layout (default: all)")
    ap.add_argument("--dev", help="dev rows for the eval split (same layout as the dialog rows)")
    ap.add_argument("--dev_n", type=int, default=100)
    ap.add_argument("--memory_n", type=int, default=1200)
    ap.add_argument(
        "--human_chat_share",
        type=float,
        help="keep human_chat at least this share of the memory rows' tokens (default: the pool's share)",
    )
    ap.add_argument("--replay_n", type=int, default=400)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--tokenizer", help="tokenizer.json, to count the picker and dialog rows exactly")
    args = ap.parse_args()
    src, out = Path(args.export_dir), Path(args.out)
    (out / "export").mkdir(parents=True, exist_ok=True)

    sft = {r["id"]: r for r in read(src / "train.sft.jsonl")}
    meta = {r["id"]: r for r in read(src / "train.jsonl")}
    short_ids = {r["id"] for r in read(Path(args.short))}
    if not short_ids <= sft.keys():
        sys.exit(f"{len(short_ids - sft.keys())} short ids are not in the export's train split")
    replay_all = [r for r in sft.values() if r.get("source") == "replay"]
    memory_all = [r for r in sft.values() if r.get("source") != "replay"]
    kept = [
        r
        for r in memory_all
        if not (meta[r["id"]]["mode"] == "whole" and meta[r["id"]]["n_tokens_row"] > MAX_WHOLE_TOKENS)
    ]
    pool = [r for r in kept if r["id"] not in short_ids]
    short = [r for r in kept if r["id"] in short_ids]
    if args.human_chat_share is None:
        memory = stratified(pool, lambda r: memory_key(meta[r["id"]]), args.memory_n, args.seed)
    else:
        memory = draw_with_share(pool, meta, args.memory_n, args.seed, args.human_chat_share)
    replay = stratified(replay_all, lambda r: r["family"], args.replay_n, args.seed)

    dialog, picker = read(Path(args.dialog)), read(Path(args.picker))
    picker_eval = read(Path(args.picker_eval))
    dev = read(Path(args.dev)) if args.dev else []
    if args.dev:
        random.Random(f"{args.seed}/dev").shuffle(dev)
        dev = dev[: args.dev_n]
        if len(dev) < args.dev_n:
            sys.exit(f"--dev has {len(dev)} rows, fewer than --dev_n {args.dev_n}")
    if args.dialog_n is not None:
        dialog = stratified(
            dialog, lambda r: (r["meta"].get("kind"), r["meta"].get("layout")), args.dialog_n, args.seed
        )
    teacher = read(Path(args.teacher)) if args.teacher else []
    ids = [r["id"] for r in dialog + teacher + picker]
    if len(set(ids)) != len(ids):
        sys.exit("duplicate ids among the dialog, teacher and picker rows")
    for r in dialog + teacher + dev:
        if [m["role"] for m in r["prompt"]] != ["system", "user", "assistant"]:
            sys.exit(f"{r['id']}: not [system, user, assistant]")

    train_sft = memory + short + replay
    shas = {
        "train.sft.jsonl": write(out / "export/train.sft.jsonl", train_sft),
        "train.jsonl": write(out / "export/train.jsonl", [meta[r["id"]] for r in train_sft if r["id"] in meta]),
        "picker_train.jsonl": write(out / "picker_train.jsonl", picker + dialog + teacher),
        "picker_eval.jsonl": write(out / "picker_eval.jsonl", picker_eval + dev),
    }
    for name in (
        "validation.sft.jsonl",
        "validation.jsonl",
    ):  # the record's eval sources, so its 40 memory rows return
        shutil.copyfile(src / name, out / "export" / name)

    def share(rows, flag):
        return sum(1 for r in rows if flag(meta[r["id"]])) / max(len(rows), 1)

    empty = lambda m: bool(m["meta"].get("empty"))  # noqa: E731
    sparse = lambda m: bool(m["meta"].get("sparse"))  # noqa: E731
    mem_tokens = sum(meta[r["id"]]["n_tokens_row"] for r in memory + short)
    replay_tokens = sum(meta[r["id"]]["n_tokens_row"] for r in replay)
    p_tokens, method = token_count(picker, args.tokenizer)
    d_tokens, _ = token_count(dialog, args.tokenizer)
    t_tokens, _ = token_count(teacher, args.tokenizer)
    counts = {
        "dialog": len(dialog),
        "teacher": len(teacher),
        "picker": len(picker),
        "memory_sampled": len(memory),
        "short": len(short),
        "replay": len(replay),
        "eval_picker": len(picker_eval),
        "eval_dev": len(dev),
    }
    total_rows = sum(counts[k] for k in ("dialog", "teacher", "picker", "memory_sampled", "short", "replay"))
    tokens = {
        "dialog": d_tokens,
        "teacher": t_tokens,
        "picker": p_tokens,
        "memory_and_short": mem_tokens,
        "replay": replay_tokens,
    }
    report = {
        "seed": args.seed,
        "counts": counts,
        "rows_per_epoch": total_rows,
        "steps_per_epoch_at_16": -(-total_rows // 16),
        "tokens_per_epoch": tokens,
        "tokens_per_epoch_total": sum(tokens.values()),
        "token_method": f"memory and replay from the export's n_tokens_row; picker and dialog by {method}",
        "empty_share": {"pool": round(share(pool, empty), 4), "sampled": round(share(memory, empty), 4)},
        "sparse_share": {"pool": round(share(pool, sparse), 4), "sampled": round(share(memory, sparse), 4)},
        "replay_families": dict(sorted(Counter(r["family"] for r in replay).items())),
        "sha256_12": shas,
    }
    (out / "mix.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps(report, indent=1) + "\n")


if __name__ == "__main__":
    main()
