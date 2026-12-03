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
