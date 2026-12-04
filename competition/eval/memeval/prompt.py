"""The prompt every model is scored with (base, tuned, hosted): the one training renders, from competition/data."""

import importlib
import importlib.util
import json
import sys
from pathlib import Path

_DATA_GEN = Path(__file__).resolve().parents[2] / "data" / "gen"


def _load_data_gen():
    """competition/data/gen's prompt and chunking modules, imported as the package ``memory_data``."""
    if not all((_DATA_GEN / name).exists() for name in ("__init__.py", "prompt.py", "chunking.py")):
        raise ImportError(f"the training prompt is missing at {_DATA_GEN}: run from a full checkout")
    if "memory_data" not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            "memory_data", _DATA_GEN / "__init__.py", submodule_search_locations=[str(_DATA_GEN)]
        )
        package = importlib.util.module_from_spec(spec)
        sys.modules["memory_data"] = package
        spec.loader.exec_module(package)
    return importlib.import_module("memory_data.prompt"), importlib.import_module("memory_data.chunking")


_data_prompt, chunking = _load_data_gen()
SYSTEM_PROMPT = _data_prompt.SYSTEM_PROMPT
SCHEMA_VERSION = getattr(_data_prompt, "SCHEMA_VERSION", 1)
PROMPT_VERSION = f"schema-v{SCHEMA_VERSION}"
# The output keys in order; schema v3 adds a fact's fade and a note's stake.
FACT_KEYS = ("quote", "text", "speaker", "kind") + (("fade",) if SCHEMA_VERSION >= 3 else ())
NOTE_KEYS = ("quote", "text", "due") + (("stake",) if SCHEMA_VERSION >= 3 else ())
build_user_message = _data_prompt.build_user_message


def build_messages(item: dict) -> list[dict]:
    """System and user messages for one normalised item."""
    user = build_user_message(item["kind"], item["date"], item.get("owner", ""), item["input"])
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def gold_reply(item: dict) -> str:
    """The reply a normalised item's gold asks for, in the output format (quote first)."""
    facts = [{k: f.get(k) for k in FACT_KEYS} for f in item["gold"]["facts"]]
    notes = [{k: n.get(k) for k in NOTE_KEYS} for n in item["gold"]["notes"]]
    return json.dumps({"facts": facts, "notes": notes}, ensure_ascii=False)


def _is_part(prompt: list[dict]) -> bool:
    user = next((m for m in prompt if m["role"] == "user"), None)
    return user is not None and ' part="' in user["content"].split("\n", 1)[0]


def few_shot_turns(examples: list[dict]) -> list[dict]:
    """Each example as a user turn and its gold reply. A part of a longer source (a training chunk row) keeps its
    stored prompt and target, which carry the part marker and the quotes already extracted, as the model is asked."""
    turns = []
    for ex in examples:
        stored = ex.get("prompt") or []
        if _is_part(stored):
            user = next(m for m in stored if m["role"] == "user")
            reply = next(m for m in stored if m["role"] == "assistant")
            turns += [{"role": "user", "content": user["content"]}, {"role": "assistant", "content": reply["content"]}]
        else:
            turns += [build_messages(ex)[1], {"role": "assistant", "content": gold_reply(ex)}]
    return turns


def build_few_shot_messages(item: dict, examples: list[dict]) -> list[dict]:
    """``build_messages`` with each example's input and gold reply as earlier turns (the prompted baseline)."""
    system, user = build_messages(item)
    return [system, *few_shot_turns(examples), user]
