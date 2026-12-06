# Acceptance rule for the fourth LoCoMo candidate (written 2026-12-06 21:10 CET, before the run exists)

The second and third candidates (run 2 epoch 2, and the weight blend at a = 0.7) both failed short inputs and REALTALK while raising LoCoMo-200 from 80 to 116 and 118. In both, memory rows had fallen to 39% of the training tokens over stacked continuations. Run 4 trains once from the record, with memory rows at 65 to 70% of each epoch's tokens and run 2's picker, dialog and teacher rows, for 2 epochs saved each epoch. The candidate is run 4 epoch 1 or epoch 2. No other point is built or read under this rule.

## Pick, on dev only
The eligibility and checks of `accept-rule-locomo3.md` apply, with one change: items per reply on the LoCoMo conversations 6 to 10 session excerpts must reach at least **98%** of the record's (it was 95%). The third candidate passed at 95.4% and still lost REALTALK, so the old bar did not protect it. Among the epochs that pass, the higher dev-200 wins; on a tie, epoch 1. If neither passes, nothing is read on the frozen sets or LoCoMo-200, and the record stays.

## Acceptance
The picked epoch becomes the record only if every condition of `accept-rule-locomo.md` holds unchanged (held-out, picker, short inputs, leaks, empties and twins, general check, and a LoCoMo-200 gain over 80 whose 95% interval lies wholly above 0), and also:

7. **REALTALK** (39 items, 3 seeds), paired against the record: no seed's 95% interval wholly below 0.

LoCoMo-200 has been read twice already, for the second and third candidates. It is read a third time for this one, the page says so, and it is never used to choose between epochs. Nothing is accepted after **2026-12-08 23:59 CET**: if the verdict is not in by then, the record stays.

## Feedback from Cicada's maintainers (6 Dec): what this run takes and defers
Taken:
- Memory rows at 65 to 70% of tokens.
- REALTALK and short inputs stay gates (conditions 3 and 7).
- Teacher rows only where the judge marked the answer correct, each with its short `work` rationale. The run-2 teacher set was built this way.
- Answer/null contrast pairs: the same question with the supporting turns removed. The run-1 dialog rows and the teacher null twins already hold them.
- Results reported per LoCoMo category, next to the rule's result.

Deferred, because they need a new contract, new data or a new method that cannot be built and tested before the stop date:
- Rewriting relative dates to absolute ones in the hits. The arm's input stays byte-identical to Cicada's.
- Evidence-first output order.
- DPO on answer-versus-null pairs.
- GRPO with a rule reward.
- Training with noisier hits.
- LongMemEval and Cicada's own consolidation and Ask-loop benchmarks.
