#!/usr/bin/env bash
# Hugging Face Jobs on one H200: the SFT (the fallback to Modal's B200, RUNBOOK section 2, b), the replay and RL
# sampling and the offline GRPO (section 2, c). Needs a write
# HF_TOKEN and HF_NAMESPACE (the account or org holding the credits) in the environment.
# The bucket is mounted at /mnt/halo and the configs at /opt/hc/configs, the paths the configs already name, so
# every config runs unchanged; an SFT job trains, then merges each saved checkpoint into the bucket; a GRPO job only trains.
#
# usage, from the repository root:
#   bash competition/train/hf_jobs.sh setup                     once: the private bucket halo-runs (shared with halo-eval)
#   bash competition/train/hf_jobs.sh data DIR [NAME]           the folder sft_dataset.py wrote -> bucket data/NAME (default hc-sft)
#   bash competition/train/hf_jobs.sh smoke CONFIG MINUTES [--dry-run]  10 steps of configs/CONFIG, then merge and check
#   bash competition/train/hf_jobs.sh sft CONFIG EPOCHS HOURS [--dry-run]  train configs/CONFIG, merge every checkpoint; HOURS is the cap
#   bash competition/train/hf_jobs.sh replay PROMPTS MINUTES [--dry-run]  the base's answers to the replay prompts
#   MAX_TOKENS=1024 bash competition/train/hf_jobs.sh sample MODEL PROMPTS N MINUTES [--dry-run]
#       N completions per prompt of PROMPTS (a local file, one kind per call: 1024 picker, 2048 extraction) from the
#       model folder MODEL in the bucket, into bucket data/rl-samples/ under the same file name; TEMPERATURE=1.0
#   bash competition/train/hf_jobs.sh grpo CONFIG HOURS [--dry-run]  offline GRPO on configs/CONFIG; saves adapters only,
#       no merge in the job: merge on Modal (modal_app.py::merge_adapter)
# data, smoke, sft, sample and grpo first check the free private storage (hf_storage.py) and stop when it is too little.
#   bash competition/train/hf_jobs.sh logs JOB_ID               follow a job; `hf jobs ps -a` lists them
set -euo pipefail
: "${HF_TOKEN:?export a write HF_TOKEN first (never the cached read-only one)}"
NS=${HF_NAMESPACE:?set HF_NAMESPACE to the account or org that holds the credits}
BUCKET=hf://buckets/$NS/halo-runs
IMAGE=public.ecr.aws/whitecircle/halo:hopper-1.3.0 # H200 is Hopper: FA3, the image of the Modal H100 smoke
# The base repo's tokenizer files go over each merged folder and export_check.py checks them, as modal_app.merge_adapter does.
BASE=mistralai/Ministral-3-8B-Instruct-2512-BF16
hf=(uvx --from huggingface_hub hf)
PRIVATE_LIMIT_GB=100 # the free plan's private storage, buckets included
# One saved and merged checkpoint in the bucket: the merged folder (17.9 GB), the temp copy of a shard the mount can leave
# behind (5 GB) and the adapter (0.4 GB).
GB_PER_CHECKPOINT=24
GRPO_CHECKPOINTS=2 # max_steps 150 at save_steps 75
GB_SMALL=1         # a dataset folder, a samples file or one adapter checkpoint

# need_storage GB_EACH COUNT: stop here when that much does not fit.
need_storage() {
  uv run --no-project --with huggingface_hub python competition/train/hf_storage.py \
    "$NS" "$PRIVATE_LIMIT_GB" "$1" "$2"
}

# Merge every checkpoint under $out into a sibling folder, put the base's tokenizer files over it and check them.
MERGE='files=$(cd /opt/hc/train && python3 -c "from export_check import BASE_TOKENIZER_FILES as f; print(*f)");
  hf download '"$BASE"' $files --local-dir /tmp/base-tokenizer;
  for c in $out/checkpoint-*; do
    m=$out-merged-$(basename $c);
    halo run merge-peft-adapters --adapter_dir $c --output_dir $m;
    for f in $files; do cp /tmp/base-tokenizer/$f $m/; done;
    python3 /opt/hc/train/export_check.py $m /tmp/base-tokenizer;
  done'

# One detached H200 job with the bucket at /mnt/halo: job NAME CAP DRY [more flags] IMAGE COMMAND...; DRY non-empty
# only prints the request.
job() {
  local name=$1 cap=$2 dry=$3
  shift 3
  "${hf[@]}" jobs run ${dry:+--dry-run} --detach --flavor h200 --timeout "$cap" --name "$name" \
    -e HF_HOME=/tmp/hf -e TMPDIR=/tmp -v "$BUCKET:/mnt/halo" "$@"
}

# A training job with the Modal image's environment: $1 name, $2 time cap, $3 an optional --dry-run, $4 the command.
train_job() {
  job "$1" "$2" "$3" \
    --secrets HF_TOKEN \
    -e PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True -e CUDA_DEVICE_MAX_CONNECTIONS=1 \
    -e HF_DATASETS_CACHE=/tmp/hf/datasets \
    -e HALO_DATA_ROOT=/mnt/halo -e HALO_IN_CONTAINER=1 -e PYTHONPATH=/workspace \
    -v ./competition/train/configs:/opt/hc/configs \
    -v ./competition/train:/opt/hc/train \
    "$IMAGE" \
    bash -c "set -e; cd /workspace; nvidia-smi --query-gpu=name,memory.total --format=csv,noheader; $4"
}

# `halo launch $2 configs/$3 $6`, then the commands $7, which find the config's own output_dir in $out.
launch() {
  local name=$1 script=$2 config=$3 cap=$4 dry=$5 flags=${6:-} after=${7:-}
  [[ -f ./competition/train/configs/$config ]] || { echo "no such config: $config" >&2; exit 1; }
  train_job "$name" "$cap" "$dry" \
    "out=\$(sed -n 's/^output_dir: *\([^ #]*\).*/\1/p' /opt/hc/configs/$config); \
      halo launch $script /opt/hc/configs/$config -n 1 $flags; $after"
}

case ${1:?setup, data, smoke, sft, replay, sample, grpo or logs} in
  setup)
    "${hf[@]}" buckets create halo-runs --private --exist-ok
    ;;
  data)
    dir=${2:?DIR from sft_dataset.py}
    [[ -f $dir/dataset_dict.json ]] || { echo "$dir is not a save_to_disk folder" >&2; exit 1; }
    need_storage "$GB_SMALL" 1
    "${hf[@]}" buckets sync "$dir" "$BUCKET/data/${3:-hc-sft}"
    ;;
  smoke)
    need_storage "$GB_PER_CHECKPOINT" 1
    train_job hc-sft "${3:?MINUTES}m" "${4:-}" \
      "out=/mnt/halo/checkpoints/hf-smoke; rm -rf \$out \$out-merged-*; \
        halo launch sft /opt/hc/configs/${2:?CONFIG} -n 1 --max_steps=10 --save_strategy=steps --save_steps=10 \
          --eval_steps=10 --output_dir=\$out; $MERGE"
    ;;
  sft)
    config=${2:?CONFIG} epochs=${3:?EPOCHS} hours=${4:?HOURS}
    need_storage "$GB_PER_CHECKPOINT" "$epochs" # one checkpoint per epoch
    launch hc-sft sft "$config" "${hours}h" "${5:-}" "--num_train_epochs=$epochs" "$MERGE"
    ;;
  grpo)
    config=${2:?CONFIG} hours=${3:?HOURS}
    if [[ -z ${4:-} ]] && grep -q '^model_name_or_path: *START_MODEL' "./competition/train/configs/$config"; then
      echo "$config still has the START_MODEL placeholder: set model_name_or_path first" >&2
      exit 1
    fi
    need_storage "$GB_SMALL" "$GRPO_CHECKPOINTS" # adapters only
    launch hc-grpo grpo/offline "$config" "${hours}h" "${4:-}"
    ;;
  sample)
    model=${2:?MODEL folder in the bucket} prompts=${3:?PROMPTS file} n=${4:?N} minutes=${5:?MINUTES}
    cap=${MAX_TOKENS:?set MAX_TOKENS: 1024 for picker prompts, 2048 for extraction} name=$(basename "$prompts")
    need_storage "$GB_SMALL" 1
    [[ -n ${6:-} ]] || "${hf[@]}" buckets cp "$prompts" "$BUCKET/data/rl-prompts/$name"
    # The vLLM image's entrypoint is `vllm serve`, which the command replaces; it has python3, no bare python.
    job hc-sample "${minutes}m" "${6:-}" \
      -v ./competition/train/reward:/opt/hc/reward \
      public.ecr.aws/whitecircle/halo:vllm-0.32.0-1.3.0 \
      bash -c "set -e; mkdir -p /mnt/halo/data/rl-samples; \
        python3 /opt/hc/reward/sample_completions.py /mnt/halo/${model#/mnt/halo/} /mnt/halo/data/rl-prompts/$name \
          /mnt/halo/data/rl-samples/$name --n $n --temperature ${TEMPERATURE:-1.0} --max_tokens $cap"
    ;;
  replay)
    # The base served as the general check serves it (SGLang, mistral tool parser), sampled by replay/sample_base.py.
    prompts=${2:?PROMPTS from replay/build_prompts.py} minutes=${3:?MINUTES}
    [[ -n ${4:-} ]] || "${hf[@]}" buckets cp "$prompts" "$BUCKET/data/replay/prompts.jsonl"
    job hc-replay "${minutes}m" "${4:-}" \
      -v ./competition/train/replay:/opt/hc/replay \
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
