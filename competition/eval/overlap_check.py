"""Exact N-word overlap checker between training JSONL files and LongMemEval_S / LoCoMo benchmarks.

Normalises case and whitespace only. Uses Pigeonhole-exact K-word anchor filtering plus full word-level
verification so memory stays small even on full LongMemEval_S (31.7M unique session words) with zero false
negatives and zero false positives.

    python3 competition/eval/overlap_check.py --lme LONGMEMEVAL.json --locomo LOCOMO10.json \
        --train SRC1.jsonl [--train SRC2.jsonl ...] [--exclude KEY=VAL] [--out REPORT.json]
"""

import argparse
import hashlib
import json
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

DEFAULT_LME_N = 20
DEFAULT_LOCOMO_N = 12

_MASK64 = (1 << 64) - 1
_BASE = 1315423911
_BIT_BITS = 28
_BIT_MASK = (1 << _BIT_BITS) - 1


@dataclass(frozen=True)
class BenchUnit:
    """One deduplicated benchmark text unit linked to one or more (qid, field) pairs."""

    unit_id: int
    text: str
    links: tuple[tuple[str, str], ...]  # ((qid, field), ...)


def normalize_words(text: str) -> list[str]:
    """Normalise case and whitespace only, returning whitespace-separated words."""
    return text.lower().split()


def _word_hash64(word: str) -> int:
    return int.from_bytes(hashlib.blake2b(word.encode("utf-8"), digest_size=8).digest(), "little")


def _anchor_params(n: int) -> tuple[int, int]:
    """Return (K, stride) with stride + K - 1 == n so every n-word run contains a strided K-word anchor."""
    if n < 1:
        raise ValueError(f"N must be >= 1, got {n}")
    k = (n // 2) + 1
    stride = n - k + 1
    return k, stride


def _rolling_hashes(words: list[str] | tuple[str, ...], k: int, word_cache: dict[str, int]) -> list[int]:
    """64-bit polynomial rolling hash for every K-word window in ``words``."""
    m = len(words)
    if m < k:
        return []
    wh = [word_cache.setdefault(w, _word_hash64(w)) for w in words]
    pow_k = pow(_BASE, k, 1 << 64)
    h = 0
    for i in range(k):
        h = (h * _BASE + wh[i]) & _MASK64
    out = [h]
    for i in range(k, m):
        h = ((h * _BASE) - (wh[i - k] * pow_k) + wh[i]) & _MASK64
        out.append(h)
    return out


def _bit_positions(h: int) -> tuple[int, int]:
    b1 = h & _BIT_MASK
    b2 = ((h >> 28) ^ (h >> 48)) & _BIT_MASK
    return b1, b2


def _set_bloom(b1: bytearray, b2: bytearray, h: int) -> None:
    p1, p2 = _bit_positions(h)
    b1[p1 >> 3] |= 1 << (p1 & 7)
    b2[p2 >> 3] |= 1 << (p2 & 7)


def _in_bloom(b1: bytearray, b2: bytearray, h: int) -> bool:
    p1, p2 = _bit_positions(h)
    return bool((b1[p1 >> 3] & (1 << (p1 & 7))) and (b2[p2 >> 3] & (1 << (p2 & 7))))


def extract_row_texts(row: dict) -> list[str]:
    """Extract all text segments from a training JSONL row (chat messages, raw content, hits, etc.)."""
    texts: list[str] = []
    for key in ("prompt", "messages"):
        msgs = row.get(key)
        if isinstance(msgs, list):
            for msg in msgs:
                if isinstance(msg, dict):
                    content = msg.get("content")
                    if isinstance(content, str) and content:
                        texts.append(content)
                    elif isinstance(content, list):
                        for part in content:
                            if isinstance(part, dict) and isinstance(part.get("text"), str):
                                texts.append(part["text"])
                            elif isinstance(part, str):
                                texts.append(part)
    for key in ("content", "input", "text", "question", "answer", "user", "system"):
        val = row.get(key)
        if isinstance(val, str) and val:
            texts.append(val)
    hits = row.get("hits")
    if isinstance(hits, list):
        for hit in hits:
            if isinstance(hit, dict) and isinstance(hit.get("text"), str) and hit["text"]:
                texts.append(hit["text"])
    return texts


def _row_id(row: dict, idx: int) -> str:
    for key in ("id", "qid", "question_id", "trace_id"):
        val = row.get(key)
        if isinstance(val, str) and val:
            return val
    return f"row-{idx}"


def load_lme_units(path: Path) -> tuple[list[str], list[BenchUnit]]:
    """Load all LongMemEval_S questions into deduplicated BenchUnits (question, answer, evidence, haystack)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    all_qids: list[str] = []
    session_texts: dict[str, str] = {}
    session_links: dict[str, list[tuple[str, str]]] = defaultdict(list)
    units: list[BenchUnit] = []

    for row in data:
        qid = f"lme:{row['question_id']}"
        all_qids.append(qid)
        q_text = str(row.get("question", ""))
        if q_text.strip():
            units.append(BenchUnit(len(units), q_text, ((qid, "question"),)))
        a_text = str(row.get("answer", ""))
        if a_text.strip():
            units.append(BenchUnit(len(units), a_text, ((qid, "answer"),)))
        ans_sids = set(row.get("answer_session_ids") or [])
        for sid, sess in zip(row.get("haystack_session_ids") or [], row.get("haystack_sessions") or [], strict=True):
            if sid not in session_texts:
                session_texts[sid] = " ".join(str(turn.get("content", "")) for turn in sess if isinstance(turn, dict))
            field = "evidence" if sid in ans_sids else "haystack"
            session_links[sid].append((qid, field))

    for sid, text in session_texts.items():
        if text.strip():
            units.append(BenchUnit(len(units), text, tuple(session_links[sid])))
    return all_qids, units


def load_locomo_units(path: Path) -> tuple[list[str], list[BenchUnit]]:
    """Load all LoCoMo conversations and QA pairs into deduplicated BenchUnits."""
    convs = json.loads(path.read_text(encoding="utf-8"))
    all_qids: list[str] = []
    units: list[BenchUnit] = []

    for conv in convs:
        unit_name = conv["sample_id"]
        conv_body = conv.get("conversation") or {}
        dia_texts: dict[str, str] = {}
        sess_keys = sorted(
            (k for k in conv_body if k.startswith("session_") and not k.endswith("_date_time")),
            key=lambda k: int(k.split("_")[1]),
        )
        sess_texts: list[str] = []
        for sk in sess_keys:
            turns = conv_body.get(sk)
            if not isinstance(turns, list):
                continue
            turn_parts: list[str] = []
            for turn in turns:
                if not isinstance(turn, dict):
                    continue
                text = str(turn.get("text", ""))
                caption = str(turn.get("blip_caption", ""))
                combined = f"{text} {caption}".strip() if caption else text
                if "dia_id" in turn:
                    dia_texts[str(turn["dia_id"])] = combined
                if combined:
                    turn_parts.append(combined)
            if turn_parts:
                sess_texts.append(" ".join(turn_parts))

        conv_qids: list[str] = []
        for idx, qa in enumerate(conv.get("qa") or []):
            qid = f"{unit_name}:q{idx:03d}"
            all_qids.append(qid)
            conv_qids.append(qid)
            q_text = str(qa.get("question", ""))
            if q_text.strip():
                units.append(BenchUnit(len(units), q_text, ((qid, "question"),)))
            for ans_key in ("answer", "adversarial_answer"):
                if qa.get(ans_key) not in (None, ""):
                    a_text = str(qa[ans_key])
                    if a_text.strip():
                        units.append(BenchUnit(len(units), a_text, ((qid, "answer"),)))
            ev_parts = [dia_texts[eid] for eid in (qa.get("evidence") or []) if eid in dia_texts]
            if ev_parts:
                e_text = " ".join(ev_parts)
                if e_text.strip():
                    units.append(BenchUnit(len(units), e_text, ((qid, "evidence"),)))

        if conv_qids and sess_texts:
            haystack_links = tuple((qid, "haystack") for qid in conv_qids)
            for s_text in sess_texts:
                if s_text.strip():
                    units.append(BenchUnit(len(units), s_text, haystack_links))

    return all_qids, units


def _parse_excludes(raw: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for item in raw:
        if "=" not in item:
            raise ValueError(f"--exclude expects KEY=VAL, got {item!r}")
        k, v = item.split("=", 1)
        out.append((k, v))
    return out


def _is_excluded(row: dict, excludes: list[tuple[str, str]]) -> bool:
    return any(str(row.get(k, "")) == v for k, v in excludes)


def _longest_match_from_anchor(
    train_words: list[str],
    t_pos: int,
    bench_words: list[str],
    b_pos: int,
    k: int,
) -> tuple[int, int]:
    """Assuming bench_words[b_pos:b_pos+k] == train_words[t_pos:t_pos+k], expand left & right to full match."""
    left = 0
    while t_pos - left > 0 and b_pos - left > 0 and train_words[t_pos - left - 1] == bench_words[b_pos - left - 1]:
        left += 1
    right = k
    t_len, b_len = len(train_words), len(bench_words)
    while t_pos + right < t_len and b_pos + right < b_len and train_words[t_pos + right] == bench_words[b_pos + right]:
        right += 1
    return t_pos - left, left + right


def check_overlap(
    train_specs: list[tuple[str, Path, list[tuple[str, str]]]],
    all_qids: list[str],
    units: list[BenchUnit],
    n: int,
) -> dict[str, object]:
    """Find every benchmark question sharing a contiguous run of >= N normalised words with any training row."""
    k, stride = _anchor_params(n)
    word_cache: dict[str, int] = {}

    # Pass 1: Bloom-index strided K-word anchors across all benchmark units of length >= N.
    b1 = bytearray(1 << (_BIT_BITS - 3))
    b2 = bytearray(1 << (_BIT_BITS - 3))
    indexed_anchors = 0
    for unit in units:
        u_words = normalize_words(unit.text)
        if len(u_words) < n:
            continue
        hashes = _rolling_hashes(u_words, k, word_cache)
        for pos in range(0, len(hashes), stride):
            _set_bloom(b1, b2, hashes[pos])
            indexed_anchors += 1

    # Pass 2: Stream training files line by line, keeping only candidate anchor hashes that pass the Bloom filter.
    # For each candidate hash we store at most a compact set of (source_label, row_id, seg_words, pos) records.
    cand_hits: dict[int, list[tuple[str, str, list[str], int]]] = defaultdict(list)
    source_stats: dict[str, dict[str, int]] = {}
    for label, path, excludes in train_specs:
        rows_read = 0
        rows_excluded = 0
        with path.open("r", encoding="utf-8") as fh:
            for idx, line in enumerate(fh):
                if not line.strip():
                    continue
                row = json.loads(line)
                if _is_excluded(row, excludes):
                    rows_excluded += 1
                    continue
                rows_read += 1
                rid = _row_id(row, idx)
                for seg in extract_row_texts(row):
                    w = normalize_words(seg)
                    if len(w) < n:
                        continue
                    hashes = _rolling_hashes(w, k, word_cache)
                    matched_positions = [pos for pos, h in enumerate(hashes) if _in_bloom(b1, b2, h)]
                    if matched_positions:
                        for pos in matched_positions:
                            lo = max(0, pos - n)
                            hi = min(len(w), pos + n + k)
                            cand_hits[hashes[pos]].append((label, rid, w[lo:hi], pos - lo))
        source_stats[label] = {
            "path": str(path),
            "rows_checked": rows_read,
            "rows_excluded": rows_excluded,
        }

    # Free Bloom arrays before Pass 3 exact verification.
    del b1, b2

    touched_fields: dict[str, set[str]] = defaultdict(set)
    touched_sources: dict[str, set[str]] = defaultdict(set)
    examples: dict[str, dict[str, object]] = {}

    if cand_hits:
        cand_hash_set = set(cand_hits)
        for unit in units:
            u_words = normalize_words(unit.text)
            if len(u_words) < n:
                continue
            hashes = _rolling_hashes(u_words, k, word_cache)
            for b_pos in range(0, len(hashes), stride):
                h = hashes[b_pos]
                if h not in cand_hash_set:
                    continue
                anchor_slice = u_words[b_pos : b_pos + k]
                for label, rid, t_words, t_pos in cand_hits[h]:
                    if t_words[t_pos : t_pos + k] != anchor_slice:
                        continue
                    start, match_len = _longest_match_from_anchor(t_words, t_pos, u_words, b_pos, k)
                    if match_len < n:
                        continue
                    snippet = " ".join(t_words[start : start + n])
                    for qid, field in unit.links:
                        touched_fields[qid].add(field)
                        touched_sources[qid].add(label)
                        if qid not in examples or match_len > examples[qid]["match_words"]:
                            examples[qid] = {
                                "source": label,
                                "row_id": rid,
                                "field": field,
                                "match_words": match_len,
                                "snippet": snippet,
                            }

    touched_qids = sorted(touched_fields)
    by_field: dict[str, int] = defaultdict(int)
    by_source: dict[str, int] = defaultdict(int)
    for qid in touched_qids:
        for field in touched_fields[qid]:
            by_field[field] += 1
        for src in touched_sources[qid]:
            by_source[src] += 1

    return {
        "n_words": n,
        "anchor_k": k,
        "anchor_stride": stride,
        "indexed_anchors": indexed_anchors,
        "total_questions": len(all_qids),
        "touched_count": len(touched_qids),
        "clean_count": len(all_qids) - len(touched_qids),
        "touched_by_field": dict(sorted(by_field.items())),
        "touched_by_source": dict(sorted(by_source.items())),
        "sources": source_stats,
        "touched_qids": touched_qids,
        "examples": {qid: examples[qid] for qid in touched_qids},
    }


def _parse_train_arg(spec: str, global_excludes: list[tuple[str, str]]) -> tuple[str, Path, list[tuple[str, str]]]:
    """Parse '[LABEL:]PATH[:exclude_key=val,...]' or plain 'PATH'."""
    excludes = list(global_excludes)
    if "::" in spec:
        label, rest = spec.split("::", 1)
    else:
        label, rest = "", spec
    if "?" in rest:
        path_str, filt = rest.split("?", 1)
        excludes.extend(_parse_excludes([x for x in filt.split("&") if x]))
    else:
        path_str = rest
    path = Path(path_str)
    return label or path.name, path, excludes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check N-word overlap between training JSONLs and benchmarks.")
    parser.add_argument(
        "--train",
        action="append",
        required=True,
        help="Training JSONL spec: PATH or LABEL::PATH or LABEL::PATH?key=val (exclude rows matching key=val)",
    )
    parser.add_argument("--exclude", action="append", default=[], help="Global row exclusion KEY=VAL")
    parser.add_argument("--lme", type=Path, default=None, help="LongMemEval_S JSON file")
    parser.add_argument("--locomo", type=Path, default=None, help="LoCoMo JSON file")
    parser.add_argument("--lme-n", type=int, default=DEFAULT_LME_N)
    parser.add_argument("--locomo-n", type=int, default=DEFAULT_LOCOMO_N)
    parser.add_argument("--out", type=Path, default=None, help="Optional JSON report path")
    args = parser.parse_args(argv)

    if args.lme is None and args.locomo is None:
        parser.error("provide at least one of --lme or --locomo")

    global_excludes = _parse_excludes(args.exclude)
    train_specs = [_parse_train_arg(s, global_excludes) for s in args.train]
    for _, p, _ in train_specs:
        if not p.is_file():
            raise SystemExit(f"training file not found: {p}")

    report: dict[str, object] = {}
    if args.lme is not None:
        qids, units = load_lme_units(args.lme)
        report["longmemeval_s"] = check_overlap(train_specs, qids, units, args.lme_n)
    if args.locomo is not None:
        qids, units = load_locomo_units(args.locomo)
        report["locomo"] = check_overlap(train_specs, qids, units, args.locomo_n)

    text = json.dumps(report, indent=2) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")

    summary = {
        bench: {
            "n_words": res["n_words"],
            "total_questions": res["total_questions"],
            "touched_count": res["touched_count"],
            "clean_count": res["clean_count"],
            "touched_by_field": res["touched_by_field"],
            "touched_by_source": res["touched_by_source"],
            "touched_qids": res["touched_qids"],
        }
        for bench, res in report.items()
    }
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
