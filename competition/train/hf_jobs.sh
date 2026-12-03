#!/usr/bin/env bash
# The full SFT as a Hugging Face Job on one H200, the fallback to Modal's B200 (RUNBOOK section 2, b). Prepared only:
# needs a write HF_TOKEN and HF_NAMESPACE (the account or org holding the credits) in the environment.
# The bucket is mounted at /mnt/halo and the configs at /opt/hc/configs, the paths the configs already name, so
# every config runs unchanged; the job trains, then merges each saved checkpoint into the bucket.
#
# usage, from the repository root:
#   bash competition/train/hf_jobs.sh setup                     once: the private bucket halo-runs (shared with halo-eval)
#   bash competition/train/hf_jobs.sh data DIR                  the folder sft_dataset.py wrote -> bucket data/hc-sft
#   bash competition/train/hf_jobs.sh sft EPOCHS HOURS [--dry-run]   train, merge every checkpoint; HOURS is the cap
#   bash competition/train/hf_jobs.sh logs JOB_ID               follow a job; `hf jobs ps -a` lists them
set -euo pipefail
: "${HF_TOKEN:?export a write HF_TOKEN first (never the cached read-only one)}"
NS=${HF_NAMESPACE:?set HF_NAMESPACE to the account or org that holds the credits}
BUCKET=hf://buckets/$NS/halo-runs
IMAGE=public.ecr.aws/whitecircle/halo:hopper-1.3.0 # H200 is Hopper: FA3, the image of the Modal H100 smoke
OUT=/mnt/halo/checkpoints/sft-ministral3-8b-lora
hf=(uvx --from huggingface_hub hf)

case ${1:?setup, data, sft or logs} in
  setup)
    "${hf[@]}" buckets create halo-runs --private --exist-ok
    ;;
  data)
    dir=${2:?DIR from sft_dataset.py}
    [[ -f $dir/dataset_dict.json ]] || { echo "$dir is not a save_to_disk folder" >&2; exit 1; }
    "${hf[@]}" buckets sync "$dir" "$BUCKET/data/hc-sft"
    ;;
  sft)
    epochs=${2:?EPOCHS} hours=${3:?HOURS}
    "${hf[@]}" jobs run ${4:+--dry-run} --detach --flavor h200 --timeout "${hours}h" --name hc-sft \
      --secrets HF_TOKEN \
      -e PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True -e CUDA_DEVICE_MAX_CONNECTIONS=1 \
      -e HF_HOME=/tmp/hf -e HF_DATASETS_CACHE=/tmp/hf/datasets -e TMPDIR=/tmp \
      -e HALO_DATA_ROOT=/mnt/halo -e HALO_IN_CONTAINER=1 -e PYTHONPATH=/workspace \
      -v ./competition/train/configs:/opt/hc/configs \
      -v "$BUCKET:/mnt/halo" \
      "$IMAGE" \
      bash -c "set -e; cd /workspace; nvidia-smi --query-gpu=name,memory.total --format=csv,noheader; \
        halo launch sft /opt/hc/configs/sft-ministral3-8b-lora.yaml -n 1 --num_train_epochs=$epochs; \
        for c in $OUT/checkpoint-*; do \
          halo run merge-peft-adapters --adapter_dir \$c --output_dir /mnt/halo/checkpoints/sft-merged-\$(basename \$c); \
        done"
    ;;
  logs)
    "${hf[@]}" jobs logs -f "${2:?JOB_ID}"
    ;;
esac
