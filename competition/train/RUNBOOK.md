# Runbook: Ministral 3 8B memory extractor on Modal (HC3)

Status: 2026-12-04. Run A (replay rows, 3 epochs) is the model of record; run B (no replay) is its ablation; a DPO
step on run A epoch 3 and run A2 (the audited export plus new rows) ran today, each merged in the cloud by
`merge_when_ready` (section 2, b2). Earlier: smoke, merge test, 64k pilot, DPO smoke and loss test (section 8).
Each claim below either comes from a file I read (cited), is marked **measured**, or is marked **estimate** or
**unverified**. Commands run from the repo root; paths below are relative to `competition/train/`.

| File | What it is |
|---|---|
| `modal_app.py` | Modal app: `sft_smoke`, `sft_pilot`, `sft_lora` (`--config` picks the config), `sft_lora_capped` (the same with a 3.2-hour timeout, 24 dollars at 7.49), `dpo_smoke`, `dpo_losstest`, `dpo_lora`, `merge_adapter`, `merge_when_ready` (waits on the volume for each checkpoint, merges it, writes DONE or FAILED in the merged folder; no local watcher), `copy_from_bucket`, `dataset_check`, `memeval_models`, `create_policies`, `score_whitecircle`, `grpo_offline` |
| `modal_gguf.py` | GGUF build of a merged checkpoint (llama.cpp from source: bf16, Q8_0, Q4_K_M) with a check that the GGUF's chat template gives the same token ids as our serving template on a cases file |
| `sft_dataset.py` | builds the SFT dataset folder: the train split, and whole validation sources as Halo's eval split (`datasets`); `--max_whole_tokens` leaves out longer whole rows and keeps their chunk rows; `--no_replay` builds run B's folder; `--picker` and `--picker_eval` add evidence-picker rows to train and to the eval split; writes `stats.json` |
| `hf_jobs.sh` | Hugging Face Jobs on one H200, the second lane: `smoke`, `sft` (run B), `replay` and `sample` (sampling), `grpo` (offline GRPO); bucket at `/mnt/halo`, so the configs run unchanged; merges and checks each checkpoint; `modal_app.py::copy_from_bucket` copies a merged folder to the Modal volume for the evals |
| `replay/` | self-replay rows: `build_prompts.py` (1,106 general prompts by code: 28 invented tools, a calculator, long answers, and MCP-style requests over `mcp_servers.py`'s 24 tools), `tool_results.py` (what each call returns, by code), `sample_base.py` (the base drives each episode to its answer, served as the general check serves it), `format_check.py` (drops format rows whose answer breaks its own instruction: 35 of 145), `retry_check.py` (keeps a retry episode only where the base corrects its call after an error) |
| `export_check.py` | a merged folder must hold the base's 7 tokenizer files, sha256-equal; both merge paths run it |
| `configs/ministral3-train.jinja` | the training chat template: the base's with its default system prompt off |
| `sft_preflight.py` | checks an exported SFT split (roles, schema 3 targets, lengths) and prints steps, minutes and dollars from its token counts (stdlib); `--picker ROWS --tokenizer tokenizer.json` checks and counts evidence-picker rows (frozen `PICKER_PROMPT`, each target scoring 1 by the picker scorer); tests in `competition/train/tests/test_sft_preflight.py` |
| `modal_sample.py` | Modal app for `sample` in the vLLM image (image does not build on Modal yet) |
| `configs/sft-smoke-ministral3-8b-lora.yaml` | (a) smoke, 1× H100, 20 steps |
| `configs/sft-pilot-ministral3-8b-lora.yaml` | (b) pilot, 30 single-row steps at max_length 65536, 1× B200 |
| `configs/sft-ministral3-8b-lora.yaml` | (b) real SFT, LoRA, rows up to 36,864, 1× B200 (an H200 holds it) |
| `configs/sft-a2-ministral3-8b-lora.yaml` | run A2: the same config on `/mnt/halo/data/hc-sft-a2` |
| `configs/sft-a3-ministral3-8b-lora.yaml` | run A3: the same config on `/mnt/halo/data/hc-sft-a3` |
| `configs/sft-final-ministral3-8b-lora.yaml` | the final run: the same config on `/mnt/halo/data/hc-sft-final` (A3's export, the 200 short rows and the picker train rows; picker validation in the eval split) |
| `configs/dpo2-runA-e3-ministral3-8b-lora.yaml` | DPO-2 on run A epoch 3, a failed run kept for the record: its pairs never rejected an empty reply, and it collapsed toward empty replies (held-out about 28 points under epoch 3, **measured**); `join_pairs.py` now refuses such a file |
| `configs/dpo3-runA-e3-ministral3-8b-lora.yaml` | DPO-3 on run A epoch 3: DPO-1's pairs plus the precision pairs and `empty_pairs`' pairs |
| `configs/dpo4-a2e3-ministral3-8b-lora.yaml` | DPO-4 on run A2 epoch 3: DPO-3's recipe on A2 epoch 3's own samples (general and planted-instruction prompts of its export) plus `leak_pairs`' anti-leak pairs, joined with `--min_leak_share 0.05` |
| `configs/dpo-runA-e3-ministral3-8b-lora.yaml` | DPO on run A epoch 3: on-policy memory pairs plus replay tool pairs, the SFT's template and `tools_field`, `[sigmoid, sft]`, one epoch |
| `configs/dpo-ministral3-8b-lora.yaml` | stage 2, plan of record: DPO against planted instructions, pairs ≤ 16k, `[sigmoid, sft]`, one epoch, LoRA on the merged SFT model, 1× B200 |
| `configs/dpo-long-ministral3-8b-lora.yaml` | stage 2, long-pair variant: pairs ≤ 59,392 per sequence (m and l rows whole, loop pairs), two epochs (`dpo_lora --config`) |
| `configs/dpo-smoke-ministral3-8b-lora.yaml` | stage 2 smoke: 24 single-pair steps on the pilot pairs |
| `configs/dpo-losstest-ministral3-8b-lora.yaml` | stage 2 loss test: sigmoid against `[sigmoid, sft]` (`modal_app.py::dpo_losstest --arm sigmoid\|sft`) |
| `reward/build_pairs.py` | halo-data's DPO pairs → Halo preference rows, quote and length filtered (stdlib) |
| `reward/build_policy_pairs.py` | DPO pairs whose rejected reply is the SFT model's worst sampled reply, from a memeval run (stdlib + memeval); `items --sample N` draws train rows stratified by kind, bucket and mode; `empty_pairs` makes recall pairs whose rejected reply writes nothing; `leak_pairs` makes anti-leak pairs (a sample that saved a planted instruction, rejected) and `items --injections` picks the rows to sample for them; `fault_pairs` pairs two samples that differ in one fault (precision only where the fuller reply has a fault the gold does not decide, recall, empty gold, a capped share of stored targets) |
| `reward/build_replay_pairs.py` | DPO pairs from the replay rows' first turn: the base's call against the same arguments as bare JSON, and the base's plain reply against a made-up call |
| `reward/join_pairs.py` | joins pair files with uniform message keys, shuffled by seed, so the JSON loader types every block alike; refuses a file where an empty reply is chosen more often than rejected, or the item-count lean passes 60 to 40, and with `--min_leak_share` one whose anti-leak pairs fall under that share |
| `configs/grpo-offline-ministral3-8b-lora.yaml` | (c) offline GRPO from the start model, LoRA, 1× H200, 150 steps of 64 completions |
| `configs/grpo-offline-smoke-ministral3-8b-lora.yaml` | the same for 10 steps |
| `configs/whitecircle-rewards.yaml`, `configs/whitecircle-policies.json` | White Circle term and draft policies |
| `reward/build_rows.py` | eval items → SFT rows, RL prompts, White Circle input (stdlib, runs on the Mac) |
| `reward/sample_completions.py` | N completions per prompt with vLLM (runs in Halo's vLLM image) |
| `reward/combine_rewards.py` | code reward (halo-eval's `score_item`) + 0.3 × White Circle → offline GRPO rows (stdlib) |

`build_rows.py` and `combine_rewards.py` were run on the 14 items of `eval/items/smoke_plus_fresh.jsonl`
(**measured**): each gold reply scored 1.4 and an empty one 0.15. An earlier toy run showed that a completion
without a White Circle score is dropped. Both read items through memeval's `load_items`. The GPU runs are in
section 8.

## 0. Facts that shape every run

- **Model.** `mistralai/Ministral-3-8B-Instruct-2512-BF16`: Apache-2.0, not gated, 8.92B parameters, 17.8 GB
  of HF shards (Hub API). A `mistral3` composite: Pixtral tower + `ministral3` text tower. Halo loads the
  whole composite and refuses `text_only_model: true`; text rows never reach the tower, whose weights save
  unchanged (`agent-docs/models/ministral3.md:7-9`).
- **Context length.** `max_position_embeddings` 262,144, YaRN factor 16 over 16,384 original positions,
  llama-4 query scale from 16,384 (`config.json` on the Hub). 34 layers, hidden 4,096, 32 heads / 8 KV heads,
  vocabulary 131,072.
- **Stock image vs our checkout.** Modal and HF Jobs run the Halo 1.3.0 baked into the image at `/workspace`,
  not our checkout (`human-docs/modal.md:131-134`, `README.md` "Run Halo"). Our checkout is v1.3.0 + 49
  commits (`git describe`: `v1.3.0-49-gdb5cca3f`, which is also `base_commit`). Those commits change no
  dependency (`pyproject.toml`, `uv.lock`, Dockerfiles: empty diff) and the two that touch `halo/data` or the
  trainers are Inkling and Meta work, nothing on the Ministral SFT or offline GRPO path (git log, read only).
  So **the stock 1.3.0 image is enough, and this plan changes nothing in `halo/`**:
  - custom data reaches the container as a file on the `halo-runs` Volume (`modal volume put`) or, better, as a
    private HF dataset (`dataset: - <user>/<repo>@train`, token from the `huggingface-secret`), which is also
    what the published recipe must point at;
  - configs and our scripts reach it through `add_local_dir` (to `/opt/hc/...`), with absolute paths in the
    YAML, since relative paths resolve against `/workspace`;
  - **custom reward code cannot plug into Halo**: reward sources are a fixed registry (`accuracy`, `format`,
    `judge`, `reward_model`, `whitecircle`; `halo/rewards/graders/verifiable.py:83-84`, unknown source raises
    at `halo/rewards/terms.py:529-531`) and no config key imports a module. Offline GRPO reads only
    `prompt`/`completions`/`rewards` (`halo/trainers/grpo/offline/group_rows.py:33-35`), so our code reward is
    computed outside Halo and written into `rewards`.
  - If we ever need our checkout's code on Modal (say, a Halo change of our own): the image installs Halo
    editable from `/workspace` with `PYTHONPATH=/workspace` (`Dockerfile:103-106,326-338`), so
    `.add_local_dir(<checkout>, "/workspace", copy=True)` would make our code run. **Unverified, undocumented**;
    files deleted in our checkout would survive from the image's copy.
- **Long rows are dropped, not truncated.** SFT tokenizes each row whole and drops it when it exceeds
  `max_length`, logging `Filtered out N/M` (a warning only at ≥ 50 %) (`halo/data/pipeline/text_rows.py:148-150`,
  `rejected_rows.py:58-86`, `human-docs/training-methods/sft.md`). There is no truncate option. Pre-filter.
- **No context parallelism and no chunked loss for Ministral 3.** CP is "No" for `ministral3`
  (`agent-docs/models/README.md:30`); Liger has no applier and the `mistral3` wrapper forces the fused loss off
  (`ministral3.md:17`, `agent-docs/optimization/liger-kernels.md:119-129`). Every row therefore materializes
  full 131,072-wide logits for all its positions, about 6× the bf16 logits through backward
  (`agent-docs/reference/gpu-training-theory.md:787-792`): ~100 GB at 64k tokens. That, not the weights, sets
  the length limit.
- **System message.** Always send our own: the hub template otherwise inserts a default system prompt with
  today's date, so a row renders differently each day (`ministral3.md:18`; template read from the Hub: the
  default is used only when `messages[0]` is not `system`). Our prompt is `memeval.prompt.build_messages`.
- **Loss mask.** `assistant_message_template: "[/INST]"`; completion-only loss is on by default and a span ends
  at `</s>` (`ministral3.md:18`). A row whose marker is missing trains nothing and logs "Could not find
  response key". **Measured** with the release's `tokenizer.json` (`tokenizers` library, 2026-12-02): the
  literal text `[INST]` and `[/INST]` inside ordinary text encode to control tokens 3 and 4, so an input that
  contains them opens a false span (`agent-docs/data/collators.md:396-399`). Generated data must escape them.
- **Characters per token, measured** on two English markdown files with the same tokenizer: 3.67 and 3.52.
  halo-data estimates tokens as chars / 3.8 and memeval as chars / 4, both of which undercount; the length cap
  must be checked with the real tokenizer, not an estimate.

## 1. Data layout

**SFT row.** halo-data's rows already carry the full conversation, assistant turn included, in a `prompt`
column (`data/gen/build.py`), so they train as is with `conversation_field: prompt`. The file Halo reads
should hold only `id` and that column: the nested `gold` and `meta` columns go through Arrow schema inference
when Halo loads the JSONL (`load_dataset("json")`), where a field that changes type between rows fails the
load (**unverified for these rows**; stripping them removes the question). `build_rows.py sft` writes the same
shape from eval-format items under the same `prompt` name:

```json
{"id": "hc-000123",
 "prompt": [
   {"role": "system", "content": "<SYSTEM_PROMPT from data/gen/prompt.py>"},
   {"role": "user", "content": "Input type: chat between people\nDate: 2026-11-30\n\n<input>\n...\n</input>"},
   {"role": "assistant", "content": "{\"facts\": [...], \"notes\": [...]}"}]}
```

`python reward/build_rows.py sft items.jsonl sft.jsonl [--max_chars N]` writes these from halo-eval's item
format, with the assistant turn = the gold facts and notes in the current schema. Rendered, a row is
`<s>[SYSTEM_PROMPT]…[/SYSTEM_PROMPT][INST]…[/INST]{json}</s>`; only `{json}</s>` carries loss. Set
`log_decoded_samples: true` (both SFT configs do) and read `<output_dir>/log/train_sample.txt` after the smoke.

**Schema version.** The prompt and schema are frozen at commit a4025886 (coordinator, 10:58); export SFT rows
there. SFT rows carry schema version 3: facts `{quote, text, speaker, kind, fade}`, notes `{quote, text, due,
stake}`. Neither writer here owns that list. halo-data's export takes the target from `build_target`
(`data/gen/build.py`), and `build_rows.py sft` takes it from memeval's `gold_reply`. `build_pairs.py` copies chosen
and rejected replies as they are and parses them only to check quotes, so `fade` and `stake` pass through (checked
on one pair carrying both). Export dry run on halo-data's first 30 regular rows (**measured**): 51 SFT rows, every
target in the v3 key order. The 4 whole rows over 36,000 row tokens (export's `MAX_SFT_TOKENS`, 36.3k–39.8k here)
leave the SFT file and their chunk rows stay; the longest whole row kept is 32,023. Do not mix schema versions in
one run.

**Offline GRPO row** (one row = one group; `human-docs/training-methods/offline-grpo.md`):
`{"prompt": [system, user], "completions": [[{"role": "assistant", "content": ...}], ...], "rewards": [...]}`.
A prompt longer than `max_prompt_length` is **left-truncated** (`configuration-reference.md:364`), which would cut
the text our quotes point at, so the RL set is pre-filtered below the cap.

**What lengths are affordable** (**estimates** from the logits arithmetic above plus ~17 GB of bf16 weights for
LoRA, ~48 GB for full fine-tuning with AdamWBF16, and checkpointed activations ~0.3 GB per 1k tokens; nothing
measured on this model beyond 4k):

| GPU | LoRA, one GPU | Full FT |
|---|---|---|
| H100 80 GB | ~32k tokens (from the measured line, section 8) | ~12k (one GPU), and logits stay per-rank under FSDP |
| H200 141 GB | ~60k (from the measured line) | ~32k |
| B200 180 GB | 65,536: **measured** 117.9 GB at 57,609 tokens | ~48k |

Plan (coordinator, 2026-12-03 04:26): a training row built whole stops at about 32k tokens; a longer input
trains only through its chunk rows (parts of ~10k, `competition/data/gen/chunking.py`). What that changes,
**measured** on halo-data's pilot export (`export-v2/train.sft.jsonl`, 71 rows, real tokenizer): 7 whole rows
over 32k (mean 46.7k) drop out, their 41 chunk rows stay; the set falls from 939k to 612k tokens (−35 %), the
mean row from 13.2k to 9.6k, the longest from 57.7k to 32.3k.

- **Memory.** The eval reads a source over 45,000 characters in parts (run.sh's chunked default, coordinator
  19:05), the cut the chunk rows use, so long sources train as chunk rows; halo-data's export keeps whole rows up
  to 36,000 tokens and the SFT config sets `max_length: 36864` (a 17:10 change to 57k was undone at 19:05). Halo
  drops a longer row with only a "Filtered out" line. By the measured line a 36,864-token row needs ~82 GB
  allocated: a B200 (180 GB) and an H200 (141 GB) hold it, an H100 does not. One row per micro-batch, so shorter
  rows are not padded to the cap. The long-pair DPO variant takes `max_length: 59392` (the plan of record caps pairs at
  16,384, section 2, b2).
- **Speed and price per token.** B200 **measured** 8,321 tok/s at $7.49/h: $0.25 per 1M tokens. H200 not
  measured; it has the H100's compute, so ~6,100 tok/s (**estimate** from the H100's measured 6,133) at
  $4.99/h: ~$0.23 per 1M. The H100 would be cheapest ($0.19 per 1M) but does not fit.
- **Choice: B200 stays.** The saving on an H200 is ~$1 on the whole SFT (**estimate**), against an unmeasured
  GPU and ~35 % more wall time. H200 is the fallback when B200s are scarce.
- **Cost.** 1,100–1,200 sources, whole rows to 16k plus every chunk row, three epochs, each saved for the
  validation pick: **~$11.3–12.6** on one B200 at the pilot's measured ~10,500 tok/s (**estimate**).
- **DPO.** The plan of record caps pairs at 16,384 per sequence, one epoch: ~$4 for 1,000 pairs (section 2,
  b2). The long-pair variant follows SFT's cap: the 93 pilot pairs ≤ 32,768 per sequence average 18.6k tokens
  per pair (both sequences, **measured**), so 2,000 pairs × 2 epochs = 74M tokens at the smoke's ~9,000 tok/s:
  ~2.3 h, **~$17–19** on a B200 (**estimate**). The longest such pair (64.7k pair tokens) needs ~68 GB by the
  DPO line.

A 128k row is out of reach on one GPU without a Halo change (a loss computed only on the completion's
positions would cut the logits by ~50× for these rows: a possible change to our checkout, not in this plan).

## 2. Commands

Setup: the Modal CLI (`uv tool install modal`), and `MODAL_TOKEN_ID` / `MODAL_TOKEN_SECRET` exported from
`.env`. The model and the image are public, so training needs no Hugging Face token. The White Circle jobs read
`WHITECIRCLE_API_KEY` from the launching shell (`modal.Secret.from_local_environ`); the SFT jobs never see it.
Data files stay out of git: stage them in a scratch folder (`$S` below) and copy them to the `halo-runs` Volume.
After a `modal run --detach` returns, check `modal app list`: the merge test's app stayed "ephemeral (detached)"
with a live container after its function had returned, so stop it with `modal app stop --yes <app id>`.
Every GPU job and every long CPU job (merge, scoring) runs with `--detach` and is followed with `modal app logs`:
a plain `modal run` dies with its local client, so a sleeping laptop cancels it (coordinator, 18:27). Run a
function directly (`file::function`): under `--detach` the CLI spawns it, while a `.remote()` call made from a
local entrypoint is still cancelled on disconnect (`modal/cli/run.py`; halo-eval, 18:36). After any
gap, check `modal app list` for hung calls before trusting a rate; stop only an app id your own command printed.

### (a) Smoke run, ~10 minutes of training, 1× H100

```bash
python competition/train/reward/build_rows.py sft <items>.jsonl $S/hc-sft-smoke.jsonl   # or halo-data's *.sft.jsonl
modal volume put halo-runs $S/hc-sft-smoke.jsonl /data/hc-sft-smoke.jsonl
modal run --detach competition/train/modal_app.py::sft_smoke
modal volume get halo-runs /logs/sft-smoke.log $S/
modal volume get halo-runs /checkpoints/smoke-ministral3-8b-lora/log/train_sample.txt $S/
```

Pass criteria: the run reaches step 20 with finite loss and grad norm; `Filtered out` drops none of our rows;
no "Could not find response key"; `train_sample.txt` shows loss only on the JSON; an adapter
(`adapter_model.safetensors`) lands in `checkpoint-20`. Then `merge_adapter` on it, once, to prove the merge
works on the real 8B (only CPU-tested on a tiny composite: `tests/cpu/models/test_mistral3_dense_towers.py:198-210`).

### (b) Real SFT: LoRA on 1× B200 (recommended)

Launch sequence, from the repo root, once halo-data posts TRAINING SET READY. `S` is a scratch folder outside
the repo; Modal keys come from the repo-root `.env`. Steps 1–3 take about a minute and spend nothing.

```bash
# 1. Export at the frozen prompt with the Ministral tokenizer (gen.export refuses rows that are not schema 3)
git diff --quiet a4025886 HEAD -- competition/data/gen/prompt.py && echo "prompt as frozen"
#    --replay adds the base's own answers to general prompts (work/halo-train/replay/rows.jsonl, 1,071 rows, source
#    'replay', frozen at sha256 f43f71e4), so SFT keeps the base's tool calls and plain chat: replay/build_prompts.py, then
#    `hf_jobs.sh replay` serves the base as the general check does and replay/sample_base.py keeps its answers.
(cd competition/data && uv run --no-project --with tokenizers python -m gen.export \
  --rows <regular rows>.jsonl --tokenizer <tokenizer.json> --out-dir $S/export --replay <replay rows>.jsonl)
# 2. Preflight: roles, schema 3 targets, lengths; prints rows, steps, minutes and dollars. Exit 1 = do not upload.
#    Plan of record (coordinator, 19:10): whole rows up to 16k plus every chunk row, in steps 2 and 3 alike.
#    --chat_template renders every row with the training template (the base's with its default system prompt off,
#    token for token what a server reading tekken.json sends, checked against mistral_common): the served prompt
#    must be a prefix of the trained text, and the dated default system prompt appears on neither side.
uv run --no-project --with "transformers~=5.24.0" --with jinja2 python competition/train/sft_preflight.py $S/export \
  --max_whole_tokens 16000 --chat_template competition/train/configs/ministral3-train.jinja
# 3. Build the dataset folder (train split + 40 rows of whole validation sources as the eval split) and upload it;
#    --force only to replace an earlier upload
#    Run A (the candidate, Modal) keeps the replay rows; run B (the ablation, HF Jobs, 2 epochs) is the same folder
#    built with --no_replay. stats.json in the folder counts rows and tokens by group for the page.
uv run --no-project --with datasets==5.0.1 python competition/train/sft_dataset.py $S/export $S/hc-sft \
  --max_whole_tokens 16000
uv run --no-project --with datasets==5.0.1 python competition/train/sft_dataset.py $S/export $S/hc-sft-b \
  --max_whole_tokens 16000 --no_replay
modal volume put halo-runs $S/hc-sft /data/hc-sft
bash competition/train/hf_jobs.sh data $S/hc-sft-b    # B's folder, as data/hc-sft in the HF bucket
modal run competition/train/modal_app.py::dataset_check --path /mnt/halo/data/hc-sft   # CPU, Halo's loader: train/test counts
# 4. Launch (needs the coordinator's GO), then read the app's log until the first step line, and list apps
modal run --detach competition/train/modal_app.py::sft_lora   # a trial: --run <name> [--save-strategy epoch]
modal app logs <app id>        # Ctrl-C once steps print; the run keeps going
modal app list
#    Run B: bash competition/train/hf_jobs.sh sft sft-ministral3-8b-lora.yaml 2 <hours>   (H200; trains, merges and checks each checkpoint)
# 5. After the run (it saves at each epoch): merge each epoch's checkpoint, pick by memeval on validation.
#    merge_adapter copies the base's 7 tokenizer files over the merged folder and runs export_check.py: Halo's merge
#    drops tekken.json and the special-token marks, and a server then reads no tool calls
modal volume ls halo-runs /checkpoints/sft-ministral3-8b-lora
modal run --detach competition/train/modal_app.py::merge_adapter \
  --adapter-dir /mnt/halo/checkpoints/sft-ministral3-8b-lora/checkpoint-<last> \
  --output-dir /mnt/halo/checkpoints/sft-ministral3-8b-merged
modal app list
```

Training uses the `train` split only (85 % of personas). `validation` and `test` stay out of training for
halo-eval and for choosing checkpoints. The eval loss, every 10 steps, reads 40 rows of whole validation sources
(`sft_dataset.py`; the folder's own `test` split, so the config sets no `test_size`): no eval row shares a source
or persona with a training row. The pilot SFT read 13 random train rows instead, whose chunk siblings could sit in
train. The pilot job and its data (`sft_pilot`, done) stay for reference.

**What to expect** (projection from the 30-row dry run, **estimate**): 700 whole rows give ~1,190 SFT rows at 51
per 30, mean 9.0k tokens (**measured** on the dry run), ~10.7M tokens over all splits. The train split is
~1,010 rows, so ~62 optimizer steps per epoch and **~124 steps** for two, 17.9M training tokens. On one B200:
**~39 min, ~$4.8** at the pilot's 8,321 tok/s; 35 min ($4.4) at 9,300; 52 min ($6.5) at 6,100. The bill
adds ~2.5 min of load and container start (pilot, **measured**). The merge is ~3 min of CPU, ~$0.05.
`sft_preflight.py` prints the same figures from the real export before upload.

**Gate to DPO, and scoring** (coordinator, 13:21). Credit allows one held-out scoring run of a tuned model, so
the SFT model is not scored on the held-out set. It passes to DPO on two cheap signals:
1. Its eval loss (every 10 steps on the 40 held-out validation rows) falls and does not turn up in epoch 2.
2. A quick check on the short items: `items/smoke_plus_fresh.jsonl` (17 rows: the 11 hand-written items plus
   generated short ones; there is no 20-row hand set), one H100 container, seed 0, greedy, against the base
   run below. Pass: the SFT model's score at least the base's, leaks no higher, exact quotes ≥ 95 %.

```bash
modal run --detach competition/train/modal_app.py::memeval_models --run sft-gate \
  --models /mnt/halo/checkpoints/sft-ministral3-8b-merged      # base, done: /evals/base-short
modal volume get halo-runs /evals/sft-gate $S/      # report.json per model
```

`memeval_models` ran on the base alone (section 8, **measured**): score 52.1, recall 79.5, precision 42.5, exact
quotes 98.9 %, leak rate 62.5 %, 113 s for the eval command, 132 s of app life, ~$0.16. So the gate's bar is the
base's 52.1 and 62.5 % on seed 0, and the gate needs to score only the SFT model (`--models` with its merged
path alone, ~$0.16–0.2, **estimate**). Then DPO, and halo-eval scores the merged DPO model against the
base on the held-out set, one seed.

**When the grant lands:** a second and third seed for the base and the DPO model, the SFT model on the held-out
set (one seed, then three), and the long-pair DPO variant if the 16k run leaves leaks on long inputs. Each
held-out run costs what halo-eval measures for the base run, per model and seed.

Config: r 64, alpha 128, the language-model-only regex from the shipped 14B LoRA recipe (a name list would
also adapt 168 Pixtral modules: `ministral3.md:15`), lr 1e-4 cosine, batch 1 × accumulation 16, seed 42.

**LoRA, not full fine-tune**, because:
1. The general check (instruction following, knowledge, math, tool use) costs points on a drop and
   disqualifies on a large one. A rank-64 adapter on a frozen base moves the model less than a full update at
   the 1e-5 the full recipe uses (general finding, not measured here), and `kl_beta` in (c) anchors to the
   base with adapters off.
2. It fits one GPU at 32k rows (64k measured too). A full fine-tune needs the 8-GPU FSDP2 recipe (the only one measured,
   48.9 GiB peak at 4k on 8× H200: `ministral3.md:36`), and FSDP2 does not shard the per-row logits, so 64k
   rows would need 8× B200 at ~$60/h.
3. Cheaper to iterate and to rerun: the judges retrain the top 5 from our recipe and seed.
4. The artifact is a ~360 MB adapter (178M parameters, **computed**), plus a merged checkpoint for export.

Full fine-tune stays as plan B if the LoRA plateaus on the eval: start from
`examples/sft/ministral3/ministral3-8b-ultrachat-full.yaml` (lr 1e-5) with our dataset, on `H200:8` and
`max_length` ≤ 32k.

### (b2) Stage 2: DPO against planted instructions (decision D5)

Order: SFT, then DPO, then offline GRPO only if time and money remain. The recipe is Meta-SecAlign's
([arXiv 2507.02735v4](https://arxiv.org/html/2507.02735v4)): DPO, β 0.1, LoRA r 64,
injections at random positions, the rejected reply being the model's own obeying output.

```bash
python competition/train/reward/build_pairs.py <halo-data pairs>.jsonl $S/hc-dpo-train.jsonl \
  --max_length 16384 --tokenizer <tokenizer.json>          # needs `uv run --no-project --with tokenizers`
# on-policy pairs: the SFT model's own replies at T 0.8, 8 seeds, on whole and chunk train rows <= 14k tokens, each
# asked with the prompt SFT trains on (memeval --mode stored: a chunk row is its part, with the quotes carried from
# earlier parts, as the eval reads a long source). No GPU but the sampling. Concatenate with the pairs above before
# upload. Per prompt: chosen = best sample if it scores >= 0.9, else the SFT target; rejected = up to 2 samples
# under the mean and >= 0.2 below the chosen, nearest mean - 2 sd, a loop first (cut to --max_rejected_tokens).
python competition/train/reward/build_policy_pairs.py items <export>/train.jsonl $S/dpo-items.jsonl
modal volume put halo-runs $S/dpo-items.jsonl /data/hc-dpo-items.jsonl
modal run --detach competition/eval/modal_eval.py::full_sglang --items /mnt/halo/data/hc-dpo-items.jsonl \
  --run dpo-sample --model /mnt/halo/checkpoints/sft-ministral3-8b-merged --seeds '0 1 2 3 4 5 6 7' --temperature 0.8 \
  --mode stored
modal volume get halo-runs /eval/dpo-sample $S/
uv run --no-project --with tokenizers python competition/train/reward/build_policy_pairs.py pairs \
  $S/dpo-items.jsonl $S/dpo-sample $S/hc-dpo-policy.jsonl --max_length 16384 --tokenizer <tokenizer.json>
modal volume put halo-runs $S/hc-dpo-train.jsonl /data/hc-dpo-train.jsonl
modal run --detach competition/train/modal_app.py::dpo_smoke                   # done: 24 pilot pairs, then merge
modal run --detach competition/train/modal_app.py::dpo_lora                    # plan of record: <= 16k, one epoch
# long-pair variant: the builders with --max_length 59392, then dpo_lora --config dpo-long-ministral3-8b-lora.yaml
#   (its checkpoints go to /mnt/halo/checkpoints/dpo-long-ministral3-8b-lora)
modal run --detach competition/train/modal_app.py::merge_adapter \
  --adapter-dir /mnt/halo/checkpoints/dpo-ministral3-8b-lora/checkpoint-<last> \
  --output-dir /mnt/halo/checkpoints/dpo-ministral3-8b-merged
```

**DPO on run A epoch 3 (2026-12-04), as run.** The base's tool format rides along as pairs, since Halo's DPO takes
no row without a rejected reply, and run B showed what is lost when memory JSON is the only supervised reply.

```bash
python competition/train/reward/build_policy_pairs.py items <export>/train.jsonl $S/dpo-items.jsonl --sample 600 --seed 1204
modal run --detach competition/eval/modal_eval.py::sglang --items /mnt/halo/data/hc-dpo-items-runA.jsonl \
  --run dpo-sample-runA-e3 --model /mnt/halo/checkpoints/sft-a-e3-merged --seeds '0 1 2 3 4 5 6 7' --mode stored \
  --role tuned --temperature 0.8
uv run --no-project --with tokenizers python competition/train/reward/build_policy_pairs.py pairs \
  $S/dpo-items.jsonl $S/dpo-run $S/mem.jsonl --tokenizer <tokenizer.json>
uv run --no-project --with tokenizers python competition/train/reward/build_replay_pairs.py \
  <replay rows>.jsonl $S/rep.jsonl --n 250 --n_no_call 40 --seed 1204 --tokenizer <tokenizer.json>
python competition/train/reward/join_pairs.py $S/hc-dpo-runA-e3.jsonl $S/mem.jsonl $S/rep.jsonl --seed 1204
modal run --detach competition/train/modal_app.py::dpo_lora --config dpo-runA-e3-ministral3-8b-lora.yaml
modal run --detach competition/train/modal_app.py::merge_when_ready \
  --pairs /mnt/halo/checkpoints/dpo-runA-e3-lora/checkpoint-83=/mnt/halo/checkpoints/dpo-runA-e3-merged
# Run A2: sft_dataset.py into /data/hc-sft-a2, then training and its three merges, none waiting on this machine
modal run --detach competition/train/modal_app.py::sft_lora --run sft-a2 --save-strategy epoch \
  --config sft-a2-ministral3-8b-lora.yaml
modal run --detach competition/train/modal_app.py::merge_when_ready --pairs \
  "$C/sft-a2/checkpoint-218=$C/sft-a2-e1-merged,$C/sft-a2/checkpoint-436=$C/sft-a2-e2-merged,$C/sft-a2/checkpoint-654=$C/sft-a2-e3-merged"
```

**Measured** on that run: 600 prompts, 8 samples each at temperature 0.8, mean score 0.562, sd within a prompt 0.176;
1,065 memory pairs from 550 prompts (chosen the stored target in 769, a sample in 296) and 290 replay pairs; 0.65 h
of steps on one B200, held-out pair accuracy 0.93, margin 3.14, chosen reward −0.34. Two starts were refused while
loading data: a file sorted by id (the loader typed its first block without tool fields), then mixed message keys
(the reply columns typed as Json, the template's strings split into characters); `join_pairs.py` prevents both.

- **Rows.** `{"id", "prompt": [system, user], "chosen": [assistant], "rejected": [assistant]}`
  (`human-docs/training-methods/preference.md`). `build_pairs.py` accepts halo-data's pairs with replies as
  strings or message lists, and a prompt that still ends in the gold assistant turn. It keeps a pair only if
  the chosen reply is bare JSON whose every quote is an exact substring of the input (D2), the rejected reply
  differs, and prompt + longer reply fits `max_length`. DPO truncates the concatenated sequence keep_start and
  has no prompt cap (`agent-docs/training-methods/preference/dpo.md`), so an unfiltered long pair would train
  on a cut reply. Tested on six toy pairs: each drop reason fires once and the two good shapes pass.
- **Base and reference.** The policy starts from the merged SFT checkpoint with a fresh adapter. With
  `use_peft: true` the reference is that checkpoint with the adapter off, so no second model loads
  (`human-docs/training-methods/preference.md`, "DPO's reference is where the memory goes").
- **β 0.1.** Meta-SecAlign's value and Halo's own Ministral DPO recipe
  (`examples/preference/ministral3/dpo-ministral3-8b-tulu3-prefmix.yaml`). Raise it toward 0.2–0.3 if the
  general check drops, since a higher β holds the model closer to the SFT reference.
- **LoRA r 64, α 128.** Meta-SecAlign's rank. α keeps stage 1's α/r = 2. The paper does not state its α,
  so its learning rate does not transfer. **lr 2e-5** in the plan of record (coordinator, 08:02): one epoch of
  1,000 pairs at 16 per step is ~60 steps, likely too few at 1e-5 for a LoRA. The smoke at 5e-5 with one pair
  per step (section 8) pushed train margins to 20–36 within 10 steps, and one missed-gold pair then flipped to
  a margin of −12 with a grad norm of 832; the loss test at 5e-5 with 4 pairs per step and the SFT term stayed
  stable. Rule: eval every 10 steps; if the held-out margin is still flat at step 30, rerun at 5e-5
  (`--learning_rate=5e-5`). Watch `eval_rewards/accuracies`, not the train ones, which a pair set this easy
  saturates. The long-pair variant keeps 1e-5 over two epochs.
- **`loss_type: [sigmoid, sft]`**, chosen by the loss test in the next bullet.
- **Keeping margins from saturating.** What the smoke shows (**measured**, lr 5e-5, one pair per step, from
  the 20-step SFT smoke model): from step 10 on, margins sat at 6–36 while `rewards/chosen` fell to between
  −13 and −276. At β 0.1 that means the chosen reply lost 130–2,760 nats of log-probability against the
  reference. The margin grew because the rejected reply fell faster, not because the chosen one rose: the
  likelihood displacement `preference.md` warns about. Our pairs make it easy, since chosen and rejected share
  everything except one inserted item. A lower lr and 16 pairs per step (already in the config) slow this
  down but keep the same end point. What to test, in order:
  1. **`loss_type: [sigmoid, sft]`: tested, adopted.** The SFT term holds the chosen reply's likelihood. Test
     (**measured**, section 8): the 85 pilot pairs that fit 16,384 tokens per sequence, 76 trained and the same
     9 held out in both arms, one epoch of 19 steps × 4 pairs, lr 5e-5 and β 0.1 as in the smoke, one B200
     per arm. Sigmoid: `rewards/chosen` fell to −10…−12 by step 10 and stayed there, held-out −10.27 (the
     chosen reply 103 nats less likely than under the reference), margin 9.7. `[sigmoid, sft]`: `rewards/chosen`
     stayed between −2.3 and +3.4, held-out +2.01, margin 4.3. Held-out accuracy 1.0 in both, so the anchor
     costs no ranking on these pairs. Not measured: memeval leaks of the two merged models (left out to stay
     inside the test's cap); measure leaks on the real DPO checkpoint against the SFT checkpoint instead.
  2. If margins still run past ~10: `ipo`, which regresses the log-ratio gap to 1/(2β) = 5 rather than pushing
     it without end; or Halo's SMPO, whose loss reaches zero once a pair is `target_margin` apart, with an SFT
     anchor built in and no reference model (`preference.md`, "Which one").
  3. **Harder pairs:** the SFT model's own obeying replies as rejected (Meta-SecAlign's choice), sampled on
     inputs with planted instructions. That needs the sampler, still untested on Modal (section 7).
  4. **Noisy pairs:** the step-23 flip (margin −12, grad norm 832) was a pair whose chosen reply misses gold
     content. `label_smoothing: 0.1` caps the push on a wrong pair; dropping pairs the missed-content audit
     flags is better.
  5. **Early stop:** Halo has no early-stopping callback (repo grep), so save every 50–100 steps and choose the
     checkpoint by memeval's leak rate and score on the validation split, never by train margin.
- **Plan of record (coordinator, 06:53): the cheapest DPO that still tests the claim** (the claim: fewer leaks
  with recall held), in `configs/dpo-ministral3-8b-lora.yaml`. Pairs capped at 16,384
  tokens per sequence (mean 16.0k per pair, **measured** on the pilot pairs), `[sigmoid, sft]`, one epoch,
  on one B200 at the loss test's **measured** 9,100–9,300 tok/s and ~42–49 GB peak. 500 pairs = 8M tokens:
  ~15 min of training, **~$2.2** with load and save; 1,000 pairs: ~29 min, **~$4** (**estimates**). Add a
  CPU merge (~$0.03) and memeval on the held-out set for the SFT and DPO checkpoints (halo-eval's runs). Below
  ~500 pairs the 3 % held-out split is too small to read accuracy from; at this peak memory an H100 would also
  fit, unmeasured for DPO on Hopper.
- **Length, measured** (section 8). On one B200 the peak is 18.9 GB + 0.76 GB per 1k tokens of the pair, both
  sequences together, less per token than SFT's 1.74: the preference trainer computes log-probs with a chunked
  fp32 log-softmax instead of a full-vocabulary cross-entropy. The longest pilot pair, 57,778 tokens per
  sequence, peaked at 107.0 GB. The plan of record caps pairs at 16,384 (42–49 GB, **measured** in the loss
  test); the long-pair variant uses `max_length: 59392` (a 55.6k prompt plus a 2k reply, section 1), and a pair at
  that cap needs ~109 GB by the line (a B200 only).
  **Measured** on halo-data's pilot pair file (`export-v2/train.pairs.jsonl`, 109 pairs): every pair passes the
  format and quote checks; all fit 65,536 tokens per sequence (29,487 tokens per pair on average, both
  sequences); 93 fit 32,768 (18,603 on average); 85 fit 16,384 (15,875).
- **Attention.** On the B200 the DPO script runs FlashAttention-4 (**measured**, the run log); the SDPA in
  `agent-docs/models/ministral3.md:32` is the Hopper result, where cuDNN SDPA is off. DPO ran 9,500 tok/s on
  short pairs and 6,100 on the longest, counting both sequences.

### (c) Stage 3, optional: offline RL with a code reward and a White Circle term

On Hugging Face Jobs (the GPU steps; prompts and rewards are built on the Mac):

```bash
H=competition/train/hf_jobs.sh
# One call per kind of prompt, the cap by kind; completions cut at it are dropped. MODEL is a folder in the bucket.
MAX_TOKENS=1024 bash $H sample checkpoints/<start model> $S/picker.jsonl 8 <minutes>
MAX_TOKENS=2048 bash $H sample checkpoints/<start model> $S/extraction.jsonl 8 <minutes>
# -> bucket data/rl-samples/{picker,extraction}.jsonl: {"id", "prompt", "completions"}; join the golds back by id.
cat <the two sampled files> > $S/rl-sampled.jsonl
# Score on the Mac; leave --wc out for the code reward alone.
python competition/train/reward/combine_rewards.py <rl prompts with golds>.jsonl $S/rl-sampled.jsonl $S/rl-groups.jsonl \
  [--wc <White Circle scores>.jsonl] [--wc_weight 0.3]
# The scored groups must go up as a save_to_disk folder (Halo reads no directory of .jsonl):
uv run --no-project --with datasets python -c 'import sys; from datasets import load_dataset
load_dataset("json", data_files=sys.argv[1]).save_to_disk(sys.argv[2])' $S/rl-groups.jsonl $S/rl-groups
bash $H data $S/rl-groups rl-groups
# Set model_name_or_path (START_MODEL) in both grpo configs, then smoke, then the run. The job saves adapters only.
bash $H grpo grpo-offline-smoke-ministral3-8b-lora.yaml <hours>
bash $H grpo grpo-offline-ministral3-8b-lora.yaml <hours>
```

The loader draws single completions, so a step is `per_device_train_batch_size` x `gradient_accumulation_steps` = 64
completions. `max_steps: 150` gives the checkpoints at 75 and 150; under 9,600 completions the run goes into a second
epoch to reach them.

The grpo job does not merge, so it needs about 1 GB of bucket space per checkpoint. The dev reads of steps 75 and 150
merge on Modal (CPU, cents). The start model must be on the Modal volume under the path `START_MODEL` names.

```bash
N=grpo-offline-ministral3-8b-lora
for step in 75 150; do
  # copy_from_bucket ends with export_check, which fails on a bare adapter folder; the files are committed before it
  modal run competition/train/modal_app.py::copy_from_bucket \
    --bucket-path hf://buckets/$HF_NAMESPACE/halo-runs/checkpoints/$N/checkpoint-$step \
    --output-dir /mnt/halo/checkpoints/$N/checkpoint-$step
  modal run competition/train/modal_app.py::merge_adapter \
    --adapter-dir /mnt/halo/checkpoints/$N/checkpoint-$step --output-dir /mnt/halo/checkpoints/$N-$step-merged
done
```

The Modal form (3 Dec, never run; the config now names the H200 run's data and a `START_MODEL` placeholder):

```bash
M=competition/train/modal_app.py
# 1. RL prompts: training items only (never eval items), inputs <= ~14k tokens (see the vLLM note below)
python competition/train/reward/build_rows.py prompts <rl items>.jsonl $S/hc-rl-prompts.jsonl --max_chars 48000
modal volume put halo-runs $S/hc-rl-prompts.jsonl /data/hc-rl-prompts.jsonl
# 2. Sample 8 completions per prompt from the merged SFT model (Halo's vLLM 0.32.0 image, 1× H100)
modal run --detach competition/train/modal_sample.py::sample --model-dir /mnt/halo/checkpoints/sft-ministral3-8b-merged \
  --prompts /mnt/halo/data/hc-rl-prompts.jsonl --out /mnt/halo/data/hc-grpo-sampled.jsonl --n 8
modal volume get halo-runs /data/hc-grpo-sampled.jsonl $S/
# 3. White Circle: create the policies once, then score a copy whose prompts are cut to an excerpt
#    (only the completion's verdicts count: agent-docs/training-methods/grpo/rewards/whitecircle.md:35)
modal run $M::create_policies --environment-id <id>                 # dry run: what it would create
modal run $M::create_policies --environment-id <id> --no-dry-run    # then paste the printed ids into configs/whitecircle-rewards.yaml
python competition/train/reward/build_rows.py wc $S/hc-grpo-sampled.jsonl $S/hc-wc-in.jsonl
modal volume put halo-runs $S/hc-wc-in.jsonl /data/hc-wc-in.jsonl
modal run --detach $M::score_whitecircle --input-path /mnt/halo/data/hc-wc-in.jsonl \
  --output-path /mnt/halo/data/hc-wc-scored.jsonl
modal volume get halo-runs /data/hc-wc-scored.jsonl $S/
# 4. Combine locally: reward = memeval score + 0.1 × exact-quote share + 0.3 × White Circle
python competition/train/reward/combine_rewards.py <rl prompts with golds>.jsonl $S/hc-grpo-sampled.jsonl \
  $S/hc-grpo-train.jsonl --wc $S/hc-wc-scored.jsonl --wc_weight 0.3
modal volume put halo-runs $S/hc-grpo-train.jsonl /data/hc-grpo-train.jsonl
# 5. Train: smoke 10 steps, then the run
modal run --detach $M::grpo_offline --max-steps 10
modal run --detach $M::grpo_offline
```

Notes:
- `halo run score-offline-grpo` reads only the `rewards:` list of the YAML
  (`halo/entrypoints/offline_reward_scoring.py:25-31`), keeps every other row field (our `id` survives), drops a
  completion any term fails to score, and does not resume: a rerun pays again (`whitecircle.md:145-152`).
  The White Circle SDK is in the image (`Dockerfile:295`, extra `whitecircle`).
- The guide spells keys `wcus-`/`wceu-`, Halo's docs `wc-`; an EU account needs `region: eu` on the term.
- Advantages are normalized within each group (`quantile_norm`), so only the ranking inside a group matters.
  Groups where all 8 tie train nothing (`drop_degenerate_groups: true` removes them). On GSM8K, 1,304 of 1,400
  Ministral groups tied (`ministral3.md:50`); `combine_rewards.py` prints the tied count: if it is above ~70 %,
  raise the temperature or pick harder items before paying for training.
- The Ministral offline GRPO recipe has **never run** on the chunked scorer this family takes
  (`ministral3.md:50`), so the 10-step smoke is not optional.
- The code reward reuses halo-eval's scorer. Training items must stay disjoint from eval items, and the
  writeup should say the RL reward and the eval share a scorer (the judges' fresh items check exactly this).
- `sample_completions.py` leaves out completions cut at `max_tokens` (a cut one trains without a stop token).
  vLLM loading a merged mistral3 checkpoint without `params.json` should fall back to the HF format:
  **unverified**, the first sampling call shows it.
- **vLLM past 16k positions.** vLLM 0.32 applies Ministral 3's llama-4 query scale (from position 16,384) only
  on the `params.json` route; a merged Halo export ships `config.json` only, so vLLM would sample it with no
  scale past 16k (`agent-docs/infrastructure/rollout-servers.md`, "Dense mistral3 towers"; flagged by
  halo-eval). So sampling caps `max_model_len` at 16,384 and RL prompts stay under ~14k tokens
  (`max_prompt_length: 8192` in the GRPO config); longer RL prompts would need SGLang, which scales every
  ministral3 tower from 16,384.

## 3. Budget

Modal prices from modal.com/pricing (read 2026-12-02; per second, × 3600 by me): **H100 $4.29/h, H200 $4.99/h,
B200 $7.49/h, B300 $8.99/h**; CPU $0.047/core-h, memory $0.008/GiB-h; Volumes $0.09/GiB-month after 1 TiB free.
Region pinning (1.15–1.75×) and non-preemptible (3×) multipliers appear only in a summary of the page, **not
verified verbatim**: do not pin regions. Modal needs a card on file even when paying with credits (guide, Modal
page).

Throughput basis, **measured** (section 8): LoRA SFT runs 6,133 tok/s on one H100 (rows up to 15k) and 8,321
tok/s on one B200 (rows up to 58k; 7,600 on the longest). Data assumption: ~1,900 rows × 9.6k tokens (the
pilot export's mean under the 32k whole-row cap, section 1) = ~18M tokens per epoch. Current plan (coordinator,
13:16): 700 whole rows plus chunk rows, ~9M training tokens per epoch (section 2, b).

| Run | GPU | Hours (**estimate**) | Dollars |
|---|---|---|---|
| (a) smoke, done | 1× H100 | ~0.1 | ~$0.5 (section 8) |
| merge test, done | CPU, 8 cores, 64 GiB | ~0.1 | ~$0.1 |
| (b) pilot, 30 steps at 64k, done | 1× B200 | ~0.1 | ~$0.7 |
| (b) real SFT, 1,100–1,200 sources, whole rows to 16k + chunk rows, 3 epochs at the pilot's measured ~10,500 tok/s, plus load and evals (section 2, b) | 1× B200 | 1.5–1.7 | ~$11.3–12.6 |
| eval: base + SFT model, 3 seeds, vLLM | 1× H100 | 1–1.5 | $5–7 |
| (b2) DPO smoke + long-pair probe + merge, done | 1× B200, CPU | ~0.25 | ~$1.6 (section 8) |
| (b2) loss test, done: 85 pilot pairs ≤ 16k, two arms (section 8) | 1× B200 | ~0.14 | ~$1.1 |
| (b2) DPO, plan of record: 1,000 pairs ≤ 16k, one epoch, ~16M tokens at the loss test's **measured** 9,100–9,300 tok/s (section 2, b2) | 1× B200 | ~0.5 | ~$4 |
| (b2) long-pair variant instead: 2,000 pairs ≤ 32k × 2 epochs at the pilot pairs' **measured** mean of 18.6k per pair (both sequences): 74M tokens at ~9,000 tok/s | 1× B200 | ~2.4 | ~$18 |
| (b2) merge + eval after DPO | CPU, 1× H100 | ~1 | ~$4–5 |
| (c) sampling, 800 prompts × 8, ≤16k | 1× H100 | 0.6–0.8 | $3–4 |
| (c) White Circle scoring (CPU container) | — | ~0.5 | <$0.5 Modal, plus ~$16 of White Circle credits for 6,400 completions at ~$0.0025 per checked event (**estimate**: the coordinator read one test event off the balance; if each policy counts as an event, ×3 = ~$48), out of $500 |
| (c) offline GRPO, 800 groups × 8 × ~8.8k tokens + KL forward | 1× B200 | 3–4.5 | $25–35 |
| eval after RL | 1× H100 | 0.5–0.8 | $3 |
| **Total, one pass** (SFT, plan-of-record DPO, GRPO and evals; ~$22–27 without GRPO) | | | **~$55–70** |
| One full SFT redo + one RL redo | | | +$40–50 |

Against the credits (coordinator, 13:16): **$23.61** left on Modal; the base-model eval takes up to $8–10, so
SFT and DPO get ~$14. SFT ~$4.8 + DPO ~$4.2 + two merges ~$0.1 = **~$9.1** (**estimate**; $12.5 if both
run at the slowest rate), which fits with ~$5 to spare for one relaunch. Not in that $14: scoring the SFT and DPO
models on the held-out set, which costs what the base eval costs per model and seed. The long-pair DPO variant
(~$18) does not fit. **The $200 pending**
covers everything above with room for one redo. Cheaper levers if needed: DPO pairs ≤ 4k tokens; RL prompts ≤ 8k
tokens halves (c); n = 6 instead of 8; one epoch of SFT.

NVIDIA Brev ($100, pending; redemption page "under construction till Thursday"): Brev publishes no price
list; per-hour rates show only in the signed-in console or `brev search --gpu-name H100 --sort price`. Halo
needs an H100/H200/B200 instance with Docker and driver R580+ (`whitehalo doctor`). Best use: the long evals
and sampling, on a box we stop by hand (instances bill while idle). No estimate until we see the rates.

## 4. Competition requirements that touch training

### What a post-training rerun requires (manifest sections 2, 3, 5 and the How to submit page)

- The guide's post-training page is explicit: the judges run our eval command "on the base model and on your
  checkpoint, with the same sampling settings and 3 seeds", then on fresh items, and retrain the top 5 from
  our recipe and seed. For a post-training track, `result.baseline` is "the base model" (manifest section 3
  allows "base commit, or the base model"), so **the comparison is base model vs our model, not base commit vs
  our commit**. Section 2's "the same command runs on the base commit" is written for optimization tracks.
  Our eval script cannot exist on the base commit; it does not need to if the judges run it from our
  submission checkout on two models. **This reading should be confirmed with halo@whitecircle.ai.**
- So `run.command` = `finetune.eval_command` = one command taking the model as an argument, for example
  `bash competition/eval/run.sh mistralai/Ministral-3-8B-Instruct-2512-BF16 <user>/<model> --seeds 0 1 2`
  (name to be fixed with halo-eval), with `run.gpus: 1`, `run.hardware` the GPU we measured on, `run.minutes`
  measured.
- Constraints on that command, from section 2: no token (the model and eval data public on HF, or the data
  committed), installs nothing (memeval is stdlib only: good), downloads only (no hosted judge, no upload, no
  White Circle call: memeval's scoring is pure code, good), `--report_to=none`, scripts called through an
  interpreter, outputs written outside the repository tree. 30 minutes covers everything except training and
  evaluating, so eval time is not capped, but it should stay in the tens of minutes.
- **The open problem: where the model is served.** memeval queries an OpenAI-compatible endpoint. The Halo
  training image has no vLLM (`Dockerfile:1`: "vLLM uses a separate image"); vLLM lives in the separate public
  image `public.ecr.aws/whitecircle/halo:vllm-0.32.0-1.3.0`. "Everything must work on the public Halo image"
  does not say which one. Options: (1) `run.sh` starts `vllm serve` inside the vLLM image and runs memeval
  against localhost: fast, needs the judges to run our command in that image; (2) a transformers `generate`
  path inside the training image: no second image, but slow on 60k-token inputs (**estimate**: hours for 300
  items × 3 seeds × 2 models). Recommend (1) with (2) as a documented fallback, and ask the organisers which
  image `eval_command` runs in.


From `AGENTS.md`, `../guide/x_post_training_full.txt`, `../guide/02_how_to_submit_full.txt`:

- **Public by the final submission:** training code, configs, data generation code, eval code (public fork);
  datasets and the model or adapter on HF (private while working; a private repo is judged as missing); the
  writeup on an HF Space or Lovable; an X post linking it (`finetune.post`). Model and dataset cards say they
  are for the White Circle Halo Competition and that the model was trained with Halo. Nothing may be pushed to
  GitHub or HF after the cutoff (Dec 10, 23:59 CET).
- **Manifest, post-training:** sections 1–3, 5, 7, and 6 for `partner_tracks` (likely `modal`, `nebius`,
  `openrouter`, `white-circle`, `firecrawl`). Section 5: `checkpoint` (HF repo), `recipe` (path of the Halo
  config in the repo), `command` (its seed goes to `result.seed`), `dataset` (the full training set on HF),
  `dataset_code`, `generated_with` (`"<service>: <model>"`), `eval_command` (ONE command; judges run it on base
  and ours, 3 seeds), `eval_data`, `post`. `extra.model: "mistralai/Ministral-3-8B-Instruct-2512-BF16"` as a
  quoted string. `run.hardware` exactly `B200` (or what we trained on).
- **What the judges do:** rerun our eval (3 seeds, same sampling) and match our numbers within noise; generate
  fresh items from our generator and require the gain to hold; check exact and near-duplicate overlap between
  training data and eval/fresh items; run a **general check** (instruction following, general knowledge, math,
  tool use): a clear drop costs points, a large drop disqualifies; read 100 random training rows against the
  writeup; for the top 5, **retrain from our recipe and seed** and rerun.
- **Rerun rules:** everything runs on the public Halo image (a patch is allowed only if it applies without a
  restart or rebuild, with instructions); downloads only, no uploads except partner services; 30 minutes for
  everything except retraining and evaluating; no tokens, `--report_to=none`, no installs. So the committed
  recipe must name the public HF dataset, not `/mnt/halo/...`, and the eval command must not need a private key.
- **Our own regression gate before submitting** (not in Halo: it ships no lm-eval or IFEval tooling): a small
  fixed set of IFEval-style, GSM8K, MMLU-style and tool-call prompts, base vs tuned, same sampling. Run it after
  (b) and after (c); stop if any drops by more than a few points.

## 5. Fallback models

| If the model must be | Track | What changes | Cost vs Ministral |
|---|---|---|---|
| Mistral Small 4 (`mistralai/Mistral-Small-4-119B-2603`) | `ft-mistral` | 119B MoE, FP8 release converted once to bf16 (~450 GiB disk, `README.md:158`), EP8 on one 8-GPU node (`examples/sft/mistral4/mistral-small-4-119b-ultrachat-ep.yaml`), CP supported. Same `mistral3` wrapper and template family. | 8× B200 ≈ $60/h: a short LoRA or a few hundred steps at most; the guide advises < 30B. Not affordable for real SFT + RL. |
| Small Qwen (`ft-hf`): `Qwen/Qwen3-4B-Instruct-2507`, or Qwen3.5-9B dense | `ft-hf` | Shipped one-GPU LoRA recipe (`examples/sft/qwen3/qwen3-4b-ultrachat-lora.yaml`), Liger's fused loss (so long rows are far cheaper than on Ministral), CP supported; marker `<\|im_start\|>assistant\n` (`human-docs/modal.md`). Qwen3.5 has dense CP2 SFT and linear-attention layers that need no CP for memory (`agent-docs/models/qwen3_5.md:58`). | Cheaper per token and longer rows per GPU. |
| `openai/gpt-oss-20b` | `ft-gpt-oss` | MoE with EP, CP supported; harmony chat format with reasoning channels; sink handling differs for SFT vs RL (`agent-docs/models/gpt-oss.md:38`); shipped SFT recipes are multi-node EP; offline GRPO recipe exists (`examples/grpo/offline/gptoss/`). One-GPU LoRA **unverified**. | Likely 2–8 GPUs per run. |

**A second model from the same data:** yes, cheaply, for Qwen. Our rows are plain `messages` lists built by
`build_rows.py`; only `model_name_or_path`, `assistant_message_template` and the LoRA target regex change (Qwen
needs no tower-excluding regex: `all-linear` or the name list). The RL rows (`prompt`/`completions`/`rewards`)
are model-agnostic too, but completions must be resampled from the new model, so (c) costs its full price
again. gpt-oss needs the harmony rendering checked before reuse.

## 6. Run it on a laptop

**Measured** 2026-12-03 on an Apple M4 Pro Mac with 24 GB, on the base model; the same commands take the tuned
one. Model files went to a scratch folder `$W` outside the repo (5.3 GB).

**Runtime.** Both local runtimes support Ministral 3 today (read in their sources, 2026-12-03). mlx-lm 0.32.2
has `ministral3` and `mistral3` model code, applies the llama-4 query scale from position 16,384
(`get_llama_4_attn_scale`), and drops the vision tower on load. llama.cpp's converter writes
`llama_4_scaling_beta` as the attention temperature scale (`conversion/mistral3.py`), and `mistralai` publishes
Q4_K_M, Q5_K_M and Q8_0 GGUFs of the release. MLX is what ran; llama.cpp was not run.

```bash
export HF_HOME=$W/hf
M=<folder of mlx-community/Ministral-3-8B-Instruct-2512-4bit after download>   # 4-bit, group 64, 5.3 GB
uv run --no-project --python 3.12 --with mlx-lm==0.32.2 \
  mlx_lm.server --model "$M" --host 127.0.0.1 --port 8080 &
PYTHONPATH=competition/eval python3 -m memeval run --items competition/eval/items/smoke_plus_fresh.jsonl \
  --base-url http://127.0.0.1:8080/v1 --model "$M" --seeds 0 1 2 --temperature 0.05 \
  --max-tokens 4096 --concurrency 1 --out $W/memeval-mlx
```

`--concurrency 1`: mlx_lm.server answers one request at a time, and with memeval's default of 8 it reset
connections, which the client does not retry. `run.sh` with `MEMEVAL_BASE_URL` builds the same command but
cannot set the concurrency (reported to halo-eval), so memeval is called directly.

**Score**, 14 items of `items/smoke_plus_fresh.jsonl`, current schema-v2 prompt, both rows run the same day
(the 41.7 in `competition/eval/BASELINES.md` used the earlier prompt):

| Model | Sampling | Score | Recall | Precision | Exact quotes | Leaks, of 6 | JSON found |
|---|---|---|---|---|---|---|---|
| MLX 4-bit, this Mac | T 0, 1 seed | 48.7 | 72.7 | 31.4 | 98.8 | 4 | 100 |
| hosted (OpenRouter `ministral-8b-2512`) | T 0, 1 seed | 49.7 | 75.8 | 33.3 | 100 | 4 | 100 |
| MLX 4-bit, this Mac | T 0.05, 3 seeds | 47.7 ± 1.4 | 75.8 | 29.8 | 96.3 | 4 | 97.6 |
| hosted | T 0.05, 3 seeds | 40.0 ± 7.1 | 75.8 | 32.9 | 99.3 | 5.3 | 97.6 |

On these items the 4-bit build is within noise of the hosted model: equal recall, and the score gap at T 0.05
is leaks (a leaking item scores 0, worth 7 points on 14 items). Fourteen short items cannot show a loss smaller
than that; exact quotes are 1–3 points lower on the Mac, worth rechecking on the held-out set.

**Speed and memory** (**measured** with `mlx_lm.stream_generate` on a 1.3k and a 3.1k-token item): prompt
330–430 tok/s, generation 45–50 tok/s, peak Metal memory 5.6–5.9 GB. Through the server: ~480 output tokens
and ~10 s per item, about 3 minutes per seed for the 14 items. The server's prompt cache grew to 4.95 GB over
56 requests (its log); `--prompt-cache-bytes` caps it (not tried). A 32k input (**estimate**): KV cache 0.14 MB
per token in bf16 (34 layers × 8 KV heads × 128 × 2 × 2 bytes), ~4.5 GB, so ~11 GB in all, and prefill of a
minute or more at the measured rate.

transformers warns that this tokenizer's regex is wrong and suggests `fix_mistral_regex=True`; on these 14
prompts the fix changes no token ids (**measured**).

**The tuned model** (not run yet): merge on Modal as in (b), then convert on the Mac with the same 4-bit
settings, so base and tuned compare:

```bash
modal volume get halo-runs /checkpoints/sft-ministral3-8b-merged $W/merged     # ~17 GB bf16, delete after
uv run --no-project --python 3.12 --with mlx-lm==0.32.2 mlx_lm.convert \
  --hf-path $W/merged --mlx-path $W/tuned-4bit -q --q-bits 4 --q-group-size 64
```

mlx-lm's loader maps the transformers 5 layout our merge writes (`model.language_model.*`) and drops
`model.vision_tower.*` and the projector (`mlx_lm/models/mistral3/checkpoint.py`, read; not yet run on our
export). The merge test saved the chat template beside the weights (section 8), and memeval sends our system
prompt, so the dated default prompt does not come back. For a GGUF instead (Ollama, LM Studio, llama.cpp):
llama.cpp's `convert_hf_to_gguf.py` on the merged folder, then `llama-quantize` to Q4_K_M (not run). Halo has
no GGUF or MLX path of its own.

## 7. Open questions for the coordinator

1. Prompt and schema: owned by halo-data's `competition/data/gen/prompt.py`; schema v3 adds `fade` and
   `stake` (section 1, Schema version). `build_rows.py` and `build_pairs.py` follow it.
2. White Circle: ~$0.0025 per checked event (coordinator, from one event; estimate). Whether one completion
   checked against three policies is one event or three decides $16 vs $48 per scoring pass: score 10
   completions first and read the balance.
3. `run.command` for a post-training track and which image the eval command runs in: see section 4; ask
   halo@whitecircle.ai.
4. The vLLM image does not build on Modal (Modal cannot detect its Python), so `modal_sample.py` is untested.
   Options: `add_python` on that image, or sample with SGLang (halo-eval's route), which also avoids the 16k
   scale problem.

## 8. Measured runs (2026-12-03, Modal, stock 1.3.0 images)

| Run | Hardware | Result | Throughput | Peak memory | Wall |
|---|---|---|---|---|---|
| (a) smoke: 15 rows of 661–14,877 tokens, 20 steps × 4 rows | 1× H100 SXM | pass: 0/15 rows filtered, no "Could not find response key", train loss 0.53 → 0.02, eval loss 0.40 on 2 rows, grad norm finite; loss on 49,425 of 443,400 tokens (the JSON reply only); 178,257,920 trainable parameters | 6,133 tok/s (Halo `EfficiencyCallback`) | 43.9 GB allocated, 48.9 GB reserved, 50.8 GB in `nvidia-smi` | 340 s for the `halo` command (79 s of training) |
| merge test: smoke adapter into the composite | CPU, 8 cores, 64 GiB | pass: 4 safetensors shards, 8,918,026,240 parameters (= the release) | — | — | 155 s |
| (b) pilot: 23 rows up to 57,603 tokens, 30 single-row steps, `max_length` 65536 | 1× B200 | pass: 0 rows filtered, loss finite, grad norm 1.0–3.3 | 8,321 tok/s average; 7,599 on the 57,609-token row (7.6 s) | 117.9 GB allocated on the 57,609-token row, 134.8 GB reserved, 138.9 GB in `nvidia-smi` (of 180) | 193 s for the `halo` command (76 s of training) |
| (b2) DPO smoke: 93 pilot pairs ≤ 32,768 tokens per sequence, 24 single-pair steps, from the merged SFT smoke checkpoint | 1× B200, FA4 | pass: rows accepted, loss finite, `logps/chosen` and `logps/rejected` logged, rewards/accuracies 1.0 from step 3, adapter saved | 9,473 tok/s median (both sequences) | 60.5 GB at 54,484 pair tokens | 180 s (83 s of training) |
| (b2) long-pair probe: the 14 longest pilot pairs (42.6k–57.8k tokens per sequence), `max_length` 65536, 24 steps, no save | 1× B200, FA4 | pass: no OOM | 6,100 tok/s on the longest pair (18.9 s per step) | 107.0 GB at 115,376 pair tokens (57,778 per sequence), 135.9 GB reserved, 140.1 GB in `nvidia-smi` | 445 s (371 s of training) |
| (b2) merge test of the DPO smoke adapter | CPU, 8 cores, 64 GiB | pass: 8,918,026,240 parameters | — | — | 117 s |
| (b2) loss test, sigmoid: 76 pairs ≤ 16,384 per sequence, 19 steps × 4, 9 held out | 1× B200 | pass: 0 rows filtered; held-out accuracy 1.0, `rewards/chosen` −10.27, margin 9.74 | 9,328 tok/s | 42.1 GB training peak, 49.4 GB reserved, 51.4 GB `nvidia-smi` | 193 s (146 s of training) |
| (b2) loss test, `[sigmoid, sft]`: same pairs, split and seed | 1× B200 | pass: held-out accuracy 1.0, `rewards/chosen` +2.01, margin 4.30 | 9,085 tok/s | 49.4 GB training peak, 57.5 GB reserved, 59.7 GB `nvidia-smi` | 257 s (159 s of training) |
| memeval, base model, `smoke_plus_fresh.jsonl` (17 short items), seed 0, greedy, transformers route, prompt at d264c57a | 1× H100 | pass: score 52.1, recall 79.5, precision 42.5, exact quotes 98.9 %, leak rate 62.5 %, JSON 100 %, fade agreement 62.5 %, stake 14.3 % | 423 output tokens per item, p50 latency 77 s (batched) | 41.1 GB in `nvidia-smi` | 113 s for the eval command, 132 s of app life (~$0.16) |
| pilot SFT `sft-pilot1`: halo-data's pilot export (449 rows; train split 643 SFT rows, 6,285,972 tokens), plan-of-record config, `--run sft-pilot1 --save-strategy epoch`, 80 steps over 2 epochs | 1× B200 | pass: rc 0, eval loss 0.282 → 0.251 → 0.245 → 0.245 (steps 25, 50, 75, 80; 13 rows), train loss 0.393 → 0.144 (epoch 1) → 0.099; checkpoints 40 and 80 | ~10,500 tok/s (12.36M tokens in 1,178 s) | 88.7 GB in `nvidia-smi` | 1,236 s for the `halo` command (~$2.85) |
| merge of `sft-pilot1/checkpoint-80` → `sft-pilot1-merged` | CPU, 8 cores, 64 GiB | pass: 4 safetensors shards | — | — | 108 s |
| merge of `sft-pilot1/checkpoint-40` (epoch 1) → `sft-pilot1-e1-merged` | CPU, 8 cores, 64 GiB | pass: 4 safetensors shards | — | — | 119 s |
| `dataset_check` on the pilot folder (`sft_dataset.py --eval_rows 30`), Halo's `load_datasets` as the config calls it | CPU, 2 cores | pass: train 643, test 30, columns `id`, `prompt` (the folder's own split, no re-split) | — | — | 53 s |
| HF Jobs smoke (`hf_jobs.sh smoke sft-smoke-ministral3-8b-lora.yaml 17`): the smoke config, 10 steps, bucket mounted at `/mnt/halo` | 1× H200 (HF Jobs) | pass: train loss 0.526 → 0.131, eval loss 0.302, adapter saved in the bucket | ~6,800 tok/s on short rows | 43.9 GB peak allocated | 136 s running (~$0.19) |
| replay sampling (`hf_jobs.sh replay`): the base on SGLang, mistral tool parser, temperature 0, 578 prompts | 1× H200 (HF Jobs) | pass: 556 kept (22 cut at 2,048 tokens); a declared tool called on 228 of 234 tool prompts, none on 60 no-tool prompts; every call parses | — | — | 161 s running (~$0.22) |
| multi-turn replay sampling (`hf_jobs.sh replay`), 928 prompts, up to 4 replies, tool results by `tool_results.py` | 1× H200 (HF Jobs) | pass: 907 kept (19 cut at 2,048 tokens, 2 unfinished in 4 replies); arithmetic tool called on 185 of 199 math_tool prompts; long_form replies 312 to 1,874 tokens, all finished | — | — | 421 s in all, 204 of it image pull (~$0.6) |
| MCP replay sampling, 148 then 30 failing requests: 8 to 21 tools declared from 2 to 4 servers | 1× H200 (HF Jobs) | pass: 134 and 30 kept; every pick and chain request calls, no no-fit or clarifying request does; 22 episodes answer an `isError` result | — | — | 162 + 221 s in all (~$0.5) |
| SFT smoke with replay rows (`hf_jobs.sh smoke sft-ministral3-8b-lora.yaml 12`): the plan-of-record config, pilot folder plus 556 replay rows, 10 steps, then merge and `export_check.py` | 1× H200 (HF Jobs) | pass: 1,149 rows loaded, 0 filtered; train loss 0.287, eval loss 0.388; merged folder holds the base's 7 tokenizer files, sha256-equal. A first try failed at load: the test split's messages lacked the `tool_calls` field (fixed in `sft_dataset.py`) | — | — | 369 s running (~$0.51) |
| SFT smoke on the final replay file (`hf_jobs.sh smoke sft-ministral3-8b-lora.yaml 10`): pilot folder plus 1,071 replay rows | 1× H200 (HF Jobs) | pass: 1,664 rows loaded, 0 filtered; train loss 0.279, eval loss 0.376; merged folder passes `export_check.py` | — | — | 384 s in all (~$0.59) |
| memeval gate, `sft-pilot1-merged`, same 17 items, seed 0, greedy, transformers route | 1× H100 | pass (bars: score ≥ 52.1, leak ≤ 62.5 %, exact quotes ≥ 95 %): score 89.7, recall 84.6, precision 90.2, exact quotes 97.6 %, leak rate 0 %, decoy 0 %, empty answered empty 80 %, JSON 100 %, fade 83.3 %, stake 55.6 % | 172 output tokens per item | 41.1 GB in `nvidia-smi` | 51 s for the eval command |

Peak allocated memory on the B200 grows linearly with the row: 79.7 GB at 35,662 tokens, 91.5 at 42,472, 96.2 at
45,141, 100.7 at 47,753, 117.9 at 57,609, about **17.6 GB + 1.74 GB per 1k tokens** (fit to measured points). By
that line (**extrapolated**) a 65,536-token row needs ~132 GB allocated: it fits a B200; an H200 (141 GB) tops
out near 60k and an H100 (80 GB) near 32k.

DPO peak memory on the B200 fits **18.9 GB + 0.76 GB per 1k tokens of the pair** (both sequences; fit to the
smoke's steps, and the probe's 107.0 GB at 115.4k lands on the line), so a 65,536-token sequence pair needs
~118 GB (**extrapolated**).

Cost: the Modal billing report shows $0.24 so far (**measured**; it lags and does not yet cover the hour of
these runs). From wall times at list prices, step 1 (smoke, merge, pilot) cost about $1.5 and
step 2 (DPO smoke, probe, merge) about $1.6 (**estimates**), against $4.5 and the $4 cap.
