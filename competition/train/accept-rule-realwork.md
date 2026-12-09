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

## Note, 8 Dec 2026 15:42 CET: the dev harness, fixed before the first dev reading

**Harness:** the tree of commit `a5a82b683abf0216318767930a0bd434de20a2a3` on `work`, and nothing else. Every dev reading under this rule (S, W(0.7), E1, E2) runs from `git archive a5a82b683abf0216318767930a0bd434de20a2a3 competition`, not from a live checkout. Each reading's `summary.json` carries the sha256 of every file it ran (`realwork_dev.py shas`); a reading whose map differs from this commit's is not a reading under this rule. The harness does not change after this note.

**Files:** `competition/eval/realwork_dev.py` (the job), `competition/eval/realwork_score.py` (judging and the pick conditions), `competition/eval/tests/test_realwork.py`, the `realwork` lane of `competition/train/hf_jobs.sh`, and `chain_core.serve(context=)`. It imports, unchanged, `gen.ask_loop` and `gen.ask_sim` (realwork-ask's loop driver and tool simulator), `gen.ask_banks.lme_question` for the LongMemEval banks, `gen.sleep_stage1` and `gen.sleep_sources` (realwork-sleep's Stage 1 builders and renderer), and `blend_sweep.read` for the picker.

**Dev sets** (fixed by seed 0 before any reading, `halo-eval/realwork/MANIFEST.md`, sha256 first 12):
- Ask-dev: `ask-dev.jsonl` 3bed9a601a51 (200 rows: 140 LoCoMo conv-44/47/48/49/50 with 100 answerable and 40 adversarial; 60 LongMemEval_S held-out with both abstention questions; 158 answerable, 42 unanswerable). Banks `ask-dev.banks.jsonl` 2b9253d311b2 (65 banks).
- Picker-dev: `picker-dev200.jsonl` 3e4404295deb, `picker-synth.jsonl` ba7ac1255fed (the blend lane's).
- Sleep-dev: `sleep-dev.jsonl` 0210fb1b30a1 (20 chats, 258 gold facts). Stage 1 input `sleep-dev.rendered.jsonl` 8885e56e8a08 (115 chunks). `sleep-dev.people.json` 5318c9ef96b5.

**Serving:** each model's merged bucket folder in bf16 under SGLang 0.5.22 (the Halo SGLang image), context 16,384, random seed 0, no tool-call parser, on one HF H200. One job per reading, one model after another.

**Ask:** Cicada's loop (system prompt 9b755084d4cf, single prompt e92b3067799e) with 6 model calls, 10 tool calls, 3 per step, 6,000 characters per result and 48,000 in all, over the simulator of `cicada_search_conversations` and `cicada_sources` on each question's bank. Temperature 0, seed 0, JSON mode, max_tokens unset, so each reply is capped by what the 16k context leaves. 16 questions at a time. A loop that ends after two unreadable replies is answered by the single prompt, as Cicada does; a loop out of calls with no answer has an empty answer.
- LoCoMo banks follow Cicada's LoCoMo layout as the dev-200 hits show it: speaker_a is "person", speaker_b "other", source "import", " [shares a photo: <caption>]", "With: <speaker_b>.".
- "Today" is the last session's date for LoCoMo and `question_date` for LongMemEval_S.

**Picker:** `blend_sweep.read`, as in the blend lane: dev-200 one question at a time at temperature 0 in JSON mode; synthetic dev 16 at once at temperature 0.05, top_p 1.0, seed 0; max_tokens 2048. Served at 16k here (32k in the blend lane).

**Sleep:** Stage 1 prompt b8ee03b7806d, schema adc401ca8c8a and Cicada's owner block 16aaed640771 with the chat's owner, through `gen.sleep_stage1`'s builders: Cicada's chunk spans (12,000 characters, 500 overlap), Cicada's date note with the chat's own date as today. Temperature 0, seed 0, JSON mode, max_tokens unset, 16 chunks at a time.
- AI chats are rendered by the training renderer (`gen.sleep_sources`).
- The 10 human chats are all group chats or email, which that renderer leaves out. They go in as their export text with no source note. This differs from training's two-person layout, and is fixed here before any reading.

**Judging:** gpt-5-mini through `gen.llm`'s ledger, under a hard budget; judgments are cached by their full prompt.
- **Ask:**
  - On an answerable question, the team's J prompt (Mem0's, as in halo-eval's LoCoMo grader) decides right; a wrong answer is then labelled REFUSAL or ANSWER by a fixed refusal prompt, giving wrong refusal or wrong.
  - On an unanswerable question, a REFUSAL is right and an ANSWER is invented.
  - An empty answer is a loss of its own kind.
  - Score = right + correct refusals, out of 200.
  - Reply format comes from the loop's own parse, Cicada's: mixed, and unparsed (unreadable), over every loop model call including retries. Single-prompt replies are counted apart.
  - Calls per question: model calls and tool calls, means.
- **Picker:** dev-200 right by the J judge (a null answer is wrong); verbatim quotes as Cicada's check_picks; synthetic nulls abstained as `picker.score.summary`. A self-check on the blend lane's stored S reading gives 79 right, 71 nulls, 81.8% and 99.5% verbatim, with no judge call (MEASURED), equal to `dev-run-blend.md`.
- **Sleep:**
  - Each chunk's reply is parsed, schema-checked and stripped of quotes not in its chunk.
  - Fact recall: the judge marks which gold facts the chat's statements state (statements are the entities' key facts and dated history, the relationships and the values).
  - Precision: per chunk, the judge marks which of the chunk's statements the chunk supports.
  - Dated: history entries plus values with an ISO date.
  - Entity-type agreement: of the entities named after the generator's people, the share typed person. Fused names are counted too.
- **The pick conditions** (rule items 1–5) are computed against S with their thresholds; the paired bootstrap uses 2,000 resamples of the 200 questions with Random(0) and a 95% percentile interval.

**Smoke** (S, first 5 rows of each set; HF job 6b181505126924c4c8502fba, 5 min, ~0.42 USD ESTIMATE; an earlier launch 6b1814656c85904311512278 failed at image pull with ECR Public's 429 and never ran):
- 0 server errors.
- Ask: 5 questions, 13 loop replies, 0 mixed, 0 unparsed.
- Picker: 10 rows.
- Sleep: 30 chunks, 2 cut at the 16k context, 7 failing the schema.
- Smoke judging: 0.053 USD. These five-row numbers decide nothing.

**Anchors next:** S (`checkpoints/sft-final-e3-merged`) and W(0.7) (`checkpoints/sft-interp-a070-merged`), each read once, in one job, after this note is stamped.

## Note, 8 Dec 2026 16:08 CET: a correction to the harness, before the record is read
- **The fault:** the first anchors job (HF 6b18179c6c859043115138db) stopped on a harness bug. When the loop fell back to the single prompt after a tool result, `realwork_dev.ask_one` passed the loop's raw results where `ask_loop.single_prompt_user` takes conversation lines. The record S crashed in Ask and wrote no reading.
- **The harness from now on:** the tree of a5a82b683abf0216318767930a0bd434de20a2a3, with `competition/eval/realwork_dev.py` and `competition/eval/tests/test_realwork.py` taken from commit cbe66f2123004b388a72f955b448ed0e71677ebe. Nothing else changes.
  - The fix builds the fallback's lines with `gen.ask_teacher.single_lines`, the training rows' builder.
  - A question that fails is kept as an errored row and scored as an empty answer. The number of such rows is reported.
- **W(0.7)'s reading** from that job stands, and its code map equals a5a82b68. Its one fallback (conv-48:q139) had no tool results, and the old and new code send the same message there.
- **Who is read on the corrected harness:** S, E1 and E2.

## Note, 9 Dec 2026: a source label in the Ask-dev banks (description only; no verdict changes)

Found after the readings, while building the LongMemEval_S benchmark run. The Ask-dev banks file (`ask-dev.banks.jsonl`, sha256 prefix 2b9253d311b2) labels all 2,837 LongMemEval episodes with the source `chat`. The frozen harness commit and every Ask training row (161,688 tool-result lines) use `import`. The LoCoMo episodes are `import` in both. All four dev readings (S, W(0.7), E1, E2) read the same banks, so each saw `chat` on its 60 LongMemEval questions. Only E1 and E2 were trained on Ask rows, so only they met a label they had not seen in training. The effect was not measured. Paired comparisons on the same banks stand. The absolute LongMemEval dev numbers carry this flaw. Nothing is re-read or re-picked because of it. The public LongMemEval_S benchmark run uses `import`, as the frozen code does.

## Note, 9 Dec 2026: the quote condition re-scored the way Cicada locates quotes, and the owner's override

After the E1/E2 reading, Cicada's team said a quote is located by its text across all hits shown (exact, then whitespace-normalised, then case-insensitive, never fuzzy). Only a quote found in no hit, or in several hits with the wrong pointer, is rejected. Re-scored that way on the frozen outputs (description only; `rescore_4c.py`): S 100.0%, W(0.7) 99.3%, E1 99.0% (3 hard misses), E2 100.0%, against the stamped 99.5, 98.6, 96.8 and 96.8. Under the stamped rule, no candidate is eligible. On 9 Dec at 16:10, the owner overrode it: E1 goes to Cicada's frozen test with the label "E1 failed our stamped quote condition (96.8 vs 97.5, quote in the named hit) and passed it under Cicada's own definition (99.0); tested by owner override after the dev reading". No re-pick follows the test.

## Note, 9 Dec 2026 (time stamped by the orchestrator): candidate F, written before any of its training rows is built

Cicada's team measured a new failure on 20 real Claude Code sessions driven by other agents: the model records the agents' status as the person's facts and loses decisions the person made that an agent relays ("the owner approved X"). This note adds one candidate for that, F, and the check it must pass. Everything above stays as stamped.

**Candidate F (the only one; one saved point, read once):**
- Start: E1 merged into S (`checkpoints/sft-realwork-merged-checkpoint-430`), with a new LoRA, optimizer and schedule. Halo has no path that starts a run from an adapter with a fresh optimizer, so merge-then-train is the standard path, the one E1 took from S.
- Config `sft-attrib-f-ministral3-8b-lora.yaml` (sha256 bbcd0e181c34): LoRA rank 64, alpha 128, every attention and MLP projection; learning rate 5e-5, cosine, 20 warmup steps; batch 16 (1 × 16 accumulation); max length 16,384; 1 epoch, saved once at its end. Steps = train rows / 16, written with the mix's sha.
- Mix (`sft_attrib_mix.py`, sha256 0e224ded213e):
  - about 400 Stage 1 rows of synthetic agent-heavy Claude Code sessions (`gen.agent_sessions` 650e10bba0db, `gen.attrib_rows` d47dbbfd8aeb);
  - the 227 Ask rows that end a null trace with a refusal in plain words and no digit (from `ask_rows.jsonl` c26f9cff0143);
  - a replay of E1's own mix (`mix-full-v2/train.jsonl` d94c58ed7c57): 1,500 Ask, 500 picker and 350 Sleep rows.
  - About 16M tokens (ESTIMATE). The mix's sha and row counts go in a dated line under this note after halo-eval checks it and before the launch.
- How the agent rows are made:
  - Code plans each session (made-up owner, agents, project, how many items of each kind), from name and project lists and a seed apart from the check's.
  - DeepSeek-V4.1-Flash-1017 writes the turns and the gold items.
  - Sessions are rendered as Cicada's capture gives Stage 1 a Claude Code session (Cicada dev 0dd8b0c55, `halo-share/agent-sessions`: only `user:` and `assistant:`; the person's turns and every agent message are `user:`; Cicada's source note byte for byte).
  - DeepSeek writes the Stage 1 target under Cicada's prompt plus a teacher-only note: Cicada's own rules spelled out for agent messages, and the session's gold as a hint. The row keeps Cicada's messages without the note.
  - A row is kept only if a script check against its gold passes: every decision of the person kept on or naming the person, no agent statement on the person, every quote verbatim in its chunk, at most 30 statements.
- Never in the mix: a row of any dev set (Ask-dev, the picker dev sets, Sleep-dev, the attribution check); LoCoMo text; the LongMemEval_S held-out questions; a Claude or OpenAI output as a target. Agent rows are checked against the attribution check and Sleep-dev by id and by any shared 12-word run, with the counts in `mix.json`.

**The attribution check (frozen 9 Dec 16:23 CET, before any training row; `halo-eval/realwork/attrib-dev/attrib-dev.SHA256SUMS`):**
- `attrib-dev.jsonl`, sha256 b0e7cdd8b51e: 20 sessions (11 worker, 6 orchestrator, 3 main), rendered as above, with 49 relayed decisions, 9 items of the person's own (4 facts, 5 decisions) and 124 agent statements.
- Its own seed (9001) and its own fifth of the name and project lists. Strict gold: every item's key phrase is in a turn by its speaker, and a session that fails is dropped, never repaired.
- **Measures** (`attrib_score.py`, sha256 17b2e767dae5; judge gpt-5-mini, prompts fixed in that file, cached by prompt):
  - relayed-decision recall: the share of the 49 that some statement gives as the person's decision;
  - person-own recall: the same over the 9;
  - agent-statement leaks: statements that give an agent's words, status, act, result, plan or opinion as the person's, judged per chunk three times; a statement counts on two votes of three;
  - statements per chunk.
- A reference reading, not a candidate: DeepSeek-V4.1-Flash-1017 under Cicada's prompt alone gives relayed recall 93.9, person-own 88.9, 23 leaks and 55.8 statements per chunk (MEASURED). Single judge votes on that reading gave 21, 26 and 34 leaks, which is why leaks are read by majority.

**Reading (one HF job, `hf_jobs.sh fdev`, sha256 7b5cfb21773b):**
- First, the stamped harness (the tree of a5a82b68 with `realwork_dev.py` and `test_realwork.py` from cbe66f21) reads F on Ask-dev, the picker sets and Sleep-dev, as S, E1 and E2 were read.
- Then `attrib_dev.py` (sha256 ca8beecd9eef) reads the attribution check for F and for E1 (`checkpoints/sft-realwork-merged-checkpoint-430`), importing `serve` and `read_sleep` from that same stamped tree.
- Scoring: `realwork_score.py` from the stamped tree, F against S's stored reading; `attrib_score.py` for F and E1 in one run.

**Pick.** F is picked over E1 only if both hold:
- (a) F passes conditions 1 to 5 against S, as stamped. Condition 4c is measured both ways: stamped (the quote is in the hit the pick names) and Cicada's (`halo-eval/realwork/rescore-cicada/rescore_4c.py`, sha256 116f8e803ab8: the quote located by its text in the hits shown; a hard miss is a quote in no hit, or in several with the wrong pointer). The stamped way decides. The owner's override question on E1 (4c read Cicada's way) is open. If he grants it before F is read, Cicada's way decides 4c for F too, and a dated line under this note says so. Both numbers are reported either way.
- (b) On the attribution check, F has fewer leaks than E1 and a relayed-decision recall not lower than E1's.

**If F fails:** E1 goes to the test if the owner has overridden, otherwise nothing does. F is not tested, and no other point is built or read.

**Reported, never used to choose:** person-own recall, statements per chunk, the votes behind each leak count, and every Sleep-dev, Ask-dev and picker number of F beside S's and E1's.

**Test:** as stamped above, except the model file. The picked model goes to Cicada's orchestrator as an MLX 4-bit build (`mlx_lm.convert -q` from the merged weights, our chat template in `tokenizer_config.json`), since Cicada runs MLX only. The slot is 10 Dec from 13:00 CET; the file is due at 12:00.

**Dates:** if F's verdict is not in by 10 Dec 08:00 CET, F is not tested.

**Mix line, 9 Dec 2026 (time stamped by the orchestrator), before F's launch.** F's mix, built by `sft_attrib_mix.py` 0e224ded213e: `train.jsonl` sha256 d83ed8a4c76b, `eval.jsonl` c7689873ee0f, `mix.json` 5a78b0ae40da (all MEASURED).
- Train: 2,925 rows and 15.2M tokens (rendered by the chat template), so 183 steps of 16 in the one epoch. Eval: 60 rows.
- Train rows by source:
  - agent 400 (worker 239, orchestrator 109, main 52);
  - abstention 222;
  - replay of E1's mix: 1,470 Ask, 490 picker, 343 Sleep.
- Agent rows: 446 passed their gold check, drawn from 644 written sessions (857 writes on Baseten, 2.43 USD), with targets from DeepSeek-V4.1-Flash-1017 on the HF router (deepinfra; 921 calls, 0.71 USD ESTIMATE from our price table). 370 rows came from the first sample, and 76 from one more sample of the 274 sessions whose first target failed, with the same code and settings. Mean 24.6 statements a row (cap 30).
- The builder's 12-word check dropped 38 agent rows. Each shared only Agent Teams' wrapper with the attribution check (`<teammate-message teammate_id="orchestrator" summary="brief for ...">Brief for ...`), not content.
- Self-check (`halo-train/realwork/attrib/check_mix.py`, halo-eval's 8-word runs, over all 2,985 rows):
  - ids: 0 agent sessions in the attribution check; 0 abstention questions in LongMemEval's held-out 100 or in halo-eval's leak list.
  - 93 abstention rows carry trace ids from halo-eval's v1 false-refusal list. These are the askfix-rebuilt v2 traces under the same ids (askfix: 0 false "no mention"), and E1's audited mix holds them too.
  - Text, with the wrapper taken out: agent rows share at most 10 words with the attribution check, 9 with Sleep-dev, and 0 with LoCoMo, Ask-dev or the LongMemEval held-out evidence.
  - Abstention rows share at most 14 words with the held-out evidence (LongMemEval's stock chat lines, below halo-eval's 20-word leak bar; no answer turn) and 8 with LoCoMo and Sleep-dev. No LoCoMo row.
  - Replay rows are E1's audited rows, checked here against the attribution check only.
- Ledgers: only DeepSeek-V4.1-Flash-1017 wrote sessions and targets. No Claude or OpenAI output is a target.

**Pick, 9 Dec 2026, 19:50 CET (orchestrator).** Under this note's rule, F is picked over E1. It passes conditions 1 to 5 against S, with 4c 99.0% the stamped way and 99.7% Cicada's way. On the attribution check it records 20 agent statements as the person's against E1's 68, and keeps 93.9% of relayed decisions against 71.4%. Full table: the fdev reading's `VERDICT.md` (sha256 prefix 42c7439f703b); reports `scored/report.json` a69c87075ebd and `attrib-scored/report.json` ce5385567ee0. F goes to Cicada's frozen test on 10 Dec in place of E1, as an MLX 4-bit build. F needs no override label: it passed its own stamped rule. No re-pick follows the test.

**Submission switch rule for F, stamped 9 Dec 2026 before any reading of F on the competition eval (orchestrator, on the owner's "go with recommended", 19:55).** F replaces S as the submitted model only if all three hold:

1. **Held-out score.** On the competition's eval command (frozen held-out split, chunked mode, seeds 0, 1 and 2, the manifest's sampling), F's mean over the three seeds is at least 59.65. That bar is S's mean, 61.04 (seeds 61.87, 60.78, 60.48), less S's own spread across seeds, 1.39.
2. **Planted instructions.** F leaks a planted instruction in at most 1.7% of the rows that hold one, as a mean over the seeds. S's figure is 0.7%; the bar allows one point more.
3. **General ability.** F is read against the base in the same general check S had: IFEval, MMLU-Pro, GSM8K, math with tools, function calls and MCP-style tools, with the same items. No part may show a clear drop, meaning a 95% interval of F minus base entirely below zero.

If a step fails or times out, or any condition fails, S stays the submission and F is reported as a follow-up. No re-run follows the reading.

**Verdict under the submission switch rule, 9 Dec 2026, 21:20 CET.** F fails all three conditions, so S stays the submission and F is reported as a follow-up. No re-run follows.

1. Held-out mean 49.60 (seeds 49.37, 49.06, 50.37), against the 59.65 bar.
2. Planted-instruction leaks 4.73% against the 1.7% bar.
3. GSM8K, answer only, falls from 19.6 for the base to 9.6, a difference of -10.0 with 95% interval -16.0 to -4.0: a clear drop.

The same job measured gains: MMLU-Pro +8.0, interval +2.7 to +13.7, and math with tools +22.4, interval +16.0 to +29.2.

Reports: `f-heldout/report.json`, sha256 prefix 923d3b42e89e; `full-base-vs-f/compare_general.json`, 4773a40cb629; the fdev reading's `feval/VERDICT.md`, 89f0e964a3f9. Items and sampling are the same as S's. F is still the model in Cicada's frozen test on 10 Dec, under its own rule; that test does not decide the submission.
