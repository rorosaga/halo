"""The real-work dev reading (accept-rule-realwork.md, "Dev") on one Hugging Face Jobs GPU.

For each model of the plan, in order: serve its merged folder from the bucket in bf16 under SGLang at 16k context
(chain_core.serve, as the chain and blend lanes do, no tool-call parser), then take the three readings and write
their raw rows to the bucket. Nothing is judged here: realwork_score.py judges on the Mac.

- ask: Ask-dev through realwork-ask's loop driver and tool simulator (competition/data/gen, imported, not copied),
  each question on the bank of its own conversations; Cicada's loop system prompt and limits, temperature 0, JSON
  mode, max_tokens left unset (SGLang caps the reply at what the 16k context leaves), 16 questions at once.
- picker: the blend lane's picker readings (blend_sweep.read): dev-200 one question at a time at temperature 0 in
  JSON mode, the synthetic dev 16 at once at temperature 0.05, top_p 1.0, seed 0; max_tokens 2048.
- sleep: Sleep-dev (rendered once by sleep-render) with Cicada's Stage 1 prompt and owner block, through
  realwork-sleep's chunker and message builders (gen.sleep_stage1): Cicada's chunk spans (12,000 characters, 500
  overlap), Cicada's date note with the conversation's own date as "today", temperature 0, JSON mode, max_tokens
  unset, 16 chunks at once.

  python3 realwork_dev.py run PLAN OUT      in the job (SGLang image), from competition/train/hf_jobs.sh realwork
  python3 realwork_dev.py check PLAN        on the Mac: why the plan cannot run (exit 1), else the bucket paths it reads
  python3 realwork_dev.py banks ASK LOCOMO10 LME OUT   on the Mac: one bank per Ask-dev question into OUT (jsonl)
  python3 realwork_dev.py sleep-render SLEEP EXPORT OUT  on the Mac: Sleep-dev rendered as Stage 1 reads it

Banks. LongMemEval_S: the question's haystack, by gen.ask_banks.lme_question (the training banks' own builder).
LoCoMo: the whole conversation, one episode per session in session order, as Cicada's LoCoMo bank shows it in the
dev-200 hits: speaker_a is "person", speaker_b "other", source "import", a shared photo as " [shares a photo:
<caption>]", episode ids by gen.ask_sim.episode_ids; title "Chat · <day>" and "With: <speaker_b>." as the training
dialog banks write them. Conversations 1 to 5 of locomo10.json are skipped by sample_id before anything is read.
Ask. A loop that ends "fallback" (two unreadable replies) is answered by the single prompt from the results so far,
as Cicada does; "no_answer" (calls past the last limit) leaves the answer empty.

PLAN: {"models": [{"tag": "s", "path": "/mnt/halo/checkpoints/sft-final-e3-merged"}, ...],
       "inputs": {"ask": file, "banks": file, "dev200": file, "synth": file, "sleep": file},
       "limit": 0}     limit N > 0 reads only the first N rows of each set (the smoke)
The lane adds "share": the folder of Cicada's shared prompt files, uploaded with the job.
OUT gets raw-<tag>-<reading>.jsonl per reading and summary.json after every model.
"""

import json
import re
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "data"))  # competition/data: the gen package, in the checkout and in the job
from gen import ask_loop, ask_sim, sleep_stage1  # noqa: E402

import blend_sweep  # noqa: E402
from chain_core import GENERAL_PORT, LOOPBACK, serve, utc_now  # noqa: E402

CONTEXT = 16384
SERVED = "policy"
READINGS = ("ask", "picker", "sleep")
INPUTS = ("ask", "banks", "dev200", "synth", "sleep")
TAG = re.compile(r"^[a-z0-9][a-z0-9-]{0,15}$")
WORKERS = 16
GREEDY = {"temperature": 0, "seed": 0}


def chat(messages: list[dict], samp: dict, json_mode: bool = True) -> dict:
    """One request to the local server: the reply, its usage, finish reason and seconds, or an error."""
    body = {"model": SERVED, "messages": messages, **samp}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    req = urllib.request.Request(
        f"http://{LOOPBACK}:{GENERAL_PORT}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    t = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            o = json.loads(r.read().decode())
        return {
            "content": o["choices"][0]["message"]["content"] or "",
            "usage": o.get("usage") or {},
            "finish": o["choices"][0].get("finish_reason"),
            "seconds": round(time.perf_counter() - t, 3),
        }
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:300]
        return {"content": "", "error": f"HTTP {e.code}: {detail}", "seconds": round(time.perf_counter() - t, 3)}
    except (OSError, ValueError, KeyError) as e:
        return {"content": "", "error": f"{type(e).__name__}: {e}"[:300], "seconds": round(time.perf_counter() - t, 3)}


def jsonl(path: str | Path) -> list[dict]:
    return [json.loads(x) for x in Path(path).read_text(encoding="utf-8").splitlines() if x.strip()]


def head(rows: list, limit: int) -> list:
    return rows[:limit] if limit else rows


# ---- sleep ---------------------------------------------------------------------------------------------------------


def render_sleep(sleep_path: str, export_path: str, out: str) -> int:
    """Sleep-dev as Stage 1 reads it, written once before any reading: an AI chat through the training rows' own
    renderer (gen.sleep_sources: Cicada's '<speaker>: <text>' transcript); a human chat (all ten are group chats or
    email, which that renderer leaves out) as its export text, with no source note. The owner is named in the system
    message either way."""
    from gen import sleep_sources  # noqa: PLC0415  on the Mac only

    want = {r["id"] for r in jsonl(sleep_path)}
    rows = {}
    with open(export_path, encoding="utf-8") as fh:
        for line in fh:
            r = json.loads(line)
            if r["id"] not in want:
                continue
            if r["source_type"] == "ai_chat":
                text, how = sleep_sources.render_turns(sleep_sources.ai_turns(r["content"], r["style"])), "rendered"
            else:
                text, how = r["content"], "export text"
            rows[r["id"]] = {
                "id": r["id"],
                "date": r["date"],
                "owner": r["owner"],
                "kind": f"{r['source_type']}/{r['style']}",
                "rendering": how,
                "source_note": "",
                "text": text,
            }
    order = [r["id"] for r in jsonl(sleep_path)]
    Path(out).write_text("".join(json.dumps(rows[i], ensure_ascii=False) + "\n" for i in order))
    print(len(rows), "conversations ->", out)
    return 0


def sleep_tasks(convs: list[dict], prompt: str, owner_block: str) -> list[dict]:
    """One task per chunk (Cicada's chunk spans), with Cicada's date note for a chat read on its own day, the
    conversation's source note and the owner block for its owner: gen.sleep_stage1's builders, as training uses."""
    tasks = []
    for c in convs:
        bounds = sleep_stage1.split_text(c["text"])
        system = sleep_stage1.system_message(prompt, owner_block, c.get("owner"))
        note = sleep_stage1.date_note(c["date"], c["date"])
        for i, (a, b) in enumerate(bounds):
            tasks.append(
                {
                    "id": c["id"],
                    "chunk": i,
                    "chunks": len(bounds),
                    "span": [a, b],
                    "messages": sleep_stage1.build_messages(system, note, c.get("source_note") or "", c["text"][a:b]),
                }
            )
    return tasks


def read_sleep(path: str, limit: int, model: str, share: str) -> list[dict]:
    prompt, _schema, owner_block = sleep_stage1.load_stage1(share)  # refuses a file whose sha256 is not pinned
    tasks = sleep_tasks(head(jsonl(path), limit), prompt, owner_block)

    def one(t: dict) -> dict:
        rep = chat(t["messages"], GREEDY)
        return {"id": t["id"], "chunk": t["chunk"], "chunks": t["chunks"], "span": t["span"], "model": model, **rep}

    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(one, tasks))


# ---- picker --------------------------------------------------------------------------------------------------------


def read_picker(dev200: str, synth: str, limit: int, model: str) -> list[dict]:
    """blend_sweep.read on both picker sets, each row tagged with its set; a limit cuts copies of the inputs."""
    rows = []
    for name, path in (("dev200", dev200), ("synth", synth)):
        if limit:
            lines = Path(path).read_text().splitlines()
            keep = lines[: limit + 1] if name == "dev200" else lines[:limit]  # dev-200's first line is the system
            path = f"/tmp/realwork-{name}-head.jsonl"
            Path(path).write_text("\n".join(keep) + "\n")
        rows += [{"set": name, **r} for r in blend_sweep.read(name, path, model)]
    return rows


# ---- ask -----------------------------------------------------------------------------------------------------------


LOOP_SHA = "9b755084d4cf"  # ask-loop-system-prompt.txt, by the rule's table
SINGLE_SHA = "e92b3067799e"  # ask-single-prompt-system.txt
LOCOMO_DEV = ("conv-44", "conv-47", "conv-48", "conv-49", "conv-50")


def bank_to_json(bank_id: str, bank: "ask_sim.Bank") -> dict:
    eps = [
        {
            "id": e.id,
            "date": e.date,
            "title": e.title,
            "source": e.source,
            "with_line": e.with_line,
            "turns": [[t.turn, t.speaker, t.text] for t in e.turns],
        }
        for e in bank.episodes
    ]
    return {"bank_id": bank_id, "episodes": eps}


def bank_from_json(row: dict) -> "ask_sim.Bank":
    return ask_sim.Bank(
        [
            ask_sim.Episode(
                e["id"], e["date"], e["title"], [ask_sim.Turn(*t) for t in e["turns"]], e["source"], e["with_line"]
            )
            for e in row["episodes"]
        ]
    )


def locomo_bank(sample: dict) -> "ask_sim.Bank":
    conv = sample["conversation"]
    a, b = conv["speaker_a"], conv["speaker_b"]
    keys = sorted((k for k in conv if re.fullmatch(r"session_\d+", k) and conv[k]), key=lambda k: int(k[8:]))
    days = [
        time.strftime("%Y-%m-%d", time.strptime(conv[f"{k}_date_time"].strip(), "%I:%M %p on %d %B, %Y")) for k in keys
    ]
    eps = []
    for eid, day, k in zip(ask_sim.episode_ids(days), days, keys, strict=True):
        turns = []
        for t in conv[k]:
            text = (t.get("text") or "").strip()
            if t.get("img_url") and t.get("blip_caption"):
                text = f"{text} [shares a photo: {t['blip_caption']}]".strip()
            if text:
                turns.append(ask_sim.Turn(len(turns) + 1, "person" if t["speaker"] == a else "other", text))
        eps.append(ask_sim.Episode(eid, day, f"Chat · {day}", turns, "import", f"With: {b}."))
    return ask_sim.Bank(eps)


def build_banks(ask_path: str, locomo_path: str, lme_path: str, out: str) -> int:
    from gen import ask_banks  # noqa: PLC0415  on the Mac only

    questions = jsonl(ask_path)
    rows = {}
    for sample in json.loads(Path(locomo_path).read_text()):
        if sample["sample_id"] in LOCOMO_DEV:  # conversations 1 to 5 (the frozen LoCoMo-200) are never read
            rows[sample["sample_id"]] = bank_to_json(sample["sample_id"], locomo_bank(sample))
    lme_ids = [q["qid"].split(":", 1)[1] for q in questions if q["source"] == "longmemeval_s"]
    for item in ask_banks.lme_questions(lme_path, lme_ids):
        rows[item["bank_id"]] = bank_to_json(item["bank_id"], item["bank"])
    missing = {q["bank"] for q in questions} - set(rows)
    if missing:
        raise SystemExit(f"no bank for {sorted(missing)[:5]}")
    Path(out).write_text("".join(json.dumps(rows[b], ensure_ascii=False) + "\n" for b in sorted(rows)))
    print(len(rows), "banks ->", out)
    return 0


def check_prompts() -> None:
    """The loop's prompt files (gen/cicada_share, which gen.ask_loop reads) against the rule's sha256 prefixes."""
    import hashlib  # noqa: PLC0415

    for name, want in (("ask-loop-system-prompt.txt", LOOP_SHA), ("ask-single-prompt-system.txt", SINGLE_SHA)):
        got = hashlib.sha256((ask_loop.SHARE / name).read_bytes()).hexdigest()[:12]
        if got != want:
            raise RuntimeError(f"{name} has sha256 {got}; the rule pins {want}")


def single_lines(q: dict, bank: "ask_sim.Bank", results: list) -> list:
    """The single prompt's OTHER CONVERSATIONS lines from the loop's results, by the training rows' own builder
    (gen.ask_teacher.single_lines); the other person is the bank's "With:" name, the owner is unnamed."""
    from gen import ask_teacher  # noqa: PLC0415  only on this path

    with_line = bank.episodes[0].with_line if bank.episodes else ""
    friend = (
        with_line[len("With: ") : -1] if with_line.startswith("With: ") and with_line != ask_sim.WITH_NOBODY else None
    )
    return ask_teacher.single_lines({"results": results, "question": q["question"]}, {"bank": bank, "friend": friend})


def ask_one(q: dict, bank: "ask_sim.Bank", model: str) -> dict:
    """One question through the loop: every model call's server reply kept beside the loop's own step record."""
    calls = []

    def call(messages: list[dict]) -> str:
        rep = chat(messages, GREEDY)
        calls.append({k: rep.get(k) for k in ("finish", "usage", "seconds", "error")})
        return rep["content"]

    trace = ask_loop.run_loop(q["question"], q["today"], call, bank.run)
    steps = [
        {"user": s["user"], "content": s["reply"], "how": s["how"], "retry": bool(s.get("retry")), **c}
        for s, c in zip(trace["steps"], calls, strict=True)
    ]
    answer, path = None, trace["status"]
    if trace["status"] == "answer":
        answer = trace["answer"].get("answer")
    elif trace["status"] == "fallback":  # Cicada: twice unreadable, and the single prompt answers instead
        user = ask_loop.single_prompt_user(q["question"], q["today"], single_lines(q, bank, trace["results"]))
        rep = chat([{"role": "system", "content": ask_loop.SINGLE_SYSTEM}, {"role": "user", "content": user}], GREEDY)
        parsed = ask_loop.parse_reply(rep["content"])[0] or {}
        answer = parsed.get("answer") if isinstance(parsed.get("answer"), str) else None
        path = "single"
        steps.append(
            {
                "user": user,
                "content": rep["content"],
                "how": "single",
                **{k: rep.get(k) for k in ("finish", "usage", "seconds", "error")},
            }
        )
    return {
        "qid": q["qid"],
        "model": model,
        "status": trace["status"],
        "path": path,
        "answer": answer,
        "answer_object": trace["answer"],
        "model_calls": trace["model_calls"],
        "tool_calls": trace["tool_calls"],
        "mixed": trace["mixed"],
        "bad": trace["bad"],
        "results": [[tool, args, len(text)] for tool, args, text in trace["results"]],
        "shown_ids": sorted(ask_loop.shown_ids(trace["results"])),
        "steps": steps,
    }


def read_ask(path: str, banks: str, limit: int, model: str) -> list[dict]:
    check_prompts()
    questions = head(jsonl(path), limit)
    wanted = {q["bank"] for q in questions}
    by_id = {}
    with open(banks, encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            if row["bank_id"] in wanted:
                by_id[row["bank_id"]] = bank_from_json(row)
    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(lambda q: ask_safe(q, by_id[q["bank"]], model), questions))


def ask_safe(q: dict, bank: "ask_sim.Bank", model: str) -> dict:
    """ask_one, with a failure of one question kept as its row (no answer, the error) rather than ending the
    model's whole reading."""
    try:
        return ask_one(q, bank, model)
    except Exception as e:  # noqa: BLE001  scored as an empty answer, and counted
        return {
            "qid": q["qid"],
            "model": model,
            "status": "harness_error",
            "path": "error",
            "answer": None,
            "error": f"{type(e).__name__}: {e}"[:500],
            "model_calls": 0,
            "tool_calls": 0,
            "steps": [],
        }


# ---- the run -------------------------------------------------------------------------------------------------------


def code_shas() -> dict[str, str]:
    """sha256 (12) of every file the reading and its scoring run: the eval folder's top-level Python and picker
    scorer, the gen package, Cicada's prompt copies it reads and the job lane. The summary carries them, so a reading proves it ran the code the dated note names."""
    import hashlib  # noqa: PLC0415

    comp = HERE.parent
    files = [
        *HERE.glob("*.py"),
        *(comp / "data" / "gen").glob("*.py"),
        *(comp / "data" / "gen" / "cicada_share").glob("*"),
    ]
    return {
        str(f.relative_to(comp)): hashlib.sha256(f.read_bytes()).hexdigest()[:12] for f in sorted(files) if f.is_file()
    }


def check_plan(plan: dict) -> str | None:
    models = plan.get("models")
    if not isinstance(models, list) or not models:
        return "plan: models must be a non-empty list"
    tags = [m.get("tag", "") for m in models]
    if len(set(tags)) != len(tags) or not all(TAG.match(t) for t in tags):
        return "plan: models need unique tags of lowercase letters, digits and dashes"
    if not all(str(m.get("path", "")).startswith("/mnt/halo/") for m in models):
        return "plan: every model path is a merged folder in the bucket (/mnt/halo/...)"
    if set(plan.get("inputs", {})) != set(INPUTS):
        return f"plan: inputs must name exactly {INPUTS}"
    if not isinstance(plan.get("limit", 0), int) or plan.get("limit", 0) < 0:
        return "plan: limit is a whole number, 0 for every row"
    return None


def reading(name: str, plan: dict, label: str) -> list[dict]:
    i, n = plan["inputs"], plan.get("limit", 0)
    if name == "ask":
        return read_ask(i["ask"], i["banks"], n, label)
    if name == "picker":
        return read_picker(i["dev200"], i["synth"], n, label)
    return read_sleep(i["sleep"], n, label, plan["share"])


def run(plan_path: str, out_dir: str) -> int:
    plan = json.loads(Path(plan_path).read_text())
    if problem := check_plan(plan):
        raise SystemExit(problem)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = {"plan": plan, "context": CONTEXT, "code": code_shas(), "started_utc": utc_now(), "models": {}}
    for m in plan["models"]:
        tag = m["tag"]
        rec = {"path": m["path"], "started_utc": utc_now()}
        summary["models"][tag] = rec
        log_path = Path(f"/tmp/server-{tag}.log")
        try:
            with log_path.open("w") as log:
                t = time.monotonic()
                server = serve(m["path"], "", log, tool_parser=False, context=CONTEXT)
                rec["serve_s"] = round(time.monotonic() - t)
                try:
                    for rd in READINGS:
                        t = time.monotonic()
                        rows = reading(rd, plan, f"realwork:{tag}")
                        text = "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
                        (out / f"raw-{tag}-{rd}.jsonl").write_text(text)
                        rec[rd] = {
                            "rows": len(rows),
                            "errors": sum(bool(x.get("error")) for x in rows),
                            "s": round(time.monotonic() - t),
                        }
                        print(tag, rd, rec[rd], flush=True)
                        (out / "summary.json").write_text(json.dumps(summary, indent=1))
                finally:
                    server.terminate()
                    server.wait(timeout=120)
            rec["status"] = "read"
        except Exception as e:  # noqa: BLE001  one failed model is reported; the next still runs
            rec["status"] = "failed"
            rec["error"] = f"{type(e).__name__}: {e}"[:2000]
            print(tag, "failed:", rec["error"], flush=True)
        if log_path.exists():
            (out / f"server-{tag}.log").write_text(log_path.read_text()[-200_000:])
        rec["ended_utc"] = utc_now()
        (out / "summary.json").write_text(json.dumps(summary, indent=1))
    summary["ended_utc"] = utc_now()
    (out / "summary.json").write_text(json.dumps(summary, indent=1))
    return 0 if all(r["status"] == "read" for r in summary["models"].values()) else 1


def main(argv: list[str]) -> int:
    match argv:
        case ["run", plan_path, out_dir]:
            return run(plan_path, out_dir)
        case ["sleep-render", sleep_path, export_path, out]:
            return render_sleep(sleep_path, export_path, out)
        case ["banks", ask_path, locomo_path, lme_path, out]:
            return build_banks(ask_path, locomo_path, lme_path, out)
        case ["shas"]:
            print(json.dumps(code_shas(), indent=1))
            return 0
        case ["check", plan_path]:
            plan = json.loads(Path(plan_path).read_text())
            if problem := check_plan(plan):
                print(problem, file=sys.stderr)
                return 1
            print(*(m["path"] for m in plan["models"]), sep="\n")
            return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
