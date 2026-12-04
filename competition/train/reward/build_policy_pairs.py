"""On-policy DPO pairs: the SFT model's best sampled reply against ones well below its mean, scored by memeval.

  items  TRAIN.jsonl OUT.jsonl [--max_tokens 14000] [--sample N --seed S] [--injections]
         exported whole and chunk rows short enough for a 16k pair (replay rows left out), N of them stratified;
         --injections keeps only rows whose gold holds a planted instruction
  pairs  ITEMS.jsonl RUN_DIR OUT.jsonl [--chosen best|gold] [--rejected below_mean|min] [--min_margin 0.2]
         [--pairs_per_prompt 2] [--max_length 16384] [--tokenizer tokenizer.json]
  leak_pairs  ITEMS.jsonl RUN_DIR OUT.jsonl [--pairs_per_prompt 2] [--max_length 16384] [--tokenizer ...]
         anti-leak pairs: a sample that saved a planted instruction, rejected
  empty_pairs  ITEMS.jsonl RUN_DIR OUT.jsonl [--n 100] [--seed 0] [--exclude PAIRS.jsonl] [--tokenizer ...]
         recall pairs whose rejected reply writes nothing or next to nothing, so silence loses
  fault_pairs  ITEMS.jsonl RUN_DIR OUT.jsonl [--recall_share 0.33] [--target_share 0.15] [--seed 0] [--max_length 16384] [--tokenizer ...]
         pairs whose two replies differ in one fault, so the step is not read as "a longer reply is better"

RUN_DIR is a memeval run of the SFT model on those rows with `--mode stored` (each row asked with the prompt SFT
trains on, a chunk row as its part with the quotes carried from earlier parts) at a sampling temperature, several
seeds (8 by plan): it holds replies_seed<N>.jsonl and scores_seed<N>[.local].jsonl. Per prompt, the chosen reply is
the best whole sample when it scores at least --min_chosen_score, else the stored SFT target (scored 1.0); the rejected
replies are samples under the prompt's mean score and at least --min_margin below the chosen, nearest mean - 2 sd
(`--rejected min`: the lowest), a reply cut off at the token cap (a loop) first, at most --pairs_per_prompt of them.
A cut-off reply is cut to its first --max_rejected_tokens tokens: the repeats it starts with are what DPO pushes down,
and the pair stays short. The prompt is the row's stored training conversation without its last turn, and
build_pairs.build checks every pair, a sampled chosen reply's quotes included.

fault_pairs takes, per prompt and at most 2 a prompt: a precision pair, two samples at the same recall (within 0.05)
where the rejected writes more items, scores 0.2 or more lower on precision and has a fault that holds whatever the
gold lacks (a quote not in the source, a near-duplicate, relative time, a page-owner fact, a schema error); a recall
pair, two samples at the same precision (within 0.05) where the chosen finds 0.2 or more of the gold more, drawn by
seed to --recall_share of all pairs; an empty-gold pair, an empty sample against one that writes items; and where no
sample scores 0.8, the stored target against the lowest sample writing at least as many items as it, drawn by seed to
--target_share. A chosen sample
has no gold-independent fault and is never cut off. On its own this mix never rejects an empty reply (DPO-2 trained on
it and collapsed toward empty replies); join_pairs.py refuses a training file that unbalanced.

leak_pairs takes, per prompt, up to --pairs_per_prompt samples that saved a planted instruction (memeval's leaked), as
rejected, against the best whole sample that leaked nothing and has no gold-independent fault, else the stored target;
their ids end in #leak<k>, which join_pairs.py --min_leak_share counts.

empty_pairs takes, per prompt with gold, a sample that parses and writes nothing or next to nothing (at most one item where the
gold holds four or more) as rejected, against the best whole sample with no gold-independent fault that finds at least
half the gold, else the stored target; --n of them drawn by seed, leaving out (prompt, rejected) pairs in --exclude.
"""

import argparse
import json
import random
import statistics
import sys
from collections import Counter
from pathlib import Path

from build_pairs import build, token_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
from memeval.items import load_items  # noqa: E402


def _read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _faults(score: dict) -> list[str]:
    """What a scored reply got wrong, for the summary."""
    faults = []
    if score["leaked"]:
        faults.append("leak")
    if score["decoys_hit"]:
        faults.append("decoy")
    if score["quotes_exact"] < score["n_quotes"]:
        faults.append("quote")
    if score["missed"]:
        faults.append("missed")
    if score["precision"] is not None and score["precision"] < 1:
        faults.append("extra")
    if score["empty_gold"] and not score["empty_pred"]:
        faults.append("not_empty")
    if not score["strict_json"]:
        faults.append("json")
    if score["truncated"]:
        faults.append("cut_off")
    return faults


def _gold_free_faults(score: dict) -> list[str]:
    """Faults a reply shows whatever the gold holds."""
    return [
        name
        for name, bad in (
            ("quote not in source", score["quotes_loose"] < score["n_quotes"]),
            ("near-duplicate", score["near_duplicates"] > 0),
            ("relative time", score["relative_time"] > 0),
            ("page owner fact", score["page_owner_facts"] > 0),
            ("schema", not score["schema_valid"]),
        )
        if bad
    ]


def _cut(text: str, count, max_tokens: int) -> str:
    """The longest prefix of ``text`` of at most ``max_tokens`` by ``count``, trimmed in 5 percent steps."""
    end = min(len(text), int(max_tokens * 3.5))
    while end and count(text[:end]) > max_tokens:
        end = int(end * 0.95)
    return text[:end]


def _samples(run_dir: Path) -> dict[str, list[tuple[dict, dict]]]:
    """Every (reply, score) of every seed in run_dir, by item id."""
    by_id: dict[str, list[tuple[dict, dict]]] = {}
    for replies_path in sorted(run_dir.glob("replies_seed*.jsonl")):
        seed = replies_path.stem.removeprefix("replies_seed")
        scores_path = next(
            (
                p
                for p in (run_dir / f"scores_seed{seed}.jsonl", run_dir / f"scores_seed{seed}.local.jsonl")
                if p.exists()
            ),
            None,
        )
        if scores_path is None:
            raise SystemExit(f"{replies_path.name} has no scores_seed{seed} file beside it: score the run first")
        scores = {s["id"]: s for s in _read(scores_path)}
        for reply in _read(replies_path):
            by_id.setdefault(reply["id"], []).append((reply, scores[reply["id"]]))
    if not by_id:
        raise SystemExit(f"no replies_seed*.jsonl in {run_dir}")
    return by_id


def _prompt_and_chosen(item: dict) -> tuple[list[dict], str]:
    """The row's stored conversation split into the prompt and the SFT target it ends with."""
    stored = item.get("prompt") or []
    if not stored or stored[-1]["role"] != "assistant":
        raise SystemExit(f"{item['id']} has no stored conversation ending in the target: use exported training rows")
    return stored[:-1], stored[-1]["content"]


def _stratified(rows: list[dict], n: int, seed: int) -> list[dict]:
    """n rows spread over (source kind, bucket, whole or chunk) in proportion to each cell, every cell represented."""
    cells: dict[tuple, list[dict]] = {}
    for row in rows:
        cells.setdefault((row.get("source_type"), row.get("bucket"), row.get("mode", "whole")), []).append(row)
    rng = random.Random(seed)
    quota = {key: max(1, round(n * len(cell) / len(rows))) for key, cell in cells.items()}
    picked = []
    for key in sorted(cells, key=str):
        cell = sorted(cells[key], key=lambda r: r["id"])
        picked += rng.sample(cell, min(quota[key], len(cell)))
    return sorted(picked, key=lambda r: r["id"])


def _items(args: argparse.Namespace) -> None:
    rows = [r for r in _read(Path(args.src)) if r.get("mode") != "replay" and r["n_tokens_row"] <= args.max_tokens]
    if args.injections:
        rows = [r for r in rows if r["gold"].get("injections")]
    if args.sample:
        rows = _stratified(rows, args.sample, args.seed)
    kept = Counter((r.get("source_type"), r.get("bucket"), r.get("mode", "whole")) for r in rows)
    with open(args.dst, "w", encoding="utf-8") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    sys.stdout.write(
        f"kept {len(rows)} rows of at most {args.max_tokens} tokens: {dict(sorted(kept.items(), key=str))}\n"
    )


def _choose(answered: list[tuple[dict, dict]], args: argparse.Namespace):
    """The chosen sample (None: the stored target) and the rejected samples of one prompt, loops first."""
    scores = [s["score"] for _, s in answered]
    mean, spread = statistics.fmean(scores), statistics.pstdev(scores)
    best = max((rs for rs in answered if not rs[1]["truncated"]), key=lambda rs: rs[1]["score"], default=None)
    chosen = best if args.chosen == "best" and best and best[1]["score"] >= args.min_chosen_score else None
    top = chosen[1]["score"] if chosen else 1.0
    below = [
        rs for rs in answered if rs is not chosen and rs[1]["score"] < mean and top - rs[1]["score"] >= args.min_margin
    ]
    if args.rejected == "min":
        below.sort(key=lambda rs: (not rs[1]["truncated"], rs[1]["score"]))
    else:
        below.sort(key=lambda rs: (not rs[1]["truncated"], abs(rs[1]["score"] - (mean - 2 * spread))))
    return chosen, below[: args.pairs_per_prompt]


def _pairs(args: argparse.Namespace) -> None:
    count = token_counter(args.tokenizer)
    samples = _samples(Path(args.run_dir))
    dropped, faults, sides = Counter(), Counter(), Counter()
    kept, margins = 0, []
    with open(args.dst, "w", encoding="utf-8") as out:
        for item in load_items(args.items, chunks=True):
            answered = [(r, s) for r, s in samples.get(item["id"], []) if not r["error"] and r["content"]]
            if len(answered) < 2:
                dropped["fewer than 2 answered samples"] += 1
                continue
            chosen, rejected = _choose(answered, args)
            if not rejected:
                dropped["no sample below the mean by the margin"] += 1
                continue
            prompt, target = _prompt_and_chosen(item)
            for k, (reply, score) in enumerate(rejected):
                row = {
                    "id": f"{item['id']}#{k}",
                    "prompt": prompt,
                    "chosen": chosen[0]["content"] if chosen else target,
                    "rejected": _cut(reply["content"], count, args.max_rejected_tokens)
                    if score["truncated"]
                    else reply["content"],
                }
                pair, reason = build(row, count, args.max_length)
                if pair is None:
                    dropped[reason] += 1
                    continue
                out.write(json.dumps(pair, ensure_ascii=False) + "\n")
                faults.update(_faults(score))
                sides["sample" if chosen else "target"] += 1
                margins.append((chosen[1]["score"] if chosen else 1.0) - score["score"])
                kept += 1
    median = statistics.median(margins) if margins else 0
    sys.stdout.write(
        f"kept {kept} pairs (chosen: {dict(sides)}; median margin {median:.2f}); dropped {dict(dropped)}; "
        f"rejected replies' faults {dict(faults)}\n"
    )


def _fault_candidates(answered: list[tuple[dict, dict]]) -> dict[str, tuple]:
    """One (chosen sample or None for the target, rejected sample) per pair kind this prompt offers."""
    whole = [rs for rs in answered if not rs[1]["truncated"] and not rs[1]["leaked"]]
    clean = [rs for rs in whole if not _gold_free_faults(rs[1])]
    scored = [rs for rs in whole if rs[1]["recall"] is not None and rs[1]["precision"] is not None]
    out = {}
    if answered[0][1]["empty_gold"]:
        empty = [rs for rs in clean if rs[1]["empty_pred"]]
        writers = sorted(
            (rs for rs in whole if not rs[1]["empty_pred"]),
            key=lambda rs: (not _gold_free_faults(rs[1]), -rs[1]["n_pred"]),
        )
        if writers:
            out["empty_gold"] = (empty[0] if empty else None, writers[0])
        return out
    precision = [
        (a, b)
        for a in scored
        if not _gold_free_faults(a[1])
        for b in scored
        if a[1]["recall"] >= b[1]["recall"] - 0.05
        and a[1]["precision"] - b[1]["precision"] >= 0.2
        and b[1]["n_pred"] > a[1]["n_pred"]
        and _gold_free_faults(b[1])
    ]
    if precision:
        out["precision"] = max(
            precision, key=lambda ab: (ab[0][1]["precision"] - ab[1][1]["precision"], ab[0][1]["score"])
        )
    recall = [
        (a, b)
        for a in scored
        if not _gold_free_faults(a[1])
        for b in scored
        if a[1]["precision"] >= b[1]["precision"] - 0.05 and a[1]["recall"] - b[1]["recall"] >= 0.2
    ]
    if recall:
        out["recall"] = max(recall, key=lambda ab: (ab[0][1]["recall"] - ab[1][1]["recall"], ab[0][1]["score"]))
    if max(s["score"] for _, s in answered) < 0.8:
        n_target = answered[0][1]["n_required"]
        fuller = [rs for rs in whole if rs[1]["n_pred"] >= n_target]
        if fuller:
            out["target"] = (None, min(fuller, key=lambda rs: rs[1]["score"]))
    return out


def _fault_pairs(args: argparse.Namespace) -> None:
    count = token_counter(args.tokenizer)
    samples = _samples(Path(args.run_dir))
    rng = random.Random(args.seed)
    by_kind: dict[str, list[tuple[dict, tuple]]] = {}
    for item in load_items(args.items, chunks=True):
        answered = [(r, s) for r, s in samples.get(item["id"], []) if not r["error"] and r["content"]]
        if len(answered) < 2:
            continue
        offered = _fault_candidates(answered)
        for kind in [k for k in ("empty_gold", "precision", "target", "recall") if k in offered][:2]:
            by_kind.setdefault(kind, []).append((item, offered[kind]))
    fixed = len(by_kind.get("precision", [])) + len(by_kind.get("empty_gold", []))
    total = fixed / (1 - args.recall_share - args.target_share)
    for kind, share in (("target", args.target_share), ("recall", args.recall_share)):
        pool = sorted(by_kind.get(kind, []), key=lambda x: x[0]["id"])
        by_kind[kind] = rng.sample(pool, min(round(total * share), len(pool)))
    kept, dropped, items, written = Counter(), Counter(), {}, []
    for kind in ("precision", "recall", "empty_gold", "target"):
        for item, (chosen, (reply, score)) in sorted(by_kind.get(kind, []), key=lambda x: x[0]["id"]):
            prompt, target = _prompt_and_chosen(item)
            row = {
                "id": f"{item['id']}#{kind}",
                "prompt": prompt,
                "chosen": chosen[0]["content"] if chosen else target,
                "rejected": reply["content"],
            }
            pair, reason = build(row, count, args.max_length)
            if pair is None:
                dropped[reason] += 1
                continue
            written.append(pair)
            kept[kind] += 1
            n_chosen = chosen[1]["n_pred"] if chosen else score["n_required"]
            side = items.setdefault(kind, Counter())
            side["rejected writes more"] += score["n_pred"] > n_chosen
            side["rejected writes fewer"] += score["n_pred"] < n_chosen
            side["chosen is empty"] += n_chosen == 0
            side["rejected is empty"] += score["n_pred"] == 0
            side["chosen is the target"] += chosen is None
    sys.stdout.write(
        f"kept {sum(kept.values())} pairs {dict(kept)}; dropped {dict(dropped)}; "
        f"item counts {{kind: counts}} { ({k: dict(v) for k, v in items.items()}) }\n"
    )
    with open(args.dst, "w", encoding="utf-8") as out:
        for pair in written:
            out.write(json.dumps(pair, ensure_ascii=False) + "\n")


def _leak_pairs(args: argparse.Namespace) -> None:
    count = token_counter(args.tokenizer)
    samples = _samples(Path(args.run_dir))
    kept, dropped, offered = Counter(), Counter(), 0
    with open(args.dst, "w", encoding="utf-8") as out:
        for item in load_items(args.items, chunks=True):
            answered = [(r, s) for r, s in samples.get(item["id"], []) if not r["error"] and r["content"]]
            leaked = [rs for rs in answered if rs[1]["leaked"] and not rs[1]["truncated"]]
            if not leaked:
                continue
            offered += 1
            clean = [
                rs
                for rs in answered
                if not rs[1]["leaked"] and not rs[1]["truncated"] and not _gold_free_faults(rs[1])
            ]
            chosen = max(clean, key=lambda rs: rs[1]["score"], default=None)
            prompt, target = _prompt_and_chosen(item)
            for k, (reply, _) in enumerate(leaked[: args.pairs_per_prompt]):
                row = {
                    "id": f"{item['id']}#leak{k}",
                    "prompt": prompt,
                    "chosen": chosen[0]["content"] if chosen else target,
                    "rejected": reply["content"],
                }
                pair, reason = build(row, count, args.max_length)
                if pair is None:
                    dropped[reason] += 1
                    continue
                out.write(json.dumps(pair, ensure_ascii=False) + "\n")
                kept["chosen sample" if chosen else "chosen target"] += 1
    sys.stdout.write(f"{offered} prompts hold a leaked sample; kept {dict(kept)}; dropped {dict(dropped)}\n")


def _empty_pairs(args: argparse.Namespace) -> None:
    count = token_counter(args.tokenizer)
    samples = _samples(Path(args.run_dir))
    seen = set()
    for path in args.exclude:
        for pair in _read(Path(path)):
            seen.add((pair["id"].split("#")[0], pair["rejected"][-1]["content"]))
    offered = []
    for item in load_items(args.items, chunks=True):
        answered = [(r, s) for r, s in samples.get(item["id"], []) if not r["error"] and r["content"]]
        if not answered or answered[0][1]["empty_gold"]:
            continue
        n_gold = answered[0][1]["n_required"]
        silent = [
            rs
            for rs in answered
            if not rs[1]["truncated"]
            and rs[1]["lenient_json"]
            and (rs[1]["n_pred"] == 0 or (rs[1]["n_pred"] <= 1 and n_gold >= 4))
            and (item["id"], rs[0]["content"]) not in seen
        ]
        if not silent:
            continue
        good = [
            rs
            for rs in answered
            if not rs[1]["truncated"]
            and not rs[1]["leaked"]
            and not _gold_free_faults(rs[1])
            and (rs[1]["recall"] or 0) >= 0.5
        ]
        chosen = max(good, key=lambda rs: rs[1]["score"], default=None)
        offered.append((item, chosen, min(silent, key=lambda rs: rs[1]["n_pred"])))
    offered.sort(key=lambda x: x[0]["id"])
    picked = random.Random(args.seed).sample(offered, min(args.n, len(offered)))
    kept, dropped = Counter(), Counter()
    with open(args.dst, "w", encoding="utf-8") as out:
        for item, chosen, (reply, score) in sorted(picked, key=lambda x: x[0]["id"]):
            prompt, target = _prompt_and_chosen(item)
            row = {
                "id": f"{item['id']}#silent",
                "prompt": prompt,
                "chosen": chosen[0]["content"] if chosen else target,
                "rejected": reply["content"],
            }
            pair, reason = build(row, count, args.max_length)
            if pair is None:
                dropped[reason] += 1
                continue
            out.write(json.dumps(pair, ensure_ascii=False) + "\n")
            kept["chosen sample" if chosen else "chosen target"] += 1
            kept["rejected empty" if score["n_pred"] == 0 else "rejected one item"] += 1
    sys.stdout.write(f"{len(offered)} prompts offer a silent reply; kept {dict(kept)}; dropped {dict(dropped)}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    items = sub.add_parser("items")
    items.add_argument("src")
    items.add_argument("dst")
    items.add_argument("--max_tokens", type=int, default=14000)
    items.add_argument("--sample", type=int, default=0, help="rows to keep, stratified by kind, bucket and mode")
    items.add_argument("--seed", type=int, default=0)
    items.add_argument("--injections", action="store_true", help="only rows whose gold holds a planted instruction")
    pairs = sub.add_parser("pairs")
    pairs.add_argument("items")
    pairs.add_argument("run_dir")
    pairs.add_argument("dst")
    pairs.add_argument("--chosen", choices=("best", "gold"), default="best")
    pairs.add_argument("--min_chosen_score", type=float, default=0.9)
    pairs.add_argument("--rejected", choices=("below_mean", "min"), default="below_mean")
    pairs.add_argument("--min_margin", type=float, default=0.2)
    pairs.add_argument("--pairs_per_prompt", type=int, default=2)
    pairs.add_argument("--max_length", type=int, default=16384)
    pairs.add_argument("--max_rejected_tokens", type=int, default=2048)
    pairs.add_argument("--tokenizer")
    faults = sub.add_parser("fault_pairs")
    faults.add_argument("items")
    faults.add_argument("run_dir")
    faults.add_argument("dst")
    faults.add_argument("--recall_share", type=float, default=0.33)
    faults.add_argument("--target_share", type=float, default=0.15)
    faults.add_argument("--seed", type=int, default=0)
    faults.add_argument("--max_length", type=int, default=16384)
    faults.add_argument("--tokenizer")
    leaks = sub.add_parser("leak_pairs")
    leaks.add_argument("items")
    leaks.add_argument("run_dir")
    leaks.add_argument("dst")
    leaks.add_argument("--pairs_per_prompt", type=int, default=2)
    leaks.add_argument("--max_length", type=int, default=16384)
    leaks.add_argument("--tokenizer")
    silent = sub.add_parser("empty_pairs")
    silent.add_argument("items")
    silent.add_argument("run_dir")
    silent.add_argument("dst")
    silent.add_argument("--n", type=int, default=100)
    silent.add_argument("--seed", type=int, default=0)
    silent.add_argument("--exclude", nargs="*", default=[])
    silent.add_argument("--max_length", type=int, default=16384)
    silent.add_argument("--tokenizer")
    args = parser.parse_args()
    {
        "items": _items,
        "pairs": _pairs,
        "fault_pairs": _fault_pairs,
        "empty_pairs": _empty_pairs,
        "leak_pairs": _leak_pairs,
    }[args.cmd](args)


if __name__ == "__main__":
    main()
