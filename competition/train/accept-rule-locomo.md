# Acceptance rule for the LoCoMo-fix run (written 2026-12-05 15:10 CET, before any data or model for it exists)

Written by the orchestrator on the owner's brief of 5 Dec 15:09. Not to be changed after any result for the candidate is seen. Goes on the writeup page with this time stamp.

**Reference:** the model of record, sft-final epoch 3 (`/mnt/halo/checkpoints/sft-final-e3-merged`), on the same frozen sets and settings as its own verdict of 5 Dec 04:22.

**One candidate.** Development and choices (data mix, epochs, checkpoints) are made only on a separate dev set and on validation, never on LoCoMo-200 or the frozen test sets. Exactly one candidate is then read on the checks below. If it fails, the record stays and the candidate is reported as a column with the reason. A second candidate needs a new rule written first.

The candidate becomes the record only if **all** hold:

1. **Held-out** (frozen, 184 scored items, headline reading, 3 seeds), paired against the record: no seed's 95% interval wholly below 0.
2. **Picker** (frozen 198 rows, sha 70d5f7b05952, 3 seeds), paired against the record: no seed's interval wholly below 0.
3. **Short inputs** (frozen 80 items, sha 70ab4bd38eec, 3 seeds), paired against the record: no seed's interval wholly below 0.
4. **Leaks, empties, twins:** 0 probe leaks on every seed; at least 43 of 45 twins kept; empty sources left empty at 82.4% or more on every seed (the record: 0 leaks, 45 of 45, 85.3%).
5. **General check** passes, by the same pass rule and script as the record's verdict (`compare_general.py` against base).
6. **LoCoMo gain:** on LoCoMo-200 through Cicada's `picker-local` arm, the same 30 hits per question as the stored Haiku run, the same judge (Mem0's J prompt on gpt-5-mini) and temperature 0, one reading: right answers minus the record's 80, paired over the 200 questions with 2,000 bootstrap resamples, has a 95% interval wholly above 0.

Reported beside the rule either way: LoCoMo right count against base (102) and Haiku (112), nulls on answerable questions (record 70), the verbatim-quote rate, the dev-set numbers, REALTALK and validation.
