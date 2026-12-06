#!/usr/bin/env bash
# The full SFT as a Hugging Face Job on one H200, the fallback to Modal's B200 (RUNBOOK section 2, b). Needs a write
# HF_TOKEN and HF_NAMESPACE (the account or org holding the credits) in the environment.
# The bucket is mounted at /mnt/halo and the configs at /opt/hc/configs, the paths the configs already name, so
# every config runs unchanged; the job trains, then merges each saved checkpoint into the bucket.
#
# usage, from the repository root:
#   bash competition/train/hf_jobs.sh setup                     once: the private bucket halo-runs (shared with halo-eval)
#   bash competition/train/hf_jobs.sh data DIR [NAME]           the folder sft_dataset.py wrote -> bucket data/NAME (default hc-sft)
#   bash competition/train/hf_jobs.sh smoke CONFIG MINUTES [--dry-run]  10 steps of configs/CONFIG, then merge and check
#   bash competition/train/hf_jobs.sh sft CONFIG EPOCHS HOURS [--dry-run]  train configs/CONFIG, merge every checkpoint; HOURS is the cap
#   bash competition/train/hf_jobs.sh replay PROMPTS MINUTES [--dry-run]  the base's answers to the replay prompts
#   bash competition/train/hf_jobs.sh logs JOB_ID               follow a job; `hf jobs ps -a` lists them
set -euo pipefail
: "${HF_TOKEN:?export a write HF_TOKEN first (never the cached read-only one)}"
NS=${HF_NAMESPACE:?set HF_NAMESPACE to the account or org that holds the credits}
BUCKET=hf://buckets/$NS/halo-runs
IMAGE=public.ecr.aws/whitecircle/halo:hopper-1.3.0 # H200 is Hopper: FA3, the image of the Modal H100 smoke
# The base repo's tokenizer files go over each merged folder and export_check.py checks them, as modal_app.merge_adapter does.
BASE=mistralai/Ministral-3-8B-Instruct-2512-BF16
hf=(uvx --from huggingface_hub hf)

# Merge every checkpoint under $out into a sibling folder, put the base's tokenizer files over it and check them.
MERGE='files=$(cd /opt/hc/train && python3 -c "from export_check import BASE_TOKENIZER_FILES as f; print(*f)");
  hf download '"$BASE"' $files --local-dir /tmp/base-tokenizer;
  for c in $out/checkpoint-*; do
    m=$out-merged-$(basename $c);
    halo run merge-peft-adapters --adapter_dir $c --output_dir $m;
    for f in $files; do cp /tmp/base-tokenizer/$f $m/; done;
    python3 /opt/hc/train/export_check.py $m /tmp/base-tokenizer;
  done'

# One H200 job with the Modal image's environment; $1 is the time cap, $2 an optional --dry-run, $3 the command.
run_h200() {
  "${hf[@]}" jobs run ${2:+--dry-run} --detach --flavor h200 --timeout "$1" --name hc-sft \
    --secrets HF_TOKEN \
    -e PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True -e CUDA_DEVICE_MAX_CONNECTIONS=1 \
    -e HF_HOME=/tmp/hf -e HF_DATASETS_CACHE=/tmp/hf/datasets -e TMPDIR=/tmp \
    -e HALO_DATA_ROOT=/mnt/halo -e HALO_IN_CONTAINER=1 -e PYTHONPATH=/workspace \
    -v ./competition/train/configs:/opt/hc/configs \
    -v ./competition/train:/opt/hc/train \
    -v "$BUCKET:/mnt/halo" \
    "$IMAGE" \
    bash -c "set -e; cd /workspace; nvidia-smi --query-gpu=name,memory.total --format=csv,noheader; $3"
}

case ${1:?setup, data, smoke, sft, replay or logs} in
  setup)
    "${hf[@]}" buckets create halo-runs --private --exist-ok
    ;;
  data)
    dir=${2:?DIR from sft_dataset.py}
    [[ -f $dir/dataset_dict.json ]] || { echo "$dir is not a save_to_disk folder" >&2; exit 1; }
    "${hf[@]}" buckets sync "$dir" "$BUCKET/data/${3:-hc-sft}"
    ;;
  smoke)
    run_h200 "${3:?MINUTES}m" "${4:-}" \
      "out=/mnt/halo/checkpoints/hf-smoke; rm -rf \$out \$out-merged-*; \
        halo launch sft /opt/hc/configs/${2:?CONFIG} -n 1 --max_steps=10 --save_strategy=steps --save_steps=10 \
          --eval_steps=10 --output_dir=\$out; $MERGE"
    ;;
  sft)
    config=${2:?CONFIG} epochs=${3:?EPOCHS} hours=${4:?HOURS}
    [[ -f ./competition/train/configs/$config ]] || { echo "no such config: $config" >&2; exit 1; }
    # the merge reads the checkpoints from the config's own output_dir
    run_h200 "${hours}h" "${5:-}" \
      "out=\$(sed -n 's/^output_dir: *\([^ #]*\).*/\1/p' /opt/hc/configs/$config); \
        halo launch sft /opt/hc/configs/$config -n 1 --num_train_epochs=$epochs; $MERGE"
    ;;
  replay)
    # The base served as the general check serves it (SGLang, mistral tool parser), sampled by replay/sample_base.py.
    prompts=${2:?PROMPTS from replay/build_prompts.py} minutes=${3:?MINUTES}
    [[ -n ${4:-} ]] || "${hf[@]}" buckets cp "$prompts" "$BUCKET/data/replay/prompts.jsonl"
    "${hf[@]}" jobs run ${4:+--dry-run} --detach --flavor h200 --timeout "${minutes}m" --name hc-replay \
      -e HF_HOME=/tmp/hf -e TMPDIR=/tmp \
      -v ./competition/train/replay:/opt/hc/replay \
      -v "$BUCKET:/mnt/halo" \
      public.ecr.aws/whitecircle/halo:sglang-0.5.22-1.3.0 \
      bash -c "set -e; python3 -m sglang.launch_server --model-path $BASE --served-model-name policy \
          --host 127.0.0.1 --port 30000 --context-length 32768 --dtype bfloat16 --random-seed 0 \
          --tool-call-parser mistral > /tmp/server.log 2>&1 & \
        for i in \$(seq 180); do curl -sf http://127.0.0.1:30000/v1/models > /dev/null && break; sleep 5; done; \
        python3 /opt/hc/replay/sample_base.py /mnt/halo/data/replay/prompts.jsonl /mnt/halo/data/replay/rows.jsonl \
          || { tail -50 /tmp/server.log; exit 1; }"
    ;;
  logs)
    "${hf[@]}" jobs logs -f "${2:?JOB_ID}"
    ;;
esac
