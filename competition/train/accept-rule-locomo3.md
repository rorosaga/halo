# Acceptance rule for the third LoCoMo candidate (written 2026-12-06 01:09 CET, before the candidate exists)

The second candidate (run 2 epoch 2) was read under `accept-rule-locomo.md` and not accepted: it failed short inputs (two of three seeds wholly below 0) and lost about 6 points on REALTALK, while LoCoMo-200 rose from 80 to 116. The third candidate is one of: run 2 epoch 1, or the weight interpolation W(a) = record + a·(run 2 epoch 2 − record) at a = 0.5 or 0.7. No other point is built without a new rule.

## Pick, on dev only
Eligible: dev-200 (LoCoMo conversations 6 to 10) at least 99; synthetic-dev nulls abstained at least 85%; picker validation no more than 2 points under the record. Then: short-dev (50 audited short rows outside the train and frozen short sets, 3 seeds) at least the record's minus 1.0; validation (seed 0) at least the record's minus 1.0; items per reply on LoCoMo conversations 6 to 10 session excerpts at least 95% of the record's. Among those that pass, the highest dev-200; on a tie, the smaller a. If none passes, nothing is read on the frozen sets or LoCoMo-200.

## Acceptance
The picked model becomes the record only if all conditions of `accept-rule-locomo.md` hold, unchanged (held-out, picker, short inputs, leaks/empties/twins, general check, LoCoMo-200 gain over 80 with a 95% interval wholly above 0), and also:

7. **REALTALK** (39 items, 3 seeds), paired against the record: no seed's 95% interval wholly below 0.

LoCoMo-200 has already been read once, for the second candidate; it is read once more, for this one, and the page says so. It is never used to choose between the points.

**Note (2026-12-06 01:18 CET, before any model was read on it):** the short-dev audit kept 21 of 44 distinct candidate rows (none under 250 characters), not 50; the condition stands as written on those 21 rows (sha c5b60cbd6706). At that size it detects only a drop of about 9 points, so the frozen short-input check (condition 3 of the first rule) remains the real test.
