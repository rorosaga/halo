"""White Circle scores for sampled completions, paced: what `halo run score-offline-grpo` writes for one
whitecircle term, plus a request rate limit.

The API reports "Rate limit exceeded" as a failed event inside a 200 reply, which Halo's scorer does not retry.
This starts at most one request per --interval seconds, retries that one failure with backoff, and scores through
Halo's own WhiteCircleScorer. Verdicts are kept in OUTPUT.verdicts.jsonl, so a rerun sends only what is unscored.
It stops when more than --max_fail_share of the completions fail or at --max_events (retries counted).
A completion without a score is left out of OUTPUT, as with on_error: invalid.

The environment and policy ids are not in the YAML (they are tied to one White Circle account): they come from
WHITECIRCLE_ENVIRONMENT_ID and WHITECIRCLE_POLICY_IDS (comma-separated), set next to WHITECIRCLE_API_KEY, and are
never printed.

Usage: python wc_paced.py whitecircle-rewards.yaml --input rows.jsonl --output scored.jsonl
"""

import argparse
import asyncio
import hashlib
import json
import os
import sys
from collections.abc import Mapping
from pathlib import Path

ENVIRONMENT_VARIABLE = "WHITECIRCLE_ENVIRONMENT_ID"
POLICIES_VARIABLE = "WHITECIRCLE_POLICY_IDS"
RATE_LIMIT = "Rate limit exceeded"
BACKOFF_S = (2.0, 4.0, 8.0)
MIN_BEFORE_STOP = 20


class Paced:
    """`score(sample)` through `scorer`, request starts spaced `interval` seconds apart, retries included."""

    def __init__(
        self, scorer, *, concurrency: int, interval: float = 1.0, max_events: int = 9500, max_fail_share: float = 0.1
    ):
        self.scorer = scorer
        self.interval, self.max_events, self.max_fail_share = interval, max_events, max_fail_share
        self.slots = asyncio.Semaphore(concurrency)
        self.clock = asyncio.Lock()
        self.next_start = 0.0
        self.requests = self.events = self.retries = self.done = self.failed = 0
        self.stopped = ""

    async def _wait_turn(self) -> None:
        async with self.clock:
            loop = asyncio.get_running_loop()
            await asyncio.sleep(max(0.0, self.next_start - loop.time()))
            self.next_start = loop.time() + self.interval

    async def score(self, sample):
        """The scorer's result, or None when stopped before a first request was sent."""
        async with self.slots:
            result = None
            for attempt in range(len(BACKOFF_S) + 1):
                if attempt:
                    await asyncio.sleep(BACKOFF_S[attempt - 1])
                await self._wait_turn()
                n_events = len(sample.prompt) + 1
                if not self.stopped and self.events + n_events > self.max_events:
                    self.stopped = f"event cap {self.max_events}"
                if self.stopped:
                    break
                self.requests += 1
                self.events += n_events
                self.retries += bool(attempt)
                result = await self.scorer.score_one(sample)
                if result.score is not None or RATE_LIMIT not in str(result.error):
                    break
            if result is None:
                return None
            self.done += 1
            self.failed += result.score is None
            if self.done >= MIN_BEFORE_STOP and self.failed > self.max_fail_share * self.done:
                self.stopped = f"{self.failed} of {self.done} completions failed"
            return result

    def tally(self) -> str:
        return (
            f"{self.requests} requests, {self.events} events (upper bound), {self.retries} retries, "
            f"{self.failed} of {self.done} completions failed" + (f"; STOPPED: {self.stopped}" if self.stopped else "")
        )


def term_fields(spec: dict, environ: Mapping[str, str]) -> dict:
    """The YAML's term fields with the account's ids from the environment in place of its placeholders."""
    environment_id = environ.get(ENVIRONMENT_VARIABLE, "").strip()
    policies = [p.strip() for p in environ.get(POLICIES_VARIABLE, "").split(",") if p.strip()]
    missing = [
        name for name, value in ((ENVIRONMENT_VARIABLE, environment_id), (POLICIES_VARIABLE, policies)) if not value
    ]
    if missing:
        raise SystemExit(f"set {' and '.join(missing)} (White Circle ids are not kept in the YAML)")
    fields = {k: v for k, v in spec.items() if k != "source"}
    return {**fields, "environment_id": environment_id, "policies": policies}


def _key(row: dict, completion: list[dict]) -> str:
    return hashlib.sha256(json.dumps([row["prompt"], completion], sort_keys=True).encode()).hexdigest()


def _read(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


async def run(args: argparse.Namespace) -> int:
    # Imported here: halo is needed to run, not to import Paced.
    import yaml  # noqa: PLC0415

    from halo.rewards.samples import ScoringSample  # noqa: PLC0415
    from halo.rewards.scorers.whitecircle import WhiteCircleScorer  # noqa: PLC0415
    from halo.rewards.terms import WhiteCircleTerm  # noqa: PLC0415

    (spec,) = yaml.safe_load(Path(args.config).read_text())["rewards"]
    term = WhiteCircleTerm(**term_fields(spec, os.environ))
    scorer = WhiteCircleScorer(term)
    paced = Paced(
        scorer,
        concurrency=term.max_concurrency,
        interval=args.interval,
        max_events=args.max_events,
        max_fail_share=args.max_fail_share,
    )

    rows = _read(Path(args.input))
    store = Path(args.output + ".verdicts.jsonl")
    scores = {v["key"]: v["score"] for v in _read(store)} if store.exists() else {}
    todo = {_key(r, c): (r, c) for r in rows for c in r["completions"]}

    async def one(key: str, row: dict, completion: list[dict]) -> None:
        text = completion[-1]["content"]
        result = await paced.score(ScoringSample(prompt=row["prompt"], completion=completion, final_answer=text))
        if result is None or result.score is None:
            return
        scores[key] = result.score
        with store.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"key": key, "score": result.score}) + "\n")

    await asyncio.gather(*(one(k, *v) for k, v in todo.items() if k not in scores))
    await scorer.aclose()

    written = dropped = 0
    with open(args.output, "w", encoding="utf-8") as out:
        for row in rows:
            kept = [(c, scores[_key(row, c)]) for c in row["completions"] if _key(row, c) in scores]
            dropped += len(row["completions"]) - len(kept)
            if kept:
                completions, rewards = map(list, zip(*kept, strict=True))
                out.write(
                    json.dumps({**row, "completions": completions, "rewards": rewards}, ensure_ascii=False) + "\n"
                )
                written += 1
    sys.stdout.write(f"{paced.tally()}\nwrote {written} rows, {dropped} completions without a score\n")
    return 1 if paced.stopped else 0


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("config")
    parser.add_argument("--input", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--interval", type=float, default=1.0, help="seconds between request starts")
    parser.add_argument("--max_events", type=int, default=9500)
    parser.add_argument("--max_fail_share", type=float, default=0.1)
    sys.exit(asyncio.run(run(parser.parse_args())))


if __name__ == "__main__":
    main()
