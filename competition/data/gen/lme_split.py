"""Split LongMemEval_S's 500 questions by seed 0: 100 held out for the real-work dev set, 400 that may be trained on.

The question ids are sorted, shuffled with random.Random(0), and the first 100 are held out. The file it writes
records the data file's sha256 so a reader can check it split the same copy.

    python -m gen.lme_split <longmemeval_s_cleaned.json> <out.json>
"""

import hashlib
import json
import random
import sys

SEED = 0
HELD_OUT = 100


def split(question_ids, seed=SEED, held_out=HELD_OUT):
    """(train, heldout): sorted id lists, heldout being the first `held_out` ids after a seeded shuffle."""
    ids = sorted(question_ids)
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate question ids")
    random.Random(seed).shuffle(ids)
    return sorted(ids[held_out:]), sorted(ids[:held_out])


def main(src, out):
    with open(src, "rb") as f:
        raw = f.read()
    rows = json.loads(raw)
    train, heldout = split([r["question_id"] for r in rows])
    kinds = {r["question_id"]: r["question_type"] for r in rows}

    def count(ids):
        c = {}
        for i in ids:
            k = "abstention" if i.endswith("_abs") else kinds[i]
            c[k] = c.get(k, 0) + 1
        return dict(sorted(c.items()))

    doc = {
        "source": "xiaowu0162/longmemeval-cleaned longmemeval_s_cleaned.json (MIT)",
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "method": f"sorted question_id, random.Random({SEED}).shuffle, first {HELD_OUT} held out",
        "counts": {"train": count(train), "heldout": count(heldout)},
        "train": train,
        "heldout": heldout,
    }
    with open(out, "w") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")
    sys.stdout.write(json.dumps(doc["counts"]) + "\n")


if __name__ == "__main__":
    main(*sys.argv[1:3])
