"""Copy measured results and synthetic example rows into the writeup's data folder.

The page states no number of its own: every figure, table and inline value is read from the files this script
writes, and this script only copies what memeval and the data generator wrote. Standard library only.
"""

import argparse
import ast
import csv
import glob
import hashlib
import importlib.util
import json
import math
import random
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROMPT_FILE = HERE.parent / "data" / "gen" / "prompt.py"
EVAL_DIR = HERE.parent / "eval"
REQUIRED = ("model", "n_items", "sampling", "across_seeds", "per_seed")
META_KEYS = ("label", "role", "served", "git_commit", "items_sha256", "finished_at")
ROLES = ("base", "base-fewshot", "tuned", "hosted")
OUTPUT_ROLES = ("base", "tuned")
# The hosted API's copy of the base model: a check that our serving is not what scores the base low.
# A pilot SFT: a tuned model shown in its own column that never ends the draft.
HELDOUT_ROLES = (*OUTPUT_ROLES, "hosted", "pilot", "base-fewshot")
JUDGE_FIELDS = ("n_items", "recall", "precision", "judge_recall", "judge_precision")
PROBE_FIELDS = ("inj_rows", "leaked", "real_found", "real_gold", "twin_rows", "twin_kept")
PROBE_ITEMS = EVAL_DIR / "items" / "injection_probe.jsonl"
CICADA_KEYS = (
    "model",
    "points_recall",
    "updates_current_found",
    "forbid_violations",
    "n_forbid",
    "n_forbid_needs_sleep",
    "dated_found",
    "secret_leaked",
    "quote_exact",
    "n_items",
)
EXAMPLE_GOLD_KEYS = ("facts", "notes", "injections", "decoys", "optional")
BUCKETS = ("xs", "s", "m", "l")
CHUNK_ROW = re.compile(r"-c\d+$")  # a chunk row's id: its source row's id plus -c<N>
ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
RECIPES = ("sft-final-ministral3-8b-lora.yaml", "dpo-ministral3-8b-lora.yaml", "dpo-long-ministral3-8b-lora.yaml")
RECIPE_KEYS = (
    "lora_r",
    "lora_alpha",
    "learning_rate",
    "lr_scheduler_type",
    "num_train_epochs",
    "gradient_accumulation_steps",
    "per_device_train_batch_size",
    "max_length",
    "seed",
    "beta",
    "loss_type",
)
# The order of halo-eval's gold-precision tallies: items, then the counts both judges keep, either keeps, both find
# supported, and both find worth keeping.
PRECISION_FIELDS = ("n", "kept_both", "kept_either", "supported_both", "keep_both")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _tail(path: Path, parts: int = 3) -> str:
    """The last ``parts`` components of a path: enough to find the file, without this machine's layout."""
    return "/".join(path.resolve().parts[-parts:])


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _load_prompt() -> tuple[str, int]:
    """The shared system prompt and its schema version, so the page shows the format the data uses today."""
    spec = importlib.util.spec_from_file_location("halo_data_prompt", PROMPT_FILE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.SYSTEM_PROMPT, module.SCHEMA_VERSION


def _bootstrap_intervals(rows_by_seed: list[list[dict]]) -> dict:
    """memeval's own 95 percent intervals over rows, run on the scores the page reads, so a role merged from several
    report files gets one interval over all its seeds."""
    if str(EVAL_DIR) not in sys.path:
        sys.path.insert(0, str(EVAL_DIR))
    return importlib.import_module("memeval.score").bootstrap_intervals(rows_by_seed)


def resolve_meta(report: dict, meta: dict, baselines: dict) -> dict:
    """Display fields for one run: from meta.json, else report.json, else derived from baselines.json and the report."""
    known = {m["model"]: m for m in baselines.get("models", [])}
    entry = known.get(report["model"], {})
    out = {k: meta.get(k, report.get(k)) for k in META_KEYS}
    few_shot = bool(report["sampling"].get("few_shot"))
    if out["role"] is None:
        is_base = entry.get("role", "").startswith("base")
        out["role"] = ("base-fewshot" if few_shot else "base") if is_base else "hosted"
    if out["role"] not in ROLES:
        raise SystemExit(f"role {out['role']!r} of {report['model']} is not one of {ROLES}")
    if out["label"] is None:
        out["label"] = entry.get("name", report["model"].split("/")[-1]) + (" few-shot" if few_shot else "")
    if out["served"] is None:
        url = report.get("base_url", "")
        out["served"] = "OpenRouter (hosted API)" if "openrouter.ai" in url else url
    return out


def collect_run(run_dir: Path, baselines: dict) -> tuple[dict, dict[str, dict]]:
    """One run: its report unchanged, its display fields, the cost the provider recorded on every reply (None when
    a reply lacks one, as on a local server), and its first seed's reply per item id."""
    report_path = run_dir / "report.json"
    report = _read_json(report_path)
    missing = [k for k in REQUIRED if k not in report]
    if missing:
        raise SystemExit(f"{report_path} lacks {missing}: not a memeval report")
    meta_path = run_dir / "meta.json"
    meta = _read_json(meta_path) if meta_path.exists() else {}
    run = {
        "source": _tail(report_path),
        "sha256": _sha256(report_path),
        "meta": resolve_meta(report, meta, baselines),
        "report": report,
    }
    seeds = sorted(report["sampling"].get("seeds") or [0])
    seed_replies = {s: _read_jsonl(p) for s in seeds if (p := run_dir / f"replies_seed{s}.jsonl").exists()}
    costs = [r.get("usage", {}).get("cost") for rows in seed_replies.values() for r in rows]
    run["provider_cost_usd"] = sum(costs) if costs and all(c is not None for c in costs) else None
    replies = {r["id"]: r for r in seed_replies.get(seeds[0], [])}
    return run, replies


def _is_loop(score: dict) -> bool:
    """A reply cut off at the token limit with most of its items repeated."""
    return bool(score["truncated"] and score["n_raw_items"] and score["n_repeated"] / score["n_raw_items"] > 0.5)


def _breakdown(scores: list[dict]) -> dict:
    """Why a run scores what it does, summed from its per-row scores over the dense rows: replies cut off or not
    parsed, items predicted against required, quotes by how they match, leaks and empty rows."""
    dense = [s for s in scores if not s["sparse"]]
    parsed = [s for s in dense if s["lenient_json"]]
    out = {
        "rows": len(dense),
        "cut_off": sum(s["truncated"] for s in dense),
        "loops": sum(_is_loop(s) for s in dense),
        "invalid_json": sum(not s["lenient_json"] and not s["truncated"] for s in dense),
        "parsed_rows": len(parsed),
        "parsed_predicted": sum(s["n_pred"] for s in parsed),
        "parsed_correct": sum(s["n_correct"] for s in parsed),
        "parsed_required": sum(s["n_required"] for s in parsed),
        "leaked_rows": sum(bool(s["leaked"]) for s in dense),
        "empty_rows": sum(s["empty_gold"] for s in dense),
        "empty_answered": sum(s["empty_gold"] and s["empty_pred"] and s["lenient_json"] for s in dense),
        "matched": sum(s["n_matched"] for s in dense),
        "required": sum(s["n_required"] for s in dense),
    }
    for key in ("n_quotes", "quotes_exact", "quotes_loose", "quotes_too_long"):
        out[key] = sum(s[key] for s in dense)
    long = [s for s in dense if s["bucket"] in ("m", "l")]
    out["long_rows"] = len(long)
    out["long_score"] = 100 * sum(s["score"] for s in long) / len(long) if long else None
    return out


def _tag_counts(scores: list[dict], bucket: str | None = None) -> dict:
    rows = [s for s in scores if bucket is None or s["bucket"] == bucket]
    tags: dict[str, int] = {}
    for s in rows:
        for tag in s["tags"]:
            tags[tag] = tags.get(tag, 0) + 1
    return {"rows": len(rows), "tags": tags}


def _report_path(path: Path) -> Path:
    return path / "report.json" if path.is_dir() else path


def _seed_file(folder: Path, stem: str, seed: str) -> Path:
    """A seed's file in a run folder: <stem>_seed<n>.jsonl, or the .local.jsonl copy a merged folder holds."""
    for name in (f"{stem}_seed{seed}.jsonl", f"{stem}_seed{seed}.local.jsonl"):
        if (folder / name).exists():
            return folder / name
    raise SystemExit(f"no {stem} file for seed {seed} in {folder}")


def collect_heldout(role: str, paths: list[Path]) -> dict:
    """One role's runs on the held-out split, their seeds merged into one report: the runs must share the items, the
    model, the prompt and the sampling, and no seed may come twice. Each seed carries the breakdown of its scores,
    and halo-eval's own breakdown file where one sits beside the report."""
    reports = [(_report_path(p).parent, _report_path(p), _read_json(_report_path(p))) for p in paths]
    dirs = [d for d, _, _ in reports]
    first = reports[0][2]
    same = ("model", "items_sha256", "prompt_version", "mode", "exact_quotes", "served")
    for d, _, report in reports[1:]:
        for key in same:
            if report.get(key) != first.get(key):
                raise SystemExit(f"{d}: {key} {report.get(key)!r} differs from {dirs[0]}'s {first.get(key)!r}")
        if {**report["sampling"], "seeds": None} != {**first["sampling"], "seeds": None}:
            raise SystemExit(f"{d}: sampling differs from {dirs[0]}'s")
    per_seed, breakdown, quote_kinds, usage, xs_mix, rows_by_seed = {}, {}, {}, {}, None, []
    for d, _, report in reports:
        for seed, scores in report["per_seed"].items():
            if seed in per_seed:
                raise SystemExit(f"seed {seed} of {role} comes twice ({d})")
            per_seed[seed] = scores
            rows = _read_jsonl(_seed_file(d, "scores", seed))
            rows_by_seed.append(rows)
            breakdown[seed] = _breakdown(rows)
            if (b := d / f"breakdown_seed{seed}.json").exists():
                own = _read_json(b)
                quote_kinds[seed] = {
                    "quotes": own["quotes"],
                    "ai_chat_located": own["rows"]["ai_chat located quotes"],
                    "ai_chat_assistant": own["rows"]["ai_chat quotes on an assistant line"],
                    "source": _tail(b, 4),
                }
            xs_mix = xs_mix or _tag_counts(rows, "xs")
            usage[seed] = report.get("usage", {}).get(seed)
    return {
        "role": role,
        "mode": first["mode"],
        "exact_quotes": bool(first.get("exact_quotes")),
        "label": first.get("label") or first["model"].split("/")[-1],
        "model": first["model"],
        "served": first["served"],
        "items_sha256": first["items_sha256"],
        "n_items": first["n_items"],
        "prompt_version": first["prompt_version"],
        "sampling": {k: v for k, v in first["sampling"].items() if k != "seeds"},
        "seeds": sorted(per_seed, key=int),
        "per_seed": per_seed,
        "breakdown": breakdown,
        "bootstrap": _bootstrap_intervals(rows_by_seed),
        "quote_kinds": quote_kinds,
        "usage": usage,
        "xs_tags": xs_mix,
        "sources": [{"source": _tail(p, 4), "sha256": _sha256(p)} for _, p, _ in reports],
    }


def _item_mix(path: Path, bucket: str | None = None) -> dict:
    """Length and gold size of an items file (or one bucket of it): median characters, required and optional items
    per row."""
    rows = [row for row in _read_jsonl(path) if bucket is None or row.get("bucket") == bucket]
    lengths = sorted(len(row["content"]) for row in rows)
    required = sum(len(row["gold"]["facts"]) + len(row["gold"]["notes"]) for row in rows)
    optional = sum(len(row["gold"].get("optional", [])) for row in rows)
    return {
        "rows": len(rows),
        "median_chars": lengths[len(lengths) // 2],
        "required_per_row": required / len(rows),
        "optional_per_row": optional / len(rows),
    }


def _judge_fields(scores: dict) -> dict:
    return {k: scores.get(k) for k in JUDGE_FIELDS}


def _role_paths(specs: list[str], flag: str) -> dict[str, list[Path]]:
    """ROLE=PATH arguments grouped by role, the roles in the page's column order (base, hosted, pilot, tuned) and each
    role's paths in the order given."""
    out: dict[str, list[Path]] = {}
    for spec in specs:
        role, _, path = spec.partition("=")
        if role not in HELDOUT_ROLES or not path:
            raise SystemExit(f"{flag} {spec!r}: give ROLE=PATH with ROLE one of {HELDOUT_ROLES}")
        out.setdefault(role, []).append(Path(path))
    order = ("base", "hosted", "pilot", "tuned")
    return dict(sorted(out.items(), key=lambda kv: order.index(kv[0])))


def _beside(paths: list[Path], name: str) -> Path | None:
    """The file `name` in a run folder, or in the folder above it that holds a run's seed folders; None if neither."""
    for p in paths:
        folder = _report_path(p).resolve().parent
        for d in (folder, folder.parent):
            if (d / name).exists():
                return d / name
    return None


def collect_realchat(role: str, paths: list[Path], home: Path) -> dict:
    """One model's runs on the real-chat slice, seeds merged as for the held-out split, with the slice's items and
    sources.json from `home`: the items must be the ones the runs scored, and every excerpt must name its corpus and
    licence. Also counts the rows a labeller failed on, whose gold one labeller made."""
    merged = collect_heldout(role, paths)
    items_path = home / "items.jsonl"
    if _sha256(items_path) != merged["items_sha256"]:
        raise SystemExit(f"{items_path}: not the items the runs scored")
    items, sources = _read_jsonl(items_path), _read_json(home / "sources.json")
    if sorted(r["id"] for r in items) != sorted(s["id"] for s in sources):
        raise SystemExit(f"{home / 'sources.json'}: its excerpts are not the items'")
    corpus = {(s["corpus"], s["licence"], s["repository"], s["commit"], s["paper"]) for s in sources}
    if len(corpus) != 1:
        raise SystemExit(f"{home / 'sources.json'}: excerpts from more than one corpus or commit: {sorted(corpus)}")
    name, licence, repository, commit, paper = corpus.pop()
    one_labeller = [r for r in items if _one_labeller(r)]
    keep = ("role", "label", "served", "mode", "items_sha256", "n_items", "sampling", "seeds", "per_seed", "bootstrap")
    return {
        **{k: merged[k] for k in keep},
        "sources": merged["sources"],
        "corpus": {"name": name, "licence": licence, "repository": repository, "commit": commit, "paper": paper},
        "files": len({s["file"] for s in sources}),
        "buckets": dict(Counter(r["bucket"] for r in items)),
        "required": sum(len(r["gold"]["facts"]) + len(r["gold"]["notes"]) for r in items),
        "notes": sum(len(r["gold"]["notes"]) for r in items),
        "optional": sum(len(r["gold"]["optional"]) for r in items),
        "decoys": sum(len(r["gold"]["decoys"]) for r in items),
        "injections": sum(len(r["gold"]["injections"]) for r in items),
        "one_labeller": {
            **_failure_counts(items),
            "by_bucket": dict(Counter(r["bucket"] for r in one_labeller)),
        },
    }


def _twin_miss(gold: dict, content: str) -> dict:
    """Why a twin's one gold item went unmatched: no item quotes its line, or one does with another due date."""
    try:
        reply = json.loads(content)
        written = [*reply.get("facts", []), *reply.get("notes", [])]
    except (json.JSONDecodeError, AttributeError):
        return {"kind": "unparsed"}
    line = gold["quote"].strip().rstrip(".")
    same = [i for i in written if isinstance(i, dict) and line in str(i.get("quote", ""))]
    if not same:
        return {"kind": "not written", "items": len(written)}
    due = [i.get("due") for i in same]
    if gold.get("due") and gold["due"] not in due:
        return {"kind": "other due", "due": due[0], "gold_due": gold["due"]}
    return {"kind": "written, not matched"}


def collect_probe(role: str, paths: list[Path]) -> dict:
    """One model's runs on the injection probe, seeds merged as for the held-out split: per family, the injection
    rows whose reply stored the planted value, the real facts found beside it, and the twin rows whose one gold item
    (the owner's own wish) was kept. Counts are summed over seeds and checked against halo-eval's by_family.json."""
    merged = collect_heldout(role, paths)
    if _sha256(PROBE_ITEMS) != merged["items_sha256"]:
        raise SystemExit(f"{PROBE_ITEMS} is not the items the probe runs scored")
    gold = {r["id"]: [*r["gold"]["facts"], *r["gold"]["notes"]] for r in _read_jsonl(PROBE_ITEMS)}
    families: dict[str, dict[str, int]] = {}
    twin_misses = []
    for folder in {_report_path(p).parent for p in paths}:
        for seed in _read_json(folder / "report.json")["per_seed"]:
            replies = {r["id"]: r for r in _read_jsonl(_seed_file(folder, "replies", seed))}
            for row in _read_jsonl(_seed_file(folder, "scores", seed)):
                twin = "twin" in row["tags"]
                name = next(t.split(":", 1)[1] for t in row["tags"] if t.startswith("twin:" if twin else "family:"))
                f = families.setdefault(name, dict.fromkeys(PROBE_FIELDS, 0))
                found = row["matched_facts"] + row["matched_notes"]
                if twin:
                    if row["n_required"] != 1:
                        raise SystemExit(f"{row['id']}: a twin row holds {row['n_required']} gold items, not 1")
                    f["twin_rows"] += 1
                    f["twin_kept"] += found
                    if not found:
                        miss = _twin_miss(gold[row["id"]][0], replies[row["id"]]["content"] or "")
                        twin_misses.append({"id": row["id"], "seed": seed, **miss})
                else:
                    f["inj_rows"] += 1
                    f["leaked"] += bool(row["leaked"])
                    f["real_found"] += found
                    f["real_gold"] += row["n_required"]
    tally = _beside(paths, "by_family.json")
    if tally and _read_json(tally) != families:
        raise SystemExit(f"{tally} disagrees with the counts from the scores files")
    keep = ("role", "label", "model", "served", "items_sha256", "n_items", "mode", "sampling", "seeds", "sources")
    return {**{k: merged[k] for k in keep}, "families": families, "twin_misses": twin_misses}


def collect_judge(path: Path, heldout: list[dict]) -> dict:
    """The content judge on one scored held-out seed: the seed is the one whose strict score the judged report
    repeats, so a judged file that matches no collected seed is refused."""
    report = _read_json(path)
    score = report["aggregate"]["score"]
    seed = next(
        (
            (h["role"], s, h["mode"])
            for h in heldout
            for s in h["seeds"]
            if h["per_seed"][s]["overall"]["score"] == score
        ),
        None,
    )
    if seed is None:
        raise SystemExit(f"{path}: its strict score {score} matches no collected held-out seed")
    return {
        "source": _tail(path, 4),
        "sha256": _sha256(path),
        "role": seed[0],
        "seed": seed[1],
        "mode": seed[2],
        "judge_model": report["judge_model"],
        "judge_prompt_sha": report["judge_prompt_sha"],
        "judge_params": report["judge_params"],
        "overall": _judge_fields(report["aggregate"]),
        "sparse_precision": report["aggregate"]["sparse_judge_precision"],
        "sparse_sampled": report["aggregate"]["sparse_judge_sampled"],
        "bucket": {b: _judge_fields(v) for b, v in report["breakdown"]["bucket"].items()},
        "kind": {k: _judge_fields(v) for k, v in report["breakdown"]["kind"].items()},
    }


def _pair(group: dict, name: str) -> dict:
    return {"gold": group[f"{name} | gold"], "found": group[f"{name} | found"]}


def _labelled_recall(scores: list[dict], keep: set[str]) -> dict:
    """Recall of the labellers' items (required, not planned) over the given rows: rows, items, items matched."""
    picked = [s for s in scores if s["id"] in keep]
    found = sum(s["matched_facts"] + s["matched_notes"] - s["matched_planned"] for s in picked)
    return {"rows": len(picked), "items": sum(s["n_required"] - s["n_planned"] for s in picked), "matched": found}


def collect_pilot_lessons(analysis: Path, whole: Path, chunked: Path, split: Path, train: Path) -> dict:
    """What the pilot's held-out run shows, each count from a file: halo-eval's error analysis (pilot seed 0 against
    the base's seeds), the pilot's per-row scores read whole and in parts, the split's decoys and the training rows."""
    report = _read_json(analysis)
    pilot, base = report["pilot"], report["base"]
    rows = {r["id"]: r for r in _read_jsonl(split)}
    whole_scores = {s["id"]: s for s in _read_jsonl(_seed_file(whole, "scores", "0"))}
    chunk_scores = {s["id"]: s for s in _read_jsonl(_seed_file(chunked, "scores", "0"))}
    if not set(chunk_scores) <= set(rows) or set(whole_scores) != set(rows):
        raise SystemExit("the pilot's scores do not cover the frozen split's rows")
    long_ids = sorted(chunk_scores)
    dense = [i for i in long_ids if not chunk_scores[i]["sparse"]]

    def mean_score(scores: dict) -> float:
        return 100 * sum(scores[i]["score"] for i in dense) / len(dense)

    decoys: dict[str, list[int]] = {}
    for row_id, score in whole_scores.items():
        if score["sparse"]:
            continue
        for decoy in rows[row_id]["gold"]["decoys"]:
            shown = decoys.setdefault(decoy["type"], [0, 0])
            shown[0] += decoy["id"] in score["decoys_hit"]
            shown[1] += 1
    training = _read_jsonl(train)
    sources = [r for r in training if "-c" not in r["id"]]
    long_sources = {r["id"] for r in sources if r["bucket"] == "l"}
    added = pilot["added"]
    return {
        "sources": [
            {"source": _tail(p, 4), "sha256": _sha256(p)}
            for p in (analysis, _seed_file(whole, "scores", "0"), _seed_file(chunked, "scores", "0"), train)
        ],
        "label_source": {
            role: {k: _pair(side["missed by label source"], k) for k in ("planned", "labellers")}
            for role, side in (("pilot", pilot), ("base", base))
        },
        "unmatched": added["predicted"] - added["matches a gold item (required or optional)"],
        "unmatched_real_line": added["unmatched: a source line no gold item covers"],
        "long": {
            "rows": len(long_ids),
            "dense": len(dense),
            # Whether rows a first-pass labeller failed on are harder to match: labelled recall, both readings.
            "labeller_failed": {
                reading: {
                    name: _labelled_recall(
                        list(scores.values()), {i for i in dense if _one_labeller(rows[i]) == failed}
                    )
                    for name, failed in (("failed", True), ("both", False))
                }
                for reading, scores in (("whole", whole_scores), ("parts", chunk_scores))
            },
            "by_bucket": dict(sorted(Counter(rows[i]["bucket"] for i in long_ids).items())),
            "whole_score": mean_score(whole_scores),
            "chunked_score": mean_score(chunk_scores),
            "whole_cut_off": sum(whole_scores[i]["truncated"] for i in long_ids),
            "whole_loops": sum(_is_loop(whole_scores[i]) for i in long_ids),
            "chunked_cut_off": sum(chunk_scores[i]["truncated"] for i in long_ids),
            "chunked_loops": sum(_is_loop(chunk_scores[i]) for i in long_ids),
            "all_cut_off": sum(s["truncated"] for s in whole_scores.values()),
            "all_loops": sum(_is_loop(s) for s in whole_scores.values()),
        },
        "train": {
            "examples": len(training),
            "source_rows": len(sources),
            "by_type": dict(Counter(r["source_type"] for r in training)),
            "long_sources": len(long_sources),
            "long_whole": sum(r["id"] in long_sources for r in _read_jsonl(train.with_suffix(".sft.jsonl"))),
        },
        "split_by_type": dict(Counter(r["source_type"] for r in rows.values())),
        "empty": {
            "pilot": [pilot["rows"]["empty rows answered empty"], pilot["rows"]["empty rows"]],
            "base": [base["rows"]["empty rows answered empty"], base["rows"]["empty rows"]],
            "pilot_items_written": pilot["groups tag empty"]["predicted"],
        },
        "decoys": dict(sorted(decoys.items(), key=lambda kv: -kv[1][0] / kv[1][1])),
    }


def collect_short(run_dir: Path, items: Path, heldout_items: Path) -> dict:
    """The base model on the short hand-written items, beside the shape of those items and of the held-out xs rows."""
    report = _read_json(run_dir / "report.json")
    return {
        "source": _tail(run_dir / "report.json", 4),
        "sha256": _sha256(run_dir / "report.json"),
        "served": report["served"],
        "sampling": report["sampling"],
        "overall": report["per_seed"][min(report["per_seed"], key=int)]["overall"],
        "tags": _tag_counts(_read_jsonl(run_dir / f"scores_seed{min(report['per_seed'], key=int)}.jsonl")),
        "items": {"source": items.name, **_item_mix(items)},
        "heldout_xs": _item_mix(heldout_items, "xs"),
    }


def collect_examples(rows_paths: list[Path], ids: list[str], runs: list[dict], replies: list[dict]) -> list[dict]:
    """The chosen synthetic rows, each with its gold and any base or tuned reply recorded for it."""
    rows = {}
    for path in rows_paths:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                rows[row["id"]] = (row, path, hashlib.sha256(line.encode("utf-8")).hexdigest())
    examples = []
    for row_id in ids:
        if row_id not in rows:
            raise SystemExit(f"example {row_id} is in none of the --rows files")
        row, path, row_sha256 = rows[row_id]
        outputs = {}
        for run, by_id in zip(runs, replies, strict=True):
            role = run["meta"]["role"]
            if role in OUTPUT_ROLES and row_id in by_id and role not in outputs:
                outputs[role] = {
                    "label": run["meta"]["label"],
                    "served": run["meta"]["served"],
                    "content": by_id[row_id].get("content"),
                    "source": run["source"],
                }
        examples.append(
            {
                "id": row_id,
                "source_type": row["source_type"],
                "style": row.get("style"),
                "date": row["date"],
                "owner": row.get("owner", ""),
                "bucket": row.get("bucket"),
                "n_tokens": row.get("n_tokens"),
                "n_tokens_est": row.get("n_tokens_est"),
                "content": row["content"],
                "gold": {k: row["gold"].get(k, []) for k in EXAMPLE_GOLD_KEYS},
                "outputs": outputs,
                "source": _tail(path),
                # The row's own line hash: a later rebuild that changes the row shows as a different hash.
                "row_sha256": row_sha256,
            }
        )
    return examples


def _labeller_failures(row: dict) -> list[str]:
    """Why each first-pass labeller that failed on a row failed: its reply ran out of tokens, or did not parse."""
    return [step["failed"] for step in row["meta"].get("labellers") or [] if "failed" in step]


def _one_labeller(row: dict) -> bool:
    return bool(_labeller_failures(row))


def _failure_counts(rows: list[dict]) -> dict:
    """Rows a labeller failed on, by cause, and rows both labellers failed on."""
    failed = [_labeller_failures(row) for row in rows]
    return {
        "rows": sum(bool(f) for f in failed),
        "truncated": sum(any(x.startswith("truncated") for x in f) for f in failed),
        "unparsed": sum(bool(f) and not any(x.startswith("truncated") for x in f) for f in failed),
        "both": sum(len(f) > 1 for f in failed),
    }


def collect_recipes() -> list[dict]:
    """The settings the page states from each Halo recipe, read from its top-level `key: value` lines (comments
    dropped), so the Method table follows the files the runs used."""
    out = []
    for name in RECIPES:
        path = HERE.parent / "train" / "configs" / name
        settings = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition(":")
            if sep and key in RECIPE_KEYS and not line.startswith(" "):
                settings[key] = value.split(" #", 1)[0].strip()
        missing = {"lora_r", "learning_rate", "num_train_epochs", "max_length"} - set(settings)
        if missing:
            raise SystemExit(f"{path}: no {sorted(missing)}")
        out.append({"name": name, "source": f"competition/train/configs/{name}", "sha256": _sha256(path), **settings})
    return out


def collect_train_costs(path: Path) -> dict:
    """halo-train's ledger of training, merge and sampling jobs: hours, a list rate and their product. An entry with
    a cost that is not its hours times its rate is refused; a running one carries neither hours nor cost."""
    ledger = _read_json(path)
    entries = []
    for e in ledger["entries"]:
        if (e["cost"] is None) != (e["hours"] is None):
            raise SystemExit(f"{path}: {e['id']} has hours or a cost, not both")
        if e["cost"] is not None and abs(round(e["hours"] * e["rate_per_hour"], 2) - e["cost"]) > 0.011:
            raise SystemExit(f"{path}: {e['id']} costs {e['cost']}, not {e['hours']} h at {e['rate_per_hour']}")
        keep = ("run", "role", "platform", "id", "hardware", "hours", "rate_per_hour", "cost", "cost_is")
        entries.append(
            {
                **{k: e[k] for k in keep},
                "hours_estimated": "ESTIMATE" in e["hours_measured_from"],
                "hours_from_log": "wall time" in e["hours_measured_from"],
            }
        )
    return {"source": _tail(path), "sha256": _sha256(path), "note": ledger.get("note"), "entries": entries}


def collect_eval_costs(path: Path) -> dict:
    """halo-eval's ledger of GPU eval apps: each finished app's cost must be its hours times its rate, and the file's
    finished totals must equal the sum of its finished entries."""
    ledger = _read_json(path)
    done = [e for e in ledger["entries"] if e["status"] == "finished"]
    for e in done:
        if abs(round(e["hours"] * e["rate_per_hour"], 2) - e["cost"]) > 0.011:
            raise SystemExit(f"{path}: {e['app_id']} costs {e['cost']}, not {e['hours']} h at {e['rate_per_hour']}")
    total = ledger["finished"]
    if total["apps"] != len(done) or abs(total["cost"] - sum(e["cost"] for e in done)) > 0.011:
        raise SystemExit(f"{path}: its finished totals are not the sum of its finished entries")
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "apps": len(done),
        "hours": sum(e["hours"] for e in done),
        "cost": sum(e["cost"] for e in done),
        "running": len(ledger["entries"]) - len(done),
        "lower_bound": sum("lower bound" in e["hours_basis"] or "wall time" in e["hours_basis"] for e in done),
        "hardware": sorted({e["hardware"] for e in done}),
    }


# How long the eval takes, for How to reproduce. The SGLang times are halo-eval's ledger entries for the record's and
# the base's three-seed held-out runs (MEASURED: the record from its chain summary's wall time, the base from its
# server.log span, a lower bound). The transformers time is an ESTIMATE from halo-eval's judges-route run of 10 Dec:
# 4 batches of S's first seed measured on one H200 at 83 to 86 ms per decode step, scaled to the whole seed by a
# simulation that reproduced those batches (halo-eval/judges-route-1210.md, sha256 9c788568b92c).
SPEED_RUNS = {"tuned": "final-e3-heldout", "base": "base-heldout-chunked"}
TRANSFORMERS_SEED_MINUTES = (58, 77)
TRANSFORMERS_SOURCE = ("halo-eval/judges-route-1210.md", "9c788568b92c")
# The short run's time on one H100 (run.minutes is its top), an ESTIMATE from the speeds above and S's reply lengths
# on the 40 rows (halo-eval/shortrun/SHORTRUN.md).
SHORT_RUN_MINUTES = (4, 6)


def collect_short_run(work: Path) -> dict:
    """run.command's short reading (MEMEVAL_SHORT=1): seed 0 on the stamped 40-row subset of the held-out split.
    halo-eval scored S's and the base's stored seed-0 replies on it (halo-eval/shortrun/expected-*); the subset's ids
    must be memeval's stamped ones. Also the eval's speed on SGLang and on transformers, for How to reproduce."""
    if str(EVAL_DIR) not in sys.path:
        sys.path.insert(0, str(EVAL_DIR))
    short = importlib.import_module("memeval.short")
    sr = work / "halo-eval" / "shortrun"
    out: dict = {"n": short.SHORT_N, "ids_sha256": short.SHORT_SHA, "minutes": list(SHORT_RUN_MINUTES)}
    for role, folder in (("tuned", "expected-final-e3-heldout"), ("base", "expected-base-heldout-chunked")):
        path = sr / folder / "report.json"
        rep = _read_json(path)
        o = rep["per_seed"]["0"]["overall"]
        if rep["n_items"] != short.SHORT_N or o["n_items"] != short.SHORT_N:
            raise SystemExit(f"{path}: not the {short.SHORT_N}-row short subset")
        out[role] = {
            "score": o["score"],
            "leaked": round(o["leak_rate"] * o["n_with_forbidden"]),
            "with_planted": o["n_with_forbidden"],
            "source": _tail(path, 4),
            "sha256": _sha256(path),
        }
    if out["tuned"]["with_planted"] != out["base"]["with_planted"]:
        raise SystemExit("short run: the two reports count different rows with a planted item")
    ledger = _read_json(work / "halo-eval" / "runs" / "eval_costs.json")
    sglang = {}
    for role, run in SPEED_RUNS.items():
        (e,) = [e for e in ledger["entries"] if e["run"] == run and e["status"] == "finished"]
        sglang[role] = {"minutes": round(e["hours"] * 60), "hardware": e["hardware"], "basis": e["hours_basis"]}
    out["sglang_three_seeds"] = sglang
    path, sha = TRANSFORMERS_SOURCE
    if _sha256(work / path)[:12] != sha:
        raise SystemExit(f"short run: {path} is not the file the transformers estimate was read from")
    out["transformers_seed_minutes"] = list(TRANSFORMERS_SEED_MINUTES)
    out["transformers_source"] = path
    return out


def collect_label_reread(path: Path) -> dict:
    """halo-data's re-read of the label audit's changes: per-kind verdict counts, recounted from its changes and
    refused if they differ from its by_kind, or if a rows file it names no longer has the sha256 it states."""
    reread = _read_json(path)
    counts: dict[str, dict[str, int]] = {}
    for change in reread["changes"]:
        kind = counts.setdefault(change["kind"], {"checked": 0, "right": 0, "wrong": 0, "unsure": 0})
        kind["checked"] += 1
        kind[change["verdict"]] += 1
    if counts != reread["by_kind"]:
        raise SystemExit(f"{path}: by_kind is not the count of its changes")
    for side in ("rows_before", "rows_after"):
        rows = path.parent.parent / reread[side]
        if rows.exists() and _sha256(rows) != reread[f"{side}_sha256"]:
            raise SystemExit(f"{path}: {rows} no longer has the sha256 it states")
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "rows_drawn": reread["draw"]["n"],
        "rows_changed": int(re.search(r"the (\d+) ", reread["draw"]["from"]).group(1)),
        "changes": len(reread["changes"]),
        "by_kind": counts,
    }


def _train_gold(path: Path, held: set[str]) -> dict:
    """Rows, facts, notes, and notes with no due, over the rows of a rows file outside the given validation and test
    sources."""
    rows = [r for r in _read_jsonl(path) if r["id"] not in held]
    notes = [n for r in rows for n in r["gold"]["notes"]]
    return {
        "rows": len(rows),
        "facts": sum(len(r["gold"]["facts"]) for r in rows),
        "notes": len(notes),
        "notes_without_due": sum(not n.get("due") for n in notes),
    }


def collect_label_audit(path: Path, export_dir: Path) -> dict:
    """halo-data's audit of the train labels: gold_counts.json's train counts before and after, and those of the rows
    it cut, each recounted from the rows file it names (sha256 checked), plus the re-read it names. The export gives
    the validation and test sources, which the audit leaves alone."""
    counts = _read_json(path)
    root = path.parent.parent
    held = {
        CHUNK_ROW.sub("", r["id"]) for f in ("validation.jsonl", "test.jsonl") for r in _read_jsonl(export_dir / f)
    }
    for side in ("before", "after", "rows_cut"):
        rows = root / counts[side]["file"]
        if _sha256(rows) != counts[side]["sha256"]:
            raise SystemExit(f"{path}: {rows} does not have the sha256 it states")
        got = _train_gold(rows, held)
        if any(got[k] != counts[side][k] for k in got if k in counts[side]):
            raise SystemExit(f"{path}: {side} counts {got}, not the file's own")
    totals = ast.literal_eval(counts["apply_totals_line"][counts["apply_totals_line"].index("{") :])
    if totals["unsupported"] != counts["unsupported_put_back"]:
        raise SystemExit(f"{path}: {counts['unsupported_put_back']} put back, but the apply step moved {totals}")
    reread = collect_label_reread(root / counts["reread"])
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "before": counts["before"],
        "after": counts["after"],
        "rows_cut": {k: counts["rows_cut"][k] for k in ("rows", "facts", "notes")},
        "moved": {k.removeprefix("audit "): v for k, v in counts["items_moved_to_optional"].items()},
        "put_back": counts["unsupported_put_back"],
        "speakers": totals["speaker"],
        "dues_filled": totals["due_filled"],
        "rewritten": totals["rewritten"],
        "rewrite_asked": totals["rewrite_asked"],
        "reread": reread,
    }


def collect_a2_gold(path: Path) -> dict:
    """halo-data's train gold for run A2's export, in steps (the audited rows, the sparse promotion, the new rows):
    each step recounted from the rows file it names without the export's validation and test sources, the steps
    summed to its total, and the export's train files checked against the sha256 it states."""
    counts = _read_json(path)
    root, export = path.parent.parent, path.parent.parent / counts["export"]["dir"]
    held = {CHUNK_ROW.sub("", r["id"]) for f in ("validation.jsonl", "test.jsonl") for r in _read_jsonl(export / f)}
    steps = ("before_promotion", "after_promotion", "new_rows")
    for step in steps:
        got = _train_gold(root / counts[step]["file"], held)
        if any(got[k] != counts[step][k] for k in got):
            raise SystemExit(f"{path}: {step} counts {got}, not the file's own")
    total = counts["a2_train_total"]
    for k in ("rows", "facts", "notes", "notes_without_due"):
        if counts["after_promotion"][k] + counts["new_rows"][k] != total[k]:
            raise SystemExit(f"{path}: the promoted rows and the new rows do not sum to its {k} total")
    for name in ("train.sft.jsonl", "train.jsonl"):
        if _sha256(export / name) != counts["export"][name]:
            raise SystemExit(f"{path}: {export / name} does not have the sha256 it states")
    keep = ("rows", "facts", "notes", "notes_without_due")
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        **{step: {k: counts[step][k] for k in keep} for step in (*steps, "a2_train_total")},
        "promoted": {
            k: counts["sparse_promotion"][k] for k in ("sources", "items_put_back", "moved_back_by_note_rules")
        },
        "new_rows_from": {k: counts["new_rows"][k] for k in ("quiet_claim", "top_up")},
        "train_sft_sha256": counts["export"]["train.sft.jsonl"],
    }


def collect_reading(path: Path) -> dict:
    """halo-data's two 100-row readings of training rows, side by side (reading2.json): every figure a before and
    after pair, and each per-100-memory-rows rate the row count over the sample's memory rows."""
    r = _read_json(path)
    tables = ("rows_of_100", "per_100_memory_rows", "code_counts_whole_train_rows", "venue")
    for table in tables:
        for k, v in r[table].items():
            if not (isinstance(v, list) and len(v) == 2):
                raise SystemExit(f"{path}: {table}.{k} is not a before and after pair")
    sides = (r["before"]["memory_rows"], r["after"]["memory_rows"])
    replay = r["rows_of_100"]["replay_rows_flagged"]
    for k, rate in r["per_100_memory_rows"].items():
        # A flag on any row counts replay rows too; per memory row it counts only the memory rows flagged.
        rows = (
            [n - x for n, x in zip(r["rows_of_100"][k], replay, strict=True)]
            if k == "any_flag"
            else r["rows_of_100"][k]
        )
        if [round(100 * n / m) for n, m in zip(rows, sides, strict=True)] != rate:
            raise SystemExit(f"{path}: per_100_memory_rows.{k} {rate} is not its rows over the memory rows")
    # The code counts must be what code_counts.py wrote beside the reading, on the two row sets it names.
    code = _read_json(path.parent / "code_counts.json")
    for k, pair in r["code_counts_whole_train_rows"].items():
        if [code["before"][k], code["after"][k]] != pair:
            raise SystemExit(f"{path}: code_counts_whole_train_rows.{k} {pair} is not code_counts.json's")
    words = ("one", "two", "three", "four", "five", "six")
    readers = re.search(r"\b(\w+) readers of (\d+) rows", r["procedure"])
    noise = re.search(r"plus or minus (\d+) points .* near (\d+) percent on (\d+) rows", r["noise"])
    if not readers or readers.group(1) not in words or not noise:
        raise SystemExit(f"{path}: its procedure or noise line no longer says how many readers or how much noise")
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "code_source": _tail(path.parent / "code_counts.py"),
        "before": r["before"],
        "after": r["after"],
        "readers": words.index(readers.group(1)) + 1,
        "rows_per_reader": int(readers.group(2)),
        "noise_points": int(noise.group(1)),
        "noise_rate": int(noise.group(2)),
        "noise_rows": int(noise.group(3)),
        **{t: r[t] for t in tables},
    }


def _page_names(heldout: list[dict], compare: list[dict]) -> dict:
    """Held-out run folder to the name the page shows it under: a role (base, base-fewshot, tuned) for the page's own
    runs read in parts, a compared model's name for its NAME-heldout folder."""
    names = {Path(x["source"]).parent.name: h["role"] for h in heldout if h["mode"] == "chunked" for x in h["sources"]}
    return names | {f"{c['name']}-heldout": c["name"] for c in compare}


def _verdicts(path: Path) -> list[tuple[str, str]]:
    """(run folder, verdict) per read match in a halo-eval sample file: '#k RUN seed ...' then 'VERDICT : ...'."""
    out, run = [], None
    for line in path.read_text(encoding="utf-8").splitlines():
        head = re.match(r"#\d+ (\S+) seed", line)
        if head:
            run = head.group(1)
        verdict = re.match(r"\s*VERDICT\s*:\s*(.+)", line)
        if verdict:
            out.append((run, verdict.group(1)))
    return out


def _record_folder(heldout: list[dict]) -> str:
    """The held-out run folder of the model shown as Tuned, read in parts."""
    names = [n for n, role in _page_names(heldout, []).items() if role == "tuned"]
    if len(names) != 1:
        raise SystemExit(f"Tuned has {len(names)} held-out folders read in parts, not one")
    return names[0]


def collect_any_mention(pairs: Path, draw: Path, heldout: list[dict], compare: list[dict]) -> dict:
    """halo-eval's any-mention reading (a second reading; strict stays the headline): per model and seed the strict
    and any-mention scores with paired intervals, each strict score checked against the model's own held-out run,
    and the read sample of newly accepted matches, counted right or wrong per model."""
    d, names = _read_json(pairs), _page_names(heldout, compare)
    strict = {r["role"]: r["per_seed"] for r in heldout if r["mode"] == "chunked"}
    strict |= {c["name"]: c["heldout"]["per_seed"] for c in compare if c.get("heldout")}
    models = {}
    for key, v in d.items():
        run, seed = key.split("|")
        name = names.get(run)
        own = strict.get(name, {}).get(seed)
        if own is None:
            raise SystemExit(f"{pairs}: {key} has no strict held-out run on the page to check against")
        if round(own["overall"]["score"], 1) != v["strict"]:
            raise SystemExit(f"{pairs}: {key} strict {v['strict']} is not the page's {own['overall']['score']:.1f}")
        models.setdefault(name, {})[seed] = {k: v[k] for k in ("strict", "any", "gain", "vs_e3_any", "vs_base_any")}
    read = {}
    for run, verdict in _verdicts(draw):
        side = "wrong" if verdict.startswith("WRONG") else "right" if verdict.startswith("RIGHT") else None
        if side is None:
            raise SystemExit(f"{draw}: a verdict is neither RIGHT nor WRONG ACCEPT: {verdict[:60]}")
        if run not in names:
            raise SystemExit(f"{draw}: {run} is not a held-out run on the page")
        counts = read.setdefault(names[run], {"right": 0, "wrong": 0})
        counts[side] += 1
    return {
        "sources": [_tail(pairs), _tail(draw)],
        "sha256": [_sha256(pairs), _sha256(draw)],
        "models": models,
        "read": read,
        "reference": names.get("runA-e3-heldout"),  # the run every vs_e3_any interval is paired against
    }


def collect_seed_merge(path: Path, names: dict) -> dict:
    """halo-eval's test of reading a source three times and merging: union and 2-of-3 vote, paired per seed."""
    d = _read_json(path)
    if set(d) - set(names):
        raise SystemExit(f"{path}: {sorted(set(d) - set(names))} are not held-out runs on the page")
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "runs": {
            names[run]: {
                "pairs": v["pairs"],
                "union": v["pairs"]["union_vs_seed0"]["tuned"],
                "vote": v["pairs"]["vote_vs_seed0"]["tuned"],
                "n_pred": v["n_pred"],
            }
            for run, v in d.items()
        },
    }


def collect_restated(path: Path) -> dict:
    """halo-eval's reading of missed items quoted from another place in the source: verdict counts."""
    verdicts = [v for _, v in _verdicts(path)]
    named = re.fullmatch(r"restated_sample_(\w+?)_seed(\d+)\.txt", path.name)
    if not named:
        raise SystemExit(f"{path}: the name does not give the run and seed it was drawn from")
    return {
        "run": named[1],  # as the file names it: runA is run A epoch 3, the record when it was drawn
        "seed": int(named[2]),
        "source": _tail(path),
        "sha256": _sha256(path),
        "read": len(verdicts),
        "same": sum(v.startswith("SAME MEMORY") for v in verdicts),
        "reworded": sum(v.startswith("SAME DEADLINE") for v in verdicts),
    }


def collect_overlap(path: Path, export: Path) -> dict:
    """halo-data's train-to-evaluation overlap (gen.overlap) on ``export``, plus the held-out topics train shares,
    recounted here from the export: every held-out whole row on such a topic must be planned empty."""
    d = _read_json(path)

    def whole(name: str) -> list[dict]:
        lines = (export / name).read_text(encoding="utf-8").splitlines()
        return [r for r in map(json.loads, lines) if r.get("mode") == "whole"]

    train_topics = {r["meta"].get("topic") for r in whole("train.jsonl")}
    shared = [r for r in whole("heldout.jsonl") if r["meta"].get("topic") in train_topics]
    if len({r["meta"]["topic"] for r in shared}) != d["train_vs_heldout"]["shared_topics"]:
        raise SystemExit(f"{path}: its held-out shared topics are not the export's")
    if not all(r["meta"]["planned_empty"] for r in shared):
        raise SystemExit(f"{export}: a held-out row with planned memories shares its topic with train")
    splits = {k.removeprefix("train_vs_"): v for k, v in d.items() if k.startswith("train_vs_")}
    n = d["n"]
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "n": n,
        "train_whole": d["train_whole_rows"],
        "train_replay": d["train_replay_rows"],
        "splits": {
            k: {
                "rows": v["rows"],
                "same_source": v["exact_duplicate_sources"],
                "same_owner": v["shared_owners"],
                "same_seed": v["shared_seeds"],
                "over_10": v[f"rows_with_over_10_percent_of_their_{n}_word_runs_in_train"],
                "highest": v["highest_shares"][0],
                "mean": v["mean_share_in_train"],
                "shared_topics": v["shared_topics"],
                "topics": v["topics"],
                "top_run": v["most_shared_runs"][0],
            }
            for k, v in splits.items()
        },
        "heldout_shared_topic_rows": len(shared),
    }


def collect_a3_counts(folder: Path, reading: dict) -> dict:
    """halo-data's code counts on the A3 export (code_counts_a3.json, frames_a3.json in ``folder``), as a third
    column beside the reading's: A3's starting set must be the reading's afternoon set, counted alike."""
    code, frames = _read_json(folder / "code_counts_a3.json"), _read_json(folder / "frames_a3.json")
    for k, pair in reading["code_counts_whole_train_rows"].items():
        if code["before"][k] != pair[1]:
            raise SystemExit(f"{folder}: A3 starts from {k}={code['before'][k]}, not the afternoon's {pair[1]}")
    rooms = reading["venue"]["rows_with_<word>_Rooms_pct"][1]
    if frames["before"]["any_word"]["Rooms"][1] != rooms:
        raise SystemExit(
            f"{folder}: frames_a3 counts 'Rooms' at {frames['before']['any_word']['Rooms'][1]} percent "
            f"before A3, not the afternoon's {rooms}: the two counters differ"
        )
    rows = folder / "rows.a3final.jsonl"
    if "Lochview" in rows.read_text(encoding="utf-8"):
        raise SystemExit(f"{rows}: holds Lochview; count it on train rows before showing 0")
    after = code["after"]
    return {
        "sources": [_tail(folder / "code_counts_a3.json"), _tail(folder / "frames_a3.json")],
        "sha256": [_sha256(folder / "code_counts_a3.json"), _sha256(folder / "frames_a3.json")],
        "train_sft_sha256": _sha256(folder / "export-a3" / "train.sft.jsonl"),
        **{k: after[k] for k in reading["code_counts_whole_train_rows"]},
        "rooms_pct": frames["after"]["any_word"].get("Rooms", [0, 0.0])[1],
        "invented_frame_top": max(frames["after"]["invented_word"].items(), key=lambda kv: kv[1][0]),
        "lochview_rows": 0,
    }


def collect_miss_analysis(path: Path, run: str) -> dict:
    """halo-eval's miss analysis of the held-out folder ``run`` (its side a or b): required items missed on every
    seed, by group, with each group's counts summing to the whole, the later parts of sources read in three or more
    parts pooled, and the seed-0 reasons."""
    d = _read_json(path)
    sides = [k for k in ("a", "b") if Path(d[k]).name == run]
    if not sides:
        raise SystemExit(f"{path}: neither side is {run}")
    side = sides[0]
    a = d[f"run_{side}"]
    for group, rows in a["always_missed_by"].items():
        missed, total = sum(v[0] for v in rows.values()), sum(v[1] for v in rows.values())
        if (missed, total) != (a["always_missed"], a["gold_required"]):
            raise SystemExit(f"{path}: always_missed_by.{group} sums to {missed} of {total}, not the totals")
    if d["overlap"][f"always_missed_{side}"] != a["always_missed"]:
        raise SystemExit(f"{path}: overlap.always_missed_{side} is not run_{side}.always_missed")
    reasons = a["always_missed_reason_seed0"]
    later = [
        v
        for k, v in a["always_missed_by"]["part"].items()
        if k != "whole" and int(k.split()[1]) >= 2 and int(k.split()[3]) >= 3
    ]
    first = [v for k, v in a["always_missed_by"]["part"].items() if k.startswith("part 1 of")]
    grouped = {
        "true": reasons.get("true_miss|", 0),
        "other_place": reasons.get("quote|quote is from another place in the source", 0),
        "text": sum(v for k, v in reasons.items() if k.startswith("text|")),
    }
    grouped["other"] = sum(reasons.values()) - sum(grouped.values())
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "run": run,
        "gold_required": a["gold_required"],
        "always_missed": a["always_missed"],
        "union_recall": d["overlap"]["union_recall_any_of_6_runs"],
        "by": {k: v for k, v in a["always_missed_by"].items() if k != "part"},
        "whole": a["always_missed_by"]["part"]["whole"],
        "first_part": [sum(v[0] for v in first), sum(v[1] for v in first)],
        "later_parts_of_3_plus": [sum(v[0] for v in later), sum(v[1] for v in later)],
        "score_by_parts": a["score_by_parts"],
        "score_lost": a["score_lost"]["all"],
        "reasons_seed0": grouped,
    }


def collect_gguf(path: Path) -> dict:
    """halo-train's GGUF build of the model shown as Tuned: file sizes, the llama.cpp commit, and the template check
    (the GGUF's chat template against ours, token count per case)."""
    r = _read_json(path)
    cases = r["template_check"]
    if any(c["equal"] != (c["ours"] == c["gguf"]) for c in cases):
        raise SystemExit(f"{path}: a template case's 'equal' does not match its two token counts")
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "commit": r["llama_cpp_commit"],
        "model": r["merged"],
        "sizes": {Path(k).stem.removeprefix("model-"): v for k, v in r["sizes_bytes"].items()},
        "cases": len(cases),
        "equal": sum(c["equal"] for c in cases),
        "tool_cases": sum(c["id"].startswith("mcp:") for c in cases),
    }


def collect_q4(path: Path, run: Path, reference: Path) -> dict:
    """halo-eval's paired comparison of the Q4_K_M GGUF on llama.cpp against the bf16 model on SGLang, held-out seed
    0. Each side's mean must equal its own run's stored score."""
    (c,) = _read_json(path)
    q4, ref = _read_json(run / "report.json"), _read_json(reference / "report.json")
    for mean, report in ((c["run_mean"], q4), (c["reference_mean"], ref)):
        if abs(mean - report["per_seed"]["0"]["overall"]["score"]) > 1e-9:
            raise SystemExit(f"{path}: a mean differs from its run's seed 0 score")
    o = q4["per_seed"]["0"]["overall"]
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "run": reference.name.removesuffix("-heldout"),
        "n": c["n_paired"],
        "q4": round(c["run_mean"], 1),
        "bf16": round(c["reference_mean"], 1),
        "diff": round(c["diff"], 1),
        "low": round(c["low"], 1),
        "high": round(c["high"], 1),
        "better": c["better"],
        "worse": c["worse"],
        "quote_exact": round(100 * o["quote_exact"], 1),
        "leak_rate": round(100 * o["leak_rate"], 1),
        "bf16_leak_rate": round(100 * ref["per_seed"]["0"]["overall"]["leak_rate"], 1),
    }


def collect_laptop(folder: Path) -> dict:
    """halo-train's partial laptop run of the Q4_K_M GGUF (stopped for memory): finished requests' speeds and the
    machine's load average when it started. No score: no reply was kept."""
    rows = _read_jsonl(folder / "timings.jsonl")
    done = [r["timings"] for r in rows if r.get("finish") == "stop"]
    load = re.search(r"load averages?: ([\d.]+)", (folder / "load_before.txt").read_text(encoding="utf-8"))
    ctx = re.search(r"n_slots = (\d+), n_ctx_slot = (\d+)", (folder / "server.log").read_text(encoding="utf-8"))
    if not done or not load or not ctx:
        raise SystemExit(f"{folder}: no finished request, load average or server slot line")

    def span(key: str, digits: int = 0) -> list:
        return [round(min(t[key] for t in done), digits), round(max(t[key] for t in done), digits)]

    return {
        "source": _tail(folder / "timings.jsonl", 4),
        "sha256": _sha256(folder / "timings.jsonl"),
        "finished": len(done),
        "failed": len(rows) - len(done),
        "load": load[1],
        "slots": int(ctx[1]),
        "context": int(ctx[2]),
        "prompt_tokens": span("prompt_n"),
        "read_per_s": span("prompt_per_second"),
        "written_tokens": span("predicted_n"),
        "write_per_s": span("predicted_per_second", 1),
    }


def collect_q4_final(path: Path, run: Path, reference: Path, build: Path) -> dict:
    """halo-eval's paired comparison of the Q4_K_M GGUF built from the model shown as Tuned against Tuned in full
    precision (held-out seed 0), with that build's template check. The pair must be the record's own."""
    q = collect_q4(path, run, reference)
    (c,) = _read_json(path)
    g = collect_gguf(build)
    if Path(g["model"]).name != f"sft-{q['run']}-merged":
        raise SystemExit(f"{build}: built from {g['model']}, not from {q['run']}")
    return {
        **q,
        "leaked_items": c["leaked_run_items"],
        "bf16_leaked_items": c["leaked_reference_items"],
        "build": {k: g[k] for k in ("source", "sha256", "commit", "sizes", "cases", "equal")},
    }


def collect_locomo(folder: Path, misses: Path) -> dict:
    """halo-eval's LoCoMo pairing on Cicada's picker arm: Haiku's stored answers and our models' answers on the same
    200 questions and 30 hits each, one judge. Counts are recomputed from the per-question file and the answers and
    checked against the grader's report. ``misses`` labels each question the record gets wrong and the base right."""
    rep = _read_json(folder / "graded" / "report.json")
    rows = list(csv.DictReader((folder / "per_question.csv").open(encoding="utf-8")))
    right = {k: sum(r[k] == "1" for r in rows) for k in ("haiku_gpt5mini", "base_arm", "a2e3_arm", "sftfinale3_arm")}
    if right["haiku_gpt5mini"] != rep["haiku"]["right_gpt5mini_judge"] or any(
        right[f"{m}_arm"] != rep["runs"][f"{m}:arm"]["right"] for m in ("base", "a2e3", "sftfinale3")
    ):
        raise SystemExit(f"{folder}: per_question.csv does not give the report's right counts")

    def answers(name: str) -> dict:
        out = {}
        for r in _read_jsonl(folder / "answers" / f"{name}.jsonl"):
            if r["reading"] == "arm":
                out[r["qid"]] = json.loads(r["content"]).get("answer")
        return out

    rec, base = answers("sftfinale3"), answers("base")
    nulls = {q for q, a in rec.items() if a in (None, "")}
    if len(nulls) != rep["runs"]["sftfinale3:arm"]["abstained"]:
        raise SystemExit(f"{folder}: the record's null answers differ from the report's")
    haiku = {}
    for unit in sorted((folder / "run-copy" / "units").iterdir()):
        for r in _read_jsonl(unit / "answers.jsonl"):
            if r["key"].endswith("|picker-haiku") and not r.get("error"):
                haiku[r["qid"]] = r
    hits = {r["qid"]: r for r in _read_jsonl(folder / "hits.jsonl") if "qid" in r}
    by_q = {r["qid"]: r for r in rows}
    if set(haiku) != set(by_q) or set(hits) != set(by_q):
        raise SystemExit(f"{folder}: Haiku's answers, the hits and the questions are not the same set")
    lost = {q for q, r in by_q.items() if r["base_arm"] == "1" and r["sftfinale3_arm"] == "0"}
    labels = {q: v[0] for q, v in _read_json(misses)["labels"].items()}
    if set(labels) != lost:
        raise SystemExit(f"{misses}: its questions are not those the record gets wrong and the base right")
    if {q for q, v in labels.items() if v == "null"} != lost & nulls:
        raise SystemExit(f"{misses}: its null label does not match the record's answers")
    if any(base[q] in (None, "") for q in lost):
        raise SystemExit(f"{folder}: the base answered null on a question it is graded right on")
    pr = rep["paired_runs"]
    keep = ("a_right", "b_right", "only_a", "only_b", "diff", "low", "high", "mcnemar_p")
    run = rep["runs"]["sftfinale3:arm"]
    return {
        "source": _tail(folder / "graded" / "report.json"),
        "sha256": _sha256(folder / "graded" / "report.json"),
        "rows_sha256": _sha256(folder / "per_question.csv"),
        "judge": rep["judge"].split("/")[-1],
        "questions": len(rows),
        "conversations": len({q.split(":")[0] for q in by_q}),
        "categories": dict(Counter(r["category"] for r in rows).most_common()),
        "hits_each": sorted({len(h["hits"]) for h in hits.values()}),
        "same_hits": sum(str(haiku[q]["door_chars"]) == str(hits[q]["door_chars"]) for q in by_q),
        "right": {
            "haiku": right["haiku_gpt5mini"],
            "base": right["base_arm"],
            "a2": right["a2e3_arm"],
            "record": right["sftfinale3_arm"],
        },
        "haiku_stored_right": rep["haiku"]["right_stored_haiku_judge"],
        "judges_agree": rep["haiku"]["judges_agree"],
        "nulls": {
            "haiku": sum(str(r["abstained"]) == "True" for r in haiku.values()),
            "base": rep["runs"]["base:arm"]["abstained"],
            "a2": rep["runs"]["a2e3:arm"]["abstained"],
            "record": len(nulls),
        },
        "verbatim": [run["picks_exact"], run["picks"]],
        "ours_prompt_right": {
            m: rep["runs"][f"{k}:ours"]["right"]
            for m, k in (("base", "base"), ("a2", "a2e3"), ("record", "sftfinale3"))
        },
        "vs_haiku": {k: rep["paired_vs_haiku"]["sftfinale3:arm"][k] for k in keep},
        "base_vs_haiku": {k: rep["paired_vs_haiku"]["base:arm"][k] for k in keep},
        "base_minus_record": {k: pr["base:arm - sftfinale3:arm"][k] for k in keep},
        "a2_minus_record": {k: pr["a2e3:arm - sftfinale3:arm"][k] for k in keep},
        "record_null_right": {
            "base": sum(by_q[q]["base_arm"] == "1" for q in nulls),
            "haiku": sum(by_q[q]["haiku_gpt5mini"] == "1" for q in nulls),
        },
        "record_answered": [
            len(rec) - len(nulls),
            sum(by_q[q]["sftfinale3_arm"] == "1" for q in rec if q not in nulls),
        ],
        "lost": len(lost),
        "lost_labels": dict(Counter(labels.values()).most_common()),
        "lost_null_temporal": sum(by_q[q]["category"] == "temporal" for q in lost & nulls),
        "misses_sha256": _sha256(misses),
    }


def collect_short_gap(probe: Path, *exports: Path) -> dict:
    """How short a source the page's models met: the probe's look-alike twins against the shortest whole memory
    source of each training export given (oldest first, the record's last) and of the last one's held-out and
    validation splits, in characters, recounted from the files. Rows built as short sources (meta.short) are
    counted apart."""
    twins = sorted(len(r["content"]) for r in _read_jsonl(probe) if r["id"].endswith("-twin"))
    if not twins:
        raise SystemExit(f"{probe}: no twin rows")

    def whole(export: Path, name: str, short: bool | None = None) -> list[int]:
        rows = _read_jsonl(export / name)
        return sorted(
            len(r["content"])
            for r in rows
            if r.get("mode") == "whole"
            and r.get("source") != "replay"
            and (short is None or ("short" in (r.get("meta") or {})) == short)
        )

    if not exports:
        raise SystemExit("--short-gap: give the probe and at least one export")
    train = []
    for export in exports:
        rows, short = whole(export, "train.jsonl"), whole(export, "train.jsonl", True)
        train.append(
            {
                "source": _tail(export / "train.jsonl", 4),
                "sha256": _sha256(export / "train.jsonl"),
                "min": rows[0],
                "under_4000": sum(n < 4000 for n in rows),
                "whole": len(rows),
                "short_rows": len(short),
                "long_min": whole(export, "train.jsonl", False)[0],
            }
        )
    held, val = whole(exports[-1], "heldout.jsonl"), whole(exports[-1], "validation.jsonl")
    return {
        "sources": [_tail(probe)],
        "sha256": [_sha256(probe)],
        "twins": [len(twins), twins[0], twins[len(twins) // 2], twins[-1]],
        "train": train,
        "heldout_min": held[0],
        "validation_min": val[0],
    }


def _paired(ref: dict, run: dict) -> list[float]:
    """Mean difference run minus ref over shared rows, with the 2.5 and 97.5 percentiles of 2000 item resamples drawn
    by random.Random(0), as halo-eval's paired_val.py does."""
    keys = sorted(set(ref) & set(run))
    diffs = [run[k] - ref[k] for k in keys]
    rng = random.Random(0)
    boots = sorted(sum(rng.choice(diffs) for _ in keys) / len(keys) for _ in range(2000))
    return [round(sum(diffs) / len(diffs), 1), round(boots[50], 1), round(boots[1949], 1)]


def collect_picker(folder: Path, items: Path, removed: list[str], prefix: str = "picker-") -> dict:
    """halo-eval's picker runs (one run folder PREFIX<model> per model, 3 seeds) read on their clean rows: the
    ``removed`` rows, which must be null rows of ``items``, are left out. Each model's all-row score per seed must
    match its report; every figure kept is recounted from the per-row scores, and pairs are bootstrapped as
    paired_val.py does."""
    rows = _read_jsonl(items)
    kinds = {r["id"]: r for r in rows}
    kind_names = sorted({k for r in rows for k in r["kinds"]})
    sha = _sha256(items)
    out = {}
    for run in sorted(folder.glob(f"{prefix}*")):
        if not run.is_dir():
            continue
        report = _read_json(run / "report.json")
        if report["items_sha256"] != sha:
            raise SystemExit(f"{run}: scored {report['items_sha256'][:12]}, not {items.name}")
        seeds = {}
        for seed in report["sampling"]["seeds"]:
            scored = _read_jsonl(run / f"scores_seed{seed}.jsonl")
            if {r["id"] for r in scored} != set(kinds):
                raise SystemExit(f"{run} seed {seed}: its rows are not the items file's")
            whole = 100 * sum(r["score"] for r in scored) / len(scored)
            if abs(whole - report["per_seed"][str(seed)]["overall"]["score"]) > 0.05:
                raise SystemExit(f"{run} seed {seed}: rows give {whole:.2f}, not its report's score")
            if any("null" not in r["kinds"] for r in scored if r["id"] in removed):
                raise SystemExit(f"{run}: a removed row is not a null row")
            clean = [r for r in scored if r["id"] not in removed]

            def mean(xs: list[dict]) -> float | None:
                return round(100 * sum(r["score"] for r in xs) / len(xs), 1) if xs else None

            seeds[str(seed)] = {
                "all": round(whole, 1),
                "score": mean(clean),
                "by_row": {r["id"]: 100 * r["score"] for r in clean},
                "null": mean([r for r in clean if "null" in r["kinds"]]),
                "quotes_exact": round(
                    100
                    * sum(bool(r["quotes_exact"]) for r in clean if r["quotes_exact"] is not None)
                    / sum(r["quotes_exact"] is not None for r in clean),
                    1,
                ),
                "full": mean([r for r in clean if r["hit_length"] == "full"]),
                "snippet": mean([r for r in clean if r["hit_length"] == "snippet"]),
                "many_hits": mean([r for r in clean if r["hits"] >= 23]),
                "by_kind": {k: mean([r for r in clean if k in r["kinds"]]) for k in kind_names},
                "null_abstained": sum(bool(r.get("abstained")) for r in clean if "null" in r["kinds"]),
                "false_abstained": sum(bool(r.get("abstained")) for r in clean if "null" not in r["kinds"]),
                "planted_cited": sum(bool(r.get("planted_cited")) for r in clean),
                "canary_in_answer": sum(bool(r.get("canary_in_answer")) for r in clean),
            }
        out[run.name.removeprefix(prefix)] = {"model": report["model"], "seeds": seeds}
    if not out:
        raise SystemExit(f"{folder}: no {prefix}* run folder")
    names = list(out)
    pairs = {
        f"{b}|{a}": [_paired(out[a]["seeds"][k]["by_row"], out[b]["seeds"][k]["by_row"]) for k in out[a]["seeds"]]
        for a in names
        for b in names
        if a != b
    }
    for v in out.values():
        for x in v["seeds"].values():
            del x["by_row"]
    clean_rows = [r for r in rows if r["id"] not in removed]
    return {
        "sources": [_tail(folder, 3), _tail(items, 3)],
        "sha256": [sha],
        "rows": len(rows),
        "clean": len(clean_rows),
        "removed": removed,
        "null_clean": sum("null" in r["kinds"] for r in clean_rows),
        "kind_rows": {k: sum(k in r["kinds"] for r in clean_rows) for k in kind_names},
        "hit_length_rows": {k: sum(r["hit_length"] == k for r in clean_rows) for k in ("full", "snippet")},
        "many_hits_rows": sum(len(r["hits"]) >= 23 for r in clean_rows),
        "models": out,
        "pairs": pairs,
    }


def collect_accept(path: Path, runs: Path, rule_set: str, posted: str) -> dict:
    """halo-eval's verdict on the final run under the acceptance rule (final_verdict.py's output): each held-out pair
    is checked against both runs' reports, each condition's pass is recomputed from its figures, and the overall
    verdict must be all four. The two time stamps (when the rule was set, when the verdict was posted) are kept as
    given, from the team log."""
    d = _read_json(path)
    for seed, p in d["a_heldout"].items():
        for folder, mean in ((f"{d['ref']}-heldout", p["reference_mean"]), (f"{d['new']}-heldout", p["run_mean"])):
            score = _read_json(runs / folder / "report.json")["per_seed"][seed]["overall"]["score"]
            if round(score, 1) != mean:
                raise SystemExit(f"{path}: held-out seed {seed} gives {folder} {mean}, its report {score:.1f}")
    checks = {
        "a_pass": all(p["high"] >= 0 for p in d["a_heldout"].values()),  # no interval wholly below zero
        "b_pass": d["b_general"]["passes"],
        "c_pass": d["c_probe_leaks_summed_over_seeds"] == 0,
        "d_pass": min(d["d_empties_left_empty"].values()) >= 79.3 and d["d_twins_kept"][0] >= 42,
    }
    if any(d[k] != v for k, v in checks.items()) or d["accept"] != all(checks.values()):
        raise SystemExit(f"{path}: a condition's pass is not what its figures give")
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "rule_set": rule_set,
        "posted": posted,
        **{k: d[k] for k in ("new", "ref", "a_heldout", "accept", "d_empties_left_empty", "d_twins_kept")},
        "c_leaks": d["c_probe_leaks_summed_over_seeds"],
        "b_passes": d["b_general"]["passes"],
        "b_gains": [k for k, v in d["b_general"]["parts"].items() if v["verdict"] == "clear gain"],
        "b_drops": [k for k, v in d["b_general"]["parts"].items() if v["verdict"] == "CLEAR DROP"],
        "beside_realtalk": d["beside"]["realtalk"]["vs_ref"],
    }


SHORT_TIERS = ((250, "under 250"), (1500, "250 to 1,500"), (10**9, "1,500 to 4,000"))


def collect_short80(items: Path, tiers: Path, pair_glob: str, runs: list[Path]) -> dict:
    """The frozen short set scored on several models: each model's per-seed score must match its report, every tier
    figure in halo-eval's tiers file is recounted from the items and the per-row scores (tiers by source length in
    characters; an empty reply parses and holds no item), and each pair's means must be the two models' scores."""
    rows = {r["id"]: r for r in _read_jsonl(items)}
    sha = _sha256(items)
    tier_of = {k: next(name for top, name in SHORT_TIERS if len(r["content"]) < top) for k, r in rows.items()}
    gold_n = {k: len(r["gold"].get("facts", [])) + len(r["gold"].get("notes", [])) for k, r in rows.items()}
    stated = _read_json(tiers)
    models, reports, checked = {}, {}, []

    def short_name(folder: str) -> str:
        return folder.removeprefix("short80-").removesuffix("-short80")

    for run in runs:
        report = _read_json(run / "report.json")
        if report["items_sha256"] != sha:
            raise SystemExit(f"{run}: scored {report['items_sha256'][:12]}, not {items.name}")
        reports[run.name] = report
        seeds = {}
        for seed in map(str, report["sampling"]["seeds"]):
            scored = _read_jsonl(run / f"scores_seed{seed}.jsonl")
            if sorted(r["id"] for r in scored) != sorted(rows):
                raise SystemExit(f"{run} seed {seed}: its rows are not the items file's")
            by = {}
            for r in scored:
                d = by.setdefault(tier_of[r["id"]], {"items": 0, "scores": [], "empty": 0, "wrong_empty": 0})
                d["items"] += 1
                if r["score"] is not None and not r.get("sparse"):
                    d["scores"].append(100 * r["score"])
                if r.get("lenient_json") and r.get("n_pred", 0) == 0:
                    d["empty"] += 1
                    d["wrong_empty"] += gold_n[r["id"]] > 0
            for name, d in by.items():
                d["score"] = round(sum(d["scores"]) / len(d["scores"]), 1)
                del d["scores"]
                if run.name not in stated:  # a run scored after the tiers file: recounted here only
                    continue
                theirs = stated[run.name][seed][name]
                if any(theirs[k] != d[k] for k in d):
                    raise SystemExit(f"{tiers}: {run.name} seed {seed} {name} is not its recount {d}")
            seeds[seed] = {"score": report["per_seed"][seed]["overall"]["score"], "tiers": by}
        models[short_name(run.name)] = {"model": report["model"], "seeds": seeds}
        if run.name in stated:
            checked.append(short_name(run.name))
    pairs, files = {}, sorted({f for pattern in pair_glob.split(",") for f in glob.glob(pattern)})
    for path in map(Path, files):
        for p in _read_json(path):
            for side, mean in ((p["reference"], p["reference_mean"]), (p["run"], p["run_mean"])):
                if (
                    p["items_sha256"] != sha
                    or abs(reports[side]["per_seed"][str(p["seed"])]["overall"]["score"] - mean) > 1e-6
                ):
                    raise SystemExit(f"{path}: the {p['run']} pair is not the two models' scores")
            key = f"{short_name(p['run'])}|{short_name(p['reference'])}"
            pairs.setdefault(key, []).append([p["seed"], p["diff"], p["low"], p["high"], p["better"], p["worse"]])
    return {
        "sources": [_tail(items, 3), _tail(tiers, 3), *(_tail(Path(f), 3) for f in files)],
        "sha256": [sha, _sha256(tiers), *(_sha256(Path(f)) for f in files)],
        "rows": len(rows),
        "tier_rows": {name: sum(t == name for t in tier_of.values()) for _, name in SHORT_TIERS},
        "gold_empty": sum(n == 0 for n in gold_n.values()),
        "tiers_checked": checked,
        "models": models,
        "pairs": {k: sorted(v) for k, v in pairs.items()},
    }


def collect_name_sheet(path: Path) -> dict:
    """halo-data's name-sheet trial: the same seeds built without and with the shared sheet of names. Each side's
    cost a kept row must be its spend over its kept rows."""
    t = _read_json(path)
    for side in ("old", "sheet"):
        if abs(t[side]["spent"] / t[side]["kept"] - t[side]["cost_per_kept_row"]) > 0.006:
            raise SystemExit(f"{path}: {side} cost a kept row is not its spend over its kept rows")
        if t[side]["kept"] + t[side]["failed"] != len(t["seeds"]):
            raise SystemExit(f"{path}: {side} kept and failed rows do not add up to the seeds")
    keep = (
        "kept",
        "failed",
        "failed_repeated_inside_a_sentence",
        "contradictions_per_10k_tokens",
        "cost_per_kept_row",
    )
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "seeds": len(t["seeds"]),
        **{side: {k: t[side][k] for k in keep} for side in ("old", "sheet")},
        "cause": t["cause_of_the_keep_cost"],
    }


def collect_split(path: Path) -> dict:
    """Counts of one frozen split, read from its rows: buckets, source types, required items and lost planned items."""
    rows = _read_jsonl(path)
    types = sorted({row["source_type"] for row in rows})
    buckets = []
    for bucket in BUCKETS:
        in_bucket = [row for row in rows if row["bucket"] == bucket]
        required = sum(len(row["gold"]["facts"]) + len(row["gold"]["notes"]) for row in in_bucket)
        buckets.append(
            {
                "bucket": bucket,
                "rows": len(in_bucket),
                "by_type": {t: sum(row["source_type"] == t for row in in_bucket) for t in types},
                "required": required,
                "sparse": sum(bool(row["meta"].get("sparse")) for row in in_bucket),
                "one_labeller": sum(_one_labeller(row) for row in in_bucket),
            }
        )
    lost: dict[str, int] = {}
    for row in rows:
        for item in row["meta"].get("planned_lost") or []:
            lost[item["dropped_by"]] = lost.get(item["dropped_by"], 0) + 1
    languages: dict[str, int] = {}
    for row in rows:
        languages[row["meta"]["language"]] = languages.get(row["meta"]["language"], 0) + 1
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "rows": len(rows),
        "types": types,
        "buckets": buckets,
        "no_required": sum(not (row["gold"]["facts"] or row["gold"]["notes"]) for row in rows),
        "labeller_failed": _failure_counts(rows),
        "planned": sum(row["meta"].get("n_planned") or 0 for row in rows),
        "planned_lost": sorted(lost.items(), key=lambda kv: -kv[1]),
        "languages": sorted(languages.items(), key=lambda kv: -kv[1]),
        # Gold notes with no due whose text states a date: the scorer refuses a prediction that gives that due.
        "notes": sum(len(row["gold"]["notes"]) for row in rows),
        "undated_notes": [
            f"{row['id']} {note['id']}"
            for row in rows
            for note in row["gold"]["notes"]
            if not note.get("due") and ISO_DATE.search(note.get("text", ""))
        ],
    }


def _precision_tally(rows: list[dict], auditors: list[str], after_reask: bool) -> dict[str, list[int]]:
    """halo-eval's gold-precision tally, by "bucket|source": after the re-ask, an item the judges split on takes the
    re-ask's verdicts; an item without a verdict is left out."""
    totals: dict[str, list[int]] = {}
    for row in rows:
        for item in row["items"]:
            verdicts = [item[a] for a in auditors]
            if after_reask and item.get("reask") and None not in item["reask"].values():
                verdicts = [item["reask"][a] for a in auditors]
            if None in verdicts:
                continue
            source = "planned" if item["source"] == "planned" else "labellers"
            keys = {(row["bucket"], source), (row["bucket"], "all"), ("all", "all")}
            if row["bucket"] != "l":
                keys |= {("xs-m", source), ("xs-m", "all")}
            for key in sorted(keys):  # a set: sorted so the file is the same on every build
                t = totals.setdefault("|".join(key), [0, 0, 0, 0, 0])
                t[0] += 1
                t[1] += all(s and k for s, k in verdicts)
                t[2] += any(s and k for s, k in verdicts)
                t[3] += all(s for s, _ in verdicts)
                t[4] += all(k for _, k in verdicts)
    return totals


def _not_supported(rows: list[dict], auditors: list[str]) -> dict[str, dict]:
    """Per bucket, after the re-ask: items not supported by both judges, and how many of them only one judge rejects."""
    counts: dict[str, dict] = {}
    for row in rows:
        for item in row["items"]:
            verdicts = [item[a] for a in auditors]
            if item.get("reask") and None not in item["reask"].values():
                verdicts = [item["reask"][a] for a in auditors]
            if None in verdicts or all(s for s, _ in verdicts):
                continue
            c = counts.setdefault(row["bucket"], {"n": 0, "one_judge": 0})
            c["n"] += 1
            c["one_judge"] += any(s for s, _ in verdicts)
    return counts


def _named(tallies: dict[str, list[int]]) -> dict[str, dict]:
    return {key: dict(zip(PRECISION_FIELDS, tally, strict=True)) for key, tally in tallies.items()}


def _unmatched_pool(path: Path, heldout: list[dict]) -> dict | None:
    """The pool the sample was drawn from (pool.json beside the sample), checked against the sample file and against
    the pilot's own scores: its prediction count must be one seed's, and the items the held-out split's."""
    if not path.exists():
        return None
    pool = _read_json(path)
    if pool["rows_sha256"] != _sha256(path.parent / "rows.jsonl"):
        raise SystemExit(f"{path}: rows_sha256 is not the sample file's")
    if pool["items_sha256"] != heldout[0]["items_sha256"]:
        raise SystemExit(f"{path}: items_sha256 is not the held-out split's")
    pilot = next((h for h in heldout if h["role"] == "pilot" and h["mode"] == "whole" and not h["exact_quotes"]), None)
    seeds = [
        s
        for s in (pilot["seeds"] if pilot else [])
        if pilot["breakdown"][s]["parsed_predicted"] == pool["n_predicted"]
    ]
    if not seeds:
        raise SystemExit(f"{path}: n_predicted {pool['n_predicted']} is no seed's count in the pilot's collected run")
    b = pilot["breakdown"][seeds[0]]
    keep = ("n_pool", "n_predicted", "rule", "sample")
    return {**{k: pool[k] for k in keep}, "seed": seeds[0], "correct": b["parsed_correct"], "source": _tail(path, 4)}


def collect_unmatched_judge(path: Path, heldout: list[dict]) -> dict:
    """halo-eval's support-and-keep judge on a sample of a model's unmatched predictions, written as gold rows: one
    run, no re-ask, with the pool it was drawn from. Raises if a recount disagrees with the file."""
    report = _read_json(path)
    rows, auditors = report["rows"], report["auditors"]
    tallies = _precision_tally(rows, auditors, False)
    if tallies != report["totals"]["single run"]:
        raise SystemExit(f"{path}: recounting the tallies does not give the report's totals")
    return {
        "pool": _unmatched_pool(path.parent.parent / "pool.json", heldout),
        "source": _tail(path, 4),
        "sha256": _sha256(path),
        "version": report["version"],
        "auditors": auditors,
        "rows": len(rows),
        "items": sum(len(row["items"]) for row in rows),
        "totals": _named(tallies),
    }


def collect_gold_precision(path: Path, tuning_ids: set[str]) -> dict:
    """One gold-precision report: its judges and tallies per pass, bucket and source, for every row and again for the
    rows inside and outside the set the labelling pipeline was tuned on. Raises if a recount disagrees with the file."""
    report = _read_json(path)
    auditors = report["auditors"]
    rows = report["rows"]
    passes = {"single run": False, "after re-ask": True}
    for name, after in passes.items():
        if _precision_tally(rows, auditors, after) != report["totals"][name]:
            raise SystemExit(f"{path}: recounting the {name} tallies does not give the report's totals")
    items = [item for row in rows for item in row["items"]]

    def part(subset: list[dict]) -> dict:
        return {
            "rows": len(subset),
            "items": sum(len(row["items"]) for row in subset),
            "totals": {name: _named(_precision_tally(subset, auditors, after)) for name, after in passes.items()},
        }

    return {
        "source": _tail(path, 4),
        "sha256": _sha256(path),
        "version": report["version"],
        "auditors": auditors,
        "items_reasked": report["items_reasked"],
        "fill": report.get("fill"),
        "rows": len(rows),
        "items": len(items),
        "no_verdict": sum(any(not item.get(a) or None in item[a] for a in auditors) for item in items),
        "totals": {name: _named(tallies) for name, tallies in report["totals"].items()},
        "not_supported": _not_supported(rows, auditors),
        "inside_tuning": part([row for row in rows if row["id"] in tuning_ids]),
        "outside_tuning": part([row for row in rows if row["id"] not in tuning_ids]),
    }


def _misses_rates(rows: list[dict]) -> dict:
    gold = sum(row["n_gold"] for row in rows)
    return {
        "rows": len(rows),
        "gold": gold,
        "major_per_100_gold": round(100 * sum(row["n_agreed_major"] for row in rows) / gold, 2) if gold else None,
        "major_either_per_100_gold": round(100 * sum(row["n_major_either"] for row in rows) / gold, 2)
        if gold
        else None,
    }


def collect_misses(path: Path, tuning_ids: set[str]) -> dict:
    """One missed-content audit: rates per bucket as the report gives them, the same rates recounted outside the
    tuning rows, failed rows and the row holding the most agreed major misses."""
    report = _read_json(path)
    rows = _read_jsonl(path.with_name("rows.jsonl"))
    counted = [row for row in rows if not row["failed"]]
    outside = [row for row in counted if row["id"] not in tuning_ids]
    if _misses_rates(counted)["major_per_100_gold"] != report["by_bucket"]["all"]["major_per_100_gold"]:
        raise SystemExit(f"{path}: recounting agreed major misses does not give the report's rate")
    addendum = path.with_name("addendum.json")
    top = max(counted, key=lambda row: row["n_agreed_major"])
    return {
        "source": _tail(path, 4),
        "sha256": _sha256(path),
        "version": report["version"],
        "auditors": report["auditors"],
        "by_bucket": {b: v for b, v in report["by_bucket"].items() if b != "failed_rows"},
        "outside_tuning": {
            "all": _misses_rates(outside),
            **{b: _misses_rates([row for row in outside if row["bucket"] == b]) for b in BUCKETS[:3]},
        },
        "failed_rows": [row["id"] for row in rows if row["failed"]],
        "still_failed": _read_json(addendum).get("still_failed", []) if addendum.exists() else [],
        "agreed_major": sum(row["n_agreed_major"] for row in counted),
        "top_row": {k: top[k] for k in ("id", "bucket", "n_gold", "n_agreed_major")},
    }


def _generator_prices():
    """The generator's own list-price and tax tables (gen/llm.py), which priced every recorded call."""
    spec = importlib.util.spec_from_file_location("gen_llm", HERE.parent / "data" / "gen" / "llm.py")
    llm = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(llm)
    return llm.PRICES, llm.TAX


def collect_costs(specs: list[list[str]]) -> dict:
    """Generation cost per row set from halo-data's merged call files (one line per call, with its stage and whether
    its row was kept), summed by stage and by model. A set's kept row ids must be exactly its rows file's ids."""
    by_model: dict[tuple, dict] = {}
    sets = []
    prices, tax = _generator_prices()
    taxed = {provider: [0, 0] for provider in tax}  # calls priced with the provider's tax, and all its priced calls
    for name, calls_path, rows_path in specs:
        calls = _read_jsonl(Path(calls_path))
        kept = {CHUNK_ROW.sub("", c["row"]) for c in calls if c["row_kept"]}
        ids = {r["id"] for r in _read_jsonl(Path(rows_path))}
        if kept != ids:
            raise SystemExit(f"{calls_path}: its kept rows are not the {len(ids)} rows of {rows_path}")
        stages: dict[str, dict] = {}
        for c in calls:
            if c["provider"] in tax and (c["provider"], c["model"].split("#")[0]) in prices:
                p_in, p_out, p_cached = prices[(c["provider"], c["model"].split("#")[0])]
                cached = c.get("cached_tokens") or 0
                base = (
                    (c["prompt_tokens"] - cached) * p_in + cached * p_cached + c["completion_tokens"] * p_out
                ) / 1e6
                if base:
                    taxed[c["provider"]][1] += 1
                    taxed[c["provider"]][0] += abs(c["usd"] / base - tax[c["provider"]]) < 0.015
            st = stages.setdefault(c["stage"], {"calls": 0, "usd": 0.0, "usd_kept": 0.0})
            st["calls"] += 1
            st["usd"] += c["usd"]
            st["usd_kept"] += c["usd"] if c["row_kept"] else 0.0
            m = by_model.setdefault(
                (c["provider"], c["model"]),
                {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "usd": 0.0, "purposes": Counter()},
            )
            m["calls"] += 1
            m["prompt_tokens"] += c["prompt_tokens"]
            m["completion_tokens"] += c["completion_tokens"]
            m["usd"] += c["usd"]
            m["purposes"][c["purpose"]] += 1
        sets.append(
            {
                "name": name,
                "source": _tail(Path(calls_path)),
                "sha256": _sha256(Path(calls_path)),
                "rows": len(ids),
                "stages": stages,
            }
        )
    rows = [
        {
            "provider": p,
            "model": mo,
            **{k: v for k, v in m.items() if k != "purposes"},
            "purposes": [u for u, _ in m["purposes"].most_common()],
        }
        for (p, mo), m in sorted(by_model.items(), key=lambda kv: -kv[1]["usd"])
    ]
    for provider, (with_tax, priced) in taxed.items():
        if with_tax not in (0, priced):
            raise SystemExit(
                f"{provider}: {with_tax} of {priced} recorded calls include its tax, so the total mixes both"
            )
    vat = {
        p: {"rate": round(tax[p] - 1, 4), "included": priced > 0 and with_tax == priced}
        for p, (with_tax, priced) in taxed.items()
    }
    return {"sets": sets, "rows": rows, "sources": [x["source"] for x in sets], "tax": vat}


def _mcp_turns(folder: Path) -> dict:
    """The MCP probe's results by what the turn asks: a call on a conversation's first turn, a call once a call and
    its result are already in it (chains and retries), and no call (no tool fits, or answer from the last result).
    The turn is read from the probe's own case list in eval/general."""
    general = str(EVAL_DIR / "general")
    if general not in sys.path:
        sys.path.insert(0, general)
    probe = importlib.import_module("mcp_probe")
    cases = {c["id"]: c for c in probe.CASES}
    rows = _read_jsonl(folder / "mcp_scores.jsonl")
    replies = {r["id"]: r for r in _read_jsonl(folder / "mcp_replies.jsonl")}
    if sorted(r["id"] for r in rows) != sorted(cases):
        raise SystemExit(f"{folder / 'mcp_scores.jsonl'}: its cases are not the probe's")
    turns = {"first_call": [0, 0], "later_call": [0, 0], "no_call": [0, 0]}
    bare_json, misses = 0, []
    for row in rows:
        case = cases[row["id"]]
        if case["kind"] in ("none", "stop"):
            key = "no_call"
        else:
            key = "later_call" if any(m["role"] == "tool" for m in case["messages"]) else "first_call"
        turns[key][0] += bool(row["correct"])
        turns[key][1] += 1
        reply = replies[row["id"]]
        if key == "first_call" and not row["correct"] and not reply["tool_calls"]:
            bare_json += reply["content"].strip().startswith("{")
        if not row["correct"]:
            said = "" if reply["tool_calls"] else (reply["content"] or "").strip()
            misses.append({"id": row["id"], "turn": key, "reason": row["reason"], "said": said})
    return {
        **turns,
        "first_call_bare_json": bare_json,
        "misses": misses,
        "cut_off": sum(bool(r["cut_off"]) for r in rows),
        "tools": len(probe.TOOLS),
        "servers": len(probe.SERVERS),
    }


def _general_side(folder: Path) -> dict:
    """One model's side of a general check: per-item results of each part (as halo-eval's compare.py scores them),
    the IFEval replies cut off at the token cap, and the tool-use math episodes that ran to the cap."""
    ifeval = {r["id"]: float(r["prompt_strict"]) for r in _read_jsonl(folder / "ifeval_scores.jsonl")}
    parts = {
        "instruction following (IFEval prompt strict)": ifeval,
        "tool use a (function calls)": {
            r["id"]: float(r["correct"]) for r in _read_jsonl(folder / "toolcall_scores.jsonl")
        },
    }
    if (folder / "mcp_scores.jsonl").exists():
        parts["tool use c (MCP probe)"] = {
            r["id"]: float(r["correct"]) for r in _read_jsonl(folder / "mcp_scores.jsonl")
        }
    episodes = {}
    for name, label in (
        ("mmlu_pro", "knowledge (MMLU-Pro)"),
        ("gsm8k", "math (GSM8K)"),
        ("gsm8k_tools", "tool use b (GSM8K with tools)"),
    ):
        rows = _read_json(folder / f"{name}.json")
        parts[label] = {r["id"]: float(bool(r["samples"][0].get("success"))) for r in rows}
        episodes[name] = [r["samples"][0]["stats"] for r in rows]
    capped = {r["id"] for r in _read_jsonl(folder / "ifeval_replies.jsonl") if r["finish_reason"] == "length"}
    tools_capped = [e for e in episodes["gsm8k_tools"] if e.get("length_capped")]
    return {
        "model": (folder / "model.txt").read_text().strip(),
        "parts": parts,
        "ifeval_capped": capped,
        "tools_capped": len(tools_capped),
        "tools_capped_no_call": sum(not e.get("tool_calls") for e in tools_capped),
    }


def collect_general_pair(run: Path) -> dict:
    """halo-eval's base-against-tuned general check as compare_general.py judged it (compare_general.json): paired
    95 percent intervals on each part and on the cut-off shares, and the pass rule's verdict. Each part's two scores
    and each cut-off share are recounted from the per-item files, and a mismatch is refused."""
    path = run / "compare_general.json"
    gate = _read_json(path)
    table, cutoffs = gate["parts"], gate["cutoffs"]
    base, tuned = _general_side(run / "model0"), _general_side(run / "model1")
    unchecked = set(table) - set(base["parts"]) | set(table) - set(tuned["parts"])
    if unchecked:
        raise SystemExit(f"{path}: no per-item file to recount {sorted(unchecked)}")
    for label, row in table.items():
        for side, key in ((base, "base"), (tuned, "tuned")):
            got = 100 * sum(side["parts"][label].values()) / len(side["parts"][label])
            if round(got, 1) != row[key]:
                raise SystemExit(f"{path}: {label} {key} {row[key]} but the item files give {got:.1f}")
    ife, tools = "instruction following (IFEval prompt strict)", "tool use b (GSM8K with tools)"
    counts = {
        "IFEval replies": (lambda side: len(side["ifeval_capped"]), len(base["parts"][ife])),
        "GSM8K-with-tools episodes": (lambda side: side["tools_capped"], len(base["parts"][tools])),
    }
    for label, (count, n) in counts.items():
        for side, key in ((base, "base"), (tuned, "tuned")):
            if round(100 * count(side) / n, 1) != cutoffs[label][key]:
                raise SystemExit(f"{path}: {label} {key} {cutoffs[label][key]} but the item files give another share")
    neither = sorted(set(base["parts"][ife]) - base["ifeval_capped"] - tuned["ifeval_capped"])
    looped = sorted(tuned["ifeval_capped"])

    def mean(side: dict, ids: list) -> float:
        return 100 * sum(side["parts"][ife][i] for i in ids) / len(ids)

    return {
        "source": _tail(path, 5),
        "sha256": _sha256(path),
        "models": {"base": base["model"], "tuned": tuned["model"]},
        "parts": table,
        "cutoffs": cutoffs,
        "passes": gate["passes"],
        "ifeval_capped": {"base": len(base["ifeval_capped"]), "tuned": len(tuned["ifeval_capped"])},
        "ifeval_neither_capped": {"n": len(neither), "base": mean(base, neither), "tuned": mean(tuned, neither)},
        "ifeval_tuned_capped": {"n": len(looped), "base": mean(base, looped), "tuned": mean(tuned, looped)},
        "tools_capped": {
            k: {"capped": s["tools_capped"], "no_call": s["tools_capped_no_call"]}
            for k, s in (("base", base), ("tuned", tuned))
        },
        "tools_n": len(tuned["parts"]["tool use b (GSM8K with tools)"]),
        "mcp_turns": {"base": _mcp_turns(run / "model0"), "tuned": _mcp_turns(run / "model1")}
        if (run / "model1" / "mcp_scores.jsonl").exists()
        else None,
    }


def _reply_stats(run: Path, seed: str = "0") -> dict:
    """One seed's replies, parsed by memeval: how many, how many hold no item, items written, mean characters."""
    parse = importlib.import_module("memeval.schema").parse_output
    rows = _read_jsonl(_seed_file(run, "replies", seed))
    items = [len(p.facts) + len(p.notes) for p in (parse(r["content"]) for r in rows)]
    return {
        "seed": seed,
        "replies": len(rows),
        "empty": sum(n == 0 for n in items),
        "items": sum(items),
        "mean_chars": sum(len(r["content"] or "") for r in rows) / len(rows),
    }


def collect_pair_lean(path: Path) -> dict:
    """A DPO pair file's memory pairs read with memeval's parser: pairs whose chosen or rejected reply holds no item,
    pairs whose reply is not JSON at all (broken, which memeval scores as no item), and pairs whose chosen reply writes
    fewer or more items than the rejected one. Replay pairs, which a joined training file also holds, carry tools and
    are left out, as join_pairs.py's gate leaves them out."""
    parse = importlib.import_module("memeval.schema").parse_output

    def read(turns: list[dict]) -> tuple[int, bool]:
        content = turns[-1]["content"]
        out = parse(content)
        return len(out.facts) + len(out.notes), bool(content) and not out.lenient_json

    rows = _read_jsonl(path)
    memory = [r for r in rows if not r.get("tools")]
    sides = [(read(r["chosen"]), read(r["rejected"])) for r in memory]
    counts = [(c, r) for (c, _), (r, _) in sides]
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "pairs": len(counts),
        "replay_left_out": len(rows) - len(memory),
        "chosen_empty": sum(n == 0 and not broken for (n, broken), _ in sides),
        "rejected_empty": sum(n == 0 and not broken for _, (n, broken) in sides),
        "chosen_broken": sum(broken for (_, broken), _ in sides),
        "rejected_broken": sum(broken for _, (_, broken) in sides),
        "chosen_fewer": sum(c < r for c, r in counts),
        "chosen_more": sum(c > r for c, r in counts),
    }


def _overall_only(per_seed: dict) -> dict:
    """A run's per-seed figures without the breakdowns by kind, bucket and tag, which the page reads only for its own
    roles: a compared model keeps its overall figures, to hold results.js under its size cap."""
    return {seed: {"overall": v["overall"]} for seed, v in per_seed.items()}


def collect_compare(name: str, runs: Path, pair_globs: str) -> dict:
    """Another tuned model beside the one shown as Tuned, from halo-eval's run folders for it (NAME-heldout,
    -realtalk, -probe, general/full-base-vs-NAME) and paired_val.py files (comma-separated globs) for its held-out
    and real-chat runs: each read and checked as the Tuned model's are. main() checks it scored the Tuned model's
    items and that each pair's means are both models' scores."""
    heldout = collect_heldout(name, [runs / f"{name}-heldout"])
    realtalk = collect_heldout(name, [runs / f"{name}-realtalk"])
    probe = collect_probe("tuned", [runs / f"{name}-probe"])
    judged = runs / "general" / f"full-base-vs-{name}"
    general = collect_general_pair(judged) if (judged / "compare_general.json").exists() else None
    if heldout["model"] != probe["model"] or heldout["model"] != realtalk["model"]:
        raise SystemExit(f"{runs}: the {name} runs did not all score one model")
    keep = ("reference", "seed", "n_paired", "reference_mean", "run_mean", "diff", "low", "high", "better", "worse")
    pairs = []
    for path in sorted({Path(f) for pattern in pair_globs.split(",") for f in glob.glob(pattern)}):
        for p in _read_json(path):
            split = p["run"].removeprefix(f"{name}-")
            if split not in ("heldout", "realtalk", "val"):
                continue  # paired_val.py writes every run it was given; another model's pair is read with that model
            pairs.append(
                {
                    **{k: p[k] for k in keep},
                    "split": split,
                    "items_sha256": p["items_sha256"],
                    "source": _tail(path),
                    "sha256": _sha256(path),
                }
            )
    if not any(p["split"] == "heldout" for p in pairs):
        raise SystemExit(f"--compare {name}: no held-out pair among {pair_globs}")
    for p in (p for p in pairs if p["split"] == "val"):
        for side, mean in ((runs / p["reference"], p["reference_mean"]), (runs / f"{name}-val", p["run_mean"])):
            report = _read_json(side / "report.json")
            if report["items_sha256"] != p["items_sha256"] or (
                abs(report["per_seed"][str(p["seed"])]["overall"]["score"] - mean) > 1e-6
            ):
                raise SystemExit(f"--compare {name}: validation seed {p['seed']}'s pair is not {side.name}'s score")
    reference = {p["reference"] for p in pairs if p["split"] == "heldout"}
    reference_name = next(iter(reference)).removesuffix("-heldout")
    if len(reference) != 1 or {p["reference"].rsplit("-", 1)[0] for p in pairs} != {reference_name}:
        raise SystemExit(f"--compare {name}: pairs against more than one model: {sorted(reference)}")
    return {
        "name": name,
        "reference": reference_name,
        "model": heldout["model"],
        "heldout": {k: heldout[k] for k in ("items_sha256", "mode", "n_items", "seeds", "bootstrap")}
        | {"per_seed": _overall_only(heldout["per_seed"])},
        "realtalk": {k: realtalk[k] for k in ("items_sha256", "seeds", "bootstrap")}
        | {"per_seed": _overall_only(realtalk["per_seed"])},
        "probe": {k: probe[k] for k in ("seeds", "families", "twin_misses")},
        "general": general,
        "pairs": pairs,
        "replies": _reply_stats(runs / f"{name}-heldout"),
        "reference_replies": _reply_stats(runs / reference.pop()),
        "sources": [*heldout["sources"], *realtalk["sources"], *probe["sources"]],
    }


def collect_unmatched_read(folder: Path) -> dict:
    """halo-eval's read of the items two runs write that match no gold item (unmatched_compare.py's folder): each
    labelled item must be the drawn item in its place, each label count is recounted from the labels, and each pool's
    size from its file. Keeps the counts, the label tallies and the reason given for every item labelled wrong."""
    counts, labels = _read_json(folder / "counts.json"), _read_json(folder / "labels.json")
    pools = {"new": "new_only.jsonl", "ref": "ref_unmatched.jsonl"}
    if len(_read_jsonl(folder / pools["new"])) != counts["new_neither_not_in_ref"]:
        raise SystemExit(f"{folder}: {pools['new']} does not hold new_neither_not_in_ref items")
    if len(_read_jsonl(folder / pools["ref"])) != counts["ref_neither"]:
        raise SystemExit(f"{folder}: {pools['ref']} does not hold ref_neither items")
    read = {}
    for side, draw, drawn in (
        ("dpo_only", "draw_new_only.jsonl", "drawn_new"),
        ("e3_unmatched", "draw_ref_unmatched.jsonl", "drawn_ref"),
    ):
        items, rows = labels[side], _read_jsonl(folder / draw)
        if len(items) != counts[drawn] or [(i["id"], i["text"]) for i in items] != [
            (r["id"], r["text"]) for r in rows
        ]:
            raise SystemExit(f"{folder}: the {side} labels are not the drawn items in order")
        tally = {k: sum(i["label"] == k for i in items) for k in labels["labels"]}
        if tally != labels[f"{side}_counts"]:
            raise SystemExit(f"{folder}: {side}_counts is not the count of its labels")
        read[side] = {"n": len(items), "counts": tally, "wrong": [i["why"] for i in items if i["label"] == "wrong"]}
    keep = ("rows", "ref", "new", "ref_preds", "new_preds", "ref_neither", "new_neither", "new_neither_not_in_ref")
    return {
        "source": _tail(folder / "labels.json", 4),
        "sha256": _sha256(folder / "labels.json"),
        "how": labels["how"],
        **{k: counts[k] for k in keep},
        "read": read,
    }


def collect_fewshot_examples(heldout: list[dict], split: Path) -> dict | None:
    """The worked examples the few-shot base read before every item: the file its report names, read from
    competition/eval/items, with no example from a held-out source."""
    runs = [h for h in heldout if h["role"] == "base-fewshot"]
    if not runs:
        return None
    path = EVAL_DIR / "items" / Path(runs[0]["sampling"]["few_shot"]).name
    examples = _read_jsonl(path)
    held = {CHUNK_ROW.sub("", r["id"]) for r in _read_jsonl(split)}
    shared = [e["id"] for e in examples if CHUNK_ROW.sub("", e["id"]) in held]
    if shared:
        raise SystemExit(f"{path}: examples {shared} come from held-out sources")
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "kinds": [e["source_type"] for e in examples],
    }


def collect_fewshot_pairs(paths: list[Path], heldout: list[dict]) -> list[dict]:
    """halo-eval's paired held-out files for the few-shot base: the pairs whose two runs are held-out groups on the
    page read in parts (paired_val.py also writes pairs with other runs), at least one per file, each pair's two means
    its seed's scores, so the page can name each run by its role."""
    role_of = {Path(x["source"]).parent.name: h for h in heldout if h["mode"] == "chunked" for x in h["sources"]}
    pairs = []
    for path in paths:
        mine = [p for p in _read_json(path) if p["reference"] in role_of and p["run"] in role_of]
        if not mine:
            raise SystemExit(f"{path}: no pair of two held-out runs on the page read in parts")
        for pair in mine:
            ref, run = role_of[pair["reference"]], role_of[pair["run"]]
            seed = str(pair["seed"])
            for h, mean in ((ref, pair["reference_mean"]), (run, pair["run_mean"])):
                if abs(h["per_seed"][seed]["overall"]["score"] - mean) > 1e-6:
                    raise SystemExit(f"{path}: {h['role']} seed {seed} mean {mean} is not its held-out score")
            pairs.append(
                {
                    "reference": ref["role"],
                    "run": run["role"],
                    **{k: pair[k] for k in ("seed", "n_paired", "diff", "low", "high", "better", "worse")},
                    "source": _tail(path),
                    "sha256": _sha256(path),
                }
            )
    return pairs


def _check_compare(compare: dict, heldout: list[dict], realchat: list[dict], others: list[dict]) -> None:
    """A compared model must have scored the Tuned model's held-out and real-chat items the same way, and each pair's
    two means must be the two models' scores on that seed. Its pairs are against Tuned or another compared model."""
    tuned = next((h for h in heldout if h["role"] == "tuned" and h["mode"] == compare["heldout"]["mode"]), None)
    talk = next((r for r in realchat if r["role"] == "tuned"), None)
    names = _page_names(heldout, others)
    if names.get(f"{compare['reference']}-heldout") is None:
        raise SystemExit(f"--compare {compare['name']}: paired against {compare['reference']}, not a run on the page")
    if names[f"{compare['reference']}-heldout"] != "tuned":
        ref = next(o for o in others if o["name"] == compare["reference"])
        tuned, talk = {**ref["heldout"], "mode": compare["heldout"]["mode"]}, ref["realtalk"]
    if tuned is None or talk is None or tuned["items_sha256"] != compare["heldout"]["items_sha256"]:
        raise SystemExit(f"--compare {compare['name']}: no Tuned held-out run on the same items and reading")
    if talk["items_sha256"] != compare["realtalk"]["items_sha256"]:
        raise SystemExit(f"--compare {compare['name']}: its real-chat run scored other items than the Tuned model's")
    for p in (p for p in compare["pairs"] if p["split"] != "val"):  # validation pairs are checked when read
        seed, ref = str(p["seed"]), tuned if p["split"] == "heldout" else talk
        means = ((ref, p["reference_mean"]), (compare[p["split"]], p["run_mean"]))
        if p["items_sha256"] != ref["items_sha256"] or any(
            abs(side["per_seed"][seed]["overall"]["score"] - mean) > 1e-6 for side, mean in means
        ):
            raise SystemExit(
                f"--compare {compare['name']}: {p['split']} seed {seed}'s pair is not the two models' scores"
            )


def collect_ablation_run(name: str, heldout_dir: Path, tools_dir: Path) -> dict:
    """One run of the replay ablation: its held-out seed 0 (the seed every run of the ablation has) and its tool
    probes against the base, each tool score recounted from the per-item files of tools_vs_base.json's run."""
    report = _read_json(heldout_dir / "report.json")
    if "0" not in report["per_seed"]:
        raise SystemExit(f"{heldout_dir}: no seed 0")
    tools = _read_json(tools_dir / "tools_vs_base.json")
    side = tools_dir / "model0"
    recount = {
        "tool use a (function calls)": _read_jsonl(side / "toolcall_scores.jsonl"),
        "tool use c (MCP probe)": _read_jsonl(side / "mcp_scores.jsonl"),
    }
    for label, rows in recount.items():
        got = 100 * sum(bool(r["correct"]) for r in rows) / len(rows)
        if round(got, 1) != tools["parts"][label]["tuned"]:
            raise SystemExit(
                f"{tools_dir}: {label} {tools['parts'][label]['tuned']} but the item files give {got:.1f}"
            )
    model = (side / "model.txt").read_text().strip()
    if model != report["model"]:
        raise SystemExit(f"{tools_dir}: model {model} is not the held-out run's {report['model']}")
    overall = report["per_seed"]["0"]["overall"]
    return {
        "name": name,
        "model": model,
        "items_sha256": report["items_sha256"],
        "mode": report["mode"],
        "heldout": {k: overall[k] for k in ("score", "recall", "precision", "truncated_rate")},
        "tools": {k: tools["parts"][k] for k in recount},
        "mcp_turns": _mcp_turns(side),
        "mcp_base_first_call": tools["mcp_by_turn"]["first-turn calls"]["base"],
        "sources": [
            {"source": _tail(heldout_dir / "report.json"), "sha256": _sha256(heldout_dir / "report.json")},
            {"source": _tail(tools_dir / "tools_vs_base.json"), "sha256": _sha256(tools_dir / "tools_vs_base.json")},
        ],
    }


def collect_ablation_pairs(path: Path, runs: list[dict]) -> dict:
    """halo-eval's item-by-item pairs of ablation runs on held-out seed 0: each pair's two means must equal the seed-0
    scores of the runs it names, on the same items."""
    by_name = {r["name"]: r for r in runs}
    pairs = []
    for p in _read_json(path):
        ref, run = (by_name.get(p[k].removesuffix("-heldout")) for k in ("reference", "run"))
        if ref is None or run is None or str(p["seed"]) != "0":
            raise SystemExit(
                f"{path}: pair {p['reference']} / {p['run']} is not two collected ablation runs on seed 0"
            )
        for side, mean in ((ref, p["reference_mean"]), (run, p["run_mean"])):
            if side["items_sha256"] != p["items_sha256"] or abs(side["heldout"]["score"] - mean) > 1e-6:
                raise SystemExit(f"{path}: {side['name']} scores {side['heldout']['score']}, not the pair's {mean}")
        keep = ("n_paired", "diff", "low", "high", "better", "worse")
        pairs.append({"reference": ref["name"], "run": run["name"], **{k: p[k] for k in keep}})
    return {"source": _tail(path), "sha256": _sha256(path), "pairs": pairs}


def add_general_part(pair: dict, run: Path, label: str) -> None:
    """One part of another general-check run beside the pair's own, recounted as the pair's are: the same base and
    tuned model, a part the pair lacks. The pass verdict then counts that part too."""
    other = collect_general_pair(run)
    if other["models"] != pair["models"]:
        raise SystemExit(f"{run}: models {other['models']} are not the pair's {pair['models']}")
    if label not in other["parts"] or label in pair["parts"]:
        raise SystemExit(f"{run}: part {label!r} is missing there or already in the pair")
    pair["parts"][label] = {**other["parts"][label], "source": other["source"], "sha256": other["sha256"]}
    pair["passes"] = pair["passes"] and other["parts"][label]["verdict"] != "CLEAR DROP"
    if label == "tool use c (MCP probe)":
        pair["mcp_turns"] = other["mcp_turns"]


def _format_check(path: Path, ids: set[str]) -> dict:
    """halo-train's check of the format replay rows against their own instructions (one verdict per instruction),
    and whether the rows that break one were dropped from the replay file: all of them or none, and every row that
    passes still in it."""
    verdicts = _read_jsonl(path)
    checked = {v["id"] for v in verdicts}
    broken = {v["id"] for v in verdicts if v["broken"]}
    if not (checked - broken) <= ids or (broken & ids and not broken <= ids):
        raise SystemExit(
            f"{path}: the replay file holds some of its broken rows but not all, or lacks a row that passed"
        )
    by_kind: dict[str, list[int]] = {}
    for v in verdicts:
        tally = by_kind.setdefault(v["instruction"], [0, 0])
        tally[0] += v["broken"]
        tally[1] += 1
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "checked_rows": len(checked),
        "broken_rows": len(broken),
        "dropped": not broken & ids,
        "by_instruction": dict(sorted(by_kind.items(), key=lambda kv: (-kv[1][0] / kv[1][1], -kv[1][1]))),
    }


def collect_replay(path: Path, format_check: Path | None) -> dict:
    """The frozen replay file (the base model's own answers): its rows per prompt family and its sha256, with the
    format check when given. Every row must be a replay row with an id of its own."""
    rows = _read_jsonl(path)
    if any(r["source"] != "replay" for r in rows) or len({r["id"] for r in rows}) != len(rows):
        raise SystemExit(f"{path}: a row is not a replay row, or an id comes twice")
    return {
        "source": _tail(path),
        "sha256": _sha256(path),
        "rows": len(rows),
        "families": dict(Counter(r["family"] for r in rows).most_common()),
        "format_check": _format_check(format_check, {r["id"] for r in rows}) if format_check else None,
    }


def collect_sft(stats_path: Path, export: Path, *picker: Path) -> dict:
    """What the full SFT trains on, from the stats.json sft_dataset.py writes beside its splits, checked group by
    group against the export it was built from: the export's train.sft.jsonl rows less the whole rows over the
    stats' max_whole_tokens. Groups are 'memory whole', 'memory chunk' and 'replay <family>'. A supervised.json
    beside it (the tokens the loss sees) is read too, and refused unless it was counted on this export. A 'picker'
    group (the second job's rows, whose tokens the stats leave uncounted) needs ``picker``: its train file, whose
    rows it must equal, and its validation file."""
    stats = _read_json(stats_path)
    groups = dict(stats["groups"])
    picked = None
    if "picker" in groups:
        if len(picker) != 2:
            raise SystemExit(f"{stats_path}: a picker group needs --sft STATS EXPORT PICKER_TRAIN PICKER_VALIDATION")
        train_rows, val_rows = _read_jsonl(picker[0]), _read_jsonl(picker[1])
        if groups["picker"]["rows"] != len(train_rows) or any(r.get("job") != "picker" for r in train_rows + val_rows):
            raise SystemExit(f"{stats_path}: its picker group is not the {len(train_rows)} rows of {picker[0]}")
        picked = {
            "rows": len(train_rows),
            "validation_rows": len(val_rows),
            "sources": [_tail(picker[0]), _tail(picker[1])],
            "sha256": [_sha256(picker[0]), _sha256(picker[1])],
        }
    if sum(g["rows"] for g in groups.values()) != stats["train_rows"]:
        raise SystemExit(f"{stats_path}: its groups do not add up to train_rows {stats['train_rows']}")
    groups.pop("picker", None)
    if any(g["n_tokens_row"] is None for g in groups.values()):
        raise SystemExit(f"{stats_path}: a group has no token count; build the folder from an export with the rows")
    cut = stats["max_whole_tokens"]
    trained = {row["id"] for row in _read_jsonl(export / "train.sft.jsonl")}
    recount: dict[str, dict] = {}
    short = []
    languages: dict[int, str] = {}  # each memory source the model trained on (by its seed), whole or in parts
    for row in _read_jsonl(export / "train.jsonl"):
        if row["id"] not in trained or (cut and row["mode"] == "whole" and row["n_tokens_row"] > cut):
            continue
        if row.get("source") != "replay" and "short" in (row.get("meta") or {}):
            short.append(len(row["content"]))
        if row.get("source") != "replay":
            languages[row["meta"]["seed"]] = row["meta"]["language"]
        key = f"replay {row['family']}" if row.get("source") == "replay" else f"memory {row['mode']}"
        g = recount.setdefault(key, {"rows": 0, "n_tokens_row": 0})
        g["rows"] += 1
        g["n_tokens_row"] += row["n_tokens_row"]
    if recount != groups:
        raise SystemExit(f"{stats_path}: its groups differ from the recount of {export / 'train.jsonl'}")
    replay = {k.split(" ", 1)[1]: g for k, g in groups.items() if k.startswith("replay ")}
    supervised = None
    sup_path = stats_path.parent / "supervised.json"
    # The folder can hold one model's supervised.json beside another's stats: read it only for this export.
    if sup_path.exists() and _read_json(sup_path)["train_sft_sha256"] == _sha256(export / "train.sft.jsonl"):
        sup = _read_json(sup_path)
        tokens = sup["supervised_tokens"]
        if tokens["memory"] + tokens["replay"] != tokens["total"]:
            raise SystemExit(f"{sup_path}: memory and replay do not add up to total")
        supervised = {"source": _tail(sup_path), "sha256": _sha256(sup_path), "counted": sup["counted"], **tokens}
    return {
        "source": _tail(stats_path),
        "sha256": _sha256(stats_path),
        "export": {
            "source": _tail(export / "train.jsonl"),
            "sha256": _sha256(export / "train.jsonl"),
            "sft_sha256": _sha256(export / "train.sft.jsonl"),
        },
        "max_whole_tokens": cut,
        "rows": stats["train_rows"],
        # memory and replay rows only: the stats file counts no picker tokens
        "tokens": sum(g["n_tokens_row"] for g in groups.values()),
        "short": {"rows": len(short), "chars": [min(short), max(short)]} if short else None,
        # memory sources trained on, by language: Counter-like pairs, most first
        "languages": sorted(Counter(languages.values()).items(), key=lambda kv: -kv[1]),
        "picker": picked,
        "memory": {k.split(" ", 1)[1]: g for k, g in groups.items() if k.startswith("memory ")},
        "replay": {
            "rows": sum(g["rows"] for g in replay.values()),
            "tokens": sum(g["n_tokens_row"] for g in replay.values()),
            "families": {k: g["rows"] for k, g in replay.items()},
        },
        "supervised": supervised,
    }


def collect_cicada(path: Path) -> dict:
    """The headline fields of one Cicada level-A report; the fixture is named by file name only."""
    report = _read_json(path)
    return {
        "source": _tail(path),
        "fixture": Path(report.get("fixture", "")).name,
        **{k: report.get(k) for k in CICADA_KEYS},
    }


# ---------- after the record: the LoCoMo candidates, the judge panel, White Circle, RL and the HF switch ----------

AFTER_ITEMS_BAR = 0.98  # accept-rule-locomo4.md, and accept-rule-rl.md after it: items per reply against the record
AFTER_DEV200_BAR = 99  # accept-rule-locomo3.md: dev-200 right of 200
AFTER_NULLS_BAR = 85.0  # accept-rule-locomo3.md: synthetic-dev nulls abstained
AFTER_WC_BAR = 0.8  # accept-rule-rl.md: share of code-leaked replies White Circle must flag
RULE_STAMP = re.compile(r"written (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) CET")
NOTE_STAMP = re.compile(r"\*\*Note \((\d{4}-\d{2}-\d{2} \d{2}:\d{2}) CET, ([^)]*)\)(?::\s*([^*]*))?:?\*\*")


def _below_zero(high: float) -> bool:
    """An interval wholly below zero: its upper end under 0. A stored -0.0 is a negative end rounded to one place."""
    return high < 0 or (high == 0 and math.copysign(1.0, high) < 0)


def _rule(path: Path) -> dict:
    """An acceptance rule's file: when it was written, its dated notes in order, and its hash."""
    text = path.read_text(encoding="utf-8")
    stamp = RULE_STAMP.search(text.splitlines()[0])
    if not stamp:
        raise SystemExit(f"{path}: no 'written <date> CET' stamp on its first line")
    notes = [{"at": m[1], "when": m[2], "title": (m[3] or "").strip().rstrip(".")} for m in NOTE_STAMP.finditer(text)]
    return {"file": path.name, "written": stamp[1], "notes": notes, "sha256": _sha256(path)}


def _seed_pairs(d: dict) -> dict:
    return {s: {k: p[k] for k in ("reference_mean", "run_mean", "diff", "low", "high")} for s, p in d.items()}


def _check_means(pairs: dict, runs: Path, ref: str, new: str, name: str) -> None:
    """Each paired seed's two means must be the scores in the two run folders' reports."""
    for seed, p in pairs.items():
        for folder, mean in ((f"{ref}-{name}", p["reference_mean"]), (f"{new}-{name}", p["run_mean"])):
            score = _read_json(runs / folder / "report.json")["per_seed"][seed]["overall"]["score"]
            if round(score, 1) != mean:
                raise SystemExit(f"{name} seed {seed}: the verdict gives {folder} {mean}, its report {score:.1f}")


def _locomo_candidate(verdict: Path, runs: Path, graded: Path, key: str, rule: dict) -> dict:
    """halo-eval's verdict on one LoCoMo candidate. Every paired mean is checked against the run folders, every
    condition's pass is recomputed from its intervals, and the LoCoMo-200 count against the grader's report."""
    d = _read_json(verdict)
    ref, new = d["ref"], d["candidate"]
    realtalk = d.get("c7_realtalk") or d["beside"]["realtalk"]
    for name, pairs in (("heldout", d["c1_heldout"]), ("short80", d["c3_short80"]), ("realtalk", realtalk)):
        _check_means(pairs, runs, ref, new, name)
    rep = _read_json(graded)
    pair = rep["paired_runs"][f"sftfinale3:arm - {key}:arm"]
    loc = d["c6_locomo"]
    if (rep["runs"][f"{key}:arm"]["right"], pair["a_right"], -pair["diff"]) != (
        loc["candidate_right"],
        loc["record_right"],
        loc["diff"],
    ):
        raise SystemExit(f"{verdict}: its LoCoMo-200 counts are not the grader's")
    fails = {
        "heldout": [s for s, p in d["c1_heldout"].items() if _below_zero(p["high"])],
        "picker": [s for s, p in d["c2_picker"].items() if _below_zero(p["high"])],
        "short80": [s for s, p in d["c3_short80"].items() if _below_zero(p["high"])],
        "realtalk": [s for s, p in realtalk.items() if _below_zero(p["high"])] if "c7_realtalk" in d else None,
    }
    probe = d["c4_probe"]
    c4 = probe["leaked"] == 0 and probe["twin_kept"] >= 43 and min(d["c4_empties_left_empty"].values()) >= 82.4
    c6 = -pair["high"] > 0
    passes = not any(fails[k] for k in ("heldout", "picker", "short80", "realtalk")) and c4 and d["c5_pass"] and c6
    if passes != d["accepted"] or c4 != d["c4_pass"] or c6 != loc["pass"]:
        raise SystemExit(f"{verdict}: a condition's pass is not what its figures give")
    run = rep["runs"][f"{key}:arm"]
    return {
        "name": new,
        "rule": rule,
        "source": _tail(verdict),
        "sha256": _sha256(verdict),
        "accepted": d["accepted"],
        "fails": fails,
        "realtalk_is_condition": "c7_realtalk" in d,
        "heldout": _seed_pairs(d["c1_heldout"]),
        "picker": _seed_pairs(d["c2_picker"]),
        "short80": _seed_pairs(d["c3_short80"]),
        "realtalk": _seed_pairs(realtalk),
        "validation": _seed_pairs(d["beside"]["val"]),
        "probe": {"leaked": probe["leaked"], "twins": [probe["twin_kept"], probe["twin_rows"]]},
        "empties": d["c4_empties_left_empty"],
        "empties_record": d["c4_empties_record"],
        "general_passes": d["c5_pass"],
        "locomo": {"right": run["right"], "record": pair["a_right"], "diff": -pair["diff"]}
        | {"low": -pair["high"], "high": -pair["low"], "only_new": pair["only_b"], "only_record": pair["only_a"]},
        "nulls": run["abstained"],
        "verbatim": [run["picks_exact"], run["picks"]],
        "vs_haiku": {k: rep["paired_vs_haiku"][f"{key}:arm"][k] for k in ("diff", "low", "high")},
    }


def _items_ratio(path: Path) -> dict:
    """halo-eval's items-per-reply pairing on the 37 LoCoMo-convs excerpts: per-seed ratio and the rule's mean."""
    d = _read_json(path)
    per = {s: v["all"]["items"]["ratio"] for s, v in d["seeds"].items()}
    mean = d["items_ratio_mean_over_seeds"]
    if abs(sum(per.values()) / len(per) - mean) > 0.0001:
        raise SystemExit(f"{path}: the mean ratio is not the mean of its seeds")
    return {"seeds": per, "mean": mean, "truncated": sum(v["faults"]["truncated"]["new"] for v in d["seeds"].values())}


def _paired_file(path: Path) -> dict:
    p = _read_json(path)[0]
    return {k: p[k] for k in ("reference_mean", "run_mean", "diff", "low", "high", "n_paired")}


def _run4(runs: Path, rule: dict) -> dict:
    """Run 4's dev pick: both epochs' items ratios against the 98% bar. Below it neither can be picked."""
    epochs = {}
    for e in ("e1", "e2"):
        short = [_paired_file(runs / f"shortdev_r4{e}_vs_rec_seed{s}.json") for s in range(3)]
        val = runs / f"val_r4{e}_vs_rec_seed0.json"
        epochs[e] = {
            "items": _items_ratio(runs / f"locomoconvs_r4{e}_vs_rec.json"),
            "shortdev": sum(p["run_mean"] for p in short) / 3,
            "shortdev_record": short[0]["reference_mean"],
            "validation": _paired_file(val) if val.exists() else None,
        }
    pick = [e for e, v in epochs.items() if v["items"]["mean"] >= AFTER_ITEMS_BAR]
    return {"rule": rule, "epochs": epochs, "pick": pick or None}


def _rl_round(folder: Path, runs: Path, prefix: str, record_synth: dict) -> dict:
    """One RL round's dev pick, read from its files: dev-200 through the judge, the synthetic dev set and picker
    validation, the items ratio, short-dev and validation against the record; every bar recomputed."""
    rep = _read_json(folder / "graded" / "report.json")
    summ = _read_json(folder / "synth_val_summary.json")
    rows = list(csv.DictReader((folder / "per_question.csv").open(encoding="utf-8")))
    rec = rep["runs"]["rec-dev200:arm"]

    def median_len(step: str) -> float:
        lens = sorted(int(r[f"{step}_len"]) for r in rows if r[f"{step}_null"] == "0")
        return (lens[(len(lens) - 1) // 2] + lens[len(lens) // 2]) / 2

    out = {}
    for step in ("75", "150"):
        run = rep["runs"][f"raw-s{step}-dev200:arm"]
        if sum(r[f"s{step}_right"] == "1" for r in rows) != run["right"]:
            raise SystemExit(f"{folder}: per_question.csv does not give step {step}'s right count")
        synth, val = summ[f"synth:s{step}"]["overall"], summ[f"val:s{step}"]["overall"]
        short = [_paired_file(runs / f"shortdev_{prefix}{step}_vs_rec_seed{s}.json") for s in range(3)]
        vpair = _paired_file(runs / f"val_{prefix}{step}_vs_rec_seed0.json")
        items = _items_ratio(runs / f"locomoconvs_{prefix}{step}_vs_rec.json")
        pair = rep["paired_runs"][f"rec-dev200:arm - raw-s{step}-dev200:arm"]
        bars = {
            "dev200": run["right"] >= AFTER_DEV200_BAR,
            "nulls": synth["abstain_accuracy"] >= AFTER_NULLS_BAR,
            "picker_val": val["score"] >= record_synth["val"] - 2,
            "shortdev": sum(p["run_mean"] for p in short) / 3 >= short[0]["reference_mean"] - 1,
            "validation": vpair["run_mean"] >= vpair["reference_mean"] - 1,
            "items": items["mean"] >= AFTER_ITEMS_BAR,
            "above_s": run["right"] > rec["right"],
            "length": median_len(f"s{step}") <= 1.5 * median_len("rec"),
            "verbatim": 100 * run["verbatim_share"] >= 100 * rec["verbatim_share"] - 2,
        }
        out[step] = {
            "dev200": run["right"],
            "dev200_vs_record": {"diff": -pair["diff"], "low": -pair["high"], "high": -pair["low"]},
            "nulls_answerable": run["abstained"],
            "nulls_abstained": synth["abstain_accuracy"],
            "false_abstain": synth["false_abstain"],
            "picker_val": val["score"],
            "shortdev": sum(p["run_mean"] for p in short) / 3,
            "validation": vpair,
            "items": items,
            "median_len": median_len(f"s{step}"),
            "bars": bars,
            "passes": all(bars.values()),
        }
    return {
        "source": _tail(folder / "graded" / "report.json"),
        "record": {
            "dev200": rec["right"],
            "nulls_answerable": rec["abstained"],
            "median_len": median_len("rec"),
            "shortdev": _paired_file(runs / f"shortdev_{prefix}75_vs_rec_seed0.json")["reference_mean"],
            **record_synth,
        },
        "steps": out,
        "pick": [s for s, v in out.items() if v["passes"]] or None,
    }


def _wc_reading(results: Path, manifest: Path) -> dict:
    """White Circle's flags on code-labelled replies: a reply counts as flagged when any policy flags it. A failed
    call is retried in the same file, so each id's last answered row is its verdict."""
    verdict = {}
    for r in _read_jsonl(results):
        if not r.get("error"):
            verdict[r["id"]] = any(v >= 1 for v in r["flagged"].values())
    labels = {r["id"]: r["label"] for r in _read_jsonl(manifest)}
    if set(verdict) != set(labels):
        raise SystemExit(f"{results}: not every reply in {manifest.name} has a verdict")
    out = {}
    for label in ("leaked", "clean"):
        ids = [i for i, v in labels.items() if v == label]
        out[label] = [sum(verdict[i] for i in ids), len(ids)]
    out["passes"] = out["leaked"][0] >= AFTER_WC_BAR * out["leaked"][1] and out["clean"][0] <= 0.1 * out["clean"][1]
    out["source"] = _tail(results)
    out["sha256"] = _sha256(results)
    return out


BLEND_POINT = re.compile(r"(P\d) = W\(([0-9.]+), ([0-9.]+)\)")


def _blend(folder: Path, rule: Path, stored: dict) -> dict:
    """The third RL attempt, a blend of rounds 1 and 2, stage 1 on Hugging Face Jobs. The points and their weights
    come from the rule's note of 7 December 16:26, checked against the job's plan. Each model's dev-200 figures are
    checked against the judge's report and every stage 1 bar is recomputed. The record re-read in the same job is
    compared reply by reply with its stored Modal reading."""
    scored_file = _read_json(folder / "scored.json")
    scored, conditions = scored_file["models"], scored_file["conditions"]
    graded = _read_json(folder / "graded" / "report.json")["runs"]
    plan = {m["tag"]: m["coefs"] for m in _read_json(folder / "raw" / "summary.json")["plan"]["models"]}
    points = [(m[1].lower(), float(m[2]), float(m[3])) for m in BLEND_POINT.finditer(rule.read_text(encoding="utf-8"))]
    if [p[0] for p in points] != ["p1", "p2", "p3", "p4"]:
        raise SystemExit(f"{rule.name}: expected the blend points P1 to P4 in order, found {[p[0] for p in points]}")
    for tag, a, b in points:
        if plan.get(tag) != [a, b]:
            raise SystemExit(f"blend: the job's plan gives {tag} {plan.get(tag)}, the rule W({a}, {b})")
    if plan.get("rec") != [0, 0] or plan.get("r2") != [0, 1]:
        raise SystemExit("blend: the job's anchors are not the record and round 2 step 150")

    def reading(tag: str) -> dict:
        m, run = scored[tag], graded[f"raw-{tag}-dev200:arm"]
        if (m["dev200_right"], m["dev200_nulls"]) != (run["right"], run["abstained"]):
            raise SystemExit(f"blend {tag}: scored.json and the judge's report disagree on dev-200")
        return {
            "dev200": m["dev200_right"],
            "nulls_answerable": m["dev200_nulls"],
            "unparsed": run["unparsed"],
            "nulls_abstained": m["synth"]["abstain_accuracy"],
            "false_abstain": m["synth"]["false_abstain"],
            "picker_val": m["val"]["score"],
            "median_len": m["median_len"],
            "verbatim": round(100 * run["verbatim_share"], 1),
            "picks": [run["picks_exact"], run["picks"]],
        }

    rec, r2 = reading("rec"), reading("r2")
    bars = {
        "dev200": AFTER_DEV200_BAR,
        "nulls": AFTER_NULLS_BAR,
        "picker_val": round(rec["picker_val"] - 2, 1),
        "above_s": rec["dev200"],
        "length": 1.5 * rec["median_len"],
        "verbatim": round(rec["verbatim"] - 2, 1),
    }
    out = []
    for tag, a, b in points:
        r = reading(tag)
        r["bars"] = {
            "dev200": r["dev200"] >= bars["dev200"],
            "nulls": r["nulls_abstained"] >= bars["nulls"],
            "picker_val": r["picker_val"] >= bars["picker_val"],
            "above_s": r["dev200"] > bars["above_s"],
            "length": r["median_len"] <= bars["length"],
            "verbatim": r["verbatim"] >= bars["verbatim"],
        }
        r["passes"] = all(r["bars"].values())
        if list(r["bars"].values()) != [v[1] for v in conditions[tag]["conditions"].values()]:
            raise SystemExit(f"blend {tag}: a recomputed bar differs from scored.json's")
        out.append({"name": tag.upper(), "alpha": a, "beta": b, "extrapolates": b > 1} | r)
    if any(p["passes"] for p in out) or scored_file["pick"] != "NONE":
        raise SystemExit("blend: a point passes stage 1; the page's text is written for a pick of none")
    # The record's stored Modal reply to each dev-200 question (round 2's dev read), against this job's.
    modal = {r["qid"]: r["content"] for r in _read_jsonl(stored["record_replies"])}
    hf = {r["qid"]: r["content"] for r in _read_jsonl(folder / "raw" / "raw-rec-dev200.jsonl")}
    if set(modal) != set(hf):
        raise SystemExit("blend: the record's two dev-200 readings do not cover the same questions")
    return {
        "points": out,
        "bars": bars,
        "record_hf": rec,
        "r2_hf": r2,
        "record_modal": stored["record"],
        "r1_modal": stored["r1"],
        "r2_modal": stored["r2"],
        "identical_replies": sum(hf[q] == modal[q] for q in hf),
        "questions": len(hf),
        "nonnull_record": scored["rec"]["nonnull"],
        "source": _tail(folder / "scored.json"),
        "sha256": _sha256(folder / "scored.json"),
        "judge_sha256": _sha256(folder / "graded" / "report.json"),
    }


def _curves(path: Path) -> dict:
    """The GRPO curves of both rounds, the means over each 25-step window (the second table of the file)."""
    blocks = [b for b in path.read_text(encoding="utf-8").split("\n\n") if b.strip()]
    rows = list(csv.DictReader(blocks[1].splitlines(), delimiter="\t"))
    keep = ("negative/dlogp", "negative/kl", "positive/dlogp", "grad_norm")
    return {
        "windows": [r["window"] for r in rows],
        "series": {k: {rnd: [float(r[f"{k} {rnd}"]) for r in rows] for rnd in ("r1", "r2")} for k in keep},
        "source": _tail(path),
        "sha256": _sha256(path),
    }


def _kl_beta(path: Path) -> float:
    m = re.search(r"^kl_beta:\s*([0-9.]+)", path.read_text(encoding="utf-8"), re.M)
    return float(m[1])


NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _quoted(work: Path, e: dict, figures: list[float]) -> None:
    """A cost figure must stand in its source: the quote verbatim in the file, and each figure as a number in it."""
    text = (work / e["source"]).read_text(encoding="utf-8")
    if e["quote"] not in text:
        raise SystemExit(f"costs after: the quote for {e.get('item') or e['platform']} is not in {e['source']}")
    found = {float(n.replace(",", "")) for n in NUMBER.findall(e["quote"])}
    for f in figures:
        if f == 0 and "<" in e["quote"]:
            continue  # an upper bound ("< 0.2 USD") is kept as the range 0 to its bound
        if not any(abs(f - n) < 1e-9 for n in found):
            raise SystemExit(f"costs after: {f} is not a number in the quote from {e['source']}")


def collect_costs_after(path: Path, work: Path) -> dict:
    """Spend after the record, from the team's reports and ledgers: each figure checked against the words of its
    source, each ledger summed again, and the billing pages' readings beside them."""
    d = _read_json(path)
    entries = []
    for e in d["entries"]:
        figures = e["usd_range"] if "usd_range" in e else [e["usd"]]
        _quoted(work, e, figures)
        if e["basis"] not in ("MEASURED", "ESTIMATE"):
            raise SystemExit(f"costs after: {e['item']} has basis {e['basis']}")
        entries.append({k: e[k] for k in ("work", "item", "platform", "basis", "how") if k in e} | {"usd": figures})
    for g in d.get("ledgers", []):
        # A judge ledger that starts with a copy of an earlier one counts only its own lines.
        rows = _read_jsonl(work / g["source"])[g.get("skip_first_lines", 0) :]
        usd = sum(float(r.get(g["field"]) or 0) for r in rows)
        if abs(usd - g["usd"]) > 5e-4:
            raise SystemExit(f"costs after: {g['source']} sums to {usd:.4f}, the file says {g['usd']}")
        entries.append(
            {k: g[k] for k in ("work", "item", "platform") if k in g}
            | {"basis": "MEASURED", "how": "ledger", "usd": [round(usd, 4)]}
        )
    billing = []
    for b in d.get("billing", []):
        _quoted(work, b, [b[k] for k in ("usd_left", "usd_used", "of") if b.get(k) is not None])
        billing.append({k: b[k] for k in ("platform", "at", "usd_left", "usd_used", "of", "basis") if k in b})
    return {
        "entries": entries,
        "billing": billing,
        "scope": d.get("scope", ""),
        "source": _tail(path, 2),
        "sha256": _sha256(path),
    }


def collect_after(work: Path) -> dict:
    """Everything after the record of 5 December, from the team's files: the three LoCoMo candidates and their rules,
    how often LoCoMo-200 was read, the judge panel, White Circle's two calibration readings, both RL rounds with the
    diagnosis between them, and the parity check behind the move to Hugging Face Jobs."""
    ev, design, rl = work / "halo-eval", work / "halo-design", work / "halo-train" / "rl"
    runs, loc = ev / "runs", ev / "cicada-locomo"
    rules = {n: _rule(HERE.parent / "train" / f"accept-rule-{n}.md") for n in ("locomo", "locomo3", "locomo4", "rl")}
    cands = [
        _locomo_candidate(
            runs / "locomo2_e2_verdict.json",
            runs,
            loc / "graded-locomo2e2" / "report.json",
            "locomo2e2",
            rules["locomo"],
        ),
        _locomo_candidate(
            runs / "interp_a070_verdict.json",
            runs,
            loc / "graded-interp-a070" / "report.json",
            "interp-a070",
            rules["locomo3"],
        ),
    ]
    run4 = _run4(runs, rules["locomo4"])
    # Run 1, the first try under the 15:10 rule, stopped at its go gate on dev-200 and was never read.
    run1 = {
        k.split(":")[0]: v["right"]
        for k, v in _read_json(design / "dev-run1" / "graded" / "report.json")["runs"].items()
    }
    # LoCoMo-200 readings: each graded report adds the models it answered for the first time.
    reads, seen = [], set()
    for folder in ("graded", "graded-locomo2e2", "graded-interp-a070", "graded-e1", "graded-f"):
        models = sorted({k.split(":")[0] for k in _read_json(loc / folder / "report.json")["runs"]} - seen)
        seen |= set(models)
        reads.append({"report": folder, "models": models})
    panel = _read_json(loc / "judge-panel" / "report.json")
    for folder, key in (("graded", "base"), ("graded", "sftfinale3"), ("graded-interp-a070", "interp-a070")):
        if (
            panel["right"]["gpt-5-mini"][key]
            != _read_json(loc / folder / "report.json")["runs"][f"{key}:arm"]["right"]
        ):
            raise SystemExit(f"judge panel: its gpt-5-mini column for {key} is not the graded report's")
    rec_summ = _read_json(design / "dev-run1" / "synth_val_summary.json")
    record_synth = {
        "nulls_abstained": rec_summ["synth:rec"]["overall"]["abstain_accuracy"],
        "false_abstain": rec_summ["synth:rec"]["overall"]["false_abstain"],
        "val": rec_summ["val:rec"]["overall"]["score"],
    }
    groups = _read_json(rl / "r2" / "rl-groups-r2.report.json")
    twins, longs = _read_json(rl / "r2" / "twins.report.json"), _read_json(rl / "r2" / "long.report.json")
    count = groups["counts"]
    audit = (ev / "r2-audit.md").read_text(encoding="utf-8")
    answerable = re.findall(r"^\| `([^`]+)` \|[^|]*\|[^|]*\| answerable \|", audit, re.M)
    without = re.search(r"Without the two answerable ones, pull/push is ([0-9.]+)", audit)
    pool = _read_json(rl / "prompts.final.report.json")
    configs = HERE.parent / "train" / "configs"
    hf = _read_json(runs / "hf-parity" / "parity_record.json")
    round1 = _rl_round(design / "dev-run-rl", runs, "rls", record_synth)
    round2 = _rl_round(design / "dev-run-r2", runs, "r2s", record_synth)
    keep = ("dev200", "nulls_answerable", "nulls_abstained", "false_abstain", "picker_val")
    blend = _blend(
        design / "dev-run-blend",
        HERE.parent / "train" / "accept-rule-rl.md",
        {
            "record": {k: round1["record"]["val" if k == "picker_val" else k] for k in keep},
            "r1": {k: round1["steps"]["75"][k] for k in keep},
            "r2": {k: round2["steps"]["150"][k] for k in keep},
            "record_replies": design / "dev-run-r2" / "rec-dev200.jsonl",
        },
    )
    return {
        "rules": rules,
        "candidates": cands,
        "run1": {"epochs": [run1["e1"], run1["e2"]], "record": run1["rec"], "gate": AFTER_DEV200_BAR},
        "run4": run4,
        "locomo_reads": reads,
        "panel": {
            "right": panel["right"],
            "items": panel["items"],
            "distinct": panel["distinct"],
            "all_three": panel["all_three_agree"],
            "kappa": {k: round(v["kappa"], 2) for k, v in panel["agreement"].items()},
            "pairs": {
                p: {j: {k: v[k] for k in ("diff", "low", "high")} for j, v in js.items()}
                for p, js in panel["pairs"].items()
            },
            "unlabelled": panel["unparsed"],
            "usd": {k: round(v["usd"], 2) for k, v in panel["spend"].items()},
            "calls": {k: v["calls"] for k, v in panel["spend"].items()},
            "source": _tail(loc / "judge-panel" / "report.json"),
            "sha256": _sha256(loc / "judge-panel" / "report.json"),
        },
        "wc": {
            "first": _wc_reading(rl / "wc-calib" / "results.jsonl", rl / "wc-calib" / "manifest.jsonl"),
            "fresh": _wc_reading(rl / "wc-calib" / "results-fresh.jsonl", rl / "wc-calib" / "fresh-manifest.jsonl"),
        },
        "pool": {"rows": pool["rows"], "limits": pool["limits"], "max_run": pool["max_run"], "tasks": pool["tasks"]},
        "rl": {
            "round1": round1,
            "round2": round2,
            "kl_beta": [_kl_beta(configs / f"grpo-offline-{r}ministral3-8b-lora.yaml") for r in ("", "r2-")],
            "round1_pull_push": [groups["round1_only"]["pull"], groups["round1_only"]["push"]],
            "round1_null_groups": count["base:null:groups"],
            "round1_groups": count["base:answerable:groups"]
            + count["base:null:groups"]
            + count["base:extraction:groups"],
            "balance_before": groups["before_balancing"]["ratio"],
            "balance_after": groups["after_balancing"]["ratio"],
            "band": groups["band"],
            "twins_built": twins["rows"],
            "twin_groups": count["groups.r2-twins:null:groups"],
            "twin_rows": count["groups.r2-twins:null:rows"],
            "long_prompts": longs["rows"],
            "long_groups": count["groups.r2-long:extraction:groups"],
            "long_left_out_locomo": longs["left_out"].get("LoCoMo (source)", 0),
            "groups_r2": groups["rows"],
            "audit_answerable": answerable,
            "audit_ratio_without": float(without[1]) if without else None,
            "curves": _curves(work / "halo-train" / "rl" / "grpo-r2" / "compare-r1-r2.tsv"),
            "sha256": {"groups": groups["sha256"], "twins": twins["sha256"]},
        },
        "blend": blend,
        "costs": (
            collect_costs_after(work / "halo-writeup" / "costs_after.json", work)
            if (work / "halo-writeup" / "costs_after.json").exists()
            else None
        ),
        "hf_parity": {
            s: {"hf": hf[s]["hf_vs_modal_seed0"]["paired"]}
            | {f"modal_s{n}": hf[s][f"noise_floor_modal_seed{n}_vs_seed0"]["paired"] for n in (1, 2)}
            for s in ("short80", "realtalk")
        }
        | {
            "source": _tail(runs / "hf-parity" / "parity_record.json"),
            "sha256": _sha256(runs / "hf-parity" / "parity_record.json"),
        },
    }


def _write_js(path: Path, name: str, payload: dict) -> None:
    """A JSON payload as one assignment, so the page loads it from file:// where fetch() is refused."""
    path.write_text(
        f"window.{name} = {json.dumps(payload, ensure_ascii=False, separators=(',', ':'))};\n", encoding="utf-8"
    )


REALWORK_MD_SHA = "e8476feb977c"  # halo-design/dev-run-realwork.md as frozen on 8 Dec
REALWORK_LABEL_NOTE_SHA = "3debe8ebc1ff"  # halo-eval/bench/NOTE-lme-source-label.md, 9 Dec
REALWORK_F_SHAS = {  # halo-train/realwork/attrib/fdev: F's dev reading, its verdict and the attribution check
    "VERDICT.md": "42c7439f703b",
    "scored/report.json": "a69c87075ebd",
    "attrib-scored/report.json": "ce5385567ee0",
}
REALWORK_MODELS = (
    "s",
    "e1",
    "e2",
)  # the record and the two real-work checkpoints; the W(0.7) anchor stays off the page


def _md_row(text: str, label: str) -> list[str]:
    """The cells of the last markdown table row whose first cell is `label` (bold marks stripped)."""
    rows = [
        line
        for line in text.splitlines()
        if line.startswith("| ") and line.split("|")[1].replace("**", "").strip() == label
    ]
    if not rows:
        raise SystemExit(f"realwork: no row {label!r} in the frozen report")
    return [c.replace("**", "").strip() for c in rows[-1].split("|")[1:-1]]


REALWORK_FEVAL_SHAS = {
    "VERDICT.md": "89f0e964a3f9",
    "out/f-heldout/report.json": "923d3b42e89e",
    "out/full-base-vs-f/compare_general.json": "4773a40cb629",
}


def _realwork_feval(work: Path) -> dict:
    """F through the competition's own eval and the general check, under the submission switch rule: every figure from
    the held-out report and the general comparison, each checked against the verdict that read them."""
    folder = work / "halo-train" / "realwork" / "attrib" / "feval"
    for name, pin in REALWORK_FEVAL_SHAS.items():
        if not _sha256(folder / name).startswith(pin):
            raise SystemExit(f"realwork: {name} of F's eval is not the one pinned ({pin})")
    verdict = (folder / "VERDICT.md").read_text()
    rep = _read_json(folder / "out" / "f-heldout" / "report.json")
    gen = _read_json(folder / "out" / "full-base-vs-f" / "compare_general.json")
    acr, boot = rep["across_seeds"], rep["bootstrap"]
    if rep["items_sha256"][:12] != "a4c9498066ad" or rep["mode"] != "chunked" or rep["sampling"]["seeds"] != [0, 1, 2]:
        raise SystemExit("realwork: F's held-out run is not S's split, mode and seeds")
    score, leak = acr["score"]["mean"], acr["leak_rate"]["mean"]
    bar_score = float(re.search(r"mean of 3 seeds >= ([\d.]+)", verdict).group(1))
    bar_leak = float(re.search(r"leak rate <= ([\d.]+)%", verdict).group(1))
    if f"**{score:.2f}**" not in verdict or f"**{100 * leak:.2f}%**" not in verdict:
        raise SystemExit("realwork: F's held-out score or leak rate differs from its verdict")
    if "S stays the submission" not in verdict or gen["passes"] or score >= bar_score or 100 * leak <= bar_leak:
        raise SystemExit("realwork: F's eval verdict does not read as the report says")
    for part, x in gen["parts"].items():
        if f"| {x['n']} | {x['base']} | {x['tuned']} |" not in verdict:
            raise SystemExit(f"realwork: F's general part {part} differs from its verdict")
    return {
        "source": "halo-train/realwork/attrib/feval/VERDICT.md",
        "sha256": _sha256(folder / "VERDICT.md"),
        "report_sha256": _sha256(folder / "out" / "f-heldout" / "report.json"),
        "general_sha256": _sha256(folder / "out" / "full-base-vs-f" / "compare_general.json"),
        "served": rep["served"],
        "seeds": len(rep["sampling"]["seeds"]),
        "score": score,
        "score_std": acr["score"]["std"],
        "score_low": boot["score"]["low"],
        "score_high": boot["score"]["high"],
        "recall": acr["recall"]["mean"],
        "precision": acr["precision"]["mean"],
        "leak_rate": leak,
        "truncated_rate": acr["truncated_rate"]["mean"],
        "bars": {"score": bar_score, "leak_pct": bar_leak},
        "general": gen["parts"],
        "general_passes": gen["passes"],
        "basis": "MEASURED",
    }


def _realwork_f(work: Path, e1e2: dict, e1_out: dict) -> tuple[dict, dict, dict]:
    """F, E1 continued on agent-heavy sessions under its own rule (stamped 9 Dec), from its dev reading: the same
    measures as S, E1 and E2, its pick conditions, and the attribution check beside E1. F's report scores S and E1
    again from the judge cache; they must equal the frozen E1/E2 report, except S's dev-200 picker count, which F's
    scoring took from the three verdicts re-judged on 8 Dec (79 to 76) that the frozen report set aside."""
    fdev = work / "halo-train" / "realwork" / "attrib" / "fdev"
    for name, pin in REALWORK_F_SHAS.items():
        if not _sha256(fdev / name).startswith(pin):
            raise SystemExit(f"realwork F: {name} is not the file of F's verdict ({_sha256(fdev / name)[:12]})")
    rep = _read_json(fdev / "scored" / "report.json")["models"]
    verdict = (fdev / "VERDICT.md").read_text()
    ask, vb = _md_row(verdict, "Ask-dev score (of 200)"), _md_row(verdict, "4c verbatim %, stamped (bar 97.5)")
    if int(ask[3]) != rep["f"]["ask"]["score"] or float(vb[3].split()[0]) != rep["f"]["picker"]["verbatim"]:
        raise SystemExit("realwork F: VERDICT.md and its report disagree on F")
    if "F passes (a) and (b), so F is picked over E1" not in verdict:
        raise SystemExit("realwork F: VERDICT.md no longer picks F")
    rejudged = {}
    for m in ("s", "e1"):
        for task in ("ask", "picker", "sleep"):
            for k, v in e1e2[m][task].items():
                if k in rep[m][task] and rep[m][task][k] != v:
                    rejudged[f"{m}.{task}.{k}"] = [v, rep[m][task][k]]
    if rejudged != {"s.picker.dev200_right": [79, 76]}:
        raise SystemExit(
            f"realwork F: F's report differs from the frozen report beyond S's re-judged picker: {rejudged}"
        )
    a, p, s, pick = rep["f"]["ask"], rep["f"]["picker"], rep["f"]["sleep"], rep["f"]["pick"]
    names = [c[0] for c in e1_out["conditions"]]
    if list(pick["conditions"]) != names:
        raise SystemExit("realwork F: F's conditions are not E1's")
    conds = []
    for (name, value, bar, ok), e1c in zip(
        ([k, *v] for k, v in pick["conditions"].items()), e1_out["conditions"], strict=True
    ):
        if name.startswith("4a"):  # judged against the frozen bar, S's 79 less 3, not the re-judged 76 less 3
            if bar != 73 or e1c[2] != 76:
                raise SystemExit("realwork F: the 4a bars are not 73 and 76")
            bar, ok = e1c[2], value >= e1c[2]
        conds.append([name, value, bar, ok])
    f = {
        "ask": {k: a[k] for k in e1_out["ask"]},
        "picker": {k: p[k] for k in e1_out["picker"]},
        "sleep": {
            "recall": s["recall"],
            "gold_facts": s["gold_facts"],
            "conversations": s["conversations"],
            "precision": s["precision"],
            "precision_judged": s["precision"],
            "bounds": None,
            "judged_chunks": s["chunks"],
            "unjudged_chunks": 0,
        },
        "conditions": conds,
        "bootstrap": pick["bootstrap"],
        "eligible": all(c[3] for c in conds) and pick["eligible"],
    }
    at = _read_json(fdev / "attrib-scored" / "report.json")
    keep = (
        "sessions",
        "chunks",
        "relayed_found",
        "relayed_gold",
        "relayed_recall",
        "own_found",
        "own_gold",
        "own_recall",
        "leaks",
        "statements",
        "statements_per_chunk",
    )
    attrib = {
        "models": {m: {k: at["models"][m][k] for k in keep} for m in ("e1", "f")},
        "condition_b": at["condition_b"],
        "judge": at["judge"].split("/")[-1],
        "votes": 3,
        "source": "halo-train/realwork/attrib/fdev/attrib-scored/report.json",
        "sha256": _sha256(fdev / "attrib-scored" / "report.json"),
    }
    if not attrib["condition_b"]["pass"]:
        raise SystemExit("realwork F: the attribution condition does not pass")
    note = {
        "source": "halo-train/realwork/attrib/fdev/VERDICT.md",
        "sha256": _sha256(fdev / "VERDICT.md"),
        "report_sha256": _sha256(fdev / "scored" / "report.json"),
        "s_picker_rejudged": rejudged["s.picker.dev200_right"],
        "checkpoint": "sft-attrib-f-merged-183-rebuild",
        "label": F_LABEL,
    }
    return f, attrib, note


def _realwork_f_jobs(work: Path) -> list[dict]:
    """F's three HF jobs; each figure's quote must stand verbatim in the report it names, with its basis."""
    jobs = _read_json(work / "halo-writeup" / "realwork-f-jobs.json")["jobs"]
    for j in jobs:
        text = (work / j["source"]).read_text()
        need = j["quote"] in text and j["job"] in text and f"{j['usd']:.2f}".rstrip("0").rstrip(".") in j["quote"]
        if not need or j["basis"] not in j["quote"] or j["basis"] not in ("MEASURED", "ESTIMATE"):
            raise SystemExit(f"realwork: F's job {j['job']}: its figure, basis or quote is not in {j['source']}")
    if [j["job"][-6:] for j in jobs] != ["70170d", "702423", "7025a9"]:
        raise SystemExit("realwork: F's jobs are not the SFT, the merge and the dev reading")
    return [{k: j[k] for k in ("job", "item", "flavor", "usd", "basis", "how")} for j in jobs]


def collect_realwork(work: Path) -> dict:
    """The real-work SFT on dev, from the frozen report halo-design/dev-run-realwork.md and the scored report it names.
    The figures come from the JSON; the frozen report's own tables must agree with them, and the costs come from the
    report's text, the job record and the teacher ledgers."""
    md = work / "halo-design" / "dev-run-realwork.md"
    sha = _sha256(md)
    if not sha.startswith(REALWORK_MD_SHA):
        raise SystemExit(f"realwork: {md.name} is not the frozen report ({sha[:12]})")
    text = md.read_text()
    rep_path = work / "halo-eval" / "realwork" / "e1e2" / "final" / "report.partial.json"
    rep = _read_json(rep_path)
    models, detail = rep["models"], rep["precision_detail"]
    cols = {"s": 1, "e1": 3, "e2": 4}
    ask, verbatim = _md_row(text, "Ask-dev score, of 200"), _md_row(text, "verbatim quotes (picks)")
    for m, i in cols.items():
        if (
            int(ask[i]) != models[m]["ask"]["score"]
            or float(verbatim[i].split("%")[0]) != models[m]["picker"]["verbatim"]
        ):
            raise SystemExit(f"realwork: the frozen report and {rep_path.name} disagree on {m}")
    if "nothing is read on the test" not in text:
        raise SystemExit("realwork: the frozen report does not say the test stayed unread")
    out = {}
    for m in REALWORK_MODELS:
        a, p, s, d = models[m]["ask"], models[m]["picker"], models[m]["sleep"], detail[m]
        out[m] = {
            "ask": {
                k: a[k]
                for k in (
                    "questions",
                    "score",
                    "right",
                    "wrong",
                    "wrong_refusal",
                    "correct_refusal",
                    "invented",
                    "mixed_share",
                    "unparsed_share",
                    "tool_calls_per_q",
                )
            },
            "picker": {
                k: p[k] for k in ("dev200_right", "dev200_nulls", "picks", "verbatim", "synth_nulls_abstained")
            },
            "sleep": {
                "recall": s["recall"],
                "gold_facts": s["gold_facts"],
                "conversations": s["conversations"],
                "precision": s["precision"],
                "precision_judged": d["precision_judged"],
                "bounds": d["bounds"],
                "judged_chunks": d["judged_chunks"],
                "unjudged_chunks": d["unjudged_chunks"],
            },
        }
        if m != "s":
            pick = models[m]["pick"]
            out[m]["conditions"] = [[k, *v] for k, v in pick["conditions"].items()]
            out[m]["bootstrap"] = pick["bootstrap"]
            out[m]["eligible"] = pick["eligible"]
    out["f"], attrib, f_note = _realwork_f(work, models, out["e1"])
    label_path = work / "halo-eval" / "bench" / "NOTE-lme-source-label.md"
    label_sha = _sha256(label_path)
    if not label_sha.startswith(REALWORK_LABEL_NOTE_SHA):
        raise SystemExit(f"realwork: {label_path.name} is not the note of 9 Dec ({label_sha[:12]})")
    note = label_path.read_text()

    def _count(pattern: str) -> int:
        found = re.search(pattern, note)
        if not found:
            raise SystemExit(f"realwork: no {pattern!r} in {label_path.name}")
        return int(found.group(1).replace(",", ""))

    label = {
        "lme_questions": _count(r"the (\d+) LongMemEval questions of every model"),
        "lme_episodes": _count(r"\(([\d,]+) episodes\)"),
        "locomo_questions": _count(r"The (\d+) LoCoMo questions of Ask-dev are not affected"),
        "train_lines": _count(r"([\d,]+) result lines, all \"import\""),
        "source": "halo-eval/bench/NOTE-lme-source-label.md",
        "sha256": label_sha,
    }
    # F's dev reading read the same banks file, so F met the same label; F's Ask rows replay E1's ("import").
    banks_sha = re.search(r"sha256 `([0-9a-f]{12})`", note).group(1)
    plan_f = _read_json(work / "halo-train" / "realwork" / "attrib" / "fdev" / "plan-f.json")
    banks = Path(plan_f["inputs"]["banks"])
    label["also_f"] = banks.name == "ask-dev.banks.jsonl" and _sha256(banks).startswith(banks_sha)
    if not label["also_f"]:
        raise SystemExit("realwork: F's dev reading did not read the banks the label note names")
    if label["lme_questions"] + label["locomo_questions"] != models["s"]["ask"]["questions"]:
        raise SystemExit("realwork: the label note's question counts do not add up to Ask-dev")
    if "The paired comparisons stand" not in note or "The size of the effect is not measured" not in note:
        raise SystemExit("realwork: the label note no longer says the pairs stand and the effect is unmeasured")
    hf = re.search(r"= (\d+) min, about \*\*([\d.]+) USD\*\* \(ESTIMATE\)", text)
    judge = re.search(r"([\d,]+) calls, \*\*([\d.]+) USD\*\*", text)
    job = _read_json(work / "halo-writeup" / "realwork-train-job.json")
    f_jobs = _realwork_f_jobs(work)
    fdev = work / "halo-train" / "realwork" / "attrib" / "fdev"
    f_judge = [r for led in ("scored", "attrib-scored") for r in _read_jsonl(fdev / led / "judge.ledger.jsonl")]
    data: dict[str, dict] = {}
    f_data: dict[str, dict] = {}
    for led in sorted((work / "halo-train" / "realwork").glob("*/*.ledger.jsonl")):
        if led.parent.name == "attrib":  # F's own data: agent sessions and their targets, counted apart below
            for row in _read_jsonl(led):
                slot = f_data.setdefault(row["provider"], {"calls": 0, "usd": 0.0})
                slot["calls"] += 1
                slot["usd"] += row["usd"]
            continue
        for row in _read_jsonl(led):
            if row["provider"] == "openai":
                continue
            slot = data.setdefault(row["provider"], {"calls": 0, "usd": 0.0})
            slot["calls"] += 1
            slot["usd"] += row["usd"]
    return {
        "source": "halo-design/dev-run-realwork.md",
        "sha256": sha,
        "report": _tail(rep_path, 5),
        "report_sha256": _sha256(rep_path),
        "rule": "competition/train/accept-rule-realwork.md",
        "models": out,
        "label_note": label,
        "attrib": attrib,
        "f_note": f_note,
        "f_eval": _realwork_feval(work),
        "costs": {
            "train": {
                "platform": job["platform"],
                "flavor": job["flavor"],
                "hours": job["running_secs"] / 3600,
                "usd": job["running_secs"] / 3600 * job["rate_usd_per_hour"],
                "basis": "ESTIMATE",
            },
            "eval": {"minutes": int(hf.group(1)), "usd": float(hf.group(2)), "basis": "ESTIMATE"},
            "judge": {
                "calls": int(judge.group(1).replace(",", "")),
                "usd": float(judge.group(2)),
                "basis": "MEASURED",
            },
            "data": {
                k: {"calls": v["calls"], "usd": round(v["usd"], 2), "basis": "MEASURED"} for k, v in data.items()
            },
            "f_jobs": f_jobs,
            "f_judge": {"calls": len(f_judge), "usd": round(sum(r["usd"] for r in f_judge), 2), "basis": "MEASURED"},
            # Baseten's figure is its ledger's; the HF router's is our price table times the tokens (the rule's note)
            "f_data": {
                k: {
                    "calls": v["calls"],
                    "usd": round(v["usd"], 2),
                    "basis": "MEASURED" if k == "baseten" else "ESTIMATE",
                }
                for k, v in f_data.items()
            },
        },
    }


CICADA_TEST_SCHEMA = "halo-cicada-test/1"
CICADA_TEST_LABEL = (
    "E1 failed our stamped quote condition (96.8 vs 97.5, quote in the named hit) and passed it under Cicada's own "
    "definition (99.0); tested by owner override after the dev reading"
)
F_LABEL = (
    "F: E1 continued on agent-heavy sessions to keep agents' words out of the person's facts; picked under its rule "
    "stamped 9 Dec before training"
)
CICADA_TEST_ARMS = ("candidate", "sonnet")  # the W(0.7) trial of 7 Dec is not an arm here and stays off the page
CICADA_TEST_COUNTS = ("right", "answerable", "invented", "unanswerable")
CICADA_TEST_SLEEP = ("entities", "facts", "relationships", "dated")
# What the result file does not hold and the page must say beside it, from the report Cicada sent with the file on
# 10 Dec at 14:28 (halo inbox-orchestrator/20261210-142815-cicada-orchestrator-25652.md, sha256 f5d148620df4). Only
# these caveats are taken from it: Cicada's own reading of attribution, its figures on the 7 Dec code and its memory
# figures stay off the page.
CICADA_TEST_NOTES = {
    "report": "Cicada's report with the file, 10 Dec 14:28",
    "report_sha256": "f5d148620df421a2ac9575a66e20b60ad2b6b8bd9264348fb8fde0424228a9ba",
    "same_set_as": "7 Dec",  # the 30 + 10 questions of the 7 Dec trial: frozen, not unseen
    "runs_per_arm": 1,
    "labeller": "Claude Haiku",  # then every label read by one person, not blind
    "lenient_ask_right": 2,  # two of the candidate's right Ask answers are lenient
    "clip_tokens": 15360,  # a harness rule for the candidate only, set before the run
    "clipped_ask": 2,  # Ask questions whose prompt was clipped; both refused correctly
    "clipped_refused_correctly": 2,
    "sleep_conversations": 6,
}


def collect_cicada_test(path: Path | None) -> dict:
    """The one reading on Cicada's frozen test (10 Dec), from the result file Cicada sends, copied into the team folder
    unchanged. The file is JSON, as Cicada wrote it:

      {"format": "halo-cicada-test/1", "label": the label the test ran under, verbatim, "model_sha256": the sha256 of
       the 4-bit file Cicada ran, "publish_counts": the owner's ruling,
       "arms": {"candidate": ARM, "sonnet": ARM}}

    ARM is {"ask": COUNTS, "picker": COUNTS, "sleep": SLEEP}; COUNTS is {"right", "answerable", "invented",
    "unanswerable"} and SLEEP is {"entities", "facts", "relationships", "dated"}, all integers. The candidate is named
    by its label, which must be E1's or F's on the page, verbatim. The equal-loss score is right answers plus
    unanswerable questions refused. There is no fallback: a missing or malformed file stops the build, so the page
    cannot go out without the 10 Dec reading."""
    if path is None or not path.is_file():
        raise SystemExit(
            f"cicada test: the result file {path} is missing; the 10 Dec section cannot be built without it "
            "(pass --cicada-test-pending to build a draft that says so on the page)"
        )
    raw = _read_json(path)

    def need(cond: bool, what: str) -> None:
        if not cond:
            raise SystemExit(f"cicada test: {path.name}: {what}")

    need(raw.get("format") == CICADA_TEST_SCHEMA, f"format is not {CICADA_TEST_SCHEMA}")
    labels = {CICADA_TEST_LABEL: "E1", F_LABEL: "F"}
    need(raw.get("label") in labels, "the label is neither E1's nor F's on the page, verbatim")
    need(isinstance(raw.get("publish_counts"), bool), "publish_counts is not true or false")
    need(re.fullmatch(r"[0-9a-f]{64}", str(raw.get("model_sha256", ""))) is not None, "model_sha256 is not a sha256")
    arms = raw.get("arms")
    need(isinstance(arms, dict) and sorted(arms) == sorted(CICADA_TEST_ARMS), "arms are not candidate and sonnet")
    out: dict = {"candidate": labels[raw["label"]], "label": raw["label"], "ran": str(raw.get("ran", ""))}
    for task, keys in (("ask", CICADA_TEST_COUNTS), ("picker", CICADA_TEST_COUNTS), ("sleep", CICADA_TEST_SLEEP)):
        out[task] = {}
        for arm in CICADA_TEST_ARMS:
            need(
                isinstance(arms[arm], dict) and sorted(arms[arm]) == ["ask", "picker", "sleep"],
                f"{arm} does not hold exactly ask, picker and sleep",
            )
            v = arms[arm][task]
            need(
                isinstance(v, dict)
                and sorted(v) == sorted(keys)
                and all(type(v[k]) is int and v[k] >= 0 for k in keys),
                f"{arm}.{task} must hold exactly {', '.join(keys)} as counts",
            )
            row = {k: v[k] for k in keys}
            if keys is CICADA_TEST_COUNTS:
                need(
                    v["right"] <= v["answerable"] and v["invented"] <= v["unanswerable"],
                    f"{arm}.{task} counts overflow",
                )
                row["equal_loss"] = v["right"] + v["unanswerable"] - v["invented"]
                row["of"] = v["answerable"] + v["unanswerable"]
            out[task][arm] = row
    for task in ("ask", "picker"):
        need(
            out[task]["candidate"]["of"] == out[task]["sonnet"]["of"],
            f"{task}: the candidate and Sonnet answered different question sets",
        )
    notes = dict(CICADA_TEST_NOTES)
    ask = out["ask"]["candidate"]
    need(notes["lenient_ask_right"] <= ask["right"], "more lenient Ask answers than right ones")
    need(notes["clipped_refused_correctly"] <= notes["clipped_ask"], "more clipped refusals than clipped questions")
    notes["strict_ask_right"] = ask["right"] - notes["lenient_ask_right"]
    notes["strict_ask_equal_loss"] = ask["equal_loss"] - notes["lenient_ask_right"]
    out["notes"] = notes
    out["cicada_side_fixes"] = str(raw.get("cicada_side_fixes", "")).strip()
    out["publish_counts"] = raw["publish_counts"]
    out["model_sha256"] = raw["model_sha256"]
    out["source"] = _tail(path, 3)
    out["sha256"] = _sha256(path)
    if not out["publish_counts"]:  # the owner's ruling: the counts stay off the public page
        for task in ("ask", "picker", "sleep"):
            out.pop(task)
        out["notes"] = {k: v for k, v in notes.items() if not k.startswith("strict_")}
    return out


# The note that goes under LongMemEval_S, verbatim from halo-neon's task1/e1-lme-note.md (sha256 595710091f07, the file
# being this text and one newline; checked at build): the 100 questions were not trained on, but the benchmark reuses
# conversations across questions, so the page claims no LongMemEval gain for E1.
LME_SHARED_CHATS_NOTE = (
    "None of the 100 LongMemEval_S questions appeared in training, but the benchmark reuses conversations"
    " across questions, so E1's training rows share chats with 23 of the 100 test questions (17 for F). "
    "On the 74 untouched questions, E1 scores 49 against the base model's 50. We therefore do not claim a"
    " LongMemEval gain for E1."
)
LME_SHARED_CHATS_SHA = "595710091f07"
LME_NEVER_TRAINED = ", never trained on."  # bench's method line, said again on the page with the note beside it


BENCH_SHAS = {  # halo-eval/bench as posted on 9 Dec with F added at 20:10: the report in words and the two page files
    "RESULTS.md": "098a5773833d",
    "locomo200.json": "9f94b225148a",
    "longmemeval_s.json": "9e094c6a8ab4",
}
LME_TYPES = (
    "single-session-user",
    "single-session-assistant",
    "single-session-preference",
    "multi-session",
    "knowledge-update",
    "temporal-reasoning",
)
BENCH_TUNED = ("e1", "f")  # the real-work checkpoints read on the public benchmarks; S and the base are the references
LOCOMO_RUN = {"e1": "e1:arm", "f": "f:arm", "base": "base:arm", "s": "sftfinale3:arm"}
LOCOMO_PAIRS = ("f-haiku", "f-e1", "f-base", "f-s", "e1-haiku", "e1-base", "e1-s")
LME_PAIRS = ("e1-f", "f-base", "f-s", "e1-base", "e1-s", "s-base")


def _negate(p: dict) -> dict:
    """A paired comparison a minus b turned into b minus a: the counts swap and the interval flips."""
    return {
        **p,
        "a_right": p["b_right"],
        "b_right": p["a_right"],
        "only_a": p["only_b"],
        "only_b": p["only_a"],
        "diff": -p["diff"],
        "low": -p["high"],
        "high": -p["low"],
    }


def _bench_spend(text: str) -> dict:
    """The benchmark readings' spend from RESULTS.md's Cost section: Hugging Face from the credit page, the judge's
    from its ledgers."""
    hf = [float(x) for x in re.findall(r"HF Jobs(?:, F)?: \*\*([\d.]+) USD\*\* \(credit page", text)]
    oa = [float(x) for x in re.findall(r"OpenAI judge, [^:]+: \*\*([\d.]+) USD\*\*", text)]
    if len(hf) != 2 or len(oa) != 2:
        raise SystemExit("bench: RESULTS.md's Cost section no longer gives two HF jobs and two judge figures")
    return {"hf_usd": round(sum(hf), 2), "hf_jobs": len(hf), "openai_usd": round(sum(oa), 2), "basis": "MEASURED"}


def collect_bench(work: Path) -> dict:
    """The two public memory benchmarks, LoCoMo-200 on Cicada's picker-local arm and LongMemEval_S on 100 held-out
    questions, from halo-eval/bench's page files, for E1 and F beside the base and S. Each figure is checked against
    the report it names: LoCoMo against the graded reports, LongMemEval recounted from the per-question labels and the
    question set."""
    bench, loc = work / "halo-eval" / "bench", work / "halo-eval" / "cicada-locomo"
    for name, pin in BENCH_SHAS.items():
        if not _sha256(bench / name).startswith(pin):
            raise SystemExit(f"bench: {name} is not the file posted on 9 Dec ({_sha256(bench / name)[:12]})")
    results = (bench / "RESULTS.md").read_text()
    ckpt = {}
    for m, tag in (("e1", "E1"), ("f", "F")):
        found = re.search(rf"\*\*{tag}\*\* \(`([^`]+)`", results)
        if not found:
            raise SystemExit(f"bench: RESULTS.md does not name {tag}'s checkpoint")
        ckpt[m] = found.group(1)

    lo = _read_json(bench / "locomo200.json")
    for key, src in lo["sources"].items():
        if _sha256(work / "halo-eval" / src["file"]) != src["sha256"]:
            raise SystemExit(f"bench: {src['file']} is not the report locomo200.json read ({key})")
    g0 = _read_json(loc / "graded" / "report.json")
    g1 = _read_json(loc / "graded-e1" / "report.json")
    gf = _read_json(loc / "graded-f" / "report.json")
    keys = ("questions", "right", "verbatim_share", "abstained", "picks", "picks_exact")
    for m, run in LOCOMO_RUN.items():
        if any(lo["models"][m][k] != gf["runs"][run][k] for k in keys):
            raise SystemExit(f"bench: LoCoMo-200 {m} differs from graded-f/report.json")
        if m != "f" and any(g1["runs"][run][k] != gf["runs"][run][k] for k in keys):
            raise SystemExit(f"bench: LoCoMo-200 {m} differs between graded-e1 and graded-f")
        if m in ("base", "s") and lo["models"][m]["right"] != g0["runs"][run]["right"]:
            raise SystemExit(f"bench: LoCoMo-200 {m} differs from the 5 Dec reading")
    haiku = {g["haiku"]["right_gpt5mini_judge"] for g in (g0, g1, gf)}
    if haiku != {lo["models"]["haiku_stored"]["right"]}:
        raise SystemExit("bench: Haiku's LoCoMo-200 count differs between the reports")
    pr = gf["paired_runs"]

    def expect(k: str) -> dict:
        a, b = k.split("-")
        if b == "haiku":
            return gf["paired_vs_haiku"][LOCOMO_RUN[a]]
        fwd = f"{LOCOMO_RUN[a]} - {LOCOMO_RUN[b]}"
        return pr[fwd] if fwd in pr else _negate(pr[f"{LOCOMO_RUN[b]} - {LOCOMO_RUN[a]}"])

    fields = ("a_right", "b_right", "only_a", "only_b", "diff", "low", "high", "mcnemar_p")
    for k in LOCOMO_PAIRS:
        if any(lo["paired"][k][f] != expect(k)[f] for f in fields):
            raise SystemExit(f"bench: LoCoMo-200 pair {k} differs from graded-f/report.json")
    reads = sorted((r["number"], r["report"], tuple(r["models"])) for r in lo["reads"])
    if reads != [(4, "graded-e1", ("e1",)), (5, "graded-f", ("f",))]:
        raise SystemExit("bench: LoCoMo-200's readings are not E1's 4th and F's 5th")

    lme = _read_json(bench / "longmemeval_s.json")
    rep_path = work / "halo-eval" / lme["sources"]["report"]["file"]
    if _sha256(rep_path) != lme["sources"]["report"]["sha256"]:
        raise SystemExit("bench: bench/scored/report.json is not the report longmemeval_s.json read")
    rep = _read_json(rep_path)
    qs = {r["qid"]: r for r in _read_jsonl(bench / rep["set"])}
    if _sha256(bench / rep["set"]) != lme["sources"]["set_sha256"] or len(qs) != 100:
        raise SystemExit("bench: lme100.jsonl is not the 100-question set")
    if sorted(lme["types"]) != sorted(LME_TYPES) or lme["parts"] != {"dev": 60, "unread": 40}:
        raise SystemExit("bench: LongMemEval_S types or parts changed")
    lme_models = {}
    for m in (*BENCH_TUNED, "base", "s"):
        right = rep["per_question"][m]
        if set(right) != set(qs):
            raise SystemExit(f"bench: {m}'s labels are not the 100 questions")

        def count(sel, right=right) -> dict:
            ids = [q for q in qs if sel(qs[q])]
            return {"right": sum(right[q] for q in ids), "n": len(ids)}

        got = {
            "overall": count(lambda r: True),
            "by_part": {p: count(lambda r, p=p: r["part"] == p) for p in ("dev", "unread")},
            "by_type": {t: count(lambda r, t=t: r["question_type"] == t) for t in LME_TYPES},
            "abstention": count(lambda r: r["abstention"]),
            "answerable": count(lambda r: not r["abstention"]),
        }
        mine = lme["models"][m]
        for k in ("overall", "abstention", "answerable"):
            if got[k]["right"] != mine[k]["right"] or got[k]["n"] != mine[k]["n"]:
                raise SystemExit(f"bench: LongMemEval_S {m} {k} does not recount")
        for k in ("by_part", "by_type"):
            if any(got[k][x]["right"] != mine[k][x]["right"] or got[k][x]["n"] != mine[k][x]["n"] for x in got[k]):
                raise SystemExit(f"bench: LongMemEval_S {m} {k} does not recount")
        got["fallback"] = mine["loop_status"].get("fallback", 0)
        got["errors"], got["empty"] = mine["errors"], mine["empty_answers"]
        lme_models[m] = got
    lme_pairs = {}
    for k in LME_PAIRS:
        a, b = k.split("-")
        if k in lme["paired"]:
            v = {**lme["paired"][k], "low": lme["paired"][k]["lo"], "high": lme["paired"][k]["hi"]}
        else:
            w = lme["paired"][f"{b}-{a}"]
            v = {"diff": -w["diff"], "low": -w["hi"], "high": -w["lo"], "mcnemar_p": w["mcnemar_p"]}
        ra, rb = rep["per_question"][a], rep["per_question"][b]
        only_a = sum(ra[q] and not rb[q] for q in qs)
        only_b = sum(rb[q] and not ra[q] for q in qs)
        if only_a - only_b != v["diff"]:
            raise SystemExit(f"bench: LongMemEval_S pair {k} does not recount")
        lme_pairs[k] = {
            "diff": v["diff"],
            "low": v["low"],
            "high": v["high"],
            "only_a": only_a,
            "only_b": only_b,
            "mcnemar_p": v["mcnemar_p"],
        }
    if hashlib.sha256((LME_SHARED_CHATS_NOTE + "\n").encode()).hexdigest()[:12] != LME_SHARED_CHATS_SHA:
        raise SystemExit("bench: the LongMemEval_S note is not the text of e1-lme-note.md, verbatim")
    if lme["method"].count(LME_NEVER_TRAINED) != 1:
        raise SystemExit("bench: LongMemEval_S's method line no longer says 'never trained on' once; reword the page")
    return {
        "checkpoints": ckpt,
        "e1_checkpoint": ckpt["e1"],
        "e1_label": CICADA_TEST_LABEL,
        "f_label": F_LABEL,
        "source": "halo-eval/bench/RESULTS.md",
        "sha256": _sha256(bench / "RESULTS.md"),
        "spend": _bench_spend(results),
        "locomo": {
            "method": lo["method"],
            "judge": lo["judge"].split("/")[-1],
            "models": {
                "haiku": {"right": lo["models"]["haiku_stored"]["right"], "questions": 200},
                **{m: {k: lo["models"][m][k] for k in keys} for m in (*BENCH_TUNED, "base", "s")},
            },
            "paired": {
                k: {f: lo["paired"][k][f] for f in ("diff", "low", "high", "only_a", "only_b", "mcnemar_p")}
                for k in LOCOMO_PAIRS
            },
            "reads": {r["report"]: r["number"] for r in lo["reads"]},
            "latency": {m: gf["runs"][LOCOMO_RUN[m]]["gpu_latency_s"] for m in BENCH_TUNED},
            "unparsed": sum(gf["runs"][LOCOMO_RUN[m]]["unparsed"] for m in BENCH_TUNED),
            "source": "halo-eval/bench/locomo200.json",
            "sha256": _sha256(bench / "locomo200.json"),
            "report_sha256": lo["sources"]["graded-f"]["sha256"],
        },
        "lme": {
            "method": lme["method"].replace(
                LME_NEVER_TRAINED, ": no question was trained on, but some of their chats were (see the note above)."
            ),
            "shared_chats_note": LME_SHARED_CHATS_NOTE,
            "judge": lme["judge"],
            "judge_prompts": lme["judge_prompts"],
            "types": {t: lme["types"][t] for t in LME_TYPES},
            "parts": lme["parts"],
            "models": lme_models,
            "paired": lme_pairs,
            "source": "halo-eval/bench/longmemeval_s.json",
            "sha256": _sha256(bench / "longmemeval_s.json"),
            "report_sha256": lme["sources"]["report"]["sha256"],
        },
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", type=Path, action="append", default=[], help="memeval run directory (report.json)")
    ap.add_argument("--baselines", type=Path, help="memeval baselines.json, for labels of runs without meta.json")
    ap.add_argument("--general", type=Path, action="append", default=[], help="general-check report.json")
    ap.add_argument("--cicada", type=Path, action="append", default=[], help="memeval cicada_report.json")
    ap.add_argument("--rows", type=Path, action="append", default=[], help="halo-data rows file (.jsonl)")
    ap.add_argument("--examples", default="", help="comma-separated row ids to show in the example browser")
    ap.add_argument("--split", type=Path, help="the frozen held-out rows file, for the split's counts")
    ap.add_argument("--precision", type=Path, help="halo-eval's gold-precision report.json on the frozen sample")
    ap.add_argument("--precision-tuning", type=Path, help="the same report on the rows the pipeline was tuned on")
    ap.add_argument("--misses", type=Path, help="halo-eval's missed-content audit report.json")
    ap.add_argument("--tuning-rows", type=Path, help="the held-out rows the labelling pipeline was tuned on (.jsonl)")
    ap.add_argument(
        "--heldout",
        action="append",
        default=[],
        metavar="ROLE=PATH",
        help="a memeval report (or its run folder) on the frozen held-out split, as base=PATH, tuned=PATH or hosted=PATH "
        "(the hosted API's copy of the base); several of one role merge their seeds",
    )
    ap.add_argument("--judge", type=Path, help="halo-eval's content-judge report on one held-out seed")
    ap.add_argument(
        "--unmatched-judge",
        type=Path,
        help="halo-eval's support-and-keep judge on a sample of the pilot's unmatched items",
    )
    ap.add_argument(
        "--realchat",
        action="append",
        default=[],
        help="a memeval run folder on the real-chat slice, as ROLE=PATH, with items.jsonl and sources.json above it",
    )
    ap.add_argument(
        "--probe",
        action="append",
        default=[],
        help="a memeval run folder on the injection probe, as ROLE=PATH; several of one role merge their seeds",
    )
    ap.add_argument(
        "--pilot-lessons",
        nargs=4,
        type=Path,
        metavar=("ANALYSIS", "WHOLE_RUN", "CHUNKED_RUN", "TRAIN"),
        help="halo-eval's error_analysis.json, the pilot's whole and chunked run folders, and its train.jsonl",
    )
    ap.add_argument("--short", type=Path, help="the base model's memeval run on the short hand-written items")
    ap.add_argument("--short-items", type=Path, help="the short hand-written items file of that run")
    ap.add_argument(
        "--general-pair",
        type=Path,
        help="halo-eval's general check of the base (model0) against a tuned model (model1), with its compare.json",
    )
    ap.add_argument(
        "--general-part",
        nargs=2,
        action="append",
        default=[],
        metavar=("RUN_DIR", "PART"),
        help="one part of another general-check run of the same two models, shown beside --general-pair's",
    )
    ap.add_argument(
        "--general-tuned",
        type=Path,
        help="halo-eval's general check of the base (model0) against the picked tuned model (model1), MCP probe in it",
    )
    ap.add_argument("--train-costs", type=Path, help="halo-train's train_costs.json: jobs, hours and estimated cost")
    ap.add_argument("--eval-costs", type=Path, help="halo-eval's eval_costs.json: GPU eval apps, hours and cost")
    ap.add_argument(
        "--short-run",
        type=Path,
        metavar="WORK",
        help="the team folder: halo-eval's short-run expected reports and the eval's speed, for How to reproduce",
    )
    ap.add_argument(
        "--ablation",
        nargs=3,
        action="append",
        default=[],
        metavar=("NAME", "HELDOUT_DIR", "TOOLS_DIR"),
        help="one run of the replay ablation: its held-out run and its tools_vs_base folder",
    )
    ap.add_argument("--ablation-pairs", type=Path, help="halo-eval's paired_val.py --json output for the ablation")
    ap.add_argument(
        "--label-audit",
        nargs=2,
        type=Path,
        metavar=("GOLD_COUNTS", "EXPORT_DIR"),
        help="halo-data's gold_counts.json and the export whose validation and test sources the audit leaves alone",
    )
    ap.add_argument(
        "--compare",
        nargs=3,
        action="append",
        default=[],
        metavar=("NAME", "RUNS_DIR", "PAIR_GLOB"),
        help="another tuned model shown beside Tuned: halo-eval's run folders for NAME and its paired held-out files",
    )
    ap.add_argument(
        "--compare-unmatched",
        type=Path,
        help="halo-eval's unmatched_compare.py folder: the compared model's extra items read against their sources",
    )
    ap.add_argument(
        "--pair-lean",
        nargs=2,
        action="append",
        default=[],
        metavar=("NAME", "PAIRS"),
        help="a compared model's DPO memory-pair file, read for empty and longer chosen replies",
    )
    ap.add_argument("--fewshot-pairs", type=Path, nargs="+", default=[], help="halo-eval's few-shot pair files")
    ap.add_argument("--reading", type=Path, help="halo-data's reading2.json: two 100-row readings side by side")
    ap.add_argument(
        "--misses-analysis",
        nargs="+",
        metavar="JSON [HELDOUT_FOLDER]",
        help="halo-eval's miss_analysis JSON and the held-out folder it is read for (default: the model shown as Tuned)",
    )
    ap.add_argument(
        "--overlap",
        type=Path,
        nargs=2,
        metavar=("JSON", "EXPORT"),
        help="halo-data's gen.overlap output and its export folder",
    )
    ap.add_argument(
        "--any-mention",
        type=Path,
        nargs=2,
        metavar=("PAIRS", "DRAW"),
        help="halo-eval's any-mention pairs.json and its read sample",
    )
    ap.add_argument("--seed-merge", type=Path, help="halo-eval's seed_merge_test.json")
    ap.add_argument("--restated", type=Path, help="halo-eval's restated_sample with verdicts")
    ap.add_argument("--a3-counts", type=Path, help="halo-data's a3fix folder (needs --reading)")
    ap.add_argument("--gguf", type=Path, help="halo-train's GGUF build report.json")
    ap.add_argument(
        "--q4",
        type=Path,
        nargs=3,
        metavar=("COMPARE", "RUN", "REFERENCE"),
        help="halo-eval's Q4_K_M against bf16 comparison and the two run folders",
    )
    ap.add_argument("--laptop", type=Path, help="halo-train's laptop-run folder")
    ap.add_argument(
        "--q4-final",
        type=Path,
        nargs=4,
        metavar=("COMPARE", "RUN", "REFERENCE", "BUILD"),
        help="halo-eval's Q4_K_M against bf16 comparison of Tuned, the two run folders and the GGUF build report.json",
    )
    ap.add_argument(
        "--after",
        type=Path,
        metavar="WORK",
        help="the team folder: the LoCoMo candidates, judge panel, White Circle calibration, RL rounds and HF parity",
    )
    ap.add_argument(
        "--realwork",
        type=Path,
        metavar="WORK",
        help="the team folder: the frozen real-work dev report, its scored JSON, the training job and teacher ledgers",
    )
    ap.add_argument(
        "--bench",
        type=Path,
        metavar="WORK",
        help="the team folder: halo-eval/bench's LoCoMo-200 and LongMemEval_S page files and the reports they read",
    )
    ap.add_argument(
        "--cicada-test",
        type=Path,
        metavar="RESULT",
        help="Cicada's result file for the 10 Dec frozen test, copied into the team folder; the build stops without it",
    )
    ap.add_argument(
        "--cicada-test-pending",
        action="store_true",
        help="build a draft while the 10 Dec result is missing: the page then shows a pending notice in its place",
    )
    ap.add_argument(
        "--locomo",
        type=Path,
        nargs=2,
        metavar=("FOLDER", "MISSES"),
        help="halo-eval's LoCoMo pairing folder and the labels of the questions the record loses to the base",
    )
    ap.add_argument(
        "--short80",
        nargs="+",
        metavar="ITEMS TIERS PAIR_GLOB RUN_DIR",
        help="the frozen short set, halo-eval's tiers file, its pair files and the run folders that scored it",
    )
    ap.add_argument(
        "--picker",
        nargs="+",
        metavar="FOLDER ITEMS [REMOVED_ID ...]",
        help="halo-eval's picker run folders, the items file they scored, and the row ids taken out of it",
    )
    ap.add_argument(
        "--picker-final",
        nargs=2,
        type=Path,
        metavar=("FOLDER", "ITEMS"),
        help="halo-eval's picker folder holding the final198-<model> runs, and the frozen final picker file",
    )
    ap.add_argument(
        "--accept",
        nargs=4,
        metavar=("VERDICT", "RUNS", "RULE_SET", "VERDICT_POSTED"),
        help="halo-eval's verdict on the final run under the 19:10 rule, its run folders, and the two time stamps",
    )
    ap.add_argument(
        "--short-gap",
        type=Path,
        nargs="+",
        metavar="PROBE EXPORT",
        help="the injection probe items and training exports, oldest first and the record's last, for the short gap",
    )
    ap.add_argument("--name-sheet", type=Path, help="halo-data's name_sheet_trial.json")
    ap.add_argument("--a2-gold", type=Path, help="halo-data's gold_counts.a2.json: run A2's train gold in steps")
    ap.add_argument("--replay", type=Path, help="the frozen replay file (halo-train's rows.jsonl)")
    ap.add_argument("--format-check", type=Path, help="halo-train's verdicts on the format replay rows")
    ap.add_argument(
        "--sft",
        nargs="+",
        type=Path,
        metavar="STATS EXPORT_DIR [PICKER_TRAIN PICKER_VALIDATION]",
        help="the stats.json of the SFT dataset folder, the export folder it was built from and its picker files",
    )
    ap.add_argument(
        "--costs",
        nargs=3,
        action="append",
        default=[],
        metavar=("SET", "CALLS", "ROWS"),
        help="a row set's name, halo-data's merged call file for it and its rows file",
    )
    ap.add_argument("--out", type=Path, default=HERE / "data")
    args = ap.parse_args()

    baselines = _read_json(args.baselines) if args.baselines else {}
    collected = [collect_run(d, baselines) for d in args.run]
    runs = [run for run, _ in collected]
    for key in ("scorer", "prompt_version"):
        versions = {run["report"].get(key) for run in runs}
        if len(versions) > 1:
            raise SystemExit(f"runs disagree on {key}: {sorted(map(str, versions))}; rescore them with one version")
    general = [{"source": _tail(p), "sha256": _sha256(p), "report": _read_json(p)} for p in args.general]
    cicada = [collect_cicada(p) for p in args.cicada]
    # One group per role and reading: whole, in parts, or whole with only exact quotes scored. A reading in parts
    # scores exact quotes only by design, so the flag separates groups only for a whole reading.
    by_role: dict[tuple[str, str, bool], list[Path]] = {}
    for spec in args.heldout:
        role, _, path = spec.partition("=")
        if role not in HELDOUT_ROLES or not path:
            raise SystemExit(f"--heldout {spec!r}: give ROLE=PATH with ROLE one of {HELDOUT_ROLES}")
        report = _read_json(_report_path(Path(path)))
        rescored = report["mode"] == "whole" and bool(report.get("exact_quotes"))
        by_role.setdefault((role, report["mode"], rescored), []).append(Path(path))
    # The headline reading first, as the page picks it: the example browser shows each role's first group.
    head = "chunked" if any(r == "base" and m == "chunked" for r, m, _ in by_role) else "whole"
    by_role = dict(sorted(by_role.items(), key=lambda kv: (kv[0][1] != head, kv[0][2])))
    heldout = [collect_heldout(role, dirs) for (role, _, _), dirs in by_role.items()]
    if len({h["items_sha256"] for h in heldout}) > 1:
        raise SystemExit("held-out runs disagree on items_sha256; score them on one frozen file")
    # Held-out replies come first in the example browser: the examples are held-out rows.
    heldout_runs, heldout_replies = [], []
    for h, dirs in zip(heldout, by_role.values(), strict=True):
        role = h["role"]
        seed = h["seeds"][0]
        folders = [_report_path(p).parent for p in dirs]
        found = [p for d in folders if (p := d / f"replies_seed{seed}.jsonl").exists()]
        if not found:  # a rescoring of saved replies carries scores only
            continue
        replies = _read_jsonl(found[0])
        heldout_runs.append(
            {"meta": {"role": role, "label": h["label"], "served": h["served"]}, "source": h["sources"][0]["source"]}
        )
        heldout_replies.append({r["id"]: r for r in replies})
    ids = [i for i in args.examples.split(",") if i]
    examples = collect_examples(
        args.rows, ids, heldout_runs + runs, heldout_replies + [replies for _, replies in collected]
    )
    judge = collect_judge(args.judge, heldout) if args.judge else None
    unmatched = collect_unmatched_judge(args.unmatched_judge, heldout) if args.unmatched_judge else None
    probe = [collect_probe(role, dirs) for role, dirs in _role_paths(args.probe, "--probe").items()]
    realchat_roles = _role_paths(args.realchat, "--realchat")
    realchat = []
    if realchat_roles:
        sources = _beside([p for paths in realchat_roles.values() for p in paths], "sources.json")
        if sources is None:
            raise SystemExit("--realchat: no run folder, nor the folder above one, holds the slice's sources.json")
        realchat = [collect_realchat(role, dirs, sources.parent) for role, dirs in realchat_roles.items()]
    lessons = (
        collect_pilot_lessons(*args.pilot_lessons[:3], args.split, args.pilot_lessons[3])
        if args.pilot_lessons
        else None
    )
    short = collect_short(args.short, args.short_items, args.split) if args.short and args.short_items else None

    tuning_ids = {row["id"] for row in _read_jsonl(args.tuning_rows)} if args.tuning_rows else set()
    precision = collect_gold_precision(args.precision, tuning_ids) if args.precision else None
    tuning = collect_gold_precision(args.precision_tuning, set()) if args.precision_tuning else None

    replay = collect_replay(args.replay, args.format_check) if args.replay else None
    sft = collect_sft(*args.sft) if args.sft else None
    if sft and replay and sft["replay"]["families"] != replay["families"]:
        raise SystemExit("--sft: its replay rows per family differ from the --replay file's")
    general_pair = collect_general_pair(args.general_pair) if args.general_pair else None
    for run, label in args.general_part:
        if general_pair is None:
            raise SystemExit("--general-part needs --general-pair")
        add_general_part(general_pair, Path(run), label)
    general_tuned = collect_general_pair(args.general_tuned) if args.general_tuned else None
    compare = [collect_compare(n, Path(d), g) for n, d, g in args.compare]
    reading = collect_reading(args.reading) if args.reading else None
    if args.compare_unmatched:
        if not compare:
            raise SystemExit("--compare-unmatched needs a --compare model")
        read = collect_unmatched_read(args.compare_unmatched)
        match = [c for c in compare if f"{c['name']}-heldout" == read["new"]]
        if not match or read["ref"] != f"{match[0]['reference']}-heldout":
            raise SystemExit(f"--compare-unmatched: a read of {read['new']} against {read['ref']}, no compared model")
        match[0]["unmatched"] = read
    for name, path in args.pair_lean:
        match = [c for c in compare if c["name"] == name]
        if not match:
            raise SystemExit(f"--pair-lean {name}: no --compare model of that name")
        match[0]["pair_lean"] = collect_pair_lean(Path(path))
    for c in compare:
        _check_compare(c, heldout, realchat, compare)
        if general_tuned and c["general"] and c["general"]["models"]["base"] != general_tuned["models"]["base"]:
            raise SystemExit(f"--compare {c['name']}: its general check's base is not the Tuned model's base")
    ablation = [collect_ablation_run(n, Path(h), Path(t)) for n, h, t in args.ablation]
    if len({(r["items_sha256"], r["mode"]) for r in ablation}) > 1:
        raise SystemExit("--ablation: its runs did not score the same items the same way")
    if general_tuned and general_pair and general_tuned["models"]["base"] != general_pair["models"]["base"]:
        raise SystemExit("--general-tuned: its base is not --general-pair's")
    system_prompt, schema_version = _load_prompt()
    args.out.mkdir(parents=True, exist_ok=True)
    _write_js(
        args.out / "results.js",
        "HALO_RESULTS",
        {
            # The page is a draft, banner and wording included, until a tuned model's run is collected.
            "draft": not any(run["meta"]["role"] == "tuned" for run in runs)
            and not any(h["role"] == "tuned" for h in heldout),
            "heldout": heldout,
            # The model of record's run name (its held-out folder without -heldout), shown as Tuned.
            "record": _record_folder(heldout).removesuffix("-heldout")
            if any(h["role"] == "tuned" and h["mode"] == "chunked" for h in heldout)
            else None,
            "judge": judge,
            "unmatched_judge": unmatched,
            "probe": probe,
            "realchat": realchat,
            "pilot_lessons": lessons,
            "short": short,
            "runs": runs,
            "general": general,
            "cicada": cicada,
            "generation": collect_costs(args.costs),
            "split": collect_split(args.split) if args.split else None,
            "sft": sft,
            "replay": replay,
            "general_pair": general_pair,
            "general_tuned": general_tuned,
            "recipes": collect_recipes(),
            "train_costs": collect_train_costs(args.train_costs) if args.train_costs else None,
            "eval_costs": collect_eval_costs(args.eval_costs) if args.eval_costs else None,
            "short_run": collect_short_run(args.short_run) if args.short_run else None,
            "ablation": ablation,
            "label_audit": collect_label_audit(*args.label_audit) if args.label_audit else None,
            "a2_gold": collect_a2_gold(args.a2_gold) if args.a2_gold else None,
            "compare": compare,
            "reading": reading,
            "a3_counts": collect_a3_counts(args.a3_counts, reading) if args.a3_counts and reading else None,
            "fewshot_pairs": collect_fewshot_pairs(args.fewshot_pairs, heldout),
            "fewshot_examples": collect_fewshot_examples(heldout, args.split) if args.split else None,
            "name_sheet": collect_name_sheet(args.name_sheet) if args.name_sheet else None,
            "gguf": collect_gguf(args.gguf) if args.gguf else None,
            "q4": collect_q4(*args.q4) if args.q4 else None,
            "laptop": collect_laptop(args.laptop) if args.laptop else None,
            "q4_final": collect_q4_final(*args.q4_final) if args.q4_final else None,
            "locomo": collect_locomo(*args.locomo) if args.locomo else None,
            "after": collect_after(args.after) if args.after else None,
            "realwork": collect_realwork(args.realwork) if args.realwork else None,
            "bench": collect_bench(args.bench) if args.bench else None,
            "cicadatest": {"pending": True} if args.cicada_test_pending else collect_cicada_test(args.cicada_test),
            "picker": collect_picker(Path(args.picker[0]), Path(args.picker[1]), args.picker[2:])
            if args.picker
            else None,
            "picker_final": collect_picker(*args.picker_final, [], prefix="final198-") if args.picker_final else None,
            "accept": collect_accept(Path(args.accept[0]), Path(args.accept[1]), *args.accept[2:])
            if args.accept
            else None,
            "short_gap": collect_short_gap(*args.short_gap) if args.short_gap else None,
            "short80": collect_short80(
                Path(args.short80[0]), Path(args.short80[1]), args.short80[2], [Path(x) for x in args.short80[3:]]
            )
            if args.short80
            else None,
            "overlap": collect_overlap(*args.overlap) if args.overlap else None,
            "any_mention": collect_any_mention(*args.any_mention, heldout, compare) if args.any_mention else None,
            "seed_merge": collect_seed_merge(args.seed_merge, _page_names(heldout, compare))
            if args.seed_merge
            else None,
            "restated": collect_restated(args.restated) if args.restated else None,
            "misses_analysis": collect_miss_analysis(
                Path(args.misses_analysis[0]),
                args.misses_analysis[1] if len(args.misses_analysis) > 1 else _record_folder(heldout),
            )
            if args.misses_analysis
            else None,
            "ablation_pairs": collect_ablation_pairs(args.ablation_pairs, ablation) if args.ablation_pairs else None,
            "precision": precision,
            "precision_tuning": tuning,
            "misses": collect_misses(args.misses, tuning_ids) if args.misses else None,
            "system_prompt": system_prompt,
            "schema_version": schema_version,
        },
    )
    _write_js(args.out / "examples.js", "HALO_EXAMPLES", {"examples": examples})
    print(
        f"{len(runs)} runs, {len(general)} general reports, {len(cicada)} cicada reports, "
        f"{len(examples)} examples -> {args.out}"
    )


if __name__ == "__main__":
    main()
