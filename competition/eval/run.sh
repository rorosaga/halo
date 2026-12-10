#!/usr/bin/env bash
# Score one model on the memory-extraction eval: serve or load it, ask it about every item, score the replies.
# No token, no hosted judge, no install. Run from the repository root:
#
#   bash competition/eval/run.sh MODEL [ITEMS] [OUT]
#
#   MODEL  a public Hub id or a local merged checkpoint (mistralai/Ministral-3-8B-Instruct-2512-BF16)
#   ITEMS  a JSONL file of eval rows, or an https URL to one (default: $MEMEVAL_ITEMS)
#   OUT    where replies and report.json go, outside the checkout (default: $HALO_SCRATCH or $TMPDIR, /memeval/<model>)
#
# MEMEVAL_SHORT=1 is the short reproduce run (run.command): seed 0 only, on the stamped 40-row subset of the held-out
# split (memeval/short.py: rows scored in the headline and read in one part, the first 40 ids in sorted order; a split
# that gives other ids is refused), into its own OUT (<...>/memeval/<model>-short). It takes minutes on the
# transformers route, where the full run (three seeds, every row: eval_command) takes hours.
#
# Labels written into report.json: MEMEVAL_LABEL (display name), MEMEVAL_ROLE (base | base-fewshot | tuned | hosted).
# Settings: MEMEVAL_MODE (chunked, the default: a source over 45,000 characters is read in parts of about 10k tokens,
# the cut the training chunk rows use; whole: every input in one prompt; FEW_SHOT runs read whole unless MEMEVAL_MODE=chunked, which puts the examples before every part), SEEDS ("0 1 2"), LIMIT (0 = every item; N = the first N), TEMPERATURE (0.05), MAX_TOKENS (8192), PART_CHARS (chunked part size; default the training cut, 36,000), CONTEXT (65536; 81920 with FEW_SHOT), PORT (30000),
# FEW_SHOT (a JSONL of worked examples shown as earlier turns, such as competition/eval/items/fewshot.jsonl; none by default),
# MEMEVAL_BACKEND (auto | url | sglang | docker | transformers), BATCH_TOKENS (0 = sized from free GPU memory; transformers only), PREFILL_TOKENS (0 = the measured cap; transformers only),
# MEMEVAL_TASK (memory, the default | picker: the evidence picker's rows, scored by competition/eval/picker),
# CONCURRENCY (requests in flight to a server: 16 for SGLang, 8 for a url; 1 for a server that answers one at a time).
#   url           an OpenAI-compatible server already running: MEMEVAL_BASE_URL, MEMEVAL_MODEL, and
#                 MEMEVAL_API_KEY_ENV naming the variable that holds its key, if it needs one, and MEMEVAL_EXTRA_BODY,
#                 JSON merged into each request (the Mistral API takes '{"seed": null, "random_seed": 0}')
#   transformers  the model loaded in-process on one GPU, the way the stock Halo image and training run it; a batch
#                 waits for its longest reply, so a model that loops to MAX_TOKENS takes hours on the held-out split
#   sglang        SGLang in this interpreter (inside the SGLang image): the route our held-out numbers come from
#   docker        the public SGLang image, started through docker: the same, from a host with no torch
# auto takes url when MEMEVAL_BASE_URL is set, else sglang where it imports (inside the SGLang image), else docker
# where it runs (a GPU host), else transformers where torch and transformers import (inside the Halo training image,
# which has neither SGLang nor a docker CLI). Our held-out numbers come from SGLang: docker or sglang.
#
# SGLang, not vLLM: SGLang 0.5.22 applies Ministral 3's llama-4 query scale from position 16,384 to the Hub release
# and to a merged Halo export alike, while vLLM 0.32 applies it only on the params.json route, which an export lacks.
# transformers is the training reference and applies it too.
set -euo pipefail

MODEL=${1:?usage: bash competition/eval/run.sh MODEL [ITEMS] [OUT]}
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
PY=${PYTHON:-$(command -v python3 || command -v python)}
for f in __init__.py prompt.py chunking.py; do  # memeval imports the training prompt and chunker from competition/data
  [[ -f $REPO/competition/data/gen/$f ]] || { echo "competition/data/gen/$f is missing: run.sh needs a full checkout of the repository" >&2; exit 2; }
done
ITEMS=${2:-${MEMEVAL_ITEMS:-}}
[[ -n $ITEMS ]] || { echo "give ITEMS (a JSONL path or https URL) or set MEMEVAL_ITEMS" >&2; exit 2; }
SHORT=${MEMEVAL_SHORT:-0}
[[ $SHORT == 0 || $SHORT == 1 ]] || { echo "MEMEVAL_SHORT is 0 or 1, not $SHORT" >&2; exit 2; }
if [[ $SHORT == 1 && ( ${LIMIT:-0} != 0 || ${MEMEVAL_TASK:-memory} != memory || -n ${FEW_SHOT:-} ) ]]; then
  echo "MEMEVAL_SHORT=1 runs the stamped subset as it is: no LIMIT, MEMEVAL_TASK or FEW_SHOT" >&2; exit 2
fi
suffix=""; [[ $SHORT == 0 ]] || suffix=-short
OUT=${3:-${HALO_SCRATCH:-${TMPDIR:-/tmp}}/memeval/$(basename "$MODEL")$suffix}
OUT=$("$PY" -c "import os,sys; print(os.path.abspath(sys.argv[1]))" "$OUT")
case "$OUT/" in "$REPO"/*) echo "OUT ($OUT) is inside the checkout; write outside it" >&2; exit 2 ;; esac
if [[ $SHORT == 1 ]]; then SEEDS=${SEEDS:-0}; else SEEDS=${SEEDS:-0 1 2}; fi
TEMPERATURE=${TEMPERATURE:-0.05}
MAX_TOKENS=${MAX_TOKENS:-8192}
FEW_SHOT=${FEW_SHOT:-}
if [[ -n $FEW_SHOT ]]; then CONTEXT=${CONTEXT:-81920}; else CONTEXT=${CONTEXT:-65536}; fi  # room for the examples
if [[ -n $FEW_SHOT ]]; then MODE=${MEMEVAL_MODE:-whole}; else MODE=${MEMEVAL_MODE:-chunked}; fi  # examples read whole by default
PORT=${PORT:-30000}
SGLANG_IMAGE=${SGLANG_IMAGE:-public.ecr.aws/whitecircle/halo:sglang-0.5.22-1.3.0}
export PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p "$OUT"

if [[ $ITEMS == https://* ]]; then
  "$PY" -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" "$ITEMS" "$OUT/items.jsonl"
  ITEMS=$OUT/items.jsonl
fi
ITEMS=$("$PY" -c "import os,sys; print(os.path.abspath(sys.argv[1]))" "$ITEMS")
if [[ $SHORT == 1 ]]; then  # the stamped subset of these rows, or a refusal
  "$PY" -m memeval short-items --items "$ITEMS" --out "$OUT/items.short.jsonl" >&2 || exit 2
  ITEMS=$OUT/items.short.jsonl
fi

# The backend for MEMEVAL_BACKEND=auto, in the order the header gives: the SGLang routes our numbers come from first.
pick_backend() {
  if [[ -n ${MEMEVAL_BASE_URL:-} ]]; then echo url
  elif "$PY" -c "import sglang" 2>/dev/null; then echo sglang
  elif command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1; then echo docker
  elif "$PY" -c "import torch, transformers" 2>/dev/null; then echo transformers
  else echo "no way to run $MODEL here: no server URL, no SGLang, no docker, no torch and transformers" >&2; return 2
  fi
}
BACKEND=${MEMEVAL_BACKEND:-auto}
[[ $BACKEND != auto ]] || BACKEND=$(pick_backend) || exit 2
if [[ $BACKEND == docker ]] && ! command -v docker >/dev/null 2>&1; then
  echo "MEMEVAL_BACKEND=docker needs a docker CLI, and this machine has none (the Halo image has none): leave" \
    "MEMEVAL_BACKEND unset, or use sglang inside the SGLang image" >&2
  exit 2
fi
echo "backend: $BACKEND   items: $ITEMS   out: $OUT   seeds: $SEEDS${suffix:+   (short run)}" >&2

server_pid="" container=""
cleanup() {
  [[ -n $server_pid ]] && kill "$server_pid" 2>/dev/null || true
  [[ -n $container ]] && docker rm -f "$container" >/dev/null 2>&1 || true
}
trap cleanup EXIT

target=(--model "$MODEL" --local --batch-tokens "${BATCH_TOKENS:-0}" --prefill-tokens "${PREFILL_TOKENS:-0}")
if [[ $BACKEND == url ]]; then
  target=(--base-url "${MEMEVAL_BASE_URL:?set MEMEVAL_BASE_URL}" --model "${MEMEVAL_MODEL:?set MEMEVAL_MODEL}"
          --concurrency "${CONCURRENCY:-8}")
  [[ -n ${MEMEVAL_API_KEY_ENV:-} ]] && target+=(--api-key-env "$MEMEVAL_API_KEY_ENV")
  [[ -n ${MEMEVAL_EXTRA_BODY:-} ]] && target+=(--extra-body "$MEMEVAL_EXTRA_BODY")
elif [[ $BACKEND == sglang || $BACKEND == docker ]]; then
  served=$MODEL
  args=(--model-path "$MODEL" --served-model-name "$served" --host 0.0.0.0 --port "$PORT"
        --context-length "$CONTEXT" --dtype bfloat16 --random-seed 0)
  if [[ $BACKEND == sglang ]]; then
    "$PY" -m sglang.launch_server "${args[@]}" >"$OUT/server.log" 2>&1 &
    server_pid=$!
  else
    mounts=()
    [[ -d $MODEL ]] && mounts=(-v "$(cd "$MODEL" && pwd):$(cd "$MODEL" && pwd):ro")
    container=memeval-$$
    docker run -d --rm --name "$container" --gpus all --ipc=host -p "$PORT:$PORT" "${mounts[@]}" \
      -e HF_HOME=/root/.cache/huggingface -v "${HF_HOME:-$HOME/.cache/huggingface}:/root/.cache/huggingface" \
      "$SGLANG_IMAGE" python3 -m sglang.launch_server "${args[@]}" >/dev/null
  fi
  base=http://127.0.0.1:$PORT/v1
  ready=""
  for _ in $(seq 1 180); do  # up to 15 minutes for the download and load
    if "$PY" -c "import urllib.request,sys; urllib.request.urlopen(sys.argv[1] + '/models', timeout=5)" "$base" 2>/dev/null; then
      ready=1; break
    fi
    sleep 5
  done
  if [[ -z $ready ]]; then
    [[ -n $container ]] && docker logs "$container" >"$OUT/server.log" 2>&1 || true
    echo "the server at $base did not come up; see $OUT/server.log" >&2; exit 1
  fi
  target=(--base-url "$base" --model "$served" --concurrency "${CONCURRENCY:-16}")
fi

gpu=$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -1 || true)
case $BACKEND in
  url) served="server at ${MEMEVAL_BASE_URL}" ;;
  transformers) served="transformers in-process${gpu:+, $gpu}" ;;
  *) served="SGLang ($BACKEND)${gpu:+, $gpu}" ;;
esac
labels=(--served "$served")
[[ -n ${MEMEVAL_LABEL:-} ]] && labels+=(--label "$MEMEVAL_LABEL")
[[ -n ${MEMEVAL_ROLE:-} ]] && labels+=(--role "$MEMEVAL_ROLE")
[[ -n $FEW_SHOT ]] && labels+=(--few-shot "$FEW_SHOT")

if [[ ${MEMEVAL_TASK:-memory} == picker ]]; then  # the evidence picker's rows, sent as their stored prompts
  [[ $BACKEND == transformers ]] && { echo "the picker runs through a server: url, sglang or docker" >&2; exit 2; }
  [[ -n $FEW_SHOT || -n ${MEMEVAL_EXTRA_BODY:-} ]] && { echo "the picker takes no FEW_SHOT or MEMEVAL_EXTRA_BODY" >&2; exit 2; }
  "$PY" -m picker run --items "$ITEMS" "${target[@]}" "${labels[@]}" --seeds $SEEDS \
    --temperature "$TEMPERATURE" --max-tokens "${PICKER_MAX_TOKENS:-2048}" --out "$OUT"
  echo "report: $OUT/report.json" >&2
  exit
fi

# shellcheck disable=SC2086
"$PY" -m memeval run --items "$ITEMS" "${target[@]}" "${labels[@]}" --seeds $SEEDS \
  --temperature "$TEMPERATURE" --max-tokens "$MAX_TOKENS" --limit "${LIMIT:-0}" --mode "$MODE" \
  ${PART_CHARS:+--part-chars "$PART_CHARS"} --out "$OUT"
echo "report: $OUT/report.json" >&2
