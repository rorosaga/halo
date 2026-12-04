# General-ability check

## What the organisers run

The only description is in the competition's participant guide ("What we do with your submission", step 4): "We run a short fixed set on the base model and yours: instruction following, general knowledge, math, and tool use. A clear drop in any of them costs points. A large drop disqualifies." No benchmark, size or sampling setting is named there, in the other guide pages, in `AGENTS.md` ("run a general check for regressions") or in `competition/submission.yaml`. Their set is unknown, so we measure our own proxy for each of the four areas, before and after training, and report both numbers in the writeup.

## Our proxy (one H100, both models, about 20 minutes, estimated)

Both models are served exactly as for the memory eval (`run.sh`'s server, bf16, temperature 0, top-p 1), then:

| Area | Data | Grader | Tool |
|---|---|---|---|
| Instruction following | `google/IFEval`, all 541 prompts (rows needing `langdetect` excluded and counted) | Prompt-level strict and loose accuracy, IFEval's verifiable instructions re-implemented on the standard library | `general/ifeval_lite.py` (new) |
| General knowledge | `TIGER-Lab/MMLU-Pro` test, seeded 300-row sample, `options` renamed `choices`, `answer_index` turned into a letter | Halo's `exam_qa` letter grading | `scripts/environments/inference/eval_env.py --env_type exam_qa` |
| Math | `openai/gsm8k` main test, first 250, answer cut to the number after `####` | Halo's `exam_qa` open-ended grading (exact, then numeric match). Its system prompt asks for the final answer directly, so the model answers without working: this is answer-only arithmetic, and scores sit far below the usual GSM8K figures | same |
| Tool use | (a) about 40 invented single-call function-calling cases with OpenAI tool schemas, some where no call is right; (b) the same 250 GSM8K test rows with Halo's `calculate` and `python` tools | (a) function name and argument values; share of replies with a parseable call. (b) Halo's `native_math` success and share of episodes with a valid call | `general/toolcall_check.py` (new); `eval_env.py --env_type native_math` |
| Tool use, MCP | (c) 40 hand-built cases over 22 tools from six invented MCP servers, all declared on every case | Right tool, arguments valid against the tool's JSON Schema at every depth, the expected values; a reply and no call where none fits or after the last result | `general/mcp_probe.py` (new, ours) |

`general/prep_halo_sets.py` writes the three JSONL files `eval_env.py` reads and prints its commands. `general/run_general.py` runs IFEval-lite and the tool-call cases against any OpenAI-compatible endpoint.

On Modal, one container runs it for several models in turn. Put the two sets on the volume first (`modal volume put halo-runs DIR/gsm8k_test250.jsonl eval/general/gsm8k_test250.jsonl`, the same for `mmlu_pro_test300_seed0.jsonl`), then run:

```bash
modal run --detach competition/eval/modal_eval.py::general --models BASE,/mnt/halo/checkpoints/MODEL --run NAME
```

The SGLang image serves each model with `--tool-call-parser mistral` and a key made for the run. IFEval-lite and the tool cases run beside the server. `eval_env.py` is not in the SGLang image, so a CPU container in the Halo image reaches the same server through a Modal tunnel. Results land in `/mnt/halo/eval/general/NAME/model<N>/`. Add `--limit 5` for a smoke run.

**Tool calls need a parser on the server.** SGLang and vLLM return `tool_calls` only when launched with a tool-call parser (`mistral` for Ministral). Halo's docs list no Mistral row in the parser table, and whether the parser works under `--tokenizer-mode hf` is unverified: test one call on the GPU before trusting (a) or (b).

Serve the folder as exported. A merged checkpoint without the base repository's tokenizer files (`tokenizer.json`, `tokenizer_config.json`, `special_tokens_map.json`, `tekken.json`, `chat_template.jinja`, `SYSTEM_PROMPT.txt`, `processor_config.json`) is read through the template's default system prompt, which adds about 540 tokens to every prompt without a system turn, and its tool calls reach the client as plain text. Run the smoke (`--limit 5`) on the exact folder to be reported or submitted before trusting any number from it.

## MCP probe

We wrote the MCP probe; neither Halo nor the organisers ship it. An agent reaches tools from MCP servers through a client that lists them as functions, so the probe checks what the model must do there. It must pick one tool out of 22, fill nested arguments to the schema and chain two calls through an MCP result. It must also stop when the result answers the user, correct a call when an error result says what was wrong, and leave the tools alone when none fits. Tool names are `server__tool`, since Mistral's tokenizer refuses a `.` in a tool name. Results come back as MCP `CallToolResult` JSON in the tool turn. The servers, tools and topics differ from those in the training replay rows, so the probe measures transfer to tools the model never trained on. `run_general.py` writes `mcp_replies.jsonl` and `mcp_scores.jsonl` beside the other parts.

## What counts as a drop

With these sizes the standard error of an accuracy near 70% is about 2.6 points on 300 MMLU-Pro rows, 2.9 on 250 GSM8K rows and 2.0 on 510 IFEval prompts. Each part is compared item by item with the base: the difference in score gets a 95% interval from a paired bootstrap over the items (2,000 resamples, seed 0).

A tuned model passes on general ability only if both of these hold:

1. No part's whole interval lies below zero. The six parts are IFEval prompt-strict, MMLU-Pro, GSM8K, the function-call cases, GSM8K with tools and the MCP probe.
2. Its cut-off replies are not clearly more frequent than the base's, on IFEval replies and on the GSM8K-with-tools episodes. Clearly means the paired interval on the share of cut-off items lies wholly above zero.

The second rule exists because a model that loops can still raise a prompt-level score. The first pilot gained 7.3 points on IFEval while 160 of its 510 replies ran to the token cap, against 33 for the base. A model that fails either rule is not submitted. `python competition/eval/general/compare_general.py RUN_DIR` prints both rules' verdicts, writes `compare_general.json` and exits 1 on a fail.

## How training protects it

- Base Ministral 3 8B is near ceiling on GSM8K (1,304 of 1,400 offline-GRPO groups tied, `agent-docs/models/ministral3.md`), so even a small math drop will show.
- LoRA on the language model only, a modest rank and few epochs drift less than a full fine-tune.
- Mix 10-20% general rows into SFT. The base model's own answers to general prompts (self-distillation) teach it nothing new and pull it back towards its starting behaviour. That is halo-train's call: this check measures whether it worked.
- Keep our system prompt only on memory rows, so the general rows train the model's default behaviour unchanged.
