---
title: Checkable memory writer
colorFrom: gray
colorTo: blue
sdk: static
app_file: index.html
pinned: false
license: apache-2.0
---

# Writeup and demo

A static page: `index.html`, `style.css`, `app.js` and `data/`. No build step, no external requests; it opens from
`file://` as well as on a Hugging Face Space with `sdk: static`.

The page states no number of its own. `collect.py` copies the eval's `report.json` files, the generator's ledgers and
a few synthetic rows into `data/results.js` and `data/examples.js`, and the page reads only those. The data files are
JavaScript assignments rather than JSON because a browser refuses `fetch()` on `file://`.

```bash
python3 competition/writeup/collect.py --baselines competition/eval/baselines.json \
    --run RUN_DIR [--run RUN_DIR ...] --general GENERAL_REPORT --cicada CICADA_REPORT \
    --rows ROWS.jsonl --examples ID,ID --ledger ROWS.jsonl.ledger.jsonl
```

The 10 Dec section needs Cicada's result file, `--cicada-test RESULT` (its format is in `collect_cicada_test`); without it the build stops, and `--cicada-test-pending` builds a draft that shows a pending notice instead.

A run directory is what `competition/eval/run.sh` writes: `report.json`, `replies_seed<N>.jsonl` and
`scores_seed<N>.jsonl`. The page shows a DRAFT banner until a run with role `tuned` is collected.
