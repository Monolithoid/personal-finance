"""Minimal OpenAI client (Responses API with a strict JSON schema), standard library only.

The key comes from the environment. Neither the key, the prompt nor the answer is ever
logged or put in an error message.
"""

from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.request

URL = "https://api.openai.com/v1/responses"
DEFAULT_MODEL = "gpt-6-luna"
TIMEOUT_SECONDS = 60


class LLMError(RuntimeError):
    """The provider could not give a usable answer. The message holds no private data."""


def configured() -> bool:
    return bool(os.environ.get("LLM_API_KEY", "").strip())


def model() -> str:
    return os.environ.get("LLM_MODEL", "").strip() or DEFAULT_MODEL


class OpenAI:
    def __init__(self):
        if not configured():
            raise LLMError("LLM_API_KEY is not set")
        self.model = model()
        self.input_tokens = 0
        self.output_tokens = 0

    def ask(self, system: str, user: str, name: str, schema: dict) -> dict:
        """One request; the answer is the JSON object described by `schema`."""
        body = {
            "model": self.model,
            "input": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "reasoning": {"effort": "low"},
            "store": False,
            "text": {"format": {"type": "json_schema", "name": name, "schema": schema, "strict": True}},
        }
        request = urllib.request.Request(
            URL,
            data=json.dumps(body).encode(),
            headers={
                "Authorization": f"Bearer {os.environ['LLM_API_KEY'].strip()}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
                payload = json.load(response)
        except urllib.error.HTTPError as error:
            raise LLMError(f"the provider answered with HTTP status {error.code}") from None
        except (OSError, ValueError, http.client.HTTPException):
            raise LLMError("the provider is unreachable or sent an unreadable answer") from None
        return self._read(payload)

    def _read(self, payload: dict) -> dict:
        try:
            usage = payload.get("usage") or {}
            self.input_tokens += usage.get("input_tokens", 0)
            self.output_tokens += usage.get("output_tokens", 0)
            if payload.get("status", "completed") != "completed":
                raise LLMError("the answer is incomplete")
            text = "".join(
                part["text"]
                for item in payload["output"]
                if item.get("type") == "message"
                for part in item["content"]
                if part.get("type") == "output_text"
            )
            answer = json.loads(text)
        except (KeyError, TypeError, AttributeError, ValueError):
            raise LLMError("the answer has an unexpected shape or was refused") from None
        if not isinstance(answer, dict):
            raise LLMError("the answer has an unexpected shape or was refused")
        return answer
