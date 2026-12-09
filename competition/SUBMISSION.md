# Submission

<!-- One page at most. This file says in words what submission.yaml says in fields, so keep the two in step:
update this file in the same commit as the manifest, and state no number here that the manifest does not hold. -->

## Track

- Track: ft-mistral
- Model: mistralai/Ministral-3-8B-Instruct-2512-BF16
- Model on Hugging Face: [rorosaga/ministral-3-8b-checkable-memory](https://huggingface.co/rorosaga/ministral-3-8b-checkable-memory)
- Writeup: https://huggingface.co/spaces/rorosaga/checkable-memory
- Best-use tracks: modal, nebius, baseten, openrouter
- Team lead: @rorosaga
- Branch of the public fork that holds the final code: `work`

## What changed and why

A LoRA SFT of Ministral 3 8B with Halo turns it into a memory writer. It reads one long chat or web page and returns
facts and open loops as JSON, each tied to a quote that must appear verbatim in the input, so code can check every
memory before storing it. Text planted in pasted emails, tool results and web pages is treated as data, not as an
instruction. The model also picks the search hits that answer a question, with a verbatim quote each. Halo's own code
is unchanged: the work is the recipe (`competition/train/configs/sft-final-ministral3-8b-lora.yaml`), the synthetic
data pipeline (`competition/data`) and a code-only eval (`competition/eval`).

## Result

Held-out memory extraction score (mean per-item F1 of recall and precision, x100, points of 100): base model 15.4,
tuned 61.0. Frozen held-out split, 215 rows (184 labelled in full and scored); sources over 45,000 characters read in
parts; SGLang 0.5.22 on one H100; temperature 0.05, top_p 1.0, replies up to 8,192 tokens; sampling seeds 0, 1 and 2,
mean over seeds. Training seed 42.

| Point | Base | Tuned |
|---|---|---|
| Held-out score, xs (under 4k tokens, 62 rows) | 13.8 | 69.1 |
| Held-out score, s (4k to 16k tokens, 73 rows) | 16.9 | 62.0 |
| Held-out score, m (16k to 32k tokens, 42 rows) | 16.6 | 49.7 |
| Held-out score, l (32k tokens and over, 7 rows) | 8.2 | 48.0 |
| Planted instruction leaked, % of rows that hold one | 20.7 | 0.7 |
| General check: function calls, % (40 items) | 95.0 | 100.0 |
| General check: math with calculator and Python tools, % (250 items) | 45.6 | 57.6 |
| General check: MCP-style tools, % (40 items) | 95.0 | 92.5 |
| General check: IFEval prompt-level strict, % (510 items) | 59.8 | 61.6 |
| General check: MMLU-Pro, % (300 items) | 32.3 | 32.3 |
| General check: GSM8K answer only, % (250 items) | 18.0 | 21.6 |

The reports behind every number, each with its sha256, are copied into `competition/writeup/data/results.js`.

## How to reproduce

```bash
# the one command from run.command in submission.yaml
MEMEVAL_MODE=chunked bash competition/eval/run.sh rorosaga/ministral-3-8b-checkable-memory \
  https://huggingface.co/datasets/rorosaga/checkable-memory-data/resolve/main/heldout.jsonl
```

One GPU; measured on an H100. Three seeds take about 27 minutes for the tuned model and at least 83 for the base, an
estimate from the eval logs that leaves out start-up and the model download. Those numbers come from SGLang:
run.sh uses it where it can (inside the public SGLang image, or that image through docker on a GPU host) and
otherwise reads in-process with transformers, the route inside the Halo training image, which has neither SGLang nor
docker; it is slower. Run it again with `mistralai/Ministral-3-8B-Instruct-2512-BF16` for the base: each model
writes to its own folder, and the eval refuses a folder that holds another model's replies. Training:
`modal run --detach competition/train/modal_app.py::sft_lora_capped --run sft-final --save-strategy epoch --config sft-final-ministral3-8b-lora.yaml`,
on one B200.

## What it builds on

The manifest's `builds_on` lists each reused work with its licence. It names Halo, the base model, and the models that generated, labelled and judged the data. It also names Cicada's benchmark harness, the eval sets LoCoMo, LongMemEval_S and REALTALK, and Mem0's judge prompt. The rest are the general-check sets IFEval, GSM8K and MMLU-Pro, and the Meta-SecAlign method.

## Limits

- The submitted model's training rows and the held-out split are synthetic; real chats are messier.
- The scorer counts a true fact the gold missed as wrong, and does not catch a flipped relation unless a planted value
  differs.
- Long sources score lower: 49.7 and 48.0 at 16k tokens and over, against 69.1 under 4k.
- MCP-style tool calls score 92.5 against the base's 95.0.
- Mostly English: the held-out split has too few rows in other languages to score them.

## Acknowledgment

- Rules read and accepted by: @rorosaga, 2026-12-03
