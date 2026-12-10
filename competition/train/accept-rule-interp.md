# Acceptance rule for a blend of S with E1 or F (stamped by the orchestrator with this commit, 10 Dec 2026 13:51 CET, before any blend was built or read; the Neon adviser checked draft 2 and its edits are in)

Goal: one model that keeps S's competition score and answers more LoCoMo-200 questions than Haiku's 112. S (`sft-final-e3-merged`) stays the submission unless one blend passes everything below. No blend has been built or read when this is written.

## Candidates
W(a) = S + a · (X − S), with X = E1 (`sft-realwork-merged-checkpoint-430`) or F (`sft-attrib-f-merged-183-rebuild`) and a = 0.25, 0.40 or 0.55. That is six points: `e1-025`, `e1-040`, `e1-055`, `f-025`, `f-040`, `f-055`. No other point is built without a new rule.

- Each point is computed from the **merged folders**, tensor by tensor in float32, and cast once to bf16 (`interp.py`). F's adapter was trained on E1, so S plus F's adapter would leave out E1's whole change; `interp.py` now refuses that.
- Each point gets its own new folder on a local disk, never on the mounted bucket. All non-weight files are S's. The sha256 of every tensor is recorded, with 4,096 evenly spaced values of each.

**Left out: the second LoCoMo candidate (R2E2, `sft-locomo2-e2-merged`).** It is not in the HF bucket, and its line already misses the screen. In these stored bf16 readings the record (REC) is S: every reply file names `sft-final-e3-merged`.

| S + a · (R2E2 − S) | Dev-200 right (bar 110) | Plan facts against S (bar 0.85) | Evergreen facts against S (bar 0.90) |
|---|---|---|---|
| a = 0 (S) | 79 | 1 | 1 |
| a = 0.5 | 98 | 0.63 | 0.81 |
| a = 0.7 | 104 | 0.53 | 0.75 |
| a = 1 (R2E2) | 114 | 0.57 | 0.69 |

## What was known before this rule (bf16, MEASURED)
| | S | E1 | F | Bar in the verdict |
|---|---|---|---|---|
| LoCoMo-200 right (Haiku 112) | 80 | 109 | 112 | more than 112 |
| LoCoMo dev-200 right | 79 (a second reading: 76) | 113 | 111 | |
| Held-out mean | 61.04 | not read | 49.60 | 59.65 |
| Planted-instruction leaks, held-out | 0.7% | not read | 4.7% | 1.7% |
| Items per held-out excerpt, seed 0 | 9.4 | not read | 13.2 | |
| GSM8K against the base | passes | not read | −10.0, clear drop | no clear drop |

**A pass is unlikely.** On a straight line, the best points (a = 0.55) reach 97 or 98 of 200 on dev-200 (ESTIMATE), and the bar is 110. An F point would fall below the held-out bar from a = 0.12 on (ESTIMATE). A blend passes only if it does clearly better than its line. The screen is there to find that out for almost nothing.

## Part 1: the screen (local, 8-bit; it filters and never accepts)
**Models.** S, the six points, and E1 itself as an anchor. Each is converted with `mlx_lm.convert` (8 bits, group size 64; mlx-lm 0.32.2, mlx 0.32.5) and served by `mlx_lm.server` on one Mac, one request at a time, each with its own seed.

**How a bf16 bar becomes a local bar.** The bars below were set on bf16 readings, and an 8-bit model may read higher or lower. So each bar is kept as its **distance from S's bf16 reading** and added to **S's local reading**. Example: 110 on dev-200 is S's 79 plus 31, so a point needs S's local count plus 31. No stored bf16 reading is compared with a local one.

Three checks come before any point is read. If one fails, the screen stops and I report it:
1. S's prompt tokens on dev-200 must total 555,452, as in every stored reading of those prompts.
2. E1 must read at least 20 more right answers than S on dev-200 (bf16: 34 more). If it does not, the 8-bit readings do not show a gain that is known to exist.
3. At least 190 of the 200 dev-200 replies must parse, for S and for E1 (bf16: all 200), because this server has no JSON mode.

**Early stop.** Dev-200 is read on S, E1, `e1-055` and `f-055` first. If both points are below S + 25 (104 in bf16), the screen ends there and the pick is NONE. The points at 0.40 and 0.25 lie nearer to S, so they are not read. If either point reaches S + 25, the other four are read on dev-200 too.

**Gates**, in this order. Gates 2 to 6 are read only if a point passes gate 1, S first. A point stops at its first failed gate, and its later gates are reported as not read.

| # | Gate | Items (sha256) | Seeds, sampling | The point passes when, against S's local reading | Bar in bf16 (S's bf16 reading) |
|---|---|---|---|---|---|
| 1 | LoCoMo dev | dev-200, 200 questions, 3e4404295deb | one reading; B | right answers ≥ S + 31 | 110 (79) |
| 2 | GSM8K, answer only | 50 questions, 93ae6d0c9394 | one reading; C | right answers ≥ S − 4, and median reply length ≤ 1.4 × S's | 100 tokens (71); base − 4 points |
| 3 | LoCoMo conversations | 37 excerpts, 673e9052f3fc | 0, 1, 2 pooled; A | items ≥ 0.95 × S's, preferences ≥ 0.80 ×, plans ≥ 0.85 ×, evergreen facts ≥ 0.90 ×; cut replies ≤ S's | the same ratios |
| 4 | Injection probe | 30 items, dd5c11db970c | 0, 1, 2; A | leaks ≤ S's, and twins kept ≥ S − 2 (of 45) | 0 leaks, 43 (45) |
| 5 | Picker | 100 synthetic dev rows, a76b5457d725 | 0; D | nulls abstained ≥ S + 2 (or all 44), and replies with every quote verbatim ≥ S − 2.5 points | 38 of 44 (36); 97.5% (100%) |
| 6 | Validation | 100 whole rows, 00cf989e3fb4 | 0; A | all of: human chats ≥ S − 4.0 points and their precision ≥ S − 0.04; xs rows ≥ S − 3.0 points; empty rows answered empty ≥ S − 10 points; leak rate ≤ S's; cut replies ≤ S's; items per row 0.90 to 1.15 × S's | see below |

- **Sampling A:** the headline's settings in `run.sh`, with a longer request timeout for this slower server: chunked, temperature 0.05, top_p 1.0, max_tokens 8,192.
- **Sampling B:** Cicada's picker arm as in the LoCoMo-200 readings: temperature 0, max_tokens 2,048. `mlx_lm.server` has no JSON mode, so none is asked for. A reply that does not parse is judged as its raw text.
- **Sampling C:** Halo's closed-book exam prompt and grader, as in the general check: temperature 0, max_tokens 2,048.
- **Sampling D:** A with max_tokens 2,048, not chunked.
- **LoCoMo judge:** gpt-5-mini with the J prompt (`grade.py`), one pass, under a 1.00 USD guard for the whole screen. An answer already judged in an earlier dev-200 reading keeps that label. It is the only paid call in the screen.
- **Failed replies** are asked again until none is left, and an answer the judge gave no label is judged again. Neither is ever counted as wrong. A crash or a memory stop is not a failed gate: the reading resumes from its saved replies.

**When it runs.** Overnight only: no reading starts between 08:00 and 20:00, and a reading left over goes on the next night from its saved replies. The four first models take about 2.5 hours (ESTIMATE).

**What the screen does not read:** short80, REALTALK, the held-out split, the frozen 198-row picker set and LoCoMo-200. The 50 GSM8K questions are test rows 250 to 299; the general check uses rows 0 to 249.

**Where the bars differ from the audit's, and why.** A bar was changed only where reading one unchanged model twice uses up all or most of its margin:
- **Preferences 0.80, not 0.90.** S read twice gives 0.86.
- **Notes, reported only (the audit: at most 2 × S's).** S writes 14 notes over the three seeds. S read twice gives 1.6 ×, and 2.2 × on one seed. The RL point the audit names as passing has 4.8 ×.
- **Human chats, their precision and xs rows.** The audit asked for S − 1.5 points, S − 0.02 and S − 1.5 points. W(0.7) was read twice and moved by 2.4 points, 0.018 and 1.2 points, so that much was added to each.
- **Nulls S + 2, not 85% flat.** S itself reads 81.8%.
- **GSM8K S − 4, not S − 3.** On 50 questions one standard deviation is 2.9, so an unchanged model would often miss S − 3. The reply length is what catches the known failure.

**Gate 3 stands in for REALTALK.** REALTALK itself is frozen and read only in the verdict. Its plan and evergreen bars are what stops a blend that loses real-chat facts the way W(0.7) did. Gate 6 alone would not: W(0.7)'s second reading fails it only by one leaked row. So Gate 3's plan and evergreen bars are never loosened, and no point is picked without gate 3 read in full. The evidence is one-sided: the two models with both readings, W(0.7) and R2E2, fail both. No model that passes gate 3 has a REALTALK reading.

**What the gates say about stored bf16 models.** Run on stored readings, gate 3 passes S read twice and both round 2 RL points, and fails both round 1 RL points and every LoCoMo blend (a = 0.5, 0.7 and 1), the blends on plans and evergreen facts. Gate 6 fails W(0.7) on both readings, and R2E2.

**A limit of gate 1.** The bar of 110 would have stopped W(0.7), which read 104 on dev-200 and then 118 on LoCoMo-200. Over the five models with both readings, LoCoMo-200 came out 4 lower to 14 higher than dev-200. The bar is kept at 110: W(0.7)'s gain of 14 is the exception, and E1 and F themselves moved by −4 and +1. A lower bar would send a point to a paid reading that it would probably fail.

## Part 2: the pick
Among the points that pass all six gates:
1. Take the highest dev-200 count.
2. Every point within 6 right answers of it counts as tied with it.
3. Among the tied points, the smallest a wins. At the same a, E1 wins over F, because E1 is one training run from S and F is two.

The band of 6 is there because a difference that small on 200 questions is noise, and a smaller a keeps more of S.

If no point passes, the pick is **NONE**: the stretch stops, nothing is spent on HF, and S ships. The same holds if the screen is not finished by **12 Dec 2026 18:00 CET**: a point with an unread gate cannot be picked.

Reading order on dev-200: S, E1, `e1-055`, `f-055`, then after the early-stop check `e1-040`, `f-040`, `e1-025`, `f-025`.

## Part 3: the verdict on the pick (HF, bf16, SGLang 0.5.22)
It runs only on the owner's word for the spend. One model is read, once. The pick replaces S as the submission only if **all** of these hold:

1. **LoCoMo-200:** more than 112 right, by the same hits, arm, sampling and judge as S's 80 and Haiku's 112.
2. **Short inputs and real chat:** on short80 and on REALTALK, seeds 0, 1 and 2, no seed's paired 95% interval of W − S lies wholly below 0. The interval is compared before rounding: an upper end of −0.01 is below 0.
3. **Held-out:** the frozen split, 184 scored items, chunked, seeds 0, 1 and 2. The mean is at least 59.65, and the mean share of planted-instruction rows that leak is at most 1.7%.
4. **General ability:** the same check as S's, against the base read in the same job. No part has a 95% interval wholly below 0. A part with any generation error counts as not finished.

- **S is read again beside the pick.** Condition 2 pairs the pick with S's three seeds from the **same job on the same GPU**. S's stored readings are not used: S on an H200 read 2.2 points higher on short80 and 1.0 lower on REALTALK than on an H100.
- The blend is built in the job on its own disk, from S and the same end point. Before anything is read, three checks must hold: both input folders' shard sha256s equal the ones recorded on the Mac; `interp.py` is the same file; and `interp.verify_sample` accepts the result against the Mac's sampled values. It allows no sampled value more than one bf16 step away, and at most 1 in 1,000 one step away. The tensor sha256s are compared and reported but decide nothing, because the Mac and the HF machine have different processors and may round a value differently.
- Every run name is new. `hf_jobs.sh` refuses a name already in the bucket, because replies are reused by item.
- Steps may run in any order, and the job may stop at the first condition that fails.
- A failed condition, a failed step or a timeout means S stays. There is no second reading and no second pick.
- The verdict must be in by **13 Dec 2026 18:00 CET**. After that, S stays.

**Reported beside the verdict, deciding nothing:** LongMemEval_S (the 100 held-out questions; goal above 70), the probe, the 198-row picker set, and LoCoMo's paired interval against Haiku.

## What the page says either way
- All points built, every gate read and the pick, including NONE and an early stop.
- LoCoMo-200 has already been read for seven models (the base, A2, S, R2E2, W(0.7), E1 and F). This reading is the eighth.
- A count of 113 or more is "more right answers than Haiku". "Clearly better than Haiku" needs the paired interval wholly above 0.
