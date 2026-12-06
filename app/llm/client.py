from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx

from app.llm.config_store import LlmSettings


@dataclass(frozen=True)
class StreamDelta:
    kind: str  # "token" | "reasoning"
    text: str


async def stream_chat_completion(
    settings: LlmSettings,
    messages: list[dict[str, str]],
    timeout_sec: float = 90.0,
) -> AsyncIterator[StreamDelta]:
    """
    Stream SSE deltas from DeepSeek or any OpenAI-compatible /chat/completions endpoint.
    """
    url = f"{settings.base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.model,
        "messages": messages,
        "stream": True,
        "temperature": settings.temperature,
        "max_tokens": settings.max_tokens,
    }

    async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_sec, connect=10.0)) as client:
        async with client.stream("POST", url, headers=headers, json=payload) as resp:
            if resp.status_code >= 400:
                body = (await resp.aread()).decode("utf-8", errors="replace")
                raise RuntimeError(f"LLM API HTTP {resp.status_code}: {body[:400]}")

            async for raw_line in resp.aiter_lines():
                line = raw_line.strip()
                if not line or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                reasoning = delta.get("reasoning_content")
                if reasoning:
                    yield StreamDelta(kind="reasoning", text=reasoning)
                content = delta.get("content")
                if content:
                    yield StreamDelta(kind="token", text=content)
