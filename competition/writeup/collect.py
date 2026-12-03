"""Copy measured results and synthetic example rows into the writeup's data folder.

The page states no number of its own: every figure, table and inline value is read from the files this script
writes, and this script only copies what memeval and the data generator wrote. Standard library only.
"""

import argparse
import hashlib
import importlib.util
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROMPT_FILE = HERE.parent / "data" / "gen" / "prompt.py"
REQUIRED = ("model", "n_items", "sampling", "across_seeds", "per_seed")
META_KEYS = ("label", "role", "served", "git_commit", "items_sha256", "finished_at")
ROLES = ("base", "base-fewshot", "tuned", "hosted")
OUTPUT_ROLES = ("base", "tuned")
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
        "planned": sum(row["meta"].get("n_planned") or 0 for row in rows),
        "planned_lost": sorted(lost.items(), key=lambda kv: -kv[1]),
        "languages": sorted(languages.items(), key=lambda kv: -kv[1]),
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


def collect_ledgers(paths: list[Path]) -> dict:
    """Calls, tokens and dollars per (provider, model, purpose), summed from the generator's ledgers."""
    totals: dict[tuple, dict] = {}
    for path in paths:
        for entry in _read_jsonl(path):
            key = (entry["provider"], entry["model"], entry.get("purpose", ""))
            t = totals.setdefault(key, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "usd": 0.0})
            t["calls"] += 1
            t["prompt_tokens"] += entry.get("prompt_tokens", 0)
            t["completion_tokens"] += entry.get("completion_tokens", 0)
            t["usd"] += entry.get("usd", 0.0)
    rows = [{"provider": p, "model": m, "purpose": u, **t} for (p, m, u), t in sorted(totals.items())]
    return {"sources": [_tail(p) for p in paths], "rows": rows}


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
    ap.add_argument("--ledger", type=Path, action="append", default=[], help="halo-data generation ledger")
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
    ids = [i for i in args.examples.split(",") if i]
    examples = collect_examples(args.rows, ids, runs, [replies for _, replies in collected])

    tuning_ids = {row["id"] for row in _read_jsonl(args.tuning_rows)} if args.tuning_rows else set()
    precision = collect_gold_precision(args.precision, tuning_ids) if args.precision else None
    tuning = collect_gold_precision(args.precision_tuning, set()) if args.precision_tuning else None

    system_prompt, schema_version = _load_prompt()
    args.out.mkdir(parents=True, exist_ok=True)
    _write_js(
        args.out / "results.js",
        "HALO_RESULTS",
        {
            # The page is a draft, banner and wording included, until a tuned model's run is collected.
            "draft": not any(run["meta"]["role"] == "tuned" for run in runs),
            "runs": runs,
            "general": general,
            "cicada": cicada,
            "generation": collect_ledgers(args.ledger),
            "split": collect_split(args.split) if args.split else None,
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
