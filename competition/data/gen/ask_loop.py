"""Cicada's Ask loop, run against any model and any tool runner, with the limits and messages Cicada's ANSWERS.md
gives (7 Dec 2026, from Cicada's api/services/ask_loop.py):

- Every step is a fresh two-message call: the constant system prompt and one user message holding the day, the
  message and every result so far (`<result n="k" tool="..." args="...">` blocks). So each step is one training row.
- A reply is ONE JSON object, either {"calls": [...]} (1 to 3) or {"answer": ...}.
- Limits: 6 model calls, 10 tool calls, 3 a step, 6,000 characters a result, 48,000 in all. Past a limit the user
  message ends with the "No more tool calls" line and the model must answer.
- A reply that is not one JSON object of the two kinds is asked again once with RETRY; a second bad reply ends the
  loop (Cicada then falls back to the single prompt; here the trace ends with status "fallback").
- A reply holding both calls and an answer runs its calls and drops the answer, unless no more calls are allowed, when
  the answer is kept (Cicada PR #1260). Such replies are flagged "mixed".

`run_loop(question, today, model, tools)` is a library function: `model(messages) -> str` and
`tools(tool, args) -> str` are injected, so the same loop drives a teacher, a served candidate or a script.
"""

import datetime as dt
import json
import re
from dataclasses import dataclass
from pathlib import Path

SHARE = Path(__file__).resolve().parent / "cicada_share"
LOOP_SYSTEM = (SHARE / "ask-loop-system-prompt.txt").read_text()
SINGLE_SYSTEM = (SHARE / "ask-single-prompt-system.txt").read_text().rstrip("\n")  # Cicada sends it without one
RETRY = "Your last reply was not one JSON object of the two kinds. Reply again with one JSON object only."
NO_MORE = "No more tool calls: {why}. Answer now from what the results above hold, as the answer object (reply 2)."
WHY_CALLS = "the limit of {n} calls is spent"
WHY_SIZE = "the results are as long as one answer may read"
WHY_TIME = "the time for this answer is up"
WHY_STEPS = "this is the last step"
CUT = "\n[... {n:,} more characters]"
ANSWER_KEYS = ("answer", "confidence", "used_entities", "used_conversations", "gaps")


@dataclass(frozen=True)
class Limits:
    model_calls: int = 6
    tool_calls: int = 10
    per_step: int = 3
    result_chars: int = 6000
    total_chars: int = 48000


LIMITS = Limits()


def today_line(today):
    d = dt.date.fromisoformat(today)
    return f"Today is {d.isoformat()} ({d.strftime('%A')})."


def clip(text, limit=6000):
    """A tool result as the loop shows it: past `limit` characters, the first `limit` (trailing space stripped) and a
    marker counting the rest."""
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + CUT.format(n=len(text) - limit)


def result_block(n, tool, args, text):
    """One result as Cicada writes it: args JSON-encoded (keys sorted, non-ASCII kept), then encoded again."""
    inner = json.dumps(args, ensure_ascii=False, sort_keys=True)
    return f'<result n="{n}" tool="{tool}" args={json.dumps(inner)}>\n{text}\n</result>'


def user_message(question, today, results, stop=None):
    """The step's user message: results are [(tool, args, text)] in call order, text already clipped; `stop` the
    reason no more calls are allowed, if any. Ends with no newline after the stop line."""
    head = f"{today_line(today)}\n\nMessage: {question}\n"
    blocks = [result_block(n, t, a, x) for n, (t, a, x) in enumerate(results, 1)]
    user = head + ("\n" + "\n\n".join(blocks) + "\n" if blocks else "")
    if stop:
        user += "\n" + NO_MORE.format(why=stop)
    return user


def parse_reply(text):
    """(object, how): the reply read as Cicada reads it. `how` is "calls", "answer", "mixed" or "bad".
    A code fence around the object is tolerated; anything else around it, or a second object, is not."""
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
    except ValueError:
        return None, "bad"
    if not isinstance(obj, dict):
        return None, "bad"
    calls = obj.get("calls")
    has_calls = isinstance(calls, list) and len(calls) > 0
    has_answer = "answer" in obj and isinstance(obj.get("answer"), str) and obj["answer"].strip() != ""
    if has_calls and not all(isinstance(c, dict) and isinstance(c.get("tool"), str) for c in calls):
        return None, "bad"
    if has_calls and has_answer:
        return obj, "mixed"
    if has_calls:
        return obj, "calls"
    if has_answer:
        return obj, "answer"
    return None, "bad"


def strict_one_object(text):
    """Whether the reply text is exactly one JSON object and nothing else (no fence, no prose)."""
    s = (text or "").strip()
    if not s.startswith("{"):
        return False
    try:
        obj, end = json.JSONDecoder().raw_decode(s)
    except ValueError:
        return False
    return isinstance(obj, dict) and end == len(s)


def canonical(obj, how):
    """The reply re-written the way the example trajectory writes it: calls as {"calls": [{"tool", "args"}]}, an
    answer with its five keys in order."""
    if how == "calls":
        return json.dumps({"calls": [{"tool": c["tool"], "args": c.get("args") or {}} for c in obj["calls"]]})
    out = {k: obj[k] for k in ANSWER_KEYS if k in obj}
    return json.dumps(out, ensure_ascii=False)


def run_loop(question, today, model, tools, limits=LIMITS):
    """Run the loop once. Returns a trace:
    {"status": "answer" | "fallback" | "no_answer", "answer": final answer object or None,
     "steps": [{"user", "reply", "how", "stop", "retry"?}], "results": [(tool, args, clipped text)], "result_steps":
     [the model call whose reply asked for each result], "model_calls", "tool_calls", "mixed": count, "bad": count}.
    A step's "user" is the exact user message of that call (a retry's carries the RETRY line)."""
    results, steps, result_steps = [], [], []
    model_calls = mixed = bad = 0
    stop = None
    while model_calls < limits.model_calls:
        if stop is None:  # checked in Cicada's order; the first that holds stays
            size = sum(len(result_block(n, t, a, x)) for n, (t, a, x) in enumerate(results, 1))
            if len(results) >= limits.tool_calls:
                stop = WHY_CALLS.format(n=limits.tool_calls)
            elif size >= limits.total_chars:
                stop = WHY_SIZE
            elif model_calls == limits.model_calls - 1:
                stop = WHY_STEPS
        user = user_message(question, today, results, stop)
        obj, how = None, "bad"
        for attempt in (user, user + "\n\n" + RETRY):
            if model_calls >= limits.model_calls:
                break
            reply = model([{"role": "system", "content": LOOP_SYSTEM}, {"role": "user", "content": attempt}])
            model_calls += 1
            obj, how = parse_reply(reply)
            steps.append({"user": attempt, "reply": reply, "how": how, "stop": stop, "retry": attempt is not user})
            if how != "bad":
                break
            bad += 1
        if how == "bad":
            return _trace("fallback", None, steps, results, model_calls, mixed, bad, result_steps)
        if how == "mixed":
            mixed += 1
            if stop:
                return _trace("answer", obj, steps, results, model_calls, mixed, bad, result_steps)
        if how == "answer":
            return _trace("answer", obj, steps, results, model_calls, mixed, bad, result_steps)
        if stop:  # calls past a limit are not run; the loop has no answer
            return _trace("no_answer", None, steps, results, model_calls, mixed, bad, result_steps)
        room = min(limits.per_step, limits.tool_calls - len(results))
        for c in obj["calls"][:room]:  # calls past the room are dropped silently, as in Cicada
            args = c.get("args") if isinstance(c.get("args"), dict) else {}
            results.append((c["tool"], args, clip(tools(c["tool"], args), limits.result_chars)))
            result_steps.append(model_calls)
    return _trace("no_answer", None, steps, results, model_calls, mixed, bad, result_steps)


def _trace(status, answer, steps, results, model_calls, mixed, bad, result_steps):
    return {
        "status": status,
        "answer": answer,
        "steps": steps,
        "results": results,
        "model_calls": model_calls,
        "tool_calls": len(results),
        "mixed": mixed,
        "bad": bad,
        "result_steps": list(result_steps),
    }


def shown_ids(results):
    """Every ep_ id and page id the results showed."""
    out = set()
    for _, _, text in results:
        out |= set(re.findall(r"\bep_\d{4}-\d{2}-\d{2}_\d{3}\b", text))
    return out


OTHER_HEADER = (
    "OTHER CONVERSATIONS (word for word, found by searching every conversation for the question's words; no page "
    "above cites these lines, so they may be about something else; each names its conversation's id; oldest first, "
    "so the last line on a subject is the latest said):"
)
OWNER_SUFFIX = " (the person this memory belongs to)"


def single_prompt_user(question, today, lines):
    """The single prompt's user message (Cicada's ask_service._build_prompt layout) for a bank with no pages: no
    entity blocks, and `lines` [(day, episode id, who, text)] as OTHER CONVERSATIONS, oldest first. How Cicada lays
    out an empty context (0 entities) was not shown: here the OTHER CONVERSATIONS block follows the context line
    after one blank line."""
    head = f"QUESTION:\n{question}\n\nCURRENT LOCAL DAY: {today}\nRETRIEVED MEMORY CONTEXT (0 entities):\n\n"
    if not lines:
        return head.rstrip("\n")
    body = [f'- {d} [{eid}], not yet read by Sleep, {who}: "{text}"' for d, eid, who, text in sorted(lines)]
    return head + OTHER_HEADER + "\n" + "\n".join(body)
