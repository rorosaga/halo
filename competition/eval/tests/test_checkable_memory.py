"""competition/checkable_memory.py: standard library only, and the same prompts, split, merge, JSON recovery and
part-by-part reading as training and the eval, so the copies in it cannot drift from the code they copy."""

import ast
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

COMP = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(COMP), str(COMP / "data"), str(COMP / "eval")]
import checkable_memory as cm
from gen import chunking
from gen.picker import PICKER_PROMPT
from gen.prompt import SYSTEM_PROMPT, build_user_message

from memeval.chunked import MemoryReader, part_bounds
from memeval.schema import _recover_object


def test_standard_library_only():
    tree = ast.parse((COMP / "checkable_memory.py").read_text())
    names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert names <= sys.stdlib_module_names, names - sys.stdlib_module_names


def test_the_prompts_are_the_frozen_ones():
    assert cm.SYSTEM_PROMPT == SYSTEM_PROMPT
    assert cm.PICKER_PROMPT == PICKER_PROMPT
    for part in (None, "2/3"):
        assert cm.user_message("web_page", "2026-01-02", "Ana", "x\ny", part) == build_user_message(
            "web_page", "2026-01-02", "Ana", "x\ny", part
        )


def _long(n_turns: int) -> str:
    return "".join(
        f"user: turn {i} " + "word " * (40 + i % 17) + ("\n\n" if i % 3 == 0 else "\n") for i in range(n_turns)
    )


def test_split_and_merge_are_the_trainings():
    for n in (5, 600, 1500, 3000):
        text = _long(n)
        for size in (chunking.CHUNK_CHARS, 5000):
            assert cm.split_chunks(text, size) == chunking.split_chunks(text, size)
    assert cm.split_chunks("a" * 100_000) == chunking.split_chunks("a" * 100_000)  # no newline at all
    chunks = ["alpha beta", "gamma delta", "beta gamma"]
    outs = [
        {"facts": [{"quote": "alpha"}, {"quote": "nope"}], "notes": [{"quote": "beta"}]},
        None,
        {"facts": [{"quote": "beta"}, {"quote": "gamma"}, "junk"], "notes": None},
    ]
    assert cm.merge_outputs(chunks, outs) == chunking.merge_outputs(chunks, outs)
    assert cm.part_messages("ai_chat", "d", "o", "c", 2, 3, ["q"]) == chunking.build_chunk_messages(
        "ai_chat", "d", "o", "c", 2, 3, ["q"]
    )


def test_recover_reads_a_reply_as_the_eval_does():
    obj = {"facts": [], "notes": []}
    replies = [
        json.dumps(obj),
        "```json\n" + json.dumps(obj) + "\n```",
        "Here you go: " + json.dumps({"facts": [{"quote": "a"}]}) + " and " + json.dumps(obj),
        "<think>" + json.dumps({"facts": ["draft"]}) + "</think>" + json.dumps(obj),
        "{not json",
        json.dumps({"other": 1}),
    ]
    for r in replies:
        want = None if r in ("{not json", json.dumps({"other": 1})) else _recover_object(r)
        assert cm.recover(r) == want, r
    assert cm.recover(None) is None


SOURCE = "user: I moved from Valencia to Porto in May 2026.\nuser: Dentist on 2027-01-15, booked.\n"


def test_verify_keeps_checkable_items_and_says_why_it_drops_the_rest():
    fact = {
        "quote": "I moved from Valencia to Porto in May 2026",
        "text": "Ana moved.",
        "speaker": "Ana",
        "kind": "fact",
        "fade": "durable",
    }
    note = {"quote": "Dentist on 2027-01-15", "text": "Ana sees the dentist.", "due": "2027-01-15", "stake": "high"}
    bad = [
        ("facts", {**fact, "quote": "I moved to Porto"}, "quote not in the source"),
        ("facts", {**fact, "kind": "job"}, "kind 'job'"),
        ("facts", {**fact, "fade": "forever"}, "fade 'forever'"),
        ("facts", {k: v for k, v in fact.items() if k != "speaker"}, "no speaker"),
        ("facts", {**fact, "quote": "x" * 241}, "quote of 241 characters"),
        ("facts", {**fact, "text": " "}, "no text"),
        ("notes", {**note, "due": "next week"}, "due 'next week'"),
        ("notes", {**note, "due": "2027-1-5"}, "due '2027-1-5'"),
        ("notes", {k: v for k, v in note.items() if k != "due"}, "no due"),
        ("notes", {**note, "stake": "huge"}, "stake 'huge'"),
        ("notes", "a string", "not an object"),
    ]
    reply = {"facts": [fact] + [b for s, b, _ in bad if s == "facts"], "notes": [note, {**note, "due": None}]}
    reply["notes"] += [b for s, b, _ in bad if s == "notes"]
    out = cm.verify("```json\n" + json.dumps(reply) + "\n```", SOURCE)
    assert [(k["item"], SOURCE[k["start"] : k["end"]] == k["quote"]) for k in out["kept"]] == [
        ("fact", True),
        ("note", True),
        ("note", True),
    ]
    assert len(out["dropped"]) == len(bad)
    for d, (_, _, want) in zip(out["dropped"], bad, strict=True):
        assert d["reason"].startswith(want), (d["reason"], want)
    assert cm.verify("no json", SOURCE)["kept"] == []


def test_verify_picker_cites_only_verbatim_evidence_on_a_named_hit():
    hits = [
        {
            "id": "e1",
            "turn": 2,
            "date": "2026-11-20",
            "source": "email",
            "speaker": "other",
            "text": "Moved to 21 Nov.",
        },
        {"id": "e0", "turn": 4, "date": "2026-10-02", "source": "whatsapp", "speaker": "person", "text": "On 14 Nov."},
    ]
    good = {"id": "e1", "turn": 2, "quote": "Moved to 21 Nov."}
    out = cm.verify_picker(
        json.dumps(
            {
                "answer": "2026-11-21",
                "evidence": [good, {"id": "e0", "turn": 4, "quote": "21 Nov"}, {"id": "e9", "turn": 1, "quote": "x"}],
            }
        ),
        hits,
    )
    assert out["answer"] == "2026-11-21" and out["cited"] == [good]
    assert [d["reason"] for d in out["dropped"]] == ["quote not in that hit's text", "names no hit"]
    lone = cm.verify_picker(
        {"answer": "2026-11-14", "evidence": [{"id": "e0", "turn": 4, "quote": "14 November"}]}, hits
    )
    assert lone["answer"] is None and lone["dropped"][-1]["reason"] == "an answer with no verbatim evidence"
    assert cm.verify_picker({"answer": None, "evidence": []}, hits) == {"answer": None, "cited": [], "dropped": []}
    assert cm.picker_user("2026-11-25", "When?", hits).count("\n{") == 2


class _Server:
    """A local OpenAI-compatible stub: records every request and answers each part with one fact quoted from it."""

    def __init__(self):
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(body)
                user = body["messages"][1]["content"]
                text = user.split(">\n", 1)[1].split("\n</source>", 1)[0]
                line = next(x for x in text.splitlines() if x.strip())[:200]
                reply = {
                    "facts": [{"quote": line, "text": "t", "speaker": "s", "kind": "fact", "fade": "active"}],
                    "notes": [],
                }
                data = json.dumps({"choices": [{"message": {"content": "```json\n" + json.dumps(reply) + "\n```"}}]})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data.encode())

            def log_message(self, *a):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/v1"


def test_extract_reads_a_long_source_part_by_part_as_the_eval_does():
    server = _Server()
    try:
        source = _long(3000)
        out = cm.extract(source, owner="Ana", date="2026-12-03", source_type="ai_chat", base_url=server.url, model="m")
        item = {"id": "x", "kind": "ai_chat", "date": "2026-12-03", "owner": "Ana", "input": source}
        bounds = part_bounds(item)
        assert len(bounds) > 2 and len(server.requests) == len(bounds)
        reader, quotes = MemoryReader(), []
        for i, req in enumerate(server.requests):  # every part's messages equal the eval's for the same quotes so far
            assert req["messages"] == reader.messages(item, bounds, i, quotes)
            assert req["temperature"] == 0
            quotes = [k["quote"] for k in out["kept"][: i + 1]]
        assert len(out["kept"]) == len(bounds) and not out["dropped"]
        assert all(source[k["start"] : k["end"]] == k["quote"] for k in out["kept"])
        short = cm.extract("user: hello there\n", owner="Ana", date="2026-12-03", base_url=server.url, model="m")
        assert server.requests[-1]["messages"][1]["content"].startswith('<source type="ai_chat" date="2026-12-03"')
        assert [k["quote"] for k in short["kept"]] == ["user: hello there"]
    finally:
        server.httpd.shutdown()


def test_the_cli_verifies_a_saved_reply(tmp_path, capsys):
    (tmp_path / "s.txt").write_text(SOURCE)
    reply = {"facts": [], "notes": [{"quote": "Dentist on 2027-01-15", "text": "t", "due": "2027-01-15"}]}
    (tmp_path / "r.txt").write_text("ok:\n" + json.dumps(reply))
    assert cm.main(["verify", str(tmp_path / "r.txt"), str(tmp_path / "s.txt")]) == 0
    out = json.loads(capsys.readouterr().out)
    assert [k["start"] for k in out["kept"]] == [SOURCE.index("Dentist")]


def test_the_cli_extracts_as_the_card_says(tmp_path, capsys):
    server = _Server()
    try:
        (tmp_path / "chat.txt").write_text("user: I teach chemistry in Porto.\n")
        argv = ["extract", str(tmp_path / "chat.txt"), "--owner", "Ana Ruiz", "--date", "2026-12-03"]
        assert cm.main([*argv, "--base-url", server.url]) == 0
        out = json.loads(capsys.readouterr().out)
        assert [k["quote"] for k in out["kept"]] == ["user: I teach chemistry in Porto."]
        assert server.requests[0]["model"] == cm.MODEL
        assert server.requests[0]["messages"][1]["content"].startswith(
            '<source type="ai_chat" date="2026-12-03" owner="Ana Ruiz">\n'
        )
    finally:
        server.httpd.shutdown()
