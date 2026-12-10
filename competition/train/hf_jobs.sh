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
#       SAVE=adapters before smoke or sft keeps the checkpoints as adapters only (0.4 GB each; adapter_stack.py): the
#       chain, realwork and bench_job.sh lanes merge them on their own disk. A config for it saves at half and at the end
#   bash competition/train/hf_jobs.sh merge MODEL OUT MINUTES [--dry-run]  the merged folder OUT in the bucket of a MODEL
#       kept as adapters only, for the lanes that need one (gguf, sample, answers) and for publishing
#   bash competition/train/hf_jobs.sh replay PROMPTS MINUTES [--dry-run]  the base's answers to the replay prompts
#   MAX_TOKENS=1024 bash competition/train/hf_jobs.sh sample MODEL PROMPTS N MINUTES [--dry-run]
#       N completions per prompt of PROMPTS (a local file, one kind per call: 1024 picker, 2048 extraction) from the
#       model folder MODEL in the bucket, into bucket data/rl-samples/ under the same file name; TEMPERATURE=1.0
#   bash competition/train/hf_jobs.sh grpo CONFIG HOURS [--dry-run]  offline GRPO on configs/CONFIG; saves adapters only,
#       no merge in the job: merge on Modal (modal_app.py::merge_adapter)
#   bash competition/train/hf_jobs.sh chain MARKER PLAN NAME MINUTES [--dry-run]
#       modal_eval.py::chain on one H200: PLAN is the same JSON file of sglang, general and gate steps, run in turn by
#       competition/eval/hf_chain.py in the SGLang image (scored by chain_core, as on Modal); MARKER (e.g. a merged
#       checkpoint's DONE) and every input the plan names must already be in the bucket. A plan with a general step
#       also starts a CPU job in the Halo image for Halo's eval_env.py, reaching the server through the jobs proxy
#       behind HF token auth (a network group cannot hold an H200 and a CPU job). The summary lands in
#       bucket eval/chains/NAME.json, the run folders under eval/ as on the Modal volume.
#   bash competition/train/hf_jobs.sh answers MODEL RUN DIR MINUTES [--dry-run]
#       the LoCoMo-200 answers of DIR/locomo_answers.py (with DIR/picker_prompt.txt) from MODEL, on bucket
#       locomo/hits.jsonl, into bucket locomo/answers/RUN.jsonl; only those two files of DIR are uploaded
#   bash competition/train/hf_jobs.sh blend PLAN NAME MINUTES [--dry-run]
#       stage 1 of the RL blend (competition/eval/blend_sweep.py): each model of PLAN built in the job from S and the
#       RL adapters, served and read on the picker dev sets as the Modal dev reads did, into bucket eval/blend/NAME;
#       PLAN's inputs are local files, uploaded with the job (their sha256 printed first)
#   CICADA_SHARE=DIR bash competition/train/hf_jobs.sh realwork PLAN NAME MINUTES [--dry-run]
#       the real-work dev reading (competition/eval/realwork_dev.py, accept-rule-realwork.md): each model of PLAN, a
#       merged folder in the bucket, served at 16k and read on Ask-dev (realwork-ask's loop and simulator), the picker
#       dev sets and Sleep-dev, into bucket eval/realwork/NAME; PLAN's inputs are local files and DIR Cicada's shared
#       prompt folder, uploaded with the job (sha256 printed first; the job checks the prompts' against the rule)
#   CICADA_SHARE=DIR STAMPED=TREE bash competition/train/hf_jobs.sh fdev PLAN ATTRIB_PLAN NAME MINUTES [--dry-run]
#       F's dev reading: the stamped harness of TREE on PLAN (as the realwork lane), then attrib_dev.py's attribution
#       reading of ATTRIB_PLAN's models with that same harness, in one job, into bucket eval/realwork/NAME
#   bash competition/train/hf_jobs.sh gguf MERGED NAME CASES MINUTES [--dry-run]
#       gguf_build.py on one CPU job (cpu-upgrade; JOB_FLAVOR overrides): llama.cpp at gguf_build.LLAMA_COMMIT, built in
#       the job, converts the merged folder MERGED in the bucket to bf16 (kept in the job only) and Q4_K_M, into bucket
#       gguf/NAME with report.json (sha256 and the template check on CASES, a local cases file uploaded with the job)
#   bash competition/train/hf_jobs.sh fetch PATH DEST            copy a bucket folder (e.g. eval/RUN) to a local folder
# data, smoke, sft, sample, grpo, chain and answers first check the free private storage (hf_storage.py) and stop when
# it is too little.
#   bash competition/train/hf_jobs.sh logs JOB_ID               follow a job; `hf jobs ps -a` lists them
set -euo pipefail
: "${HF_TOKEN:?export a write HF_TOKEN first (never the cached read-only one)}"
NS=${HF_NAMESPACE:?set HF_NAMESPACE to the account or org that holds the credits}
BUCKET=hf://buckets/$NS/halo-runs
IMAGE=public.ecr.aws/whitecircle/halo:hopper-1.3.0 # H200 is Hopper: FA3, the image of the Modal H100 smoke
SGLANG_IMAGE=public.ecr.aws/whitecircle/halo:sglang-0.5.22-1.3.0 # modal_eval.py's sglang_image
# The base repo's tokenizer files go over each merged folder and export_check.py checks them, as modal_app.merge_adapter does.
BASE=mistralai/Ministral-3-8B-Instruct-2512-BF16
hf=(uvx --from huggingface_hub hf)
PRIVATE_LIMIT_GB=100 # the free plan's private storage, buckets included
# One saved and merged checkpoint in the bucket: the merged folder (17.9 GB), the temp copy of a shard the mount can leave
# behind (5 GB) and the adapter (0.4 GB).
GB_PER_CHECKPOINT=24
GRPO_CHECKPOINTS=2 # max_steps 150 at save_steps 75
SFT_ADAPTER_SAVES=2 # SAVE=adapters: the configs save at half and at the end
GB_SMALL=1         # a dataset folder, a samples file or one adapter checkpoint
GB_GGUF=6          # one Q4_K_M of the 8B (5.2 GB) and its report

# bucket_has PATH: PATH (/mnt/halo/... or bucket-relative) is a file or a non-empty folder in the bucket.
# The job id in `hf jobs run`'s output: "id: X" from the current hf CLI, "id=X" from older ones.
job_id() {
  { grep -oE '(^|[[:space:]])id[=:][[:space:]]*[0-9a-f]{24}' | grep -oE '[0-9a-f]{24}' | head -1; } || true # none: empty
}

bucket_has() {
  [[ -n $("${hf[@]}" buckets ls "$NS/halo-runs/${1#/mnt/halo/}" -q 2>/dev/null) ]]
}

# require_merged PATH: stop here when PATH is kept as adapters only, in a lane that loads a merged folder.
require_merged() {
  ! bucket_has "$1/STACK.json" || { echo "$1 is kept as adapters only: run hf_jobs.sh merge first" >&2; exit 1; }
}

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

# What a training lane does with its checkpoints, by SAVE: "merged" (the default) merges each into the bucket; "adapters"
# keeps them as saved and leaves the merge to the job that reads them, and builds the start model on the job's disk when
# it is itself kept as adapters (adapter_stack.py). Both sets of commands read $out; "adapters" also $start.
checkpoints_plan() {
  case ${SAVE:-merged} in
    merged) gb_each=$GB_PER_CHECKPOINT before='' model='' after=$MERGE ;;
    adapters)
      gb_each=$GB_SMALL
      before='kept=$(sed -n "s/^model_name_or_path: *\([^ #]*\).*/\1/p" $config);
        start=$(python3 /opt/hc/train/adapter_stack.py resolve $kept);'
      model='--model_name_or_path=$start'
      after="python3 /opt/hc/train/adapter_stack.py mark \$out \$kept --saves ${1:?}"
      ;;
    *) echo "SAVE is merged or adapters, not $SAVE" >&2; exit 1 ;;
  esac
}

# One detached H200 job (JOB_FLAVOR overrides) with the bucket at /mnt/halo: job NAME CAP DRY [more flags] IMAGE
# COMMAND...; DRY non-empty only prints the request.
job() {
  local name=$1 cap=$2 dry=$3
  shift 3
  "${hf[@]}" jobs run ${dry:+--dry-run} --detach --flavor "${JOB_FLAVOR:-h200}" --timeout "$cap" --name "$name" \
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

# The commands $8, `halo launch $2 configs/$3 $6`, then the commands $7; both find the config in $config and its own
# output_dir in $out.
launch() {
  local name=$1 script=$2 config=$3 cap=$4 dry=$5 flags=${6:-} after=${7:-} before=${8:-}
  [[ -f ./competition/train/configs/$config ]] || { echo "no such config: $config" >&2; exit 1; }
  train_job "$name" "$cap" "$dry" \
    "config=/opt/hc/configs/$config; out=\$(sed -n 's/^output_dir: *\([^ #]*\).*/\1/p' \$config); \
      $before halo launch $script \$config -n 1 $flags; $after"
}

# The eval folder and the extraction prompt it loads, where modal_eval.py's images put them.
EVAL_MOUNTS=(-v ./competition/eval:/opt/hc/competition/eval -v ./competition/data/gen:/opt/hc/competition/data/gen
  -v ./competition/train:/opt/hc/train) # adapter_stack.py merges a model kept as adapters only

case ${1:?setup, data, smoke, merge, sft, replay, sample, grpo, chain, answers, blend, realwork, fdev, gguf, fetch or logs} in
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
    checkpoints_plan 1
    need_storage "$gb_each" 1
    train_job hc-sft "${3:?MINUTES}m" "${4:-}" \
      "out=/mnt/halo/checkpoints/hf-smoke; rm -rf \$out \$out-merged-*; config=/opt/hc/configs/${2:?CONFIG}; \
        $before halo launch sft \$config -n 1 $model --max_steps=10 --save_strategy=steps --save_steps=10 \
          --eval_steps=10 --output_dir=\$out; $after"
    ;;
  merge)
    model=${2:?MODEL} out=${3:?OUT folder in the bucket} minutes=${4:?MINUTES}
    bucket_has "$model/STACK.json" || { echo "no STACK.json in the bucket for $model" >&2; exit 1; }
    ! bucket_has "$out" || { echo "$out exists" >&2; exit 1; }
    need_storage "$GB_PER_CHECKPOINT" 1
    train_job hc-merge "${minutes}m" "${5:-}" \
      "out=/mnt/halo/${out#/mnt/halo/}; files=\$(cd /opt/hc/train && python3 -c 'from export_check import BASE_TOKENIZER_FILES as f; print(*f)'); \
        hf download $BASE \$files --local-dir /tmp/base-tokenizer; \
        merged=\$(python3 /opt/hc/train/adapter_stack.py resolve /mnt/halo/${model#/mnt/halo/}); \
        for f in \$files; do cp /tmp/base-tokenizer/\$f \$merged/; done; \
        python3 /opt/hc/train/export_check.py \$merged /tmp/base-tokenizer; \
        mkdir -p \$out; for f in \$merged/*; do [[ \$f == */DONE ]] || cp \$f \$out/; done; cp \$merged/DONE \$out/"
    ;;
  sft)
    config=${2:?CONFIG} epochs=${3:?EPOCHS} hours=${4:?HOURS}
    saves=$epochs # one checkpoint per epoch
    [[ ${SAVE:-merged} != adapters ]] || saves=$SFT_ADAPTER_SAVES
    checkpoints_plan "$saves"
    need_storage "$gb_each" "$saves"
    launch hc-sft sft "$config" "${hours}h" "${5:-}" "$model --num_train_epochs=$epochs" "$after" "$before"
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
    require_merged "$model"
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
  chain)
    marker=${2:?MARKER} plan=${3:?PLAN file} name=${4:?NAME} minutes=${5:?MINUTES} dry=${6:-}
    [[ $name =~ ^[a-z0-9][a-z0-9-]{0,36}$ ]] || { echo "NAME: lowercase letters, digits and dashes, 37 at most" >&2; exit 1; }
    needs=$(python3 competition/eval/hf_chain.py check "$plan") # exits on a plan modal_eval.py::chain would refuse
    bucket_has "$marker" || { echo "the marker is not in the bucket: $marker" >&2; exit 1; }
    ! bucket_has "$(dirname "$marker")/FAILED" || { echo "a FAILED file sits beside $marker" >&2; exit 1; }
    for p in $(grep -v '^general=\|^new=' <<<"$needs"); do
      bucket_has "$p" || { echo "the plan reads $p, which is not in the bucket" >&2; exit 1; }
    done
    for p in "/mnt/halo/eval/chains/$name.json" $(sed -n 's/^new=//p' <<<"$needs"); do # replies are reused by item
      ! bucket_has "$p" || { echo "$p exists: one reading per run" >&2; exit 1; }
    done
    need_storage "$GB_SMALL" 1
    [[ -n $dry ]] || "${hf[@]}" buckets cp "$plan" "$BUCKET/eval/chains/plans/$name.json"
    expose=() # a general step: the server and the control port through the jobs proxy, behind HF token auth
    [[ $needs != *general=1* ]] || expose=(--expose 30000 --expose 30001)
    launched=$(job hc-chain "${minutes}m" "$dry" ${expose[@]+"${expose[@]}"} \
      --secrets HF_TOKEN -e HALO_SCRATCH=/mnt/halo/eval "${EVAL_MOUNTS[@]}" \
      "$SGLANG_IMAGE" \
      bash -c "set -e; mkdir -p /mnt/halo/eval/chains; \
        python3 /opt/hc/competition/eval/hf_chain.py run /mnt/halo/eval/chains/plans/$name.json $name")
    echo "$launched"
    if [[ $needs == *general=1* ]]; then # Halo's eval_env.py, from the Halo image, as modal_eval's general_halo_client
      gpu_job=$(job_id <<<"$launched")
      [[ -n $gpu_job || -n $dry ]] || { echo "no GPU job id in the launch output" >&2; exit 1; }
      JOB_FLAVOR=cpu-upgrade job hc-chain-halo "${minutes}m" "$dry" \
        --secrets HF_TOKEN -e CHAIN_GPU_JOB="${gpu_job:-DRY-RUN}" "${EVAL_MOUNTS[@]}" \
        "$IMAGE" bash -c "cd /workspace && python3 /opt/hc/competition/eval/hf_chain.py client"
    fi
    ;;
  answers)
    model=${2:?MODEL} run=${3:?RUN} dir=${4:?DIR holding locomo_answers.py and picker_prompt.txt} minutes=${5:?MINUTES}
    for f in locomo_answers.py picker_prompt.txt; do [[ -f $dir/$f ]] || { echo "no $dir/$f" >&2; exit 1; }; done
    bucket_has locomo/hits.jsonl || { echo "bucket locomo/hits.jsonl is missing" >&2; exit 1; }
    [[ $model != /mnt/halo/* ]] || bucket_has "$model" || { echo "the model is not in the bucket: $model" >&2; exit 1; }
    [[ $model != /mnt/halo/* ]] || require_merged "$model"
    ! bucket_has "locomo/answers/$run.jsonl" || { echo "locomo/answers/$run.jsonl exists: one reading per run" >&2; exit 1; }
    need_storage "$GB_SMALL" 1
    stage=$(mktemp -d)
    cp "$dir/locomo_answers.py" "$dir/picker_prompt.txt" "$stage/"
    job hc-answers "${minutes}m" "${6:-}" --secrets HF_TOKEN -v "$stage:/opt/hc/locomo" \
      "$SGLANG_IMAGE" \
      bash -c "set -e; nvidia-smi --query-gpu=name,memory.total --format=csv,noheader; \
        python3 /opt/hc/locomo/locomo_answers.py $model $run /mnt/halo/locomo /opt/hc/locomo/picker_prompt.txt"
    ;;
  blend)
    plan=${2:?PLAN file} name=${3:?NAME} minutes=${4:?MINUTES} dry=${5:-}
    [[ $name =~ ^[a-z0-9][a-z0-9-]{0,36}$ ]] || { echo "NAME: lowercase letters, digits and dashes, 37 at most" >&2; exit 1; }
    reads=$(python3 competition/eval/blend_sweep.py check "$plan") # exits on a plan the job would refuse
    for p in $reads; do
      bucket_has "$p" || { echo "the plan reads $p, which is not in the bucket" >&2; exit 1; }
    done
    ! bucket_has "eval/blend/$name" || { echo "eval/blend/$name exists: one reading per run" >&2; exit 1; }
    need_storage "$GB_SMALL" 1
    stage=$(mktemp -d)
    python3 - "$plan" "$stage" <<'PY'
import hashlib, json, shutil, sys
plan, stage = json.load(open(sys.argv[1])), sys.argv[2]
for reading, path in plan["inputs"].items():
    shutil.copy(path, f"{stage}/{reading}.jsonl")
    print(reading, hashlib.sha256(open(path, "rb").read()).hexdigest()[:12], path)
    plan["inputs"][reading] = f"/opt/hc/blend/{reading}.jsonl"
json.dump(plan, open(f"{stage}/plan.json", "w"), indent=1)
PY
    job hc-blend "${minutes}m" "$dry" --secrets HF_TOKEN \
      -v ./competition/eval:/opt/hc/competition/eval -v ./competition/train:/opt/hc/train -v "$stage:/opt/hc/blend" \
      "$SGLANG_IMAGE" \
      bash -c "set -e; nvidia-smi --query-gpu=name,memory.total --format=csv,noheader; df -h /tmp | tail -1; \
        python3 /opt/hc/competition/eval/blend_sweep.py run /opt/hc/blend/plan.json /mnt/halo/eval/blend/$name"
    ;;
  realwork)
    plan=${2:?PLAN file} name=${3:?NAME} minutes=${4:?MINUTES} dry=${5:-}
    share=${CICADA_SHARE:?set CICADA_SHARE to the folder of the shared Cicada prompt files}
    [[ $name =~ ^[a-z0-9][a-z0-9-]{0,36}$ ]] || { echo "NAME: lowercase letters, digits and dashes, 37 at most" >&2; exit 1; }
    reads=$(python3 competition/eval/realwork_dev.py check "$plan") # exits on a plan the job would refuse
    for p in $reads; do
      bucket_has "$p/DONE" || { echo "no DONE in the bucket for $p" >&2; exit 1; }
    done
    ! bucket_has "eval/realwork/$name" || { echo "eval/realwork/$name exists: one reading per run" >&2; exit 1; }
    need_storage "$GB_SMALL" 1
    stage=$(mktemp -d)
    mkdir -p "$stage/share/format-check"
    python3 - "$plan" "$stage" "$share" <<'PY'
import hashlib, json, shutil, sys
plan, stage, share = json.load(open(sys.argv[1])), sys.argv[2], sys.argv[3]
for reading, path in plan["inputs"].items():
    shutil.copy(path, f"{stage}/{reading}.jsonl")
    print(reading, hashlib.sha256(open(path, "rb").read()).hexdigest()[:12], path)
    plan["inputs"][reading] = f"/opt/hc/realwork/{reading}.jsonl"
for f in ("ask-loop-system-prompt.txt", "ask-loop-tool-schemas.json", "ask-single-prompt-system.txt",
          "stage1-extraction-system-prompt.txt", "stage1-extraction-schema.json",
          "format-check/stage1-system-owner-block.txt"):
    shutil.copy(f"{share}/{f}", f"{stage}/share/{f}")
    print("share", hashlib.sha256(open(f"{share}/{f}", "rb").read()).hexdigest()[:12], f)
plan["share"] = "/opt/hc/realwork/share"
json.dump(plan, open(f"{stage}/plan.json", "w"), indent=1)
PY
    job hc-realwork "${minutes}m" "$dry" --secrets HF_TOKEN "${EVAL_MOUNTS[@]}" -v "$stage:/opt/hc/realwork" \
      "$SGLANG_IMAGE" \
      bash -c "set -e; nvidia-smi --query-gpu=name,memory.total --format=csv,noheader; \
        python3 /opt/hc/competition/eval/realwork_dev.py run /opt/hc/realwork/plan.json /mnt/halo/eval/realwork/$name"
    ;;
  fdev)
    # F's dev reading (accept-rule-realwork.md, note of 9 Dec): the stamped harness on PLAN (every set), then the
    # attribution check (attrib_dev.py) on ATTRIB_PLAN's models, in one job. STAMPED is the stamped tree's folder
    # (launch_watch.sh's trees/<commit>, overlay applied): its competition/eval and competition/data/gen are what the
    # job runs for both readings; only attrib_dev.py comes from this checkout.
    plan=${2:?PLAN file} aplan=${3:?ATTRIB_PLAN file} name=${4:?NAME} minutes=${5:?MINUTES} dry=${6:-}
    share=${CICADA_SHARE:?set CICADA_SHARE to the folder of the shared Cicada prompt files}
    stamped=${STAMPED:?set STAMPED to the stamped tree folder}
    [[ $name =~ ^[a-z0-9][a-z0-9-]{0,36}$ ]] || { echo "NAME: lowercase letters, digits and dashes, 37 at most" >&2; exit 1; }
    reads=$(python3 "$stamped/competition/eval/realwork_dev.py" check "$plan")
    areads=$(python3 -c 'import json,sys; print(*[m["path"].removeprefix("/mnt/halo/") for m in json.load(open(sys.argv[1]))["models"]])' "$aplan")
    for p in $reads $areads; do
      bucket_has "$p/DONE" || { echo "no DONE in the bucket for $p" >&2; exit 1; }
    done
    ! bucket_has "eval/realwork/$name" || { echo "eval/realwork/$name exists: one reading per run" >&2; exit 1; }
    need_storage "$GB_SMALL" 1
    stage=$(mktemp -d)
    mkdir -p "$stage/share/format-check"
    cp competition/eval/attrib_dev.py "$stage/attrib_dev.py"
    python3 - "$plan" "$aplan" "$stage" "$share" <<'PY'
import hashlib, json, shutil, sys
plan, aplan, stage, share = json.load(open(sys.argv[1])), json.load(open(sys.argv[2])), sys.argv[3], sys.argv[4]
sha = lambda p: hashlib.sha256(open(p, "rb").read()).hexdigest()[:12]
for reading, path in plan["inputs"].items():
    shutil.copy(path, f"{stage}/{reading}.jsonl")
    print(reading, sha(path), path)
    plan["inputs"][reading] = f"/opt/hc/realwork/{reading}.jsonl"
for f in ("ask-loop-system-prompt.txt", "ask-loop-tool-schemas.json", "ask-single-prompt-system.txt",
          "stage1-extraction-system-prompt.txt", "stage1-extraction-schema.json",
          "format-check/stage1-system-owner-block.txt"):
    shutil.copy(f"{share}/{f}", f"{stage}/share/{f}")
    print("share", sha(f"{share}/{f}"), f)
plan["share"] = aplan["share"] = "/opt/hc/realwork/share"
shutil.copy(aplan["attrib"], f"{stage}/attrib.jsonl")
print("attrib", sha(aplan["attrib"]), aplan["attrib"])
aplan["attrib"] = "/opt/hc/realwork/attrib.jsonl"
print("attrib_dev.py", sha(f"{stage}/attrib_dev.py"))
json.dump(plan, open(f"{stage}/plan.json", "w"), indent=1)
json.dump(aplan, open(f"{stage}/attrib-plan.json", "w"), indent=1)
PY
    out=/mnt/halo/eval/realwork/$name
    job hc-fdev "${minutes}m" "$dry" --secrets HF_TOKEN \
      -v "$stamped/competition/eval:/opt/hc/competition/eval" -v "$stamped/competition/data/gen:/opt/hc/competition/data/gen" \
      -v "$stage:/opt/hc/realwork" "$SGLANG_IMAGE" \
      bash -c "nvidia-smi --query-gpu=name,memory.total --format=csv,noheader; \
        python3 /opt/hc/competition/eval/realwork_dev.py run /opt/hc/realwork/plan.json $out; a=\$?; \
        python3 /opt/hc/realwork/attrib_dev.py run /opt/hc/competition/eval /opt/hc/realwork/attrib-plan.json $out; b=\$?; \
        exit \$((a || b))"
    ;;
  gguf)
    merged=${2:?MERGED folder in the bucket} name=${3:?NAME} cases=${4:?CASES file} minutes=${5:?MINUTES} dry=${6:-}
    [[ $name =~ ^[a-z0-9][a-z0-9-]{0,36}$ ]] || { echo "NAME: lowercase letters, digits and dashes, 37 at most" >&2; exit 1; }
    [[ -f $cases ]] || { echo "no cases file: $cases" >&2; exit 1; }
    merged=${merged#/mnt/halo/}
    bucket_has "$merged/DONE" || { echo "the merged folder has no DONE in the bucket: $merged" >&2; exit 1; }
    require_merged "$merged"
    ! bucket_has "gguf/$name" || { echo "gguf/$name exists: one build per name" >&2; exit 1; }
    need_storage "$GB_GGUF" 1
    stage=$(mktemp -d)
    cp "$cases" "$stage/cases.json"
    echo "cases $(shasum -a 256 "$cases" | cut -c1-12) $cases"
    # python:3.12 has git and a compiler; cmake comes from apt. The bf16 file stays in the job's /tmp (50 GB disk).
    JOB_FLAVOR=${JOB_FLAVOR:-cpu-upgrade} job hc-gguf "${minutes}m" "$dry" \
      -v ./competition/train:/opt/hc/train -v "$stage:/opt/hc/gguf" \
      python:3.12 \
      bash -c "set -e; apt-get update -qq && apt-get install -y -qq cmake > /dev/null; nproc; df -h /tmp | tail -1; \
        python3 /opt/hc/train/gguf_build.py setup; \
        pip install -q -r /opt/llama.cpp/requirements/requirements-convert_hf_to_gguf.txt jinja2; \
        python3 /opt/hc/train/gguf_build.py build --merged /mnt/halo/$merged --out /mnt/halo/gguf/$name \
          --work /tmp/gguf --cases /opt/hc/gguf/cases.json --kinds Q4_K_M"
    ;;
  fetch)
    "${hf[@]}" buckets sync "$BUCKET/${2:?PATH in the bucket}" "${3:?DEST folder}"
    ;;
  logs)
    "${hf[@]}" jobs logs -f "${2:?JOB_ID}"
    ;;
esac
