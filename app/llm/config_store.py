from __future__ import annotations

import json
import os
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal

ProviderMode = Literal["auto", "deepseek", "openai-compatible", "offline"]


@dataclass
class LlmSettings:
    provider: ProviderMode = "auto"
    base_url: str = "https://api.deepseek.com/v1"
    model: str = "deepseek-chat"
    api_key: str = ""
    temperature: float = 0.2
    max_tokens: int = 1800


def mask_api_key(key: str) -> str:
    cleaned = key.strip()
    if not cleaned:
        return ""
    if len(cleaned) <= 8:
        return "*" * len(cleaned)
    return f"{cleaned[:4]}****{cleaned[-4:]}"


class LlmConfigStore:
    """Thread-safe runtime LLM settings store (DeepSeek default + env fallback)."""

    def __init__(self, config_path: Path) -> None:
        self._path = config_path
        self._lock = threading.RLock()
        self._settings = self._load_initial()

    def _load_initial(self) -> LlmSettings:
        env_key = os.getenv("DEEPSEEK_API_KEY") or os.getenv("OPENAI_API_KEY") or ""
        env_base = os.getenv("LLM_BASE_URL") or "https://api.deepseek.com/v1"
        env_model = os.getenv("LLM_MODEL") or "deepseek-chat"
        settings = LlmSettings(
            provider="auto",
            base_url=env_base,
            model=env_model,
            api_key=env_key,
        )
        if self._path.exists():
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
                for field_name in ("provider", "base_url", "model", "api_key", "temperature", "max_tokens"):
                    if field_name in raw and raw[field_name] not in (None, ""):
                        setattr(settings, field_name, raw[field_name])
            except Exception:
                pass
        return settings

    def get(self) -> LlmSettings:
        with self._lock:
            return LlmSettings(**asdict(self._settings))

    def has_api_key(self) -> bool:
        with self._lock:
            return bool(self._settings.api_key.strip())

    def resolve_effective_mode(self) -> Literal["deepseek", "openai-compatible", "offline"]:
        with self._lock:
            if self._settings.provider == "offline":
                return "offline"
            if not self._settings.api_key.strip():
                return "offline"
            if "deepseek" in self._settings.base_url.lower() or self._settings.provider == "deepseek":
                return "deepseek"
            return "openai-compatible"

    def update(
        self,
        provider: ProviderMode | None = None,
        base_url: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        persist: bool = True,
    ) -> LlmSettings:
        with self._lock:
            if provider is not None:
                self._settings.provider = provider
            if base_url is not None and base_url.strip():
                self._settings.base_url = base_url.strip().rstrip("/")
            if model is not None and model.strip():
                self._settings.model = model.strip()
            if api_key is not None:
                # Allow empty string only if explicitly clearing, ignore masked sentinel
                if "****" not in api_key:
                    self._settings.api_key = api_key.strip()
            if temperature is not None:
                self._settings.temperature = float(temperature)
            if max_tokens is not None:
                self._settings.max_tokens = int(max_tokens)

            if persist:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                # Persist provider/base_url/model/api_key locally under knowledge/
                self._path.write_text(
                    json.dumps(asdict(self._settings), ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            return LlmSettings(**asdict(self._settings))
