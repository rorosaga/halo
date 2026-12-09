"""Mix candidate F's SFT (accept-rule-realwork.md, note of 9 Dec): E1 continued on agent-heavy Stage 1 rows,
abstention rows and a replay of E1's own mix, seeded, so the same inputs give the same files.

Sources:
- agent: Stage 1 rows of synthetic agent-heavy Claude Code sessions (gen.attrib_rows), each passing its gold check.
- abstain: from the Ask rows (gen.ask_teacher / ask_script output, v2), the final step of every null trace whose
  answer is a refusal in plain words (REFUSAL below) and holds no digit; one row per trace.
- replay: rows of E1's mix (mix-full-v2/train.jsonl) drawn by source, --replay_ask / --replay_picker / --replay_sleep
  rows; a weight-2 copy (#w2) is never drawn and no row is drawn twice.

Checks, counted in mix.json: every agent row's conversation id and every 12-word run of its transcript against the
attribution dev check (attrib-dev.jsonl) and Sleep-dev (sleep-dev.rendered.jsonl): a row sharing an id or any 12-word
run is dropped. Rows over --max_length tokens (rendered by the chat template) and rows with [INST]/[/INST] out of place
are dropped. A seeded --eval_share of each source, by group, is held out for the eval loss.

usage (from the repository root):
  uv run --no-project --with "transformers~=5.24.0" --with jinja2 --with tokenizers --with datasets==5.0.1 \\
    python competition/train/sft_attrib_mix.py OUT --agent ROWS --ask ASK_ROWS --replay MIX_TRAIN \\
      --attrib_dev ATTRIB_DEV --sleep_dev SLEEP_DEV --tokenizer tokenizer.json \\
      --chat_template competition/train/configs/ministral3-train.jinja [--dataset DIR]
"""

import argparse
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sft_realwork_mix import _messages, ask_row, counter, read, sha12, write  # noqa: E402

NGRAM = 12
REFUSAL = re.compile(
    r"\b(?:not mentioned|no mention|never mentioned|nothing (?:in|on|about|that)|holds nothing|has nothing|no record|"
    r"(?:could ?n[o']t|can ?n[o']t|cannot|did ?n[o']t) (?:find|answer|see|tell)|does ?n[o']t (?:say|mention|record)|"
    r"not (?:in|recorded|stated|said)|no conversation|(?:does|did) ?n[o']t (?:have|hold|show)|"
    r"did not mention|nothing (?:stored|I found)|none of it)\b",
    re.I,
)


def words(text: str) -> list[str]:
    return re.findall(r"\w+", text.casefold())


def ngrams(text: str, n: int = NGRAM) -> set[tuple]:
    w = words(text)
    return {tuple(w[i : i + n]) for i in range(len(w) - n + 1)}


def transcript(row: dict) -> str:
    """The user message of a Stage 1 row (notes and transcript)."""
    return next(m["content"] for m in row["messages"] if m["role"] == "user")


def agent_row(r: dict) -> dict:
    return {
        "id": f"agent:{r['id']}",
        "source": "agent",
        "family": f"stage1/{r['kind']}",
        "group": f"agent:{r['conv_id']}",
        "prompt": _messages(r["messages"]),
    }


def answer_of(row: dict) -> str | None:
    try:
        ans = json.loads(row["messages"][-1]["content"]).get("answer")
    except (ValueError, AttributeError):
        return None
    return ans if isinstance(ans, str) else None


def abstain_rows(ask_rows: list[dict]) -> tuple[list[dict], Counter]:
    """The final step of each null trace whose answer is a plain-words refusal with no digit."""
    last: dict[str, dict] = {}
    for r in ask_rows:
        if r.get("null") and (r["trace_id"] not in last or r["step"] > last[r["trace_id"]]["step"]):
            last[r["trace_id"]] = r
    why = Counter()
    out = []
    for tid in sorted(last):
        r = last[tid]
        ans = answer_of(r)
        if ans is None:
            why["no_answer_field"] += 1
        elif not REFUSAL.search(ans):
            why["not_plain_refusal"] += 1
        elif re.search(r"\d", ans):
            why["has_digit"] += 1
        else:
            row = ask_row(r)
            out.append({**row, "id": row["id"].replace("ask:", "abstain:", 1), "source": "abstain"})
            why["kept"] += 1
    return out, why


def draw(rows: list[dict], n: int, rng: random.Random) -> list[dict]:
    rows = sorted(rows, key=lambda r: r["id"])
    return rng.sample(rows, min(n, len(rows)))


def hold_out(rows: list[dict], share: float, rng: random.Random) -> tuple[list[dict], list[dict]]:
    groups = sorted({r.get("group", r["id"]) for r in rows})
    rng.shuffle(groups)
    held = set(groups[: round(share * len(groups))])
    return [r for r in rows if r.get("group", r["id"]) not in held], [
        r for r in rows if r.get("group", r["id"]) in held
    ]


def build(args) -> dict:
    rng = random.Random(args.seed)
    report: dict = {"seed": args.seed, "inputs_sha256_12": {}}
    for k in ("agent", "ask", "replay", "attrib_dev", "sleep_dev"):
        report["inputs_sha256_12"][k] = sha12(getattr(args, k))

    # agent rows, with the dev overlap checks
    dev_ids, dev_grams = set(), set()
    for s in read(args.attrib_dev):
        dev_ids.add(s["id"])
        dev_grams |= ngrams(s["text"])
    sleep_grams = set()
    for c in read(args.sleep_dev):
        dev_ids.add(c["id"])
        sleep_grams |= ngrams(c["text"])
    agent, overlap = [], Counter()
    for r in read(args.agent):
        g = ngrams(transcript(r))
        if r["conv_id"] in dev_ids:
            overlap["id_in_dev"] += 1
        elif g & dev_grams:
            overlap["12gram_in_attrib_dev"] += 1
        elif g & sleep_grams:
            overlap["12gram_in_sleep_dev"] += 1
        else:
            agent.append(agent_row(r))
            overlap["clean"] += 1
    report["agent_overlap"] = dict(sorted(overlap.items()))

    # abstention rows
    abstain, why = abstain_rows(read(args.ask))
    abstain = draw(abstain, args.abstain_n, rng) if args.abstain_n else abstain
    report["abstain"] = dict(sorted(why.items()))

    # replay of E1's mix
    pool: dict[str, list[dict]] = {}
    for r in read(args.replay):
        if not r["id"].endswith("#w2"):
            pool.setdefault(r["source"], []).append({**r, "group": r["id"]})
    taken = {r["id"].replace("abstain:", "ask:", 1) for r in abstain}
    replay = []
    for src, n in (("ask", args.replay_ask), ("replay", args.replay_picker), ("sleep", args.replay_sleep)):
        got = draw([r for r in pool.get(src, []) if r["id"] not in taken], n, rng)
        replay += [{**r, "source": f"replay-{src}"} for r in got]
    report["replay_drawn"] = dict(sorted(Counter(r["source"] for r in replay).items()))

    rows = agent + abstain + replay
    drops = Counter()
    if args.tokenizer:
        count, _, _ = counter(args.tokenizer, args.chat_template)
        kept = []
        for r in rows:
            n, t, fault = count(r)
            if fault:
                drops[f"marker:{r['source']}"] += 1
            elif n > args.max_length:
                drops[f"over_max_length:{r['source']}"] += 1
            else:
                kept.append({**r, "n_tokens": n, "n_target": t})
        rows = kept
    report["dropped"] = dict(sorted(drops.items()))

    train, held = [], []
    for src in sorted({r["source"] for r in rows}):
        tr, ev = hold_out([r for r in rows if r["source"] == src], args.eval_share, rng)
        train += tr
        held += ev
    rng.shuffle(train)

    def public(r):
        return {k: r[k] for k in ("id", "source", "family", "prompt")}

    def tally(split):
        t: dict[str, dict] = {}
        for r in split:
            s = t.setdefault(r["source"], {"rows": 0, "tokens": 0, "target_tokens": 0})
            s["rows"] += 1
            s["tokens"] += r.get("n_tokens", 0)
            s["target_tokens"] += r.get("n_target", 0)
        return dict(sorted(t.items()))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    report["sha256_12"] = {
        "train.jsonl": write(out / "train.jsonl", [public(r) for r in train]),
        "eval.jsonl": write(out / "eval.jsonl", [public(r) for r in held]),
    }
    report.update(
        train=tally(train),
        eval=tally(held),
        train_rows=len(train),
        eval_rows=len(held),
        train_tokens=sum(r.get("n_tokens", 0) for r in train),
        max_length=args.max_length if args.tokenizer else None,
        families=dict(sorted(Counter(r["family"] for r in train).items())),
    )
    if args.dataset:
        from datasets import Dataset, DatasetDict  # noqa: PLC0415

        tr = Dataset.from_list([public(r) for r in train])
        ev = Dataset.from_list([public(r) for r in held], features=tr.features)
        DatasetDict({"train": tr, "test": ev}).save_to_disk(args.dataset)
        report["dataset"] = str(args.dataset)
    (out / "mix.json").write_text(json.dumps(report, indent=1) + "\n", encoding="utf-8")
    return report


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out")
    ap.add_argument("--agent", required=True)
    ap.add_argument("--ask", required=True)
    ap.add_argument("--replay", required=True)
    ap.add_argument("--attrib_dev", required=True)
    ap.add_argument("--sleep_dev", required=True)
    ap.add_argument("--abstain_n", type=int, default=0, help="0 keeps every eligible abstention row")
    ap.add_argument("--replay_ask", type=int, default=1500)
    ap.add_argument("--replay_picker", type=int, default=500)
    ap.add_argument("--replay_sleep", type=int, default=350)
    ap.add_argument("--eval_share", type=float, default=0.02)
    ap.add_argument("--max_length", type=int, default=16384)
    ap.add_argument("--tokenizer")
    ap.add_argument("--chat_template")
    ap.add_argument("--dataset")
    ap.add_argument("--seed", type=int, default=0)
    report = build(ap.parse_args())
    keys = ("agent_overlap", "abstain", "replay_drawn", "dropped", "train", "train_rows", "train_tokens")
    sys.stdout.write(json.dumps({k: report[k] for k in keys}, indent=1) + "\n")


if __name__ == "__main__":
    main()
