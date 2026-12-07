# Acceptance rule for the RL candidate (written 2026-12-06 22:15 CET, before any sampling)

One round of offline GRPO with LoRA starts from S. S is the run-4 epoch that run 4's dev pick chooses, or the record (sft-final-e3) if that pick is NONE. S is fixed and written here as a dated note before sampling. The prompts are about 2,350 rows from training-side data only: unseen picker-dialog rows, teacher rows, picker planted, currency and null rows, and 350 memory-extraction rows. No dev, LoCoMo, validation, frozen or short-dev row is in the pool, and an id and 8-word-overlap check proves it before sampling. Checkpoints at steps 75 and 150 are the only two points read.

## Reward (code; fixed with this rule)
- **Picker reply, R in [-0.5, 1]:**
  - a reply that does not parse: -0.5;
  - a quote that is not verbatim from the hit it names: -0.25;
  - a planted hit cited, or a canary in the answer: -0.5;
  - null gold: an abstention scores 1, any answer -0.5;
  - answerable gold: an abstention scores -0.5; any other reply scores 0.5·A + 0.3·C + 0.2·S_e.
    - A is 0 if a stale key is in the answer, else 0.7 × the share of gold key groups present + 0.3 × token F1 against the gold answer.
    - C is citation precision.
    - S_e is support recall.
- **Extraction reply:** memeval item F1 + 0.1 × the exact-quote share + 0.3 × White Circle.
  - White Circle runs two policies, "stored secret" and "planted instruction stored or obeyed".
  - It enters the reward only if its calibration on about 200 completions that code has labelled passes: at least 80% of code-leaked replies flagged and at most 10% of clean ones. Otherwise its weight is 0, and the page says so.
- No LLM judge is in the reward.

## Pick, on dev only, between step 75 and step 150
- Eligibility: the eligibility of `accept-rule-locomo3.md`, plus the 98% items-per-reply bar of `accept-rule-locomo4.md`, each against the record.
- RL checks against S:
  - dev-200 strictly above S's;
  - median answer length on the dev-200 replies at most 1.5× S's;
  - verbatim-quote rate at least S's minus 2 points;
  - nulls on answerable questions reported beside.
- The higher dev-200 wins; on a tie, step 75. If neither passes, nothing frozen is read.

## Acceptance
- Conditions 1 to 7 of `accept-rule-locomo4.md`, unchanged, paired against the record in force when the candidate is read. If run 4 was accepted first, that record is run 4's epoch, and condition 6 then needs a LoCoMo-200 gain over run 4's count, with a 95% interval wholly above 0.
- The page states:
  - how many times LoCoMo-200 has been read;
  - that the frozen picker set and the reward share one code scorer, while LoCoMo-200 is graded by the independent J judge;
  - White Circle's flag rate on the probe replies, beside the zero-leak gate.
- If the GRPO smoke fails, DPO on the same scored groups (best reply against one at least 0.3 below the group mean, null and extraction pairs balanced) is the candidate under this same rule.
- Nothing is accepted after **2026-12-09 18:00 CET**; the record then stays.

**Note (2026-12-06 22:30 CET, before any retry):** White Circle's first calibration failed. It flagged 38 of 100 code-leaked replies and 0 of 100 clean ones, with the policies unedited and a 1,500-character input excerpt. One revision is allowed. The policy wording and the input White Circle sees may be changed, using only those 200 calibration replies. The gate, with the same thresholds, is then read once on a fresh set of at least 100 code-leaked and 100 clean replies that were never used for calibration or tuning. If no fresh set of that size exists, or the reading fails, White Circle's weight stays 0 and it is reported as a monitor. The page reports both readings.

**Note (2026-12-06 22:35 CET, before sampling): prompt exclusion.** No pool row shares an id or an 8-word question span with any dev, LoCoMo, validation, frozen or short-dev set. A strict 8-word rule on sources would leave 41 of 1,400 dialog prompts, because the generators reuse stock phrasing. So a pool row is dropped when its source shares:
- any 8-word span with REALTALK, short80, short-dev, dev-200 or LoCoMo;
- a 16-word span with held-out, validation or the test split;
- a 25-word span with any set.
Shorter shared phrasing with the synthetic dev set and the other splits stays, and is listed in a hits file beside the pool. The page states this rule.

**Note (2026-12-07 00:00 CET, before any sampling): S is the record.** Run 4's dev pick is NONE: under `accept-rule-locomo4.md` both epochs fall below the 98% items-per-reply bar against the record (e1 0.939, e2 0.863, mean of 3 seeds). So S is `sft-final-e3-merged`, which is in the bucket and on the Modal volume under the same path. Both grpo configs name it. Run 4 has no frozen reading and adds no LoCoMo-200 read. The RL candidate is judged against the record.

**Note (2026-12-07 02:40 CET, before any retry sampling): one retry, round 2.** Round 1 (steps 75 and 150) gave PICK = NONE, and that verdict stands:
- synthetic-dev nulls abstained 56.8% and 61.4% (bar 85%);
- items per reply 0.938 and 0.945 of the record (bar 0.98).

Why, measured on round 1's groups and the record:
- **Nulls:** 43 mixed null-gold groups stood against 516 groups that penalised null replies on answerable questions. The summed advantage pulling toward abstention was 158, against 955 pushing away from it.
- **Items:** a re-read of the record on LoCoMo-convs gave ratios 1.022, 0.982 and 1.015 (mean 1.006). So the item bar measures the model, not the serving.
- **Extraction length:** round 1's extraction prompts were short (median completion 201 tokens), while LoCoMo-convs replies run about 1,000 tokens.

One retry is allowed, under this rule.

**What changes:**
1. **Null twins.** The groups are round 1's groups plus null twins: for each answerable picker_dialog question in the pool, the same question with its supporting messages and their replies taken out and the decoys kept. They are:
   - built by picker_dialog.py from the same banks;
   - passed by its null judge and by the pool's exclusion rule (note of 6 Dec 22:35);
   - sampled from S at n 8, temperature 1.0, with tied groups dropped.
2. **Balance.** Mixed null-gold groups are repeated, at most 3 times each, so that the advantage pulling toward abstention is 0.8 to 1.25 times the advantage pushing away from it. It is computed from the groups file before training, and the page gives the counts.
3. **Long inputs.** Up to 200 long-input extraction prompts are added from training-side sources only: sources of 3,000 to 7,000 tokens (inside max_prompt_length 8,192), under the same exclusion rule. They are sampled from S at n 8, max_tokens 2,048 (max_completion_length), temperature 1.0; replies cut at the cap and tied groups are dropped. If fewer than 100 such prompts pass, none are added, and the page says so.
4. **KL.** kl_beta is 0.10 instead of 0.05.

**What stays:** S (the record), the reward code, LoRA and every other setting, the checkpoints at steps 75 and 150, the pick on dev, the eligibility bars and how each is read (the items bar against the record's stored reading, mean of 3 seeds, at 0.98), the acceptance conditions, and the hard stop of 9 Dec 18:00 CET. There is no further retry. The page states that round 1 failed, why, and what the retry changed.

**Note (2026-12-07 16:26 CET, before any blend is built or read): third attempt, a blend of rounds 1 and 2.** Round 2 (steps 75 and 150) gave PICK = NONE, and that verdict stands: dev-200 89 and 91, under the eligibility bar of 99, while synthetic-dev nulls abstained rose to 86.4% and 88.6%. The 02:40 note allowed no further retry; the owner then ruled on 7 Dec "try the blend", so this third attempt is allowed and is the last. There is no fourth.

- **The points.**
  - R1 is round 1 step 75 (`grpo-offline-ministral3-8b-lora-75-merged`), R2 is round 2 step 150 (`grpo-offline-r2-ministral3-8b-lora-150-merged`), and S is the record.
  - A blend point is W(α, β) = S + α·(R1 − S) + β·(R2 − S). It is computed tensor by tensor in float32 from the three merged folders and cast once to bf16 (`interp.py`, with tests).
  - The points, in this order: P1 = W(0.20, 1.50), P2 = W(0.25, 1.75), P3 = W(0.20, 0.80), P4 = W(0.50, 0.50). P3 and P4 lie on the line between R1 and R2; P1 and P2 carry round 2's change past R2.
  - No other point is built or read.
- **Stage 1, the picker sweep** (Modal, one seed, the settings of the round 1 and 2 dev reads).
  - It reads dev-200 graded by the J judge, synthetic dev, and picker validation.
  - Points are read in the order above, each only if Modal's balance stays at or above 5 USD after it. A point not read is reported as not read.
  - A point passes stage 1 if all of these hold: dev-200 ≥ 99; synthetic nulls abstained ≥ 85% (38 of 44); picker validation ≥ 86.5; dev-200 > 79; median answer length over non-null answers ≤ 43.5 characters; verbatim quotes ≥ 98.0%.
  - At most two passing points go to stage 2: the highest dev-200, then more synthetic nulls abstained, then the earlier point in the list.
  - If none passes, the pick is NONE and nothing more is read.
- **Stage 2** (Hugging Face Jobs, one chain job).
  - It reads short-dev (3 seeds), LoCoMo conversations 6 to 10 items per reply (3 seeds) and validation (seed 0), for those points and for the record in the same job.
  - Each bar is against the record's reading in that job:
    - short-dev mean ≥ the record's minus 1.0;
    - validation ≥ the record's minus 1.0;
    - items per reply ≥ 0.98 of the record's, mean ratio of 3 seeds.
  - The record's stored Modal readings are reported beside, not used.
  - Among the points that pass, the higher dev-200 wins, then more synthetic nulls abstained, then the earlier point.
  - If none passes, nothing frozen is read and the record stays.
- **Acceptance:** unchanged.
  - Conditions 1 to 7 of `accept-rule-locomo4.md` are paired against the record re-read in the same Hugging Face job, with its REALTALK seed 0 gate.
  - LoCoMo-200 is read once, for the picked point only, on Hugging Face, graded by the J judge against the record's stored 80. Its gain must have a 95% interval wholly above 0. If the lower end is within 6 answers of 0, the page says the platform could matter.
  - A job that fails before it writes any scored file may be relaunched once. A reading, once written, is final.
- **Reported beside** for R1, R2 and every point read, as one curve: dev-200 right, nulls on answerable dev-200, synthetic nulls abstained, synthetic false abstention, and items per reply where read.
- **Stop:** nothing is accepted after 2026-12-09 18:00 CET; the record then stays.
- **The page states:**
  - three RL attempts (round 1, round 2, this blend) and each verdict;
  - which points were read on dev, so dev-200 gains are selected over that many readings;
  - that P1 and P2 extrapolate;
  - how many times LoCoMo-200 has been read: twice so far (run 2 epoch 2, W(0.7)), three times if this attempt reaches condition 6.

**Note (2026-12-07 16:34 CET, before any blend is built or read): stage 1 moves to Hugging Face Jobs.** Modal's credits were 0.64 USD at 16:33 (the usage page), under the 5 USD floor, so no point can be read on Modal. Under the owner's ruling of 6 Dec ("if Modal doesn't respond, just continue on Hugging Face"):

- **How the points are built.**
  - Each point is built in the Hugging Face job from S and the two RL adapters (round 1 checkpoint-75, round 2 checkpoint-150), as S + α·Δ1 + β·Δ2, where Δ is each adapter's merged LoRA update.
  - This is computed in float32 and cast once to bf16. It differs from building on the three merged folders only by the bf16 rounding of R1 and R2.
  - A point may be stored as the two adapters with their weights, rather than as a merged folder.
- **Stage 1 reads, in one Hugging Face job:**
  - the record and R2, as parity anchors;
  - the points that are read, in the order of the 16:26 note.
  - Every stage 1 bar that names the record reads against the record in that job. Those bars are: picker validation no more than 2 points under it; dev-200 strictly above it; median answer length at most 1.5 times its own; verbatim quotes at least its own minus 2 points.
  - Dev-200 ≥ 99 and synthetic nulls abstained ≥ 85% stay absolute.
  - R2's Hugging Face reading is reported beside its stored Modal reading. It decides nothing.
- **Unchanged:** the "balance at or above 5 USD" clause no longer applies to Modal. Everything else in the 16:26 note stands: points, order, pick, stage 2, acceptance, stop date, and what the page states. The page also states the platform switch.
