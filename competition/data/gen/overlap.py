"""Train-to-eval overlap of an export: exact duplicate sources, shared runs of N words, shared owners, seeds and
topics, for train against validation, test and heldout. Only what the model reads as input is compared: the source of
each whole row, and the messages of train's replay rows; the fixed system prompt and the gold are left out.

Run from competition/data: python3 -m gen.overlap --export DIR --out overlap.json
"""

import argparse
import collections
import hashlib
import json
import logging
import re

logger = logging.getLogger(__name__)

EVAL_SPLITS = ("validation", "test", "heldout")


def words(text):
    return re.findall(r"\w+", text.lower())


def ngrams(text, n):
    """The set of hashes of every run of `n` words in text (Python's hash, so stable within one process only)."""
    w = words(text)
    return {hash(tuple(w[i : i + n])) for i in range(len(w) - n + 1)}


def _read(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def _owner(row):
    p = row["meta"]["persona"]
    return f"{p['name']}|{p['city']}|{p['occupation']}"


def _train_texts(rows):
    for r in rows:
        if r.get("mode") == "whole":
            yield r["content"]
        elif r.get("mode") == "replay":
            yield "\n".join(m.get("content") or "" for m in r["prompt"])


def compare(train, other, n):
    """Overlap of one eval split's whole rows with train. Returns a JSON-ready dict."""
    rows = [r for r in other if r.get("mode") == "whole"]
    grams = {r["id"]: ngrams(r["content"], n) for r in rows}
    wanted = set().union(*grams.values()) if grams else set()
    hit = collections.Counter()
    for text in _train_texts(train):
        for g in ngrams(text, n) & wanted:
            hit[g] += 1
    share = {i: (len(g & hit.keys()) / len(g) if g else 0.0) for i, g in grams.items()}
    examples = {}
    for r in rows:
        w = words(r["content"])
        for i in range(len(w) - n + 1):
            g = hash(tuple(w[i : i + n]))
            if g in hit and g not in examples:
                examples[g] = " ".join(w[i : i + n])
    rows_by_gram = collections.Counter(g for gs in grams.values() for g in gs & hit.keys())
    train_whole = [r for r in train if r.get("mode") == "whole"]
    digest = {hashlib.sha256(r["content"].encode()).hexdigest() for r in train_whole}
    worst = sorted(share.items(), key=lambda x: -x[1])[:5]
    return {
        "rows": len(rows),
        "exact_duplicate_sources": sum(hashlib.sha256(r["content"].encode()).hexdigest() in digest for r in rows),
        f"rows_sharing_any_{n}_word_run": sum(s > 0 for s in share.values()),
        f"rows_with_over_10_percent_of_their_{n}_word_runs_in_train": sum(s > 0.1 for s in share.values()),
        f"rows_with_over_50_percent_of_their_{n}_word_runs_in_train": sum(s > 0.5 for s in share.values()),
        "mean_share_in_train": round(sum(share.values()) / len(share), 5) if share else 0.0,
        "highest_shares": [[i, round(s, 4)] for i, s in worst],
        "most_shared_runs": [[examples[g], c] for g, c in rows_by_gram.most_common(10)],
        "shared_owners": len({_owner(r) for r in rows} & {_owner(r) for r in train_whole}),
        "shared_seeds": len({r["meta"]["seed"] for r in rows} & {r["meta"]["seed"] for r in train_whole}),
        "shared_topics": len({r["meta"].get("topic") for r in rows} & {r["meta"].get("topic") for r in train_whole}),
        "topics": len({r["meta"].get("topic") for r in rows}),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--export", required=True, help="an export folder holding train.jsonl and the eval splits")
    ap.add_argument("--out", required=True)
    ap.add_argument("--n", type=int, default=8, help="words in a shared run")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    train = _read(f"{args.export}/train.jsonl")
    res = {"n": args.n, "train_whole_rows": sum(r.get("mode") == "whole" for r in train)}
    res["train_replay_rows"] = sum(r.get("mode") == "replay" for r in train)
    for split in EVAL_SPLITS:
        res[f"train_vs_{split}"] = compare(train, _read(f"{args.export}/{split}.jsonl"), args.n)
    with open(args.out, "w") as f:
        json.dump(res, f, indent=1, ensure_ascii=False)
    logger.info(json.dumps(res, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
