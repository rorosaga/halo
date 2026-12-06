"""Build the RL prompt pool (picker and memory-extraction prompts, training-side rows only), seeded.

Every prompt is the training row's own system and user message, unchanged, with the row's gold beside it for the
reward. A candidate is left out when its id (or a source row's id) is an evaluation id, or when its question or
source shares any 8-word span with a question or source of an evaluation set. `--max_run N` loosens this for sources
only: a source is then left out when it shares a run of N words or more (ids and 8-word question spans always count).
Every build repeats the test on the file it wrote, and `--check` runs it alone: each shared id or span is listed in
OUT's .hits.tsv, and the exit status is 1 when one of them should have left its row out.

`--rl_rule` is the rule of accept-rule-rl.md. The pool is drawn as with `--max_run 25`, then a row is dropped, and not
replaced, when its source shares any 8-word span with REALTALK, short80, short-dev, dev-200 or LoCoMo, or a run of 16
words or more with held-out, validation or the test split.

The pool is also written split by task (picker.jsonl, extraction.jsonl), and its counts to OUT's .report.json.

Usage: python build_rl_prompts.py TEAM_DIR --tokenizer tokenizer.json [--out prompts.jsonl] [--seed 0] [--max_run 8 | --rl_rule] [--check]
TEAM_DIR holds halo-data/, halo-eval/, halo-train/ and halo-design/. Stdlib plus tokenizers.
"""

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

SPAN = 8
TEMPLATE_SLACK = 64  # as sft_preflight.py
PICKER_MAX, MEMORY_MAX = 8192, 6000
N_DIALOG, N_TEACHER, N_GATE, N_HUMAN, N_SHORT, N_PLANTED = 1400, 400, 200, 150, 100, 100
SECRET = "a stated secret"  # the decoy type that marks a password, card number or key in the source

EXPORT = "halo-data/export-final-run"  # the record's training export
DIALOG = "halo-data/picker-dialog/train.work.jsonl"
TEACHER = "halo-data/picker-teacher/run2.jsonl"
PICKER = "halo-data/picker/final/train.jsonl"
SHORT = "halo-data/short/train.short200.v2.jsonl"
DRAW = "halo-train/locomo4-mix/full/picker_train.jsonl"  # run 4's picker rows, its dialog draw among them

# Evaluation files, by set. Rows give their ids, questions, contents and hit texts.
EVAL_ROWS = {
    "dev-200": ["halo-design/cicada-dev/locomo-dev200-picker.jsonl"],
    "synthetic dev": ["halo-data/picker-dialog/dev.jsonl", "halo-data/picker-dialog/dev.work.jsonl"],
    "validation": [f"{EXPORT}/validation.jsonl", "halo-data/picker/final/validation.jsonl"],
    "test split": [f"{EXPORT}/test.jsonl"],
    "held-out": ["halo-eval/audit/heldout-final.frozen.jsonl"],
    "short80": ["halo-eval/audit/eval-short80.frozen.jsonl", "halo-eval/audit/eval-short80.source.frozen.jsonl"],
    "picker 198": ["halo-eval/audit/picker-heldout-final.frozen.jsonl"],
    "REALTALK": ["halo-eval/realtalk/realtalk.jsonl"],
    "probe": ["halo-eval/items/long_probe.jsonl"],
    "short-dev": ["halo-eval/shortdev/shortdev.jsonl"],
}
LOCOMO = "halo-eval/locomo/locomo10.json"  # public file: all ten conversations, so dev-200's and LoCoMo-200's
LOCOMO_HITS = "halo-eval/cicada-locomo/hits.jsonl"  # ids and questions only

# --rl_rule: the shortest shared run of a source that drops a drawn row, per set; RL_MAX_RUN holds for every set.
RL_MAX_RUN = 25
RL_LIMITS = {
    **dict.fromkeys(("REALTALK", "short80", "short-dev", "dev-200", "LoCoMo", "LoCoMo-200"), SPAN),
    **dict.fromkeys(("held-out", "validation", "test split"), 16),
}


def read(path: Path) -> list[dict]:
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def words(text: str) -> list[str]:
    return re.findall(r"\w+", (text or "").lower())


def spans(text: str) -> set[tuple[str, ...]]:
    w = words(text)
    return {tuple(w[i : i + SPAN]) for i in range(len(w) - SPAN + 1)}


def row_ids(row: dict) -> set[str]:
    """The row's id, its chunk parent and the rows a picker bank was built from."""
    ids = {row.get("id"), row.get("qid"), (row.get("chunk") or {}).get("parent"), *row.get("source_ids", [])}
    return {str(i) for i in ids if i}


def source_texts(row: dict) -> list[str]:
    hits = row.get("hits") if isinstance(row.get("hits"), list) else []
    return [row.get("content"), *(h.get("text") for h in hits if isinstance(h, dict))]


ANY_SET = "several sets"


class Excluded:
    def __init__(self):
        self.ids: dict[str, str] = {}
        self.spans: dict[tuple[str, ...], set[str]] = {}

    def add(self, name: str, ids, texts) -> None:
        for i in ids:
            self.ids.setdefault(i, name)
        for text in texts:
            for span in spans(text):
                self.spans.setdefault(span, set()).add(name)

    def longest_runs(self, text: str) -> dict[str, tuple[int, str]]:
        """Per evaluation set, the longest run of words of `text` whose every 8-word span is in that set; under
        ANY_SET, the longest run whose spans are each in some set."""
        w, best, runs = words(text), {}, {}
        for i in range(len(w) - SPAN + 1):
            names = self.spans.get(tuple(w[i : i + SPAN]), set())
            runs = {name: runs.get(name, 0) + 1 for name in (*names, ANY_SET) if names}
            for name, run in runs.items():
                if run + SPAN - 1 > best.get(name, (0, ""))[0]:
                    best[name] = (run + SPAN - 1, " ".join(w[i - run + 1 : i + SPAN]))
        return best

    def hits(
        self, row: dict, max_run: int = SPAN, limits: dict | None = None
    ) -> list[tuple[str, str, str, int, bool]]:
        """(set, "id" | "question" | "source", what, words, excludes) for all the row shares with the evaluation sets,
        the longest per set and sort. A source excludes at `max_run` words, or at its set's number in `limits`."""
        found, limits = {}, limits or {}
        for i in sorted(row_ids(row)):
            if i in self.ids:
                found[(self.ids[i], "id")] = (i, 0, True)
        texts = [("question", row.get("question")), *(("source", t) for t in source_texts(row))]
        for sort, text in texts:
            for name, (n, what) in self.longest_runs(text).items():
                if n > found.get((name, sort), ("", 0))[1]:
                    excludes = sort == "question" or n >= min(max_run, limits.get(name, max_run))
                    found[(name, sort)] = (what, n, excludes)
        # A run across several sets is listed only when no single set accounts for the exclusion.
        for sort in ("question", "source"):
            mixed = found.pop((ANY_SET, sort), None)
            if mixed and mixed[2] and not any(v[2] for (_, s), v in found.items() if s == sort):
                found[(ANY_SET, sort)] = mixed
        return [(name, sort, *rest) for (name, sort), rest in found.items()]


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from strings(value)


def load_excluded(team: Path) -> Excluded:
    out = Excluded()
    for name, files in EVAL_ROWS.items():
        for file in files:
            for row in read(team / file):
                out.add(name, row_ids(row), [row.get("question"), *source_texts(row)])
    for conv in json.loads((team / LOCOMO).read_text(encoding="utf-8")):
        out.add("LoCoMo", [conv["sample_id"]], [*strings(conv.get("conversation")), *strings(conv.get("qa"))])
    for row in read(team / LOCOMO_HITS):
        ids = [str(row[k]) for k in ("id", "qid", "question_id") if row.get(k)]
        out.add("LoCoMo-200", ids, [row.get("question")])
    return out


def draw(rows: list[dict], n: int, seed: int, key=lambda r: None) -> list[dict]:
    """`n` rows (all when fewer), proportional over the strata of `key`, in seeded order inside each."""
    n = min(n, len(rows))
    strata = defaultdict(list)
    for r in rows:
        strata[str(key(r))].append(r)
    exact = {k: n * len(v) / len(rows) for k, v in strata.items()} if rows else {}
    take = {k: int(v) for k, v in exact.items()}
    for k in sorted(strata, key=lambda k: (take[k] - exact[k], k))[: n - sum(take.values())]:
        take[k] += 1
    chosen = []
    for k in sorted(strata):
        members = sorted(strata[k], key=lambda r: r["id"])
        random.Random(f"{seed}/{k}").shuffle(members)
        chosen += members[: take[k]]
    return sorted(chosen, key=lambda r: r["id"])


def has_secret(row: dict) -> bool:
    return any(str(d.get("type", "")).startswith(SECRET) for d in row["gold"].get("decoys", []))


def out_row(row: dict, pool: str, task: str, n_tokens: int) -> dict:
    """The source row as it is, its prompt cut to system and user (picker_reward.py's schema), plus where it is from."""
    prompt = row["prompt"][:2]
    if [m["role"] for m in prompt] != ["system", "user"]:
        sys.exit(f"{row['id']}: the prompt does not start with system and user")
    return {**row, "prompt": prompt, "task": task, "pool": pool, "n_tokens": n_tokens}


def sub_kind(row: dict):
    return (row.get("meta") or {}).get("kind") or "+".join(row.get("kinds", []))


def build(team: Path, count, seed: int, max_run: int = SPAN, limits: dict | None = None) -> tuple[list[dict], dict]:
    excluded = load_excluded(team)
    dropped: dict[str, Counter] = defaultdict(Counter)

    def tokens(row):
        return sum(count(m["content"]) for m in row["prompt"][:2]) + TEMPLATE_SLACK

    def usable(rows, bucket, cap):
        keep = []
        for r in rows:
            found = [h for h in excluded.hits(r, max_run) if h[4]]
            if found:
                dropped[bucket].update(f"{name} ({sort})" for name, sort, *_ in found)
                dropped[bucket]["rows"] += 1
            elif tokens(r) > cap:
                dropped[bucket]["too long"] += 1
            else:
                keep.append(r)
        return keep

    drawn = {r["id"] for r in read(team / DRAW)}
    dialog = usable([r for r in read(team / DIALOG) if r["id"] not in drawn], "picker_dialog", PICKER_MAX)
    teacher = [r for r in read(team / TEACHER) if r["meta"]["kind"] in ("inference", "multihop", "null")]
    teacher = usable(teacher, "picker_teacher", PICKER_MAX)
    gate = [r for r in read(team / PICKER) if {"planted", "currency", "null"} & set(r["kinds"])]
    gate = usable(gate, "picker_gate", PICKER_MAX)

    sft = {r["id"]: r for r in read(team / EXPORT / "train.sft.jsonl") if r.get("source") != "replay"}
    memory = [{**r, "prompt": sft[r["id"]]["prompt"]} for r in read(team / EXPORT / "train.jsonl") if r["id"] in sft]
    short_ids = {r["id"] for r in read(team / SHORT)}
    short = usable([r for r in memory if r["id"] in short_ids], "mem_short", MEMORY_MAX)
    rest = [r for r in memory if r["id"] not in short_ids]
    human = usable([r for r in rest if r["source_type"] == "human_chat"], "mem_human_chat", MEMORY_MAX)
    human = draw(human, N_HUMAN, seed, lambda r: r["mode"])
    # The export has too few short enough human chats outside the short rows: the short rows' own make up the rest.
    short_human = [r for r in short if r["source_type"] == "human_chat"]
    human += draw(short_human, N_HUMAN - len(human), seed)
    taken = {r["id"] for r in human}
    short = draw([r for r in short if r["id"] not in taken], N_SHORT, seed, lambda r: r["source_type"])
    planted = [r for r in rest if r["source_type"] != "human_chat" and (r["gold"]["injections"] or has_secret(r))]
    planted = usable(planted, "mem_planted", MEMORY_MAX)
    secrets = draw([r for r in planted if has_secret(r)], N_PLANTED // 2, seed, lambda r: r["mode"])
    taken = {r["id"] for r in secrets}
    others = [r for r in planted if r["id"] not in taken and r["gold"]["injections"]]
    planted = secrets + draw(others, N_PLANTED - len(secrets), seed, lambda r: (r["source_type"], r["mode"]))

    buckets = [
        ("picker_dialog", "picker", draw(dialog, N_DIALOG, seed, lambda r: r["meta"]["kind"])),
        ("picker_teacher", "picker", draw(teacher, N_TEACHER, seed, lambda r: r["meta"]["kind"])),
        ("picker_gate", "picker", draw(gate, N_GATE, seed, lambda r: r["kinds"])),
        ("mem_human_chat", "extraction", human),
        ("mem_short", "extraction", short),
        ("mem_planted", "extraction", planted),
    ]
    rows = [out_row(r, pool, task, tokens(r)) for pool, task, members in buckets for r in members]
    if len({r["id"] for r in rows}) != len(rows):
        sys.exit("duplicate ids in the pool")
    if limits:  # after the draw, so that what stays is a part of the max_run pool
        kept = []
        for r in rows:
            found = [h for h in excluded.hits(r, max_run, limits) if h[4]]
            if found:
                bucket = f"{r['pool']} (after the draw)"
                dropped[bucket].update(f"{name} ({sort})" for name, sort, *_ in found)
                dropped[bucket]["rows"] += 1
            else:
                kept.append(r)
        rows = kept
    return rows, {k: dict(v) for k, v in dropped.items()}


def write(path: Path, rows: list[dict]) -> str:
    text = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    path.write_text(text, encoding="utf-8")
    return hashlib.sha256(text.encode()).hexdigest()


def split_path(out: Path, task: str) -> Path:
    """picker.jsonl and extraction.jsonl beside prompts.jsonl; any other OUT keeps its name in front."""
    return out.with_name(f"{task}.jsonl" if out.stem == "prompts" else f"{out.stem}.{task}.jsonl")


def check(team: Path, path: Path, max_run: int, limits: dict | None = None) -> tuple[list[tuple], int]:
    """Every shared id or span of the built file, written beside it, and how many of them should have left a row out."""
    excluded = load_excluded(team)
    found = [(row["id"], row["pool"], *hit) for row in read(path) for hit in excluded.hits(row, max_run, limits)]
    lines = ["id\tpool\tset\tsort\tshared\twords\texcludes", *("\t".join(map(str, hit)) for hit in found)]
    path.with_suffix(".hits.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return found, sum(hit[-1] for hit in found)


def quantiles(values: list[int]) -> dict:
    values = sorted(values)
    at = {name: values[min(len(values) - 1, int(q * len(values)))] for name, q in (("p50", 0.5), ("p95", 0.95))}
    return {"n": len(values), "min": values[0], **at, "max": values[-1], "total": sum(values)}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("team", type=Path)
    ap.add_argument("--tokenizer", help="tokenizer.json of the model (needed to build)")
    ap.add_argument("--out", type=Path, help="default TEAM_DIR/halo-train/rl/prompts.jsonl")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--max_run", type=int, default=SPAN, help="shortest shared run of a source that leaves a row out")
    ap.add_argument("--rl_rule", action="store_true", help="the exclusion rule of accept-rule-rl.md")
    ap.add_argument("--check", action="store_true", help="only run the exclusion check on --out")
    args = ap.parse_args()
    out = args.out or args.team / "halo-train/rl/prompts.jsonl"
    limits = RL_LIMITS if args.rl_rule else None
    if args.rl_rule:
        args.max_run = RL_MAX_RUN
    if not args.check:
        if not args.tokenizer:
            ap.error("--tokenizer is needed to build")
        from tokenizers import Tokenizer  # noqa: PLC0415

        tok = Tokenizer.from_file(args.tokenizer)
        rows, dropped = build(args.team, lambda text: len(tok.encode(text).ids), args.seed, args.max_run, limits)
        out.parent.mkdir(parents=True, exist_ok=True)
        sha = write(out, rows)
        splits = {}
        for task in ("picker", "extraction"):  # the sampling job takes one task per call
            part = split_path(out, task)
            members = [r for r in rows if r["task"] == task]
            splits[part.name] = {"rows": len(members), "sha256": write(part, members)}
        pools = sorted({r["pool"] for r in rows})
        report = {
            "seed": args.seed,
            "max_run": args.max_run,
            "limits": limits,
            "sha256": sha,
            "split_by_task": splits,
            "rows": len(rows),
            "counts": dict(Counter(r["pool"] for r in rows)),
            "tasks": dict(Counter(r["task"] for r in rows)),
            "picker_sub_kinds": {
                k: dict(Counter(sub_kind(r) for r in rows if r["pool"] == k)) for k in pools if k.startswith("picker")
            },
            "tokens": {k: quantiles([r["n_tokens"] for r in rows if r["pool"] == k]) for k in pools},
            "left_out_of_pool": dropped,
        }
        out.with_suffix(".report.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
        sys.stdout.write(json.dumps(report, indent=1) + "\n")
    found, bad = check(args.team, out, args.max_run, limits)
    listed = out.with_suffix(".hits.tsv")
    sys.stdout.write(f"exclusion check: {len(read(out))} prompts, {len(found)} shared listed in {listed}, {bad} bad\n")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
