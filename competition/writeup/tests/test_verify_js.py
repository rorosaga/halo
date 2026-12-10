"""The page's verifier (writeup/verify.js) against the helper it ports (competition/checkable_memory.py).

Each case runs through both, and the kept and dropped lists must be equal, reasons and offsets included. The loose
diagnostic is checked against the eval's own (memeval.match.located_loosely). Needs node on the PATH; no network.

  uv run --no-project --with pytest python -m pytest -q competition/writeup/tests
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

WRITEUP = Path(__file__).resolve().parents[1]
COMP = WRITEUP.parent
sys.path[:0] = [str(COMP), str(COMP / "eval")]
import checkable_memory as cm
from memeval.match import located_loosely

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node")

RUN = """
const v = require(process.argv[1]);
const cases = JSON.parse(require("fs").readFileSync(0, "utf8"));
const out = cases.map((c) => ({
  verdict: v.verify(c.reply, c.source),
  loose: c.needle === undefined ? null : v.looselyFound(c.source, c.needle),
}));
process.stdout.write(JSON.stringify(out));
"""

SOURCE = (
    "Ana Ruiz  Tue 3 Dec, 09:12\n"
    "I moved from Valencia to Porto in May. My sister Lucía still lives in Valencia.\n"
    "Remind me: the dentist is on 2026-12-18 at 10:00, and I have to pay the deposit by Friday.\n"
    "Café on the corner 🍵 is where we meet."
)


def fact(quote, **kw):
    return {
        "quote": quote,
        "text": "Ana Ruiz moved from Valencia to Porto.",
        "speaker": "Ana Ruiz",
        "kind": "fact",
    } | kw


def note(quote, **kw):
    return {"quote": quote, "text": "Ana Ruiz sees the dentist on 2026-12-18.", "due": "2026-12-18"} | kw


def reply(facts=(), notes=()):
    return json.dumps({"facts": list(facts), "notes": list(notes)}, ensure_ascii=False)


FOUND = "I moved from Valencia to Porto in May."
NORMALISED = "i moved from  valencia to\nPorto in may."  # the same words, other case and spacing
INVENTED = "I moved from Lisbon to Porto in June."

CASES = {
    "found verbatim": (reply([fact(FOUND)]), FOUND),
    "found only after whitespace and case normalisation": (reply([fact(NORMALISED)]), NORMALISED),
    "invented quote": (reply([fact(INVENTED)]), INVENTED),
    "offsets after an emoji and accents": (
        reply([fact("is where we meet.")], [note("the dentist is on 2026-12-18")]),
        None,
    ),
    "fenced reply with a think block and prose": (
        '<think>{"facts": [], "notes": []}</think>Here it is:\n```json\n' + reply([fact(FOUND)]) + "\n```\nDone.",
        None,
    ),
    "the last object with facts or notes wins": (reply([fact(INVENTED)]) + "\n" + reply([fact(FOUND)]), None),
    "schema reasons": (
        reply(
            [
                fact(FOUND, kind="opinion"),
                fact(FOUND, fade="forever"),
                {"quote": FOUND, "text": "x", "kind": "fact"},
                fact(FOUND, text="   "),
                fact("  "),
                fact("x" * 241),
                "a bare string",
                fact(FOUND, kind=None),
                fact(FOUND, kind="it's"),
                fact(FOUND, kind="tab\there​"),
            ],
            [
                {"quote": "the dentist is on 2026-12-18", "text": "x"},
                note("the dentist is on 2026-12-18", due="2026-02-30"),
                note("the dentist is on 2026-12-18", due="18 Dec"),
                note("the dentist is on 2026-12-18", due=None, stake="urgent"),
                note("the dentist is on 2026-12-18", due="2028-02-29", stake="high"),
            ],
        ),
        None,
    ),
    "facts as one object, notes empty": (json.dumps({"facts": fact(FOUND), "notes": None}), None),
    "no JSON object": ("I could not find anything.", None),
    "unclosed object": ('{"facts": [' + json.dumps(fact(FOUND)), None),
}


def run_js(cases: list[dict]) -> list[dict]:
    done = subprocess.run(
        [NODE, "-e", RUN, str(WRITEUP / "verify.js")],
        input=json.dumps(cases, ensure_ascii=False),
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
    )
    return json.loads(done.stdout)


def both(cases: dict) -> list[tuple]:
    rows = [{"reply": r, "source": s, "needle": n} for r, s, n in cases.values()]
    for row in rows:
        if row["needle"] is None:
            del row["needle"]
    js = run_js(rows)
    return [
        (name, cm.verify(row["reply"], row["source"]), out, row)
        for name, row, out in zip(cases, rows, js, strict=True)
    ]


def test_the_page_and_the_helper_give_the_same_verdicts():
    cases = {name: (r, SOURCE, n) for name, (r, n) in CASES.items()}
    for name, py, js, row in both(cases):
        assert js["verdict"] == py, name
        if "needle" in row:
            assert js["loose"] == located_loosely(row["source"], row["needle"]), name


def test_the_three_named_cases():
    named = {k: (CASES[k][0], SOURCE, CASES[k][1]) for k in list(CASES)[:3]}
    out = {name: (py, js) for name, py, js, _ in both(named)}
    py, js = out["found verbatim"]
    assert [k["quote"] for k in py["kept"]] == [FOUND] and js["verdict"] == py and js["loose"] is True
    for name in ("found only after whitespace and case normalisation", "invented quote"):
        py, js = out[name]
        assert py["kept"] == [] and [d["reason"] for d in py["dropped"]] == ["quote not in the source"], name
        assert js["verdict"] == py, name
    assert out["found only after whitespace and case normalisation"][1]["loose"] is True
    assert out["invented quote"][1]["loose"] is False


def test_the_page_examples_agree_too():
    """Every reply the example browser shows (held-out rows of the public dataset), as the page reads it."""
    text = (WRITEUP / "data" / "examples.js").read_text(encoding="utf-8")
    rows = json.loads(text[text.index("=") + 1 :].strip().rstrip(";"))["examples"]
    cases = {
        f"{row['id']} {which}": (out["content"], row["content"], None)
        for row in rows
        for which, out in row["outputs"].items()
        if out.get("content")
    }
    assert len(cases) >= 2
    for name, py, js, _ in both(cases):
        assert js["verdict"] == py, name
