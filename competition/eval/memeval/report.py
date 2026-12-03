"""Plain-text tables of a report: headline across seeds, then by length bucket and by input kind."""

COLUMNS = (
    ("score", "score", 1),
    ("recall", "recall", 100),
    ("precision", "prec", 100),
    ("quote_exact", "quote=", 100),
    ("leak_rate", "leak", 100),
    ("decoy_rate", "decoy", 100),
    ("empty_correct", "empty_ok", 100),
    ("json_lenient", "json", 100),
    ("json_strict", "strict", 100),
    ("truncated_rate", "cut_off", 100),
    ("fade_agree", "fade", 100),
    ("fade_severe", "fade_sev", 100),
    ("stake_agree", "stake", 100),
    ("n_items", "n", 1),
)
# Gold-free checks (memeval.checks) and schema v3 validity, outside the score.
CHECKS = (
    ("speaker_line", "spk=line", 100),
    ("relative_time_rate", "rel_time", 100),
    ("near_duplicate_rate", "near_dup", 100),
    ("page_owner_facts", "page_own", 1),
    ("page_notes", "page_note", 1),
    ("repeat_rate", "repeat", 100),
    ("fade_valid", "fade_ok", 100),
    ("stake_valid", "stake_ok", 100),
    ("n_items", "n", 1),
)


def _cell(value, scale) -> str:
    if value is None:
        return "-"
    return f"{value * scale:.1f}" if isinstance(value, float) else str(value)


def _table(title: str, groups: dict, columns=COLUMNS) -> list[str]:
    head = f"{title:<18}" + "".join(f"{label:>10}" for _, label, _ in columns)
    lines = [head, "-" * len(head)]
    for name, metrics in groups.items():
        lines.append(f"{name:<18}" + "".join(f"{_cell(metrics.get(k), s):>10}" for k, _, s in columns))
    return lines


SPARSE = (
    ("sparse_planned_recall", "planned-item recall"),
    ("sparse_quote_exact", "exact quotes"),
    ("sparse_leak_rate", "leaks"),
    ("sparse_json_lenient", "JSON"),
    ("sparse_schema_valid", "schema"),
    ("sparse_repeat_rate", "repeated items"),
    ("sparse_truncated_rate", "cut off"),
    ("sparse_judge_precision", "judge precision"),
)


def _sparse_lines(overall: dict) -> list[str]:
    """Sparse items, outside every number above: their labels cover planned items only, so no full score."""
    if not overall.get("sparse_n_items"):
        return []
    sampled = overall.get("sparse_judge_sampled")
    cells = [f"{label} {_cell(overall.get(key), 100)}" for key, label in SPARSE]
    return [
        "",
        f"sparse items ({overall['sparse_n_items']}, labels cover planned items only; not in the score or any column"
        f" above; judge precision on a sample of {sampled if sampled is not None else 0} predictions):",
        "  " + " | ".join(cells),
    ]


def format_report(report: dict) -> str:
    lines = [f"model: {report.get('model', '?')}   items: {report.get('items')} ({report.get('n_items')})"]
    for metric, stats in report.get("across_seeds", {}).items():
        scale = 1 if metric == "score" else 100
        lines.append(
            f"  {metric:<14} {stats['mean'] * scale:6.1f} ± {stats['std'] * scale:4.1f}  (seeds: {stats['n']})"
        )
    boot = report.get("bootstrap") or {}
    if boot:
        lines.append(f"  95% interval over {boot['n_items']} items ({boot['resamples']} resamples):")
        for metric in ("score", "recall", "precision"):
            scale = 1 if metric == "score" else 100
            lines.append(f"    {metric:<12} {boot[metric]['low'] * scale:6.1f} to {boot[metric]['high'] * scale:5.1f}")
    seeds = report.get("per_seed", {})
    if seeds:
        first_seed, rep = next(iter(seeds.items()))
        lines += ["", f"breakdown, seed {first_seed}:"]
        lines += _table("overall", {"all": rep["overall"]})
        lines += [""] + _table("length (tokens)", rep["bucket"])
        lines += _sparse_lines(rep["overall"])
        lines += [""] + _table("input kind", rep["kind"])
        lines += [""] + _table("checks, by kind", {"all": rep["overall"], **rep["kind"]}, CHECKS)
        if rep.get("tag"):
            lines += [""] + _table("tag", rep["tag"])
    for seed, use in report.get("usage", {}).items():
        lines.append(f"usage seed {seed}: {use}")
    return "\n".join(lines)


def format_comparison(reports: list[dict]) -> str:
    """One row per model: headline metrics as seed means, then the per-bucket score, then cost."""
    buckets = sorted({b for rep in reports for seed in rep["per_seed"].values() for b in seed["bucket"]})
    head = (
        f"{'model':<34}"
        + "".join(f"{label:>10}" for _, label, _ in COLUMNS[:-1])
        + "".join(f"{'score_' + b:>10}" for b in buckets)
        + f"{'tok_out':>9}{'usd':>8}"
    )
    lines = [head, "-" * len(head)]
    for rep in reports:
        seeds = list(rep["per_seed"].values())

        def mean(get, seeds=seeds):
            return _mean([get(s) for s in seeds])

        row = f"{rep['model'][-34:]:<34}"
        for key, _, scale in COLUMNS[:-1]:
            row += f"{_cell(mean(lambda s, k=key: s['overall'][k]), scale):>10}"
        for b in buckets:
            row += f"{_cell(mean(lambda s, b=b: s['bucket'].get(b, {}).get('score')), 1):>10}"
        use = list(rep.get("usage", {}).values())
        tok = _mean([u["completion_tokens_per_item"] for u in use])
        usd = sum(u["est_usd"] or 0 for u in use)
        row += f"{_cell(tok, 1):>9}{usd:>8.3f}"
        lines.append(row)
    return "\n".join(lines)


def _mean(values):
    values = [v for v in values if v is not None]
    return sum(values) / len(values) if values else None
