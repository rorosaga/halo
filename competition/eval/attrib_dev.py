"""The attribution dev check's Stage 1 reading (accept-rule-realwork.md, note of 9 Dec: candidate F), in the same job
as F's stamped dev reading and with the stamped harness's own code.

For each model of the plan, in order: serve its merged folder from the bucket in bf16 under SGLang at 16k context,
then read the attribution sessions (halo-eval/realwork/attrib-dev/attrib-dev.jsonl) with Cicada's Stage 1 prompt,
owner block and the session's source note, through the stamped harness's realwork_dev.serve and read_sleep
(temperature 0, seed 0, JSON mode, max_tokens unset, Cicada's chunk spans, the date note with the session's own date
as today). The harness is imported from HARNESS, the stamped tree's competition/eval folder, never from this
checkout, so this reading runs the very code the Sleep-dev reading runs.

  python3 attrib_dev.py run HARNESS PLAN OUT     in the job (SGLang image)
  PLAN: {"models": [{"tag": "f", "path": "/mnt/halo/checkpoints/..."}, ...], "attrib": file, "share": dir}
OUT gets raw-<tag>-attrib.jsonl per model and attrib-summary.json (with the sha256 of this file and of the harness
files it imported).
"""

import hashlib
import json
import sys
import time
from pathlib import Path


def sha12(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:12]


def run(harness: str, plan_path: str, out_dir: str) -> int:
    h = Path(harness)
    sys.path.insert(0, str(h))
    sys.path.insert(0, str(h.parent / "data"))
    import realwork_dev as rd  # noqa: PLC0415  the stamped harness

    plan = json.loads(Path(plan_path).read_text())
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = {
        "plan": plan,
        "code": {
            "attrib_dev.py": sha12(Path(__file__)),
            "harness/realwork_dev.py": sha12(h / "realwork_dev.py"),
            "harness/chain_core.py": sha12(h / "chain_core.py"),
            "harness/gen/sleep_stage1.py": sha12(h.parent / "data" / "gen" / "sleep_stage1.py"),
        },
        "attrib_sha12": sha12(Path(plan["attrib"])),
        "started_utc": rd.utc_now(),
        "models": {},
    }
    for m in plan["models"]:
        tag = m["tag"]
        rec = summary["models"][tag] = {"path": m["path"], "started_utc": rd.utc_now()}
        log_path = Path(f"/tmp/server-attrib-{tag}.log")
        try:
            with log_path.open("w") as log:
                t = time.monotonic()
                server = rd.serve(m["path"], "", log, tool_parser=False, context=rd.CONTEXT)
                rec["serve_s"] = round(time.monotonic() - t)
                try:
                    t = time.monotonic()
                    rows = rd.read_sleep(plan["attrib"], 0, f"attrib:{tag}", plan["share"])
                    (out / f"raw-{tag}-attrib.jsonl").write_text(
                        "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
                    )
                    rec["attrib"] = {
                        "rows": len(rows),
                        "errors": sum(bool(x.get("error")) for x in rows),
                        "s": round(time.monotonic() - t),
                    }
                    print(tag, "attrib", rec["attrib"], flush=True)
                finally:
                    server.terminate()
                    server.wait(timeout=120)
            rec["status"] = "read"
        except Exception as e:  # noqa: BLE001  one failed model is reported; the next still runs
            rec["status"] = "failed"
            rec["error"] = f"{type(e).__name__}: {e}"[:2000]
            print(tag, "failed:", rec["error"], flush=True)
        if log_path.exists():
            (out / f"server-attrib-{tag}.log").write_text(log_path.read_text()[-200_000:])
        rec["ended_utc"] = rd.utc_now()
        (out / "attrib-summary.json").write_text(json.dumps(summary, indent=1))
    summary["ended_utc"] = rd.utc_now()
    (out / "attrib-summary.json").write_text(json.dumps(summary, indent=1))
    return 0 if all(r["status"] == "read" for r in summary["models"].values()) else 1


def main(argv: list[str]) -> int:
    match argv:
        case ["run", harness, plan_path, out_dir]:
            return run(harness, plan_path, out_dir)
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
