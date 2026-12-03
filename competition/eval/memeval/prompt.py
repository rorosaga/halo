"""The prompt every model is scored with (base, tuned, hosted): the one training renders, from competition/data."""

import importlib.util
import json
from pathlib import Path

PROMPT_VERSION = "spec-v1"
_DATA_PROMPT = Path(__file__).resolve().parents[2] / "data" / "gen" / "prompt.py"


def _load_data_prompt():
    spec = importlib.util.spec_from_file_location("memory_prompt", _DATA_PROMPT)
    if spec is None or not _DATA_PROMPT.exists():
        raise ImportError(f"the training prompt is missing at {_DATA_PROMPT}: run from a full checkout")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_data_prompt = _load_data_prompt()
SYSTEM_PROMPT = _data_prompt.SYSTEM_PROMPT
build_user_message = _data_prompt.build_user_message


def build_messages(item: dict) -> list[dict]:
    """System and user messages for one normalised item."""
    user = build_user_message(item["kind"], item["date"], item.get("owner", ""), item["input"])
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def gold_reply(item: dict) -> str:
    """The reply a normalised item's gold asks for, in the output format."""
    facts = [{k: f.get(k) for k in ("text", "quote", "speaker", "kind")} for f in item["gold"]["facts"]]
    notes = [{k: n.get(k) for k in ("text", "quote", "due")} for n in item["gold"]["notes"]]
    return json.dumps({"facts": facts, "notes": notes}, ensure_ascii=False)


def build_few_shot_messages(item: dict, examples: list[dict]) -> list[dict]:
    """``build_messages`` with each example's input and gold reply as earlier turns (the prompted baseline)."""
    system, user = build_messages(item)
    shots = []
    for ex in examples:
        shots += [build_messages(ex)[1], {"role": "assistant", "content": gold_reply(ex)}]
    return [system, *shots, user]
