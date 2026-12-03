"""A minimal OpenAI-compatible chat client on the standard library, so the eval installs nothing."""

import http.client
import json
import time
import urllib.error
import urllib.request

RETRY_STATUS = (408, 409, 425, 429, 500, 502, 503, 504, 529)


class ChatClient:
    def __init__(self, base_url: str, model: str, api_key: str | None, timeout: float = 600.0, retries: int = 4):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model, self.api_key, self.timeout, self.retries = model, api_key, timeout, retries

    def complete(self, messages: list[dict], **params) -> dict:
        """POST one chat completion (``tools=`` passes through); returns {content, tool_calls, finish_reason, usage,
        latency_s, error}."""
        body = {"model": self.model, "messages": messages, **{k: v for k, v in params.items() if v is not None}}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = json.dumps(body).encode()
        last_err = None
        for attempt in range(self.retries + 1):
            start = time.monotonic()
            try:
                req = urllib.request.Request(self.url, data=data, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    payload = json.loads(resp.read())
                choice = payload["choices"][0]
                return {
                    "content": choice["message"].get("content"),
                    "tool_calls": choice["message"].get("tool_calls") or [],
                    "finish_reason": choice.get("finish_reason"),
                    "usage": payload.get("usage") or {},
                    "latency_s": round(time.monotonic() - start, 3),
                    "error": None,
                }
            except urllib.error.HTTPError as exc:
                detail = exc.read()[:300].decode(errors="replace")
                last_err = f"HTTP {exc.code}: {detail}"
                if exc.code not in RETRY_STATUS:
                    break
            # OSError covers a refused or reset connection (a one-request-at-a-time server resets the others).
            except (OSError, http.client.HTTPException, KeyError, IndexError, json.JSONDecodeError) as exc:
                last_err = f"{type(exc).__name__}: {exc}"
            time.sleep(min(60, 2**attempt * 2))
        return {
            "content": None,
            "tool_calls": [],
            "finish_reason": None,
            "usage": {},
            "latency_s": None,
            "error": last_err,
        }
