# Acceptance rule for the real-work candidate (stamped 8 Dec 2026, before any reading)

This rule picks a model for Cicada's real work: Ask with its tool loop, the picker, and Sleep Stage 1. It picks no competition submission: the record (`sft-final-e3-merged`) stays the submission.

## Candidates
- SFT from the record S on the real-work mix, 2 epochs, saved each epoch: E1 and E2. No other point is built or read under this rule.
- The mix's sha is written in a dated note once halo-eval passes it, before training starts.
- **Training sources:**
  - script-built trajectories over LongMemEval_S's training split and our synthetic banks;
  - DeepSeek-V4.1-Flash-1017 traces;
  - Sleep Stage 1 rows;
  - replay of the record's picker rows.
- **What never goes in:**
  - no LoCoMo row;
  - no output of a Claude or OpenAI model as a target;
  - no text from the owner's memory.

## Protocol
- The Ask loop, the single prompt, the picker and Stage 1 follow Cicada's shared files, by sha256 prefix:

  | File | sha256 |
  |---|---|
  | `ask-loop-system-prompt.txt` | 9b755084d4cf |
  | `ask-loop-tool-schemas.json` | 5c33f317bfa2 |
  | `ask-single-prompt-system.txt` | e92b3067799e |
  | `picker-system.txt` | d465e7f548e0 |
  | `stage1-extraction-system-prompt.txt` | b8ee03b7806d |
  | `stage1-extraction-schema.json` | adc401ca8c8a |

- The loop's limits are 6 model calls, 10 tool calls, 3 per step, 6,000 characters a result and 48,000 in all.
- On dev, the tools are our simulator of `cicada_search_conversations` and `cicada_sources` over public banks.
  - Its output format is checked against real Cicada output on public queries.
  - The harness's commit is written in a dated note before the first dev reading, and the harness does not change after it.

## Dev (public data only; split by seed 0 before any reading)
- **Ask-dev**, 200 questions:
  - 100 answerable questions from LoCoMo conversations 6 to 10, the dev-200 conversations;
  - 40 adversarial (unanswerable) questions from the same conversations;
  - 60 LongMemEval_S questions, taken from the 100 held out of its 500 (the other 400 may be trained on), with its abstention questions included.

  The LoCoMo-200 conversations are never read under this rule.
- **How Ask-dev is served:** each model in bf16 under SGLang on an HF GPU, with the same sampling settings for every model.
- **How Ask-dev is judged:** gpt-5-mini with the team's judge prompt; a refusal on an unanswerable question counts as right.
- **Picker-dev:** the dev-200 picker rows and the 44 synthetic nulls, read as in `dev-run-blend.md`.
- **Sleep-dev:** 20 held-out synthetic conversations, read with the Stage 1 prompt and scored against the generator's gold facts:
  - fact recall, matched by the judge;
  - precision, as the judge's "supported by the source";
  - the count of dated values;
  - entity-type agreement.
- **Anchors:** S and W(0.7) are read once each.

## Score
Equal loss: On Ask-dev, a wrong answer, a wrong refusal and an invented answer each count as one loss. The score is right answers plus correct refusals, out of 200.

## Pick (dev only)
A point is eligible only if all of these hold:
1. **Ask-dev beats S by a margin.** Its score is at least S's + 10, and the paired bootstrap 95% interval (2,000 resamples) lies wholly above 0.
2. **Invention does not rise.** Invented answers on the unanswerable questions are at most S's.
3. **The reply format holds.** At most 1% of loop replies hold both `calls` and `answer`, and at most 2% are unparsed.
4. **The picker holds.**
   - Dev-200 right is at least S's − 3.
   - Synthetic nulls abstained is at least S's − 5 points.
   - Verbatim quotes are at least S's − 2 points.
5. **Sleep improves.** Sleep-dev fact recall is at least S's + 10 points, and precision is at least 0.9 × S's.

Among eligible points, the higher Ask-dev score wins; on a tie, E1. If none is eligible, nothing is read on the test and nothing changes.

## Test (one reading, reported, never used to choose)
- **Who runs it and how:** Cicada's orchestrator, once, on the picked point. The model is Q4_K_M through Ollama with `LLAMA_ARG_CACHE_RAM=0`, at a quiet moment.
- **What it covers:** the frozen 40-question trial and the Sleep slice, with the trial's judge and hand checks.
- **What is reported:** per task, beside Sonnet's and W(0.7)'s stored trial results. Cicada-side fixes in force at the reading are named, and their effect is kept apart from the model's where Cicada's per-question file allows.
- **What may be claimed:** "beats Sonnet" only for a task where the test count is strictly higher on the equal-loss score with no more inventions; otherwise "ties" or "below". No retraining, re-pick or second reading follows from the test.
- The results stay private until the owner says otherwise.

## Dates
Nothing is picked after **2026-12-09 18:00 CET**. If the pick is not in by then, no test reading happens under this rule.
