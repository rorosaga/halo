#!/usr/bin/env bash
# The public-benchmark reading (bench_public.py) as one Hugging Face Jobs GPU, as hf_jobs.sh's realwork lane runs
# realwork_dev.py: Halo's SGLang image on one H200, competition/eval and competition/data/gen uploaded read-only, the
# bucket at /mnt/halo, the plan's input files staged beside it (an input under /mnt/halo/ is read in the bucket).
# Raw rows land in the bucket at eval/bench/NAME.
#
#   HF_TOKEN=... HF_NAMESPACE=... bash competition/eval/bench_job.sh PLAN NAME MINUTES [--dry-run]   (from the repo)
# BENCH=g_dev.py runs G's dev read (g_dev.py, accept-rule-g.md Part 1) the same way, with Halo's answer grader mounted
# for its GSM8K reading; its output goes to eval/gdev/NAME.
set -euo pipefail
: "${HF_TOKEN:?export a write HF_TOKEN first}"
NS=${HF_NAMESPACE:?set HF_NAMESPACE to the account that holds the credits}
plan=${1:?PLAN file} name=${2:?NAME} minutes=${3:?MINUTES} dry=${4:-}
BENCH=${BENCH:-bench_public.py}
case $BENCH in
  bench_public.py) dest=eval/bench/$name ;;
  g_dev.py) dest=eval/gdev/$name ;;
  *) echo "BENCH is bench_public.py or g_dev.py, not $BENCH" >&2; exit 1 ;;
esac
SGLANG_IMAGE=public.ecr.aws/whitecircle/halo:sglang-0.5.22-1.3.0
hf=(uvx --from huggingface_hub hf)
[[ $name =~ ^[a-z0-9][a-z0-9-]{0,36}$ ]] || { echo "NAME: lowercase letters, digits and dashes, 37 at most" >&2; exit 1; }
bucket_has() { [[ -n $("${hf[@]}" buckets ls "$NS/halo-runs/${1#/mnt/halo/}" -q 2>/dev/null) ]]; }

reads=$(python3 competition/eval/$BENCH check "$plan") # exits on a plan the job would refuse
for p in $reads; do
  bucket_has "$p/DONE" || { echo "no DONE in the bucket for $p" >&2; exit 1; }
done
! bucket_has "$dest" || { echo "$dest exists: one reading per run" >&2; exit 1; }
# An input already in the bucket (/mnt/halo/...) is read there, not staged: an uploaded folder reads slowly in the job.
for p in $(python3 -c 'import json,sys; print(*(v for v in json.load(open(sys.argv[1]))["inputs"].values() if v.startswith("/mnt/halo/")))' "$plan"); do
  bucket_has "$p" || { echo "no $p in the bucket" >&2; exit 1; }
done
stage=$(mktemp -d)
python3 - "$plan" "$stage" <<'PY'
import hashlib, json, shutil, sys
plan, stage = json.load(open(sys.argv[1])), sys.argv[2]
for reading, path in plan["inputs"].items():
    if path.startswith("/mnt/halo/"):
        print(reading, "in the bucket,", path)
        continue
    shutil.copy(path, f"{stage}/{reading}.jsonl")
    print(reading, hashlib.sha256(open(path, "rb").read()).hexdigest()[:12], path.rsplit("/", 1)[-1])
    plan["inputs"][reading] = f"/opt/hc/bench/{reading}.jsonl"
json.dump(plan, open(f"{stage}/plan.json", "w"), indent=1)
PY
"${hf[@]}" jobs run ${dry:+--dry-run} --detach --flavor h200 --timeout "${minutes}m" --name hc-bench \
  --secrets HF_TOKEN -e HF_HOME=/tmp/hf -e TMPDIR=/tmp -v "hf://buckets/$NS/halo-runs:/mnt/halo" \
  -v ./competition/eval:/opt/hc/competition/eval -v ./competition/data/gen:/opt/hc/competition/data/gen \
  -v ./competition/train:/opt/hc/train -v "$stage:/opt/hc/bench" -v ./halo/rewards/graders:/opt/hc/halo/rewards/graders \
  "$SGLANG_IMAGE" \
  bash -c "set -e; nvidia-smi --query-gpu=name,memory.total --format=csv,noheader; \
    python3 /opt/hc/competition/eval/$BENCH run /opt/hc/bench/plan.json /mnt/halo/$dest"
