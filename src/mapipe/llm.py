"""LLM clients. The pipeline works without one; with one, it plans and narrates.

`OpenAICompatibleModel` talks to any server that speaks the OpenAI chat
completions API (OpenAI, Groq, Together, a local Ollama or vLLM server).
`ScriptedModel` returns fixed replies, for tests and offline demos.
"""
from __future__ import annotations

import os
from typing import Protocol

import httpx


class ChatModel(Protocol):
    name: str

    def complete(self, system: str, user: str) -> str: ...


class OpenAICompatibleModel:
    def __init__(self, model: str, base_url: str | None = None, api_key: str | None = None, timeout: float = 60):
        self.name = model
        self.base_url = (base_url or os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")).rstrip("/")
        self.api_key = api_key or os.environ.get("LLM_API_KEY", "")
        self.timeout = timeout

    def complete(self, system: str, user: str) -> str:
        r = httpx.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"} if self.api_key else {},
            json={
                "model": self.name,
                "temperature": 0,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            },
            timeout=self.timeout,
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


class ScriptedModel:
    """Returns the given replies in order (the last one repeats)."""

    def __init__(self, replies: list[str], name: str = "scripted"):
        self.name = name
        self.replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        return self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]


def from_env() -> ChatModel | None:
    """Build a model from LLM_MODEL / LLM_BASE_URL / LLM_API_KEY, or None."""
    model = os.environ.get("LLM_MODEL")
    return OpenAICompatibleModel(model) if model else None
