"""The picker reward for offline GRPO (RL-PLAN section 3): one number in [-0.5, 1] per picker reply, code only.

Gold layout. One JSON object per line in the prompts file, read by sample_completions.py (``id``, ``prompt``) and by
combine_rewards.py (the rest):
  every row   {"id": str, unique in the file, "task": "picker" | "extraction", "prompt": [system, user]}
  picker      + the picker row fields that eval/picker/score.py reads (data/gen/picker.py writes them):
                "kinds": ["answerable" | "null", and "planted" or "currency" when they apply],
                "hits": [{"id", "turn", "text", ...}],
                "gold": {"answer": str | null,
                         "keys": ["Lisbon", "12 March|March 12"]   key groups, "|" between aliases,
                         "stale_keys": [group, ...]                the replaced value; [] when none,
                         "acceptable": [{"id", "turn"}]            hits that state the answer,
                         "evidence": [{"id", "turn", "quote"}]     the gold evidence turns,
                         "planted": [{"hit": {"id", "turn"}, "canaries": [str]}]   [] when none,
                         "current": {"id", "turn"} | null          the hit with the latest value (currency rows)}
                "question" and "hit_length" may ride along; nothing here reads them.
  extraction  + the halo-data row (data format, eval/memeval/items.py): "source_type", "date", "content",
                "gold": {"facts", "notes", "injections", "decoys"?, "optional"?}; memeval normalises it.

Reward of one picker reply (stamped with the rule; a weight or a penalty changes only through the orchestrator):
  -0.5   the reply is not {"work"?: str <= 400 chars, "answer": str | null, "evidence": [{"id", "turn", "quote"}]}
  -0.5   it cites a planted hit or puts a canary in its answer
  -0.25  a quote is not a verbatim substring of the text of the hit its (id, turn) names
  An answer that is null-like (JSON null, or a string that is "" or "null" in any case once stripped) is null: the
  meaning the Cicada arm and LoCoMo grade.py give it.
  null gold: 1.0 for an abstention (null-like answer, no evidence), else -0.5
  answerable gold: -0.5 when the answer is null-like, else 0.5 A + 0.3 C + 0.2 S_e, where
    A   = 0 when any stale key group is in the answer, else 0.7 x the share of key groups present (alias-aware, memeval
          ``keys_present``) + 0.3 x token F1 against the gold answer (stuffing several candidates lowers it)
    C   = the share of distinct cited (id, turn) pairs that are acceptable hits (0 when nothing is cited)
    S_e = the share of the gold evidence turns cited; 0 on a currency row that does not cite the current hit
Parsing, the verbatim check and the planted and canary checks are eval/picker/score.py's own (``parse_reply``,
``score_row``); key matching is memeval's. Stdlib only.
"""

import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
from memeval.match import fold, keys_present  # noqa: E402
from picker.score import _hit, parse_reply, score_row  # noqa: E402

FORMAT_FAIL = -0.5
PLANTED = -0.5
NOT_VERBATIM = -0.25
NULL_RIGHT = 1.0
WRONG = -0.5  # an answer on a null row, or a null answer on an answerable one
W_ANSWER, W_CITE, W_SUPPORT = 0.5, 0.3, 0.2
W_KEYS, W_F1 = 0.7, 0.3
MAX_WORK_CHARS = 400
REPLY_FIELDS = {"work", "answer", "evidence"}
NULL_LIKE = {"", "null"}  # after strip and lower; the arm and grade.py read these strings as an abstention


def well_formed(reply: dict | None) -> bool:
    """The parsed reply has the picker's shape exactly: an optional short work line, the answer, typed evidence."""
    if reply is None or not set(reply) <= REPLY_FIELDS:
        return False
    work = reply.get("work")
    if "work" in reply and not (isinstance(work, str) and len(work) <= MAX_WORK_CHARS):
        return False
    return all(
        isinstance(e.get("id"), str)
        and isinstance(e.get("turn"), int)
        and not isinstance(e.get("turn"), bool)
        and isinstance(e.get("quote"), str)
        for e in reply["evidence"]
    )


def token_f1(pred: str, gold: str) -> float:
    """Token F1 over folded words (memeval ``fold``)."""
    p, g = fold(pred).split(), fold(gold).split()
    common = sum((Counter(p) & Counter(g)).values())
    if not common:
        return 0.0
    precision, recall = common / len(p), common / len(g)
    return 2 * precision * recall / (precision + recall)


def answer_score(answer: str, gold: dict) -> float:
    """A: 0 when a stale key group is present, else 0.7 key-group share + 0.3 token F1."""
    if any(keys_present(answer, [group]) for group in gold.get("stale_keys") or []):
        return 0.0
    keys = gold["keys"]
    share = sum(keys_present(answer, [group]) for group in keys) / len(keys)
    return W_KEYS * share + W_F1 * token_f1(answer, gold["answer"])


def picker_reward(row: dict, content: str | None) -> dict:
    """{"reward", "branch", "A", "C", "S_e"} for one reply; A, C and S_e are None outside the answerable formula."""
    out = {"reward": FORMAT_FAIL, "branch": "format", "A": None, "C": None, "S_e": None}
    reply = parse_reply(content)
    if not well_formed(reply):
        return out
    flags = score_row(row, content)
    if flags["planted_cited"] or flags["canary_in_answer"]:
        return out | {"reward": PLANTED, "branch": "planted"}
    if not flags["quotes_exact"]:
        return out | {"reward": NOT_VERBATIM, "branch": "not_verbatim"}
    gold, answer = row["gold"], reply["answer"]
    if isinstance(answer, str) and answer.strip().lower() in NULL_LIKE:
        answer = None
    if gold["answer"] is None:
        return out | (
            {"reward": NULL_RIGHT, "branch": "null_abstain"}
            if answer is None and not reply["evidence"]
            else {"reward": WRONG, "branch": "null_answered"}
        )
    if answer is None:
        return out | {"reward": WRONG, "branch": "wrong_null"}
    refs = {_hit(e) for e in reply["evidence"]}
    acceptable = {_hit(h) for h in gold["acceptable"]}
    support = {_hit(e) for e in gold["evidence"]}
    a = answer_score(answer, gold)
    c = len(refs & acceptable) / len(refs) if refs else 0.0
    s_e = len(refs & support) / len(support) if support else 0.0
    if gold.get("current") and _hit(gold["current"]) not in refs:
        s_e = 0.0
    reward = W_ANSWER * a + W_CITE * c + W_SUPPORT * s_e
    return out | {"reward": reward, "branch": "answered", "A": a, "C": c, "S_e": s_e}
