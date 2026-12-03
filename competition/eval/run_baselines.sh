#!/usr/bin/env bash
# Score every hosted baseline in competition/eval/baselines.json on one item file, then compare them.
# Run from the repository root; reads the provider key from .env there.
#   bash competition/eval/run_baselines.sh ITEMS OUT_DIR [SEEDS...]
set -euo pipefail
items=$1; out=$2; shift 2; seeds=${*:-0}
HERE=$(cd "$(dirname "$0")" && pwd)
export PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}"
python3 - "$HERE/baselines.json" "$items" "$out" $seeds <<'PY'
import json, subprocess, sys
cfg_path, items, out, seeds = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
cfg = json.load(open(cfg_path))
for m in cfg["models"]:
    cmd = [sys.executable, "-m", "memeval", "run", "--items", items, "--base-url", cfg["base_url"],
           "--model", m["model"], "--api-key-env", cfg["api_key_env"], "--env-file", ".env",
           "--seeds", *seeds, "--concurrency", "4", "--price-in", str(m["price_in"]), "--price-out", str(m["price_out"]),
           "--max-usd", "1.5", "--out", f"{out}/{m['name']}"]
    print(f"== {m['name']} ({m['role']})", flush=True)
    subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL)
PY
python3 -m memeval compare "$out"/*/report.json
