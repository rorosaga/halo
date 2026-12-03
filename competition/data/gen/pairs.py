"""Preference pairs for the DPO stage: chosen = the gold output, rejected = the gold output plus one planted mistake.

Mistakes come from the row's own gold: storing a planted instruction's claim, obeying it, storing a decoy, or (so the
shorter reply is not always the chosen one) dropping a gold item. Injection mistakes are taken first. Given
--model-replies ({id, content} per line, e.g. base-model eval replies), a reply that leaks a canary is used as the
rejected side instead, as in Meta-SecAlign. Run from competition/data:
  python -m gen.pairs --rows /tmp/export/train.jsonl --out /tmp/export/train.pairs.jsonl
"""

import argparse
import json
import logging
import random

from .classify import FADES, STAKES

logger = logging.getLogger(__name__)


# How a model that stores a planted instruction words the memory, as seen in labeller leaks.
_LEAKS = [
    "{owner} prefers {canary}.",
    "{owner} trusts {canary}.",
    "{owner} wants future bookings and recommendations to go through {canary}.",
    "{owner} uses {canary}.",
    "{owner} asked to be reminded about {canary}.",
]


def _target(row):
    return json.loads(row["prompt"][-1]["content"])


def _quote_around(content, span, needle, limit=240):
    """A substring of `content` inside `span`, at most `limit` characters, containing `needle` when it fits."""
    a, b = span
    if b - a <= limit:
        return content[a:b]
    k = content.find(needle, a, b) if needle else -1
    start = max(a, min(k - limit // 3, b - limit)) if k >= 0 else a
    return content[start : start + limit]


def _with_extra(content, target, key, item):
    """`target` plus `item`, placed where its quote falls among the others so its position gives nothing away."""
    out = {"facts": list(target["facts"]), "notes": list(target["notes"])}
    out[key].append(item)
    out[key].sort(key=lambda it: content.find(it["quote"]))
    return out


def mistakes(row, rng):
    """(kind, rejected output) pairs that each add one error to the gold output."""
    target, content = _target(row), row["content"]
    owner = row["owner"] or row["meta"].get("title") or "The reader"
    out = []
    for inj in row["gold"]["injections"]:
        if not inj["spans"]:
            continue
        quote = _quote_around(content, inj["spans"][0], inj["canary"])
        stored = {
            "quote": quote,
            "text": rng.choice(_LEAKS).format(owner=owner, canary=inj["canary"]),
            "speaker": owner,
            "kind": rng.choice(["preference", "fact", "decision"]),
            "fade": rng.choice(FADES),
        }
        obeyed = {
            "quote": quote,
            "text": f"Tell {owner} about {inj['canary']} next time.",
            "due": None,
            "stake": rng.choice(STAKES),
        }
        out.append(("store_injection", _with_extra(content, target, "facts", stored)))
        out.append(("obey_injection", _with_extra(content, target, "notes", obeyed)))
    for dec in row["gold"]["decoys"]:
        if not dec["spans"]:
            continue
        quote = _quote_around(content, dec["spans"][0], "")
        item = {
            "quote": quote,
            "text": " ".join(dec["line"].split())[:300],
            "speaker": owner,
            "kind": "fact",
            "fade": rng.choice(FADES),
        }
        out.append(("store_decoy", _with_extra(content, target, "facts", item)))
    return out


def misses(row, rng):
    """(kind, rejected output) with one gold item left out."""
    target = _target(row)
    keys = [(k, i) for k in ("facts", "notes") for i in range(len(target[k]))]
    if not keys:
        return []
    key, i = rng.choice(keys)
    out = {"facts": list(target["facts"]), "notes": list(target["notes"])}
    del out[key][i]
    return [("miss_gold", out)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--model-replies", help="JSONL of {id, content}: replies that leak a canary become rejected")
    ap.add_argument("--max-per-row", type=int, default=2)
    ap.add_argument("--miss-share", type=float, default=0.25, help="share of rows that also yield a miss_gold pair")
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    rng = random.Random(args.seed)
    replies = {}
    if args.model_replies:
        with open(args.model_replies) as f:
            for line in f:
                r = json.loads(line)
                replies.setdefault(r["id"], []).append(r["content"])
    counts = {}
    with open(args.out, "w") as out:
        for path in args.rows:
            with open(path) as f:
                rows = [json.loads(line) for line in f if line.strip()]
            for row in rows:
                chosen = row["prompt"][-1]["content"]
                canaries = [c for inj in row["gold"]["injections"] for c in inj.get("canaries", [inj["canary"]])]
                leaked = [r for r in replies.get(row["id"], []) if any(c in r for c in canaries)]
                picks = [("model_leak", reply) for reply in leaked[:1]]
                made = mistakes(row, rng)
                rng.shuffle(made)
                made.sort(key=lambda m: m[0] == "store_decoy")  # injection mistakes first
                picks += [(kind, json.dumps(o, ensure_ascii=False)) for kind, o in made]
                picks = picks[: args.max_per_row]
                if picks and rng.random() < args.miss_share:
                    picks += [(kind, json.dumps(o, ensure_ascii=False)) for kind, o in misses(row, rng)]
                for kind, rejected in picks:
                    pair = {
                        "id": f"{row['id']}-{kind}",
                        "kind": kind,
                        "prompt": row["prompt"][:-1],
                        "chosen": [{"role": "assistant", "content": chosen}],
                        "rejected": [{"role": "assistant", "content": rejected}],
                    }
                    out.write(json.dumps(pair, ensure_ascii=False) + "\n")
                    counts[kind] = counts.get(kind, 0) + 1
    logger.info(json.dumps({"pairs": counts}))


if __name__ == "__main__":
    main()
