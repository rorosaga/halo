"""OpenAI-compatible chat client for Nebius, OpenRouter, Mistral, OpenAI, Baseten and the Hugging Face router, with a
spend ledger and a hard budget."""

import http.client
import json
import logging
import os
import random
import threading
import time
import urllib.error
import urllib.request

logger = logging.getLogger(__name__)

PROVIDERS = {
    "nebius": ("https://api.tokenfactory.nebius.com/v1/chat/completions", "NEBIUS_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1/chat/completions", "MISTRAL_API_KEY"),
    "openai": ("https://api.openai.com/v1/chat/completions", "OPENAI_API_KEY"),
    "baseten": ("https://inference.baseten.co/v1/chat/completions", "BASETEN_API_KEY"),
    # Hugging Face Inference Providers: a model id ends in ':host' to pin the host that serves it, billed to HF credit.
    "hf": ("https://router.huggingface.co/v1/chat/completions", "HF_TOKEN"),
}
# How each provider takes its key; the rest use a bearer token.
AUTH_SCHEME = {"baseten": "Api-Key "}
# Where a call goes when its host refuses it for rate (429), spent credit (402) or no pinned backend (503): the same
# model on the first host of its order it has not tried, cheapest first and Nebius last. Baseten allows 15 requests
# and 100k tokens a minute.
OVERFLOW_ORDER = (
    ("openrouter", "deepseek/deepseek-v4.1-flash-1017"),
    ("mistral", "deepseek-v4-1-flash-1017"),
    ("baseten", "deepseek-ai/DeepSeek-V4.1-Flash-1017"),
    ("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017"),
)
GPT_OSS_ORDER = (("baseten", "openai/gpt-oss-120b"), ("nebius", "openai/gpt-oss-120b"))
OVERFLOW_CODES = (402, 429, 503)
# Seconds a call waits out a dead connection on its own host before it fails. time.monotonic stops while the Mac
# sleeps, so a lid closed for hours spends none of it and the call waits for the network after the wake.
OFFLINE_PATIENCE = 15 * 60
# The file a spend guard writes a provider's name to when it stops it (one name a line); overflow skips those.
STOPPED_HOSTS_VAR = "HC_STOPPED_HOSTS"
# The row a thread is building, recorded on each ledger line so cost can be split by row.
call_context = threading.local()
# Requests a minute a provider is held to, across threads (opt-in: empty unless a caller sets it).
RATE_LIMITS = {}
_rate_lock = threading.Lock()
_next_start = {}


def _wait_turn(provider):
    """Sleep until `provider` may take another request under RATE_LIMITS."""
    per_minute = RATE_LIMITS.get(provider)
    if not per_minute:
        return
    with _rate_lock:
        start = max(time.monotonic(), _next_start.get(provider, 0.0))
        _next_start[provider] = start + 60.0 / per_minute
    time.sleep(max(0.0, start - time.monotonic()))


# USD per million tokens (prompt, completion, cached prompt), read from each provider's price list on 2026-12-03.
PRICES = {
    ("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017"): (0.30, 1.20, 0.006),
    ("nebius", "Qwen/Qwen3-30B-A3B-Instruct-2507"): (0.10, 0.30, 0.10),
    ("nebius", "MiniMaxAI/MiniMax-M3.1-Flash"): (0.15, 0.60, 0.015),
    ("nebius", "google/gemma-3-27b-it"): (0.10, 0.30, 0.04),
    ("nebius", "openai/gpt-oss-120b"): (0.15, 0.60, 0.10),
    ("nebius", "zai-org/GLM-5.3-Flash"): (0.15, 0.50, 0.03),
    ("nebius", "zai-org/GLM-5.4"): (1.40, 4.40, 1.40),
    ("nebius", "reflection/beam"): (0.25, 1.00, 0.05),
    ("openrouter", "deepseek/deepseek-v4.1-flash-1017"): (0.02, 0.20, 0.02),
    ("mistral", "mistral-small-2603"): (0.15, 0.60, 0.15),
    ("mistral", "deepseek-v4-1-flash-1017"): (0.30, 1.20, 0.007),
    ("openai", "gpt-4.1-mini"): (0.40, 1.60, 0.10),
    ("openai", "gpt-5-mini"): (0.25, 2.00, 0.025),
    ("baseten", "deepseek-ai/DeepSeek-V4.1-Flash-1017"): (0.30, 1.20, 0.007),
    ("baseten", "openai/gpt-oss-120b"): (0.10, 0.50, 0.10),
    ("hf", "deepseek-ai/DeepSeek-V4.1-Flash-1017:deepinfra"): (0.098, 0.294, 0.00294),
    ("hf", "MiniMaxAI/MiniMax-M3.1-Flash:nebius"): (0.15, 0.60, 0.015),
    # Baseten's price list of 2026-12-05 (the run-2 teacher pilot's check model).
    ("baseten", "deepseek-ai/DeepSeek-V4-Pro-0813"): (1.32, 3.96, 0.132),
}
# Tax a provider takes from the balance on top of usage: Nebius charges 21 percent VAT.
TAX = {"nebius": 1.21}

# Extra request fields that turn off or bound reasoning, per model. A "#think" suffix names the same API model with its
# default reasoning left on.
EXTRA = {
    "deepseek-ai/DeepSeek-V4.1-Flash-1017": {"chat_template_kwargs": {"thinking": False}},
    "openai/gpt-oss-120b": {"reasoning_effort": "low"},
    "zai-org/GLM-5.4": {"reasoning_effort": "low"},
    "gpt-5-mini": {"reasoning_effort": "low"},
    "deepseek-ai/DeepSeek-V4.1-Flash-1017#think": {},
    "MiniMaxAI/MiniMax-M3.1-Flash": {},
    # Beam refuses a retry turn whose earlier reasoning is not sent back; the retries here never send it.
    "reflection/beam": {"allow_missing_thinking": True},
    # One OpenRouter backend for every call, at the fp4 weights Nebius serves, so the model behind a row is known.
    # The router ignores chat_template_kwargs; its own reasoning switch turns DeepSeek's thinking off.
    "deepseek-ai/DeepSeek-V4.1-Flash-1017:deepinfra": {"reasoning": {"enabled": False}},
    "MiniMaxAI/MiniMax-M3.1-Flash:nebius": {},
    # gen.picker_teacher: the teacher (thinking on, its default) on either host, and the bank writer (thinking off).
    # Their own names keep them out of OVERFLOW_ORDER (no move to another host) and out of REASONING_HEADROOM (the
    # teacher's max_tokens is the whole cap, thinking included).
    "deepseek-ai/DeepSeek-V4.1-Flash-1017:deepinfra#teacher": {},
    "deepseek-ai/DeepSeek-V4.1-Flash-1017#teacher": {},
    "deepseek-ai/DeepSeek-V4.1-Flash-1017#writer": {"chat_template_kwargs": {"thinking": False}},
    "deepseek-ai/DeepSeek-V4-Pro-0813": {},
    "deepseek/deepseek-v4.1-flash-1017": {
        "reasoning": {"enabled": False},
        "provider": {"order": ["sail-research"], "quantizations": ["fp4"], "allow_fallbacks": False},
    },
}


# Models whose hidden reasoning counts against max_tokens and cannot be turned off.
REASONING_HEADROOM = {
    "MiniMaxAI/MiniMax-M3.1-Flash": 10000,
    "MiniMaxAI/MiniMax-M3.1-Flash:nebius": 10000,
    "openai/gpt-oss-120b": 3000,
    "zai-org/GLM-5.4": 6000,
    "gpt-5-mini": 6000,
    "reflection/beam": 2000,
    "deepseek-ai/DeepSeek-V4.1-Flash-1017#think": 8000,
}


# OpenAI reasoning models take max_completion_tokens and only the default temperature.
COMPLETION_TOKENS_ONLY = frozenset({"gpt-5-mini"})


class BudgetExceeded(RuntimeError):
    pass


class TruncatedError(ValueError):
    """The reply hit max_tokens: its text is cut, so a caller may retry rather than parse it."""


class Ledger:
    """Thread-safe running cost, tax included; refuses new calls once `budget` USD is spent."""

    def __init__(self, budget, path):
        self.budget = budget
        self.path = path
        self.spent = 0.0
        self.calls = 0
        self.tokens = {"prompt": 0, "completion": 0}
        self._lock = threading.Lock()

    def check(self):
        if self.spent >= self.budget:
            raise BudgetExceeded(f"spent ${self.spent:.3f} of ${self.budget:.2f}")

    def add(self, provider, model, usage, seconds, purpose, served=None):
        p_in, p_out, p_cached = PRICES[(provider, model.split("#")[0])]
        pt, ct = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
        cached = (
            (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
            or usage.get("prompt_cache_hit_tokens")
            or 0
        )
        cost = ((pt - cached) * p_in + cached * p_cached + ct * p_out) / 1e6 * TAX.get(provider, 1.0)
        with self._lock:
            self.spent += cost
            self.calls += 1
            self.tokens["prompt"] += pt
            self.tokens["completion"] += ct
            with open(self.path, "a") as f:
                f.write(
                    json.dumps(
                        {
                            "t": round(time.time()),
                            "provider": provider,
                            "model": model,
                            "purpose": purpose,
                            "row": getattr(call_context, "row", None),
                            "prompt_tokens": pt,
                            "completion_tokens": ct,
                            "cached_tokens": cached,
                            "reasoning_tokens": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
                            or 0,
                            "usd": round(cost, 6),
                            "seconds": round(seconds, 1),
                            **(served or {}),
                        }
                    )
                    + "\n"
                )
        return cost


def is_offline(e):
    """Whether `e` is a connection-level failure (refused, reset, DNS, a timeout, a body cut off) rather than an
    answer from the host."""
    return isinstance(e, (OSError, http.client.HTTPException)) and not isinstance(e, urllib.error.HTTPError)


def chat(
    ledger,
    provider,
    model,
    messages,
    *,
    max_tokens,
    temperature=0.9,
    purpose="",
    retries=4,
    timeout=300,
    response_format=None,
):
    """One chat completion; returns the message text. Waits out a dead connection on the same host for up to
    OFFLINE_PATIENCE seconds of awake time, retries transient HTTP errors with backoff, sends a call its host refuses
    with an OVERFLOW_CODES status to the OVERFLOW host, and raises TruncatedError at once. Only an answered call is
    written to the ledger. `response_format` (e.g. {"type": "json_object"}) is sent as given."""
    if model in REASONING_HEADROOM:
        max_tokens += REASONING_HEADROOM[model]
    attempt = 0
    offline_since, offline_tries = None, 0
    tried = {(provider, model)}
    while True:
        ledger.check()
        _wait_turn(provider)
        t0 = time.time()
        body = {
            "model": model.split("#")[0],
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
            **EXTRA.get(model, {}),
        }
        if response_format:
            body["response_format"] = response_format
        if model in COMPLETION_TOKENS_ONLY:
            body["max_completion_tokens"] = body.pop("max_tokens")
            del body["temperature"]
        url, key_var = PROVIDERS[provider]
        req_headers = {
            "Authorization": AUTH_SCHEME.get(provider, "Bearer ") + os.environ[key_var],
            "Content-Type": "application/json",
        }
        try:
            req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=req_headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.load(r)
            served = {"generation": d.get("id"), "served_by": d.get("provider")} if provider == "openrouter" else None
            ledger.add(provider, model, d.get("usage") or {}, time.time() - t0, purpose, served)
            text = d["choices"][0]["message"].get("content") or ""
            if d["choices"][0].get("finish_reason") == "length":
                raise TruncatedError(f"truncated at max_tokens={max_tokens}")
            return text
        except TruncatedError:
            raise  # the same request would be cut again; the caller decides whether to retry
        except (OSError, http.client.HTTPException, KeyError, ValueError) as e:
            if is_offline(e):
                offline_since = offline_since or time.monotonic()
                if time.monotonic() - offline_since >= OFFLINE_PATIENCE:
                    raise
                logger.info("offline: %s %r; waiting to retry", provider, e)
                time.sleep(min(60, 2**offline_tries) + random.random())
                offline_tries += 1
                continue
            offline_since, offline_tries = None, 0
            code = getattr(e, "code", None)
            order = next((o for o in (OVERFLOW_ORDER, GPT_OSS_ORDER) if (provider, model) in o), ())
            stopped = stopped_hosts()
            nxt = next((h for h in order if h not in tried and h[0] not in stopped), None)
            if code in OVERFLOW_CODES and nxt:  # a move takes no retry
                logger.info("overflow: %s answered %s; moving to %s", provider, code, nxt[0])
                provider, model = nxt
                tried.add(nxt)
                continue
            if code in (400, 401, 403, 404) or attempt >= retries:
                raise
            time.sleep(2**attempt + random.random())
            attempt += 1


def stopped_hosts():
    """Providers a spend guard has stopped, read afresh from the file $HC_STOPPED_HOSTS names; none when it is unset or
    the file does not exist yet."""
    path = os.environ.get(STOPPED_HOSTS_VAR)
    if not path or not os.path.exists(path):
        return set()
    with open(path) as f:
        return {line.strip() for line in f if line.strip()}


def parse_json(text):
    """The first JSON object in `text`, tolerating code fences and leading prose."""
    s = text.strip()
    if s.startswith("```"):
        s = s.split("\n", 1)[1].rsplit("```", 1)[0]
    start = s.find("{")
    if start < 0:
        raise ValueError("no JSON object in reply")
    obj, _ = json.JSONDecoder(strict=False).raw_decode(s[start:])
    return obj
