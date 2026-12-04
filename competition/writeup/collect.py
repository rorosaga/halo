"""Copy measured results and synthetic example rows into the writeup's data folder.

The page states no number of its own: every figure, table and inline value is read from the files this script
writes, and this script only copies what memeval and the data generator wrote. Standard library only.
"""

import argparse
import ast
import hashlib
import importlib.util
import json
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
HELDOUT_ROLES = (*OUTPUT_ROLES, "hosted", "pilot")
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
RECIPES = ("sft-ministral3-8b-lora.yaml", "dpo-ministral3-8b-lora.yaml", "dpo-long-ministral3-8b-lora.yaml")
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
        "serving_only": sum("lower bound" in e["hours_basis"] for e in done),
        "hardware": sorted({e["hardware"] for e in done}),
    }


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
            for key in keys:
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


def collect_costs(specs: list[list[str]]) -> dict:
    """Generation cost per row set from halo-data's merged call files (one line per call, with its stage and whether
    its row was kept), summed by stage and by model. A set's kept row ids must be exactly its rows file's ids."""
    by_model: dict[tuple, dict] = {}
    sets = []
    for name, calls_path, rows_path in specs:
        calls = _read_jsonl(Path(calls_path))
        kept = {CHUNK_ROW.sub("", c["row"]) for c in calls if c["row_kept"]}
        ids = {r["id"] for r in _read_jsonl(Path(rows_path))}
        if kept != ids:
            raise SystemExit(f"{calls_path}: its kept rows are not the {len(ids)} rows of {rows_path}")
        stages: dict[str, dict] = {}
        for c in calls:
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
    return {"sets": sets, "rows": rows, "sources": [x["source"] for x in sets]}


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


def collect_sft(stats_path: Path, export: Path) -> dict:
    """What the full SFT trains on, from the stats.json sft_dataset.py writes beside its splits, checked group by
    group against the export it was built from: the export's train.sft.jsonl rows less the whole rows over the
    stats' max_whole_tokens. Groups are 'memory whole', 'memory chunk' and 'replay <family>'. A supervised.json
    beside it (the tokens the loss sees) is read too, and refused unless it was counted on this export."""
    stats = _read_json(stats_path)
    groups = stats["groups"]
    if sum(g["rows"] for g in groups.values()) != stats["train_rows"]:
        raise SystemExit(f"{stats_path}: its groups do not add up to train_rows {stats['train_rows']}")
    if any(g["n_tokens_row"] is None for g in groups.values()):
        raise SystemExit(f"{stats_path}: a group has no token count; build the folder from an export with the rows")
    cut = stats["max_whole_tokens"]
    trained = {row["id"] for row in _read_jsonl(export / "train.sft.jsonl")}
    recount: dict[str, dict] = {}
    for row in _read_jsonl(export / "train.jsonl"):
        if row["id"] not in trained or (cut and row["mode"] == "whole" and row["n_tokens_row"] > cut):
            continue
        key = f"replay {row['family']}" if row.get("source") == "replay" else f"memory {row['mode']}"
        g = recount.setdefault(key, {"rows": 0, "n_tokens_row": 0})
        g["rows"] += 1
        g["n_tokens_row"] += row["n_tokens_row"]
    if recount != groups:
        raise SystemExit(f"{stats_path}: its groups differ from the recount of {export / 'train.jsonl'}")
    replay = {k.split(" ", 1)[1]: g for k, g in groups.items() if k.startswith("replay ")}
    supervised = None
    sup_path = stats_path.parent / "supervised.json"
    if sup_path.exists():
        sup = _read_json(sup_path)
        tokens = sup["supervised_tokens"]
        if sup["train_sft_sha256"] != _sha256(export / "train.sft.jsonl"):
            raise SystemExit(f"{sup_path}: counted on another train.sft.jsonl than {export}'s")
        if tokens["memory"] + tokens["replay"] != tokens["total"]:
            raise SystemExit(f"{sup_path}: memory and replay do not add up to total")
        supervised = {"source": _tail(sup_path), "sha256": _sha256(sup_path), "counted": sup["counted"], **tokens}
    return {
        "source": _tail(stats_path),
        "sha256": _sha256(stats_path),
        "export": {"source": _tail(export / "train.jsonl"), "sha256": _sha256(export / "train.jsonl")},
        "max_whole_tokens": cut,
        "rows": stats["train_rows"],
        "tokens": sum(g["n_tokens_row"] for g in groups.values()),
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


def _write_js(path: Path, name: str, payload: dict) -> None:
    """A JSON payload as one assignment, so the page loads it from file:// where fetch() is refused."""
    path.write_text(f"window.{name} = {json.dumps(payload, ensure_ascii=False, indent=1)};\n", encoding="utf-8")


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
    ap.add_argument("--replay", type=Path, help="the frozen replay file (halo-train's rows.jsonl)")
    ap.add_argument("--format-check", type=Path, help="halo-train's verdicts on the format replay rows")
    ap.add_argument(
        "--sft",
        nargs=2,
        type=Path,
        metavar=("STATS", "EXPORT_DIR"),
        help="the stats.json of the SFT dataset folder and the export folder it was built from",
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
            "ablation": ablation,
            "label_audit": collect_label_audit(*args.label_audit) if args.label_audit else None,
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
