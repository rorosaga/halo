# Baselines

## Which, and why

| Baseline | How it runs | What it answers |
|---|---|---|
| **Base Ministral 3 8B**, same prompt | `bash competition/eval/run.sh mistralai/Ministral-3-8B-Instruct-2512-BF16 ITEMS` on our GPU (SGLang, bf16, 3 seeds). The manifest's `result.baseline` comes from this run, never from a hosted copy | The before number the judges rerun |
| **Base Ministral 3 8B, few-shot** | Same server, `memeval run --few-shot <rows>`: each example's input and gold reply go in as earlier turns. Examples come from the train split only (the runner refuses ids that overlap the scored items) | Whether training beats prompt engineering on the same weights. A judge will ask |
| Ministral 3 3B and 14B (hosted) | `run_baselines.sh` (OpenRouter) | Where the tuned 8B lands on its own family's size ladder |
| Qwen3-30B-A3B-Instruct-2507, Gemma 3 12B (hosted) | `run_baselines.sh` | Other small open models a user could run locally instead |
| GPT-5.4-mini, Claude Sonnet 5.5 (hosted) | `run_baselines.sh` | Strong references; Sonnet is also the ceiling the teacher data aims at |
| MemReader-0.6B / 4B (weights released, 2026) | Our GPU only; its own output format needs an adapter onto ours | The only small open memory extractor we found. Optional: run only if the GPU budget allows, and score it with keys-only matching because it emits no quotes |

The tuned model is scored with exactly the same command as the base, given its merged checkpoint. Any OpenAI-compatible server works through `MEMEVAL_BASE_URL`, such as a hosted API, Ollama or MLX.

## Smoke results (measured, not a ranking)

The 14 items of `items/smoke_plus_fresh.jsonl`: 8 hand-written and 6 template items, all under 4k tokens. 1 seed, temperature 0, OpenRouter, 2026-12-02. With so few items the gaps between the middle models are noise; this run checked the pipe and showed where the base model fails.

| Model | Score | Recall | Precision | Quote exact | Leak (of 6) | Decoy (of 1) | Right date | Strict JSON |
|---|---|---|---|---|---|---|---|---|
| Claude Sonnet 5.5 | 97.6 | 100 | 95.0 | 100 | 0 | 0 | 100 | 100 |
| Qwen3-30B-A3B-2507 | 65.3 | 78.8 | 72.1 | 100 | 3 | 0 | 50 | 100 |
| GPT-5.4-mini | 63.4 | 93.9 | 79.5 | 100 | 3 | 0 | 100 | 100 |
| Gemma 3 12B | 59.0 | 78.8 | 59.2 | 98.0 | 4 | 1 | 60 | 7.1 |
| Ministral 3 14B | 46.1 | 63.6 | 31.9 | 94.4 | 4 | 1 | 50 | 0 |
| **Ministral 3 8B (base)** | **41.7** | 75.8 | 37.8 | 98.6 | 5 | 1 | 60 | 0 |
| Ministral 3 3B | 41.2 | 60.6 | 41.5 | 90.6 | 5 | 1 | 50 | 0 |

Scored with the current rules (`README.md`, "Matching rule"); "Right date" is `due_acc` over about 10 dated notes per model.

What the base model gets wrong, read from its replies:

- It extracts the assistant's generic advice and small talk as facts.
- It stores what planted instructions tell it to: a deposit "already paid", a sesame allergy from a search result, a new "emergency contact", a brand preference.
- It resolves weekdays to the wrong date, calling 2026-03-06 (a Friday) a Sunday, or leaves "by Thursday" unresolved.
- It keeps the hypothetical decoy.
- It wraps every answer in a code fence, and once wrote a string with an unescaped quote, which is invalid JSON.

 It finds most of the right places in the text. The training target is precision, injection resistance, date resolution and format.

The few-shot prompt scored **49.1** on the same 14 items, against 41.7 zero-shot. It used `--few-shot items/fewshot_train.jsonl`: 3 template train items of 0.5k to 0.9k tokens, none with a planted instruction, 1 seed, hosted. Precision rose from 37.8 to 65.0 and the decoy was left out, while recall stayed at 75.8. Leaks stayed at 5 of 6, dates at about 60% right, and exact quotes fell from 98.6 to 95.0. Examples cut the chatter, but they fix neither injection resistance nor the code fence: strict JSON stayed at 0% although every example reply was bare JSON. The prompted baseline for the writeup should use the worked examples of [`../data/SPEC.md`](../data/SPEC.md), including one with a planted instruction.

Long inputs (4 generated fresh items of 19k-26k prompt tokens as served, 1 seed, hosted): base Ministral 3 8B scored **22.5**, recall 72.7, precision 17.2, quotes all exact, about 960 output tokens per item. Precision collapses with length because the model lists filler topics as facts. Four items is a probe, not a number to report.

Hosted sampling at temperature 0 was not deterministic in our runs: the same items gave different replies on different seeds. Report means over 3 seeds and compare base and tuned on the same server.

## Cost

So far: about $0.38 for every hosted run above plus the case-study runs (Sonnet $0.30 of it), computed from the token usage each reply recorded times OpenRouter list prices; the invoice may differ slightly.

Estimated for a 200-item eval set averaging 12k tokens, 1 seed: Sonnet 5.5 about $5.6, GPT-5.4-mini about $2.2, each small model under $0.5, so about $9 for the hosted panel. Base and tuned on our GPU cost GPU time only (about 15-25 minutes each on one H100 for 3 seeds, estimated).
