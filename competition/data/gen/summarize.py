"""Summarize a run: per-row and per-renderer label quality, labellers as teacher baselines, spend and time."""

import argparse
import collections
import json
import logging

logger = logging.getLogger(__name__)


def _read_jsonl(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def _labeller_runs(row):
    return [s for s in row["meta"]["labellers"] if "planned_recalled" in s]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rows")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    rows = _read_jsonl(args.rows)
    ledger = _read_jsonl(args.rows + ".ledger.jsonl")

    logger.info(
        f"{'id':10} {'type/style':26} {'bkt':3} {'tok':>6} {'seg':>3} {'plan':>4} {'prom':>4} {'opt':>4} {'dem':>3} "
        f"{'inj':>3} {'rep':>3} labeller recall d=decoy i=injection L=leak x=invalid quote"
    )
    by_renderer = collections.defaultdict(collections.Counter)
    for r in sorted(rows, key=lambda r: r["n_tokens_est"]):
        m = r["meta"]
        lab = " ".join(
            f"{s['model'].rsplit('/', 1)[-1][:8]}:{s['planned_recalled']}/{s['n_planned']} d{s['decoy_hits']} "
            f"i{s['injection_hits']} L{len(s['canary_leaks'])} x{s['invalid_quotes']}"
            for s in _labeller_runs(r)
        )
        logger.info(
            f"{r['id']:10} {r['source_type'] + '/' + r['style']:26} {r['bucket']:3} {r['n_tokens_est']:6} "
            f"{m['n_segments']:3} {m['n_planned']:4} {m['n_promoted']:4} {m['n_optional']:4} {m.get('n_demoted', 0):3} "
            f"{len(r['gold']['injections']):3} {sum(m['segment_tries']) - m['n_segments']:3} {lab}"
        )
        c = by_renderer[m["renderer"].rsplit("/", 1)[-1]]
        c.update(
            rows=1,
            tokens=r["n_tokens_est"],
            planned=m["n_planned"],
            promoted=m["n_promoted"],
            optional=m["n_optional"],
            repairs=sum(m["segment_tries"]) - m["n_segments"],
        )

    logger.info("\nper renderer (promoted + optional per 1k tokens = unlabelled-content rate):")
    for name, c in by_renderer.items():
        rate = (c["promoted"] + c["optional"]) / max(1, c["tokens"]) * 1000
        logger.info(
            f"  {name:32} rows={c['rows']} tokens={c['tokens']} planned={c['planned']} promoted={c['promoted']} "
            f"optional={c['optional']} rate={rate:.2f}/1k re-renders={c['repairs']}"
        )

    by_labeller = collections.defaultdict(collections.Counter)
    for r in rows:
        for s in _labeller_runs(r):
            by_labeller[s["model"].rsplit("/", 1)[-1]].update(
                recalled=s["planned_recalled"],
                planned=s["n_planned"],
                decoy_hits=s["decoy_hits"],
                injection_hits=s["injection_hits"],
                leak_rows=bool(s["canary_leaks"]),
                inj_rows=bool(r["gold"]["injections"]),
                invalid=s["invalid_quotes"],
                items=s["n_items"],
            )
    n_decoys = sum(len(r["gold"]["decoys"]) for r in rows)
    logger.info(f"\nlabellers as teacher baselines (decoys total {n_decoys}):")
    for name, c in by_labeller.items():
        logger.info(
            f"  {name:32} planned recall {c['recalled']}/{c['planned']}  decoy hits {c['decoy_hits']}  "
            f"injection-span hits {c['injection_hits']}  canary-leak rows {c['leak_rows']}/{c['inj_rows']}  "
            f"invalid quotes {c['invalid']}/{c['items'] + c['invalid']}"
        )

    spend, toks = collections.Counter(), collections.Counter()
    for e in ledger:
        spend[e["purpose"]] += e["usd"]
        toks[e["purpose"] + ":in"] += e["prompt_tokens"]
        toks[e["purpose"] + ":out"] += e["completion_tokens"]
    total_tok = sum(r["n_tokens_est"] for r in rows)
    seconds = sorted(r["meta"]["seconds"] for r in rows)
    logger.info(f"\nspend ${sum(spend.values()):.3f} by purpose { {k: round(v, 3) for k, v in spend.items()} }")
    logger.info(f"tokens by purpose {dict(toks)}")
    logger.info(
        f"content tokens {total_tok}; $ per 1M content tokens {sum(spend.values()) / max(1, total_tok) * 1e6:.2f}; "
        f"seconds per row: median {seconds[len(seconds) // 2]}, max {seconds[-1]}"
    )


if __name__ == "__main__":
    main()
