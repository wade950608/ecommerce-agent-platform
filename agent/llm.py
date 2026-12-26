"""Unified OpenAI-compatible LLM client supporting local Ollama, OpenAI, and Gemini."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

PRESETS: dict[str, tuple[str, str]] = {
    "local": ("http://127.0.0.1:11434/v1", "qwen3:1.7b"),
    "openai": ("https://api.openai.com/v1", "gpt-4o-mini"),
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/", "gemini-2.5-flash"),
}

_THINK_RE = re.compile(r"<think>.*?</think>\s*", flags=re.DOTALL)


@dataclass(slots=True)
class ToolCallSpec:
    id: str
    name: str
    arguments: str


@dataclass(slots=True)
class LLMResponse:
    content: str
    tool_calls: list[ToolCallSpec] = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0


class LLMBackend(Protocol):
    profile: str
    model: str

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse: ...


def strip_think_tags(text: str | None) -> str:
    if not text:
        return ""
    return _THINK_RE.sub("", text).strip()


class OpenAICompatibleLLM:
    """Calls any OpenAI-compatible /chat/completions endpoint via .env profile."""

    def __init__(self, profile: str | None = None) -> None:
        self.profile = (profile or os.getenv("LLM_PROFILE", "local")).lower()
        p = self.profile.upper()
        default_base, default_model = PRESETS.get(self.profile, PRESETS["local"])
        self.base_url = os.getenv(f"{p}_BASE_URL") or os.getenv("LLM_BASE_URL") or default_base
        self.model = os.getenv(f"{p}_MODEL") or os.getenv("LLM_MODEL") or default_model
        self.api_key = os.getenv(f"{p}_API_KEY") or ("ollama" if self.profile == "local" else "")
        req_timeout = 300 if self.profile == "local" else 120
        self.client = OpenAI(
            base_url=self.base_url, api_key=self.api_key or "ollama", timeout=req_timeout
        )

    def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if tools:
            kwargs["tools"] = tools
        if self.profile == "local":
            kwargs["max_tokens"] = 512
            kwargs["extra_body"] = {
                "reasoning_effort": "none",
                "think": False,
                "keep_alive": "30m",
            }

        resp = self.client.chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        calls: list[ToolCallSpec] = []
        for tc in msg.tool_calls or []:
            calls.append(
                ToolCallSpec(
                    id=tc.id,
                    name=tc.function.name,
                    arguments=tc.function.arguments or "{}",
                )
            )
        usage = resp.usage
        return LLMResponse(
            content=strip_think_tags(msg.content),
            tool_calls=calls,
            prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
            completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        )


def get_llm(profile: str | None = None) -> OpenAICompatibleLLM:
    return OpenAICompatibleLLM(profile=profile)
