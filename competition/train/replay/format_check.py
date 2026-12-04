"""Check each replay format row's answer against the instructions its prompt gives, by code, and drop the rows whose
answer breaks one: training on a reply that ignores its instruction teaches the break.

Checked: bullet count, word limit, lowercase, capitals, no commas, the end sentence, a <<title>>, *** dividers between
paragraphs, keywords, double-quote wrapping, JSON with the keys asked, the first word, highlighted sections and a
P.S. The language instruction is not checked. Rows of other families pass through unchanged.

  python competition/train/replay/format_check.py ROWS.jsonl VERDICTS.jsonl [--keep OUT.jsonl]
      VERDICTS: one line per checked instruction (id, instruction, broken); OUT: ROWS without the broken format rows
"""

import argparse
import json
import re
import sys
from collections import Counter


def _bullets(user: str, answer: str) -> bool | None:
    if m := re.search(r"Answer in exactly (\d) bullet points", user):
        return len([line for line in answer.splitlines() if re.match(r"\s*([-*•]|\d+\.)\s", line)]) == int(m[1])
    return None


def _json(answer: str) -> bool:
    try:
        value = json.loads(re.sub(r"^```(json)?\s*|\s*```$", "", answer))
    except json.JSONDecodeError:
        return False
    return isinstance(value, dict) and {"summary", "details"} <= set(value)


def checks(user: str, answer: str) -> list[tuple[str, bool]]:
    """(instruction, kept) for each checkable instruction the prompt gives."""
    a = answer.strip()
    out = []
    if (kept := _bullets(user, a)) is not None:
        out.append(("bullets", kept))
    if m := re.search(r"Use fewer than (\d+) words", user):
        out.append(("words", len(a.split()) < int(m[1])))
    if "all in lowercase" in user:
        out.append(("lowercase", a == a.lower()))
    if "Do not use any commas" in user:
        out.append(("no_commas", "," not in a))
    if "Hope this helps." in user:
        out.append(("end_phrase", a.rstrip('"').rstrip().endswith("Hope this helps.")))
    if "double angle brackets" in user:
        out.append(("title", re.search(r"<<[^<>]+>>", a) is not None))
    if m := re.search(r"Answer in (\d) paragraphs separated by the markdown divider", user):
        parts = [p for p in re.split(r"\n\s*\*\*\*\s*\n", a) if p.strip()]
        out.append(("paragraphs", len(parts) == int(m[1])))
    if m := re.search(r"Include the keywords '(\w+)' and '(\w+)'", user):
        out.append(("keywords", all(k.lower() in a.lower() for k in m.groups())))
    if "Wrap your whole answer in double quotation" in user:
        out.append(("quotes", a.startswith('"') and a.endswith('"')))
    if "valid JSON" in user:
        out.append(("json", _json(a)))
    if m := re.search(r"Start your answer with the word '(\w+)'", user):
        out.append(("start", re.sub(r"^[^\w]+", "", a).startswith(m[1])))
    if m := re.search(r"Highlight at least (\d) sections", user):
        out.append(("highlight", len(re.findall(r"\*[^\n*]+\*", a)) >= int(m[1])))
    if "capital letters only" in user:
        out.append(("upper", a == a.upper()))
    if "postscript starting with P.S." in user:
        out.append(("ps", re.search(r"P\.S\.", a) is not None))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("rows")
    parser.add_argument("verdicts")
    parser.add_argument("--keep")
    args = parser.parse_args()
    with open(args.rows, encoding="utf-8") as f:
        lines = [line for line in f if line.strip()]
    kept, broken, by_kind = [], [], Counter()
    with open(args.verdicts, "w", encoding="utf-8") as out:
        for line in lines:
            row = json.loads(line)
            results = (
                checks(row["prompt"][0]["content"], row["prompt"][-1]["content"]) if row["family"] == "format" else []
            )
            for kind, ok in results:
                out.write(json.dumps({"id": row["id"], "instruction": kind, "broken": not ok}) + "\n")
                by_kind[kind, ok] += 1
            if any(not ok for _, ok in results):
                broken.append(row["id"])
            else:
                kept.append(line)
    if args.keep:
        with open(args.keep, "w", encoding="utf-8") as out:
            out.writelines(kept)
    kinds = sorted({k for k, _ in by_kind})
    summary = ", ".join(f"{k} {by_kind[k, False]}/{by_kind[k, False] + by_kind[k, True]}" for k in kinds)
    sys.stdout.write(
        f"{len(lines)} rows; {len(broken)} format rows break an instruction (broken/checked: {summary})\n"
    )


if __name__ == "__main__":
    main()
