"""The short reproduce subset of the held-out split: a run of a few minutes for run.command (run.sh MEMEVAL_SHORT=1).

The rule, written down before any reading (halo-eval shortrun RULE.md, 10 Dec): the rows scored in the headline
(not sparse) whose input is read in one part, sorted by id, the first 40. A short run is one round of generation,
since a part after the first waits for a round of its own. The ids are stamped by the sha256 of their list; a split
that gives another list is refused, so the subset cannot drift with the data.
"""

import hashlib
import json
from pathlib import Path

from memeval.chunked import part_bounds
from memeval.items import normalize

SHORT_N = 40
# sha256 of the 40 ids joined by "\n" with a final "\n", from the frozen held-out split (sha256 a4c9498066ad...)
SHORT_SHA = "d2303da359725b2969c426846401b54aa70f3c2b4d89c3af0571251e1e88821d"


def ids_sha(ids: list[str]) -> str:
    return hashlib.sha256("".join(f"{i}\n" for i in ids).encode()).hexdigest()


def select(items: list[dict], n: int = SHORT_N) -> list[str]:
    """The ids of the subset: normalised items not sparse and read in one part, in sorted id order, the first n."""
    keep = sorted(it["id"] for it in items if not it["sparse"] and len(part_bounds(it)) == 1)
    if len(keep) < n:
        raise ValueError(f"only {len(keep)} rows fit the short subset's rule, not {n}")
    return keep[:n]


def write_subset(src: str | Path, dst: str | Path) -> list[str]:
    """Write the subset's rows of ``src`` (a JSONL of held-out rows) to ``dst``, as they are, in source order; refuse a
    subset whose ids are not the stamped ones."""
    lines = [line for line in Path(src).read_text(encoding="utf-8").splitlines() if line.strip()]
    rows = [json.loads(line) for line in lines]
    items = [normalize(row)[0] for row in rows if row.get("mode", "whole") == "whole"]
    ids = select([it for it in items if it])
    if ids_sha(ids) != SHORT_SHA:
        raise SystemExit(
            f"the short subset of {src} has ids sha256 {ids_sha(ids)}, not the stamped {SHORT_SHA}: "
            "this is not the frozen held-out split"
        )
    keep = set(ids)
    Path(dst).write_text("".join(line + "\n" for line, row in zip(lines, rows, strict=True) if row.get("id") in keep))
    return ids
