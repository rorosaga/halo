"""OpenAI-compatible chat client for Nebius Token Factory and OpenRouter, with a spend ledger and a hard budget."""

import json
import os
import random
import threading
import time
import urllib.error
import urllib.request

PROVIDERS = {
    "nebius": ("https://api.tokenfactory.nebius.com/v1/chat/completions", "NEBIUS_API_KEY"),
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_API_KEY"),
    "mistral": ("https://api.mistral.ai/v1/chat/completions", "MISTRAL_API_KEY"),
    "openai": ("https://api.openai.com/v1/chat/completions", "OPENAI_API_KEY"),
}

# USD per million tokens (prompt, completion), read from each provider's /models on 2026-12-02.
PRICES = {
    ("nebius", "deepseek-ai/DeepSeek-V4.1-Flash-1017"): (0.30, 1.20),
    ("nebius", "Qwen/Qwen3-30B-A3B-Instruct-2507"): (0.10, 0.30),
    ("nebius", "MiniMaxAI/MiniMax-M3.1-Flash"): (0.15, 0.60),
    ("nebius", "google/gemma-3-27b-it"): (0.10, 0.30),
    ("nebius", "openai/gpt-oss-120b"): (0.15, 0.60),
    ("nebius", "zai-org/GLM-5.3-Flash"): (0.15, 0.50),
    ("openrouter", "deepseek/deepseek-v4.1-flash-1017"): (0.02, 0.20),
    ("mistral", "mistral-small-2603"): (0.15, 0.60),
    ("openai", "gpt-4.1-mini"): (0.40, 1.60),
    ("nebius", "reflection/beam"): (0.25, 1.00),
}

# Extra request fields that turn off or bound reasoning, per model. A "#think" suffix names the same API model with its
# default reasoning left on.
EXTRA = {
    "deepseek-ai/DeepSeek-V4.1-Flash-1017": {"chat_template_kwargs": {"thinking": False}},
    "openai/gpt-oss-120b": {"reasoning_effort": "low"},
    "deepseek-ai/DeepSeek-V4.1-Flash-1017#think": {},
    "MiniMaxAI/MiniMax-M3.1-Flash": {},
    # Beam refuses a retry turn whose earlier reasoning is not sent back; the retries here never send it.
    "reflection/beam": {"allow_missing_thinking": True},
}


# Models whose hidden reasoning counts against max_tokens and cannot be turned off.
REASONING_HEADROOM = {
    "MiniMaxAI/MiniMax-M3.1-Flash": 10000,
    "openai/gpt-oss-120b": 3000,
    "reflection/beam": 2000,
    "deepseek-ai/DeepSeek-V4.1-Flash-1017#think": 8000,
}


class BudgetExceeded(RuntimeError):
    pass


class TruncatedError(ValueError):
    """The reply hit max_tokens: its text is cut, so a caller may retry rather than parse it."""


class Ledger:
    """Thread-safe running cost; refuses new calls once `budget` USD is spent."""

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

    def add(self, provider, model, usage, seconds, purpose):
        p_in, p_out = PRICES[(provider, model.split("#")[0])]
        pt, ct = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
        cost = (pt * p_in + ct * p_out) / 1e6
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
                            "prompt_tokens": pt,
                            "completion_tokens": ct,
                            "usd": round(cost, 6),
                            "seconds": round(seconds, 1),
                        }
                    )
                    + "\n"
                )
        return cost


def chat(ledger, provider, model, messages, *, max_tokens, temperature=0.9, purpose="", retries=4, timeout=300):
    """One chat completion; returns the message text. Retries transient HTTP errors with backoff; raises TruncatedError at once."""
    url, key_var = PROVIDERS[provider]
    if model in REASONING_HEADROOM:
        max_tokens += REASONING_HEADROOM[model]
    body = {
        "model": model.split("#")[0],
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        **EXTRA.get(model, {}),
    }
    req_headers = {"Authorization": "Bearer " + os.environ[key_var], "Content-Type": "application/json"}
    for attempt in range(retries + 1):
        ledger.check()
        t0 = time.time()
        try:
            req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=req_headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.load(r)
            ledger.add(provider, model, d.get("usage") or {}, time.time() - t0, purpose)
            text = d["choices"][0]["message"].get("content") or ""
            if d["choices"][0].get("finish_reason") == "length":
                raise TruncatedError(f"truncated at max_tokens={max_tokens}")
            return text
        except TruncatedError:
            raise  # the same request would be cut again; the caller decides whether to retry
        except (
            urllib.error.HTTPError,
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            KeyError,
            ValueError,
        ) as e:
            code = getattr(e, "code", None)
            if code in (400, 401, 403, 404) or attempt == retries:
                raise
            time.sleep(2**attempt + random.random())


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
