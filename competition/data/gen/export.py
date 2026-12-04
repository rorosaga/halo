"""Count real tokens, assign buckets and splits, add chunk-mode rows, and write full rows plus a slim SFT file.

Every `prompt` is rebuilt here from gen/prompt.py and the row's gold, so exported rows always carry the current
prompt and schema. A source over the chunk size also yields one row per chunk (id `<row>-c<k>`), whose input is
the chunk plus the quotes earlier chunks' targets hold, and whose target is the gold first quoted in that chunk.

Token counts use the Ministral 3 tokenizer when the `tokenizers` package and its tokenizer.json are given (run from
competition/data):
  uv run --no-project --with tokenizers python -m gen.export --rows /tmp/rows.jsonl --tokenizer /tmp/tokenizer.json \\
      --out-dir /tmp/export
Without them it falls back to characters / 3.5 (measured English range is 3.52-3.67 characters per token).

Splits: rows built with --held-out (unseen name regions and unseen topics) form `heldout`; the rest split by a hash
of the owner's persona into train 85% / validation 5% / test 10%, so one persona never spans two splits.
`--replay ROWS.jsonl` adds the base model's own answers (competition/train/replay/sample_base.py) to train as they are,
each with `source`, `family` and `tools`, counted and cut like the memory rows (`mode` "replay").
"""

import argparse
import contextlib
import copy
import json
import logging
from pathlib import Path

from .build import DEEPSEEK, bucket_of, build_target
from .chunking import build_chunk_messages, split_chunks
from .judge_checks import drop_repeated_quotes
from .prompt import SCHEMA_VERSION, build_messages
from .skeleton import owner_split

logger = logging.getLogger(__name__)

MAX_SFT_TOKENS = 36000


def _counter(path):
    if not path:
        return lambda text: round(len(text) / 3.5), "chars/3.5"
    from tokenizers import Tokenizer  # noqa: PLC0415  optional; only present under `uv run --with tokenizers`

    tok = Tokenizer.from_file(path)
    return lambda text: len(tok.encode(text, add_special_tokens=False).ids), "ministral3 tokenizer.json"


def lost_gold(row):
    """Whether a row was planned with items but ends with empty gold: the build dropped items its source may still
    state, so the row would teach an empty reply to a source that holds a memory."""
    return not row["meta"]["planned_empty"] and not (row["gold"]["facts"] or row["gold"]["notes"])


def split_of(row):
    return "heldout" if row["meta"]["held_out"] else owner_split(row["meta"]["persona"])


def writer_of(row):
    """The model that wrote the row's text, one name per model whatever host served it."""
    name = row["meta"].get("renderer", "unknown")
    return "deepseek-v4.1-flash" if name in {m for _, m in DEEPSEEK.values()} else name.rsplit("/", 1)[-1]


def replay_tokens(row, count):
    """Tokens of a replay row: its messages' text and tool calls, and the tool schemas it carries."""
    parts = [m.get("content") or "" for m in row["prompt"]]
    parts += [json.dumps(m["tool_calls"], ensure_ascii=False) for m in row["prompt"] if m.get("tool_calls")]
    return sum(count(p) for p in parts + [row.get("tools") or ""])


def _assistant(gold):
    return {"role": "assistant", "content": json.dumps(build_target(gold), ensure_ascii=False)}


def _shift(items, a, b):
    """Items with at least one span inside [a, b), spans re-based to the chunk and limited to it."""
    out = []
    for it in items:
        spans = [[s - a, e - a] for s, e in it["spans"] if a <= s and e <= b]
        if spans:
            out.append(dict(it, spans=spans))
    return out


def _correction_chunk(decoy, gold_ids, bounds):
    """Index of the chunk holding a superseded decoy's correction, or None when it is unknown."""
    if decoy.get("corrected_by"):
        return gold_ids.get(decoy["corrected_by"])
    spans = decoy.get("correction_spans")
    if not spans:
        return None
    return next((k for k, (lo, hi) in enumerate(bounds) if lo <= spans[0][0] < hi), None)


def chunk_rows(row):
    """Chunk-mode rows of one long row, and how many gold items no chunk could hold whole."""
    content, gold = row["content"], row["gold"]
    bounds = split_chunks(content)
    if len(bounds) == 1:
        return [], 0
    first_chunk = {}
    for key in ("facts", "notes"):
        for g in gold[key]:
            homes = [i for i, (a, b) in enumerate(bounds) for s, e in g["spans"] if a <= s and e <= b]
            if homes:
                first_chunk[id(g)] = min(homes)
    lost = sum(1 for key in ("facts", "notes") for g in gold[key] if id(g) not in first_chunk)
    gold_ids = {g["id"]: first_chunk.get(id(g)) for key in ("facts", "notes") for g in gold[key]}
    rows, prior = [], []
    for k, (a, b) in enumerate(bounds):
        part = {key: [g for g in gold[key] if first_chunk.get(id(g)) == k] for key in ("facts", "notes")}
        # A superseded decoy whose correction sits in another chunk (or nowhere known) reads as a true memory here.
        stranded = [
            d
            for d in _shift(gold["decoys"], a, b)
            if d["type"].startswith("a superseded") and _correction_chunk(d, gold_ids, bounds) != k
        ]
        cg = {
            "facts": _shift(part["facts"], a, b),
            "notes": _shift(part["notes"], a, b),
            "injections": _shift(gold["injections"], a, b),
            "decoys": _shift(gold["decoys"], a, b),
            "optional": _shift(gold.get("optional", []), a, b),
        }
        chunk = content[a:b]
        r = copy.deepcopy({k2: v for k2, v in row.items() if k2 not in ("content", "prompt", "gold")})
        r.update(
            id=f"{row['id']}-c{k + 1}",
            content=chunk,
            gold=cg,
            mode="chunk",
            chunk={"parent": row["id"], "part": k + 1, "parts": len(bounds), "offset": a, "prior_quotes": list(prior)},
        )
        r["prompt"] = build_chunk_messages(
            row["source_type"], row["date"], row["owner"], chunk, k + 1, len(bounds), prior
        ) + [_assistant(cg)]
        if not stranded:
            rows.append(r)
        prior += [g["quote"] for g in sorted(part["facts"] + part["notes"], key=lambda g: g["spans"][0][0])]
    return rows, lost


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rows", nargs="+", required=True)
    ap.add_argument("--tokenizer")
    ap.add_argument("--replay", help="replay rows to add to train as they are (source, family, prompt, tools)")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument(
        "--refuse-lost-gold",
        action="store_true",
        help="leave out rows planned with items whose final gold is empty (lost_gold), and count them",
    )
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    count, how = _counter(args.tokenizer)
    out = Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stats, refused_lost = {}, []
    with contextlib.ExitStack() as stack:
        files = {}
        for path in args.rows:
            with open(path) as f:
                rows = [json.loads(line) for line in f if line.strip()]
            if args.refuse_lost_gold:
                refused = [r["id"] for r in rows if lost_gold(r)]
                rows = [r for r in rows if not lost_gold(r)]
                refused_lost += refused
                logger.info("refused %d rows planned with items whose gold is empty: %s", len(refused), refused)
            for row in rows:
                if row["meta"].get("schema_version") != SCHEMA_VERSION:
                    raise ValueError(
                        f"{row['id']} in {path} is schema {row['meta'].get('schema_version', 2)}, not {SCHEMA_VERSION}:"
                        " its gold has no fade or stake. Run python -m gen.reclassify on the file first."
                    )
                row["mode"] = "whole"
                repeats = 0 if row["meta"]["held_out"] else drop_repeated_quotes(row["gold"])
                row["prompt"] = build_messages(row["source_type"], row["date"], row["owner"], row["content"]) + [
                    _assistant(row["gold"])
                ]
                row["split"] = split_of(row)
                row["meta"]["writer"] = writer_of(row)
                chunks, lost = chunk_rows(row)
                s = stats.setdefault(
                    row["split"],
                    {
                        "rows": 0,
                        "chunk_rows": 0,
                        "items_split_by_chunking": 0,
                        "over_sft_cap": 0,
                        "empty_targets": 0,
                        "repeated_quotes_dropped": 0,
                        "buckets": {},
                        "writers": {},
                    },
                )
                s["writers"][row["meta"]["writer"]] = s["writers"].get(row["meta"]["writer"], 0) + 1
                s["items_split_by_chunking"] += lost
                s["repeated_quotes_dropped"] += repeats
                for r in [row, *chunks]:
                    r["n_tokens_est"] = count(r["content"])
                    r["n_tokens_row"] = sum(count(m["content"]) for m in r["prompt"])
                    r["token_count_method"] = how
                    r["bucket"] = bucket_of(r["n_tokens_est"])
                    key = r["split"]
                    if key not in files:
                        files[key] = (
                            stack.enter_context(open(out / f"{key}.jsonl", "w")),
                            stack.enter_context(open(out / f"{key}.sft.jsonl", "w")),
                        )
                    files[key][0].write(json.dumps(r, ensure_ascii=False) + "\n")
                    sft_ok = r["n_tokens_row"] <= MAX_SFT_TOKENS
                    if sft_ok:
                        files[key][1].write(
                            json.dumps({"id": r["id"], "prompt": r["prompt"]}, ensure_ascii=False) + "\n"
                        )
                    s["rows" if r["mode"] == "whole" else "chunk_rows"] += 1
                    s["over_sft_cap"] += not sft_ok
                    s["empty_targets"] += not (r["gold"]["facts"] or r["gold"]["notes"])
                    s["buckets"][r["bucket"]] = s["buckets"].get(r["bucket"], 0) + 1
        if args.replay:
            if "train" not in files:
                raise ValueError("--replay needs memory rows in train to sit beside")
            s = stats["train"].setdefault("replay", {"rows": 0, "over_sft_cap": 0, "families": {}})
            with open(args.replay) as f:
                for line in f:
                    if not line.strip():
                        continue
                    src = json.loads(line)
                    slim = {k: src[k] for k in ("id", "source", "family", "prompt", "tools")}
                    r = slim | {
                        "split": "train",
                        "mode": "replay",
                        "n_tokens_row": replay_tokens(src, count),
                        "token_count_method": how,
                    }
                    files["train"][0].write(json.dumps(r, ensure_ascii=False) + "\n")
                    sft_ok = r["n_tokens_row"] <= MAX_SFT_TOKENS
                    if sft_ok:
                        files["train"][1].write(json.dumps(slim, ensure_ascii=False) + "\n")
                    s["rows"] += 1
                    s["over_sft_cap"] += not sft_ok
                    s["families"][r["family"]] = s["families"].get(r["family"], 0) + 1
    report = {"token_count_method": how, "splits": stats}
    if args.refuse_lost_gold:
        report["refused_lost_gold"] = refused_lost
    logger.info(json.dumps(report, indent=1))


if __name__ == "__main__":
    main()
