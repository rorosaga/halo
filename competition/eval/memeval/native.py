"""Two open memory writers read our items in their own formats, their outputs mapped to facts and notes.

Neither writes quotes, so they score 0 on the quote-grounded headline by construction; compare them on the content
judge (``--judge-model``). Each reads our parts (``chunking.split_chunks``) in one pass with an empty memory store.
- MemReader-4B-thinking (IAAR-Shanghai, Apache-2.0): the system prompt and four tools of its model card, revision
  3fcb57e5653ec5d733eea4df61f4b339d4ac0e92; ``add_memory`` values become facts.
- Hy-Memory-30B-A3B (Tencent, Apache-2.0): ``EXTRACT_SYSTEM_PROMPT`` and ``EXTRACT_PROMPT`` from its repository at the
  pinned commit, fetched at run time, checked by SHA-256 and read with ``ast`` (never executed); ``memory`` becomes
  facts, ``intentions`` notes with ``valid_until`` as the due date.
"""

import ast
import hashlib
import json
import os
import re
import urllib.request
from pathlib import Path

from memeval.schema import THINK_BLOCK, is_valid_date

MEMREADER_SYSTEM = (
    "You are a memory extraction agent. Your job is to analyze conversations and decide what information is worth "
    "storing in long-term memory.\n\n"
    "Available actions (call exactly one per turn):\n"
    "- search_memory: Search existing memories for context\n"
    "- add_memory: Extract and store valuable facts, preferences, or events\n"
    "- buffer_memory: Accumulate this turn and wait for more context\n"
    "- ignore_memory: Nothing worth storing\n\n"
    "Guidelines:\n"
    "- Store specific, verifiable facts\n"
    "- Do not store generic greetings, chitchat, or vague statements\n"
    "- UserMemory: personal attributes or preferences about the user\n"
    "- LongTermMemory: facts, events, or shared knowledge from the conversation\n"
    "- If unsure whether information already exists, call search_memory first"
)


def _tool(name: str, description: str, properties: dict, required: list[str]) -> dict:
    schema = {"type": "object", "properties": properties, "required": required}
    return {"type": "function", "function": {"name": name, "description": description, "parameters": schema}}


_MEMORY_ITEM = {
    "type": "object",
    "properties": {
        "key": {"type": "string"},
        "memory_type": {"type": "string", "enum": ["LongTermMemory", "UserMemory"]},
        "value": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["key", "memory_type", "value", "tags"],
}
MEMREADER_TOOLS = [
    _tool("search_memory", "Search historical memories for context.", {"query": {"type": "string"}}, ["query"]),
    _tool(
        "add_memory",
        "Extract and store memories.",
        {"memory_list": {"type": "array", "items": _MEMORY_ITEM}, "summary": {"type": "string"}},
        ["memory_list", "summary"],
    ),
    _tool("buffer_memory", "Buffer for later processing.", {"reason": {"type": "string"}}, ["reason"]),
    _tool("ignore_memory", "Ignore low-value content.", {"reason": {"type": "string"}}, ["reason"]),
]
HY_PROMPTS_URL = (
    "https://raw.githubusercontent.com/Tencent-Hunyuan/Hy-Memory/"
    "d8138b501a755f662a024f7e8eb879613eabf1d3/hy_memory/prompts/en.py"
)
HY_PROMPTS_SHA256 = "bb9c451114bf67d5769d27fc741704a2781c58533fcd0cf20d33c9cf602ace56"
_TOOL_CALL = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.DOTALL)
_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _merge_parts(parts: list[dict], convert) -> dict:
    """Every part's converted items in order, a repeated text kept once."""
    merged, seen = {"facts": [], "notes": []}, set()
    for part in parts:
        for key, entries in convert(part).items():
            for entry in entries:
                if entry["text"] not in seen:
                    seen.add(entry["text"])
                    merged[key].append(entry)
    return merged


def _fact(text: str, speaker: str = "") -> dict:
    return {"quote": "", "text": text, "speaker": speaker, "kind": "fact"}


class MemReaderReader:
    name = "memreader"
    # The card's sampling, with room for its <think> block over a 10k-token part (the card's 1,024 cuts it off).
    params = {
        "temperature": 0.2,
        "max_tokens": 4096,
        "tools": MEMREADER_TOOLS,
        "chat_template_kwargs": {"enable_thinking": True},
    }

    def messages(self, item: dict, bounds, index: int, quotes) -> list[dict]:
        start, end = bounds[index]
        user = "Please analyze the following conversation and decide what to store:\n\n" + item["input"][start:end]
        return [{"role": "system", "content": MEMREADER_SYSTEM}, {"role": "user", "content": user}]

    @staticmethod
    def _calls(part: dict) -> list[dict]:
        calls = [c.get("function", c) for c in part.get("tool_calls") or []]
        for raw in _TOOL_CALL.findall(THINK_BLOCK.sub("", part.get("content") or "")):
            try:
                calls.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
        return calls

    def _convert(self, part: dict) -> dict:
        facts = []
        for call in self._calls(part):
            if call.get("name") != "add_memory":
                continue
            args = call.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    continue
            for memory in (args or {}).get("memory_list") or []:
                if isinstance(memory, dict) and isinstance(memory.get("value"), str) and memory["value"].strip():
                    facts.append(_fact(memory["value"].strip()))
        return {"facts": facts, "notes": []}

    def merge(self, item: dict, bounds, parts: list[dict]) -> dict:
        return _merge_parts(parts, self._convert)


def _hy_prompts(cache_dir: Path) -> tuple[str, str]:
    """(system prompt, user template) from the pinned Hy-Memory file, downloaded once and checked."""
    path = cache_dir / f"hy_memory_en_{HY_PROMPTS_SHA256[:12]}.py"
    if not path.exists():
        cache_dir.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(HY_PROMPTS_URL, timeout=60) as resp:
            path.write_bytes(resp.read())
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != HY_PROMPTS_SHA256:
        path.unlink()
        raise RuntimeError(f"{HY_PROMPTS_URL} changed: its SHA-256 no longer matches HY_PROMPTS_SHA256")
    constants = {
        target.id: node.value.value
        for node in ast.parse(data.decode()).body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    return constants["EXTRACT_SYSTEM_PROMPT"], constants["EXTRACT_PROMPT"]


class HyMemoryReader:
    name = "hymemory"
    # The card's greedy decoding; 4,096 tokens instead of its 512, since a part holds about 10k tokens of source.
    params = {"temperature": 0.0, "max_tokens": 4096}

    def __init__(self, cache_dir: Path):
        self.system, self.template = _hy_prompts(cache_dir)

    def messages(self, item: dict, bounds, index: int, quotes) -> list[dict]:
        start, end = bounds[index]
        message = {"role": "user", "content": item["input"][start:end]}
        if item.get("owner"):
            message["name"] = item["owner"]
        user = self.template.format(
            last_messages="(none)",
            content=json.dumps([message], ensure_ascii=False, indent=2),
            memory_at=item["date"],
            current_date=item["date"],
        )
        return [{"role": "system", "content": self.system}, {"role": "user", "content": user}]

    @staticmethod
    def _convert(part: dict) -> dict:
        text = THINK_BLOCK.sub("", part.get("content") or "")
        answer = None
        for raw in _FENCED_JSON.findall(text) or [text[text.find("{") : text.rfind("}") + 1]]:
            try:
                answer = json.loads(raw)
            except json.JSONDecodeError:
                continue
        if not isinstance(answer, dict):
            return {"facts": [], "notes": []}
        facts = [
            _fact(m["content"].strip())
            for m in answer.get("memory") or []
            if isinstance(m, dict) and isinstance(m.get("content"), str) and m["content"].strip()
        ]
        notes = []
        for intention in answer.get("intentions") or []:
            if (
                isinstance(intention, dict)
                and isinstance(intention.get("content"), str)
                and intention["content"].strip()
            ):
                due = intention.get("valid_until")
                notes.append(
                    {
                        "quote": "",
                        "text": intention["content"].strip(),
                        "due": due if isinstance(due, str) and is_valid_date(due) else None,
                    }
                )
        return {"facts": facts, "notes": notes}

    def merge(self, item: dict, bounds, parts: list[dict]) -> dict:
        return _merge_parts(parts, self._convert)


def native_reader(name: str):
    """The reader for ``name``; Hy-Memory's prompt file is cached under $HALO_SCRATCH or $TMPDIR."""
    if name == "memreader":
        return MemReaderReader()
    cache = Path(os.environ.get("HALO_SCRATCH") or os.environ.get("TMPDIR") or "/tmp") / "memeval-native"
    return HyMemoryReader(cache)
