"""Настройки AI-движка. Читаются из переменных окружения при каждом вызове
get_settings(), поэтому в тестах их можно менять через monkeypatch.

Провайдер один — OpenAI. Ключ обязателен: без него движок не стартует (никаких тихих заглушек)."""
from __future__ import annotations

import os
from dataclasses import dataclass

try:  # .env необязателен
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

from .errors import AIConfigError

SUPPORTED_PROVIDERS = ("openai",)


@dataclass(frozen=True)
class Settings:
    provider: str
    openai_api_key: str
    openai_model: str
    openai_search_model: str
    openai_fallback_model: str
    temperature: float
    timeout_s: float
    max_retries: int
    max_syllabus_chars: int      # бюджет текста на ВСЕ загруженные силлабусы
    max_curriculum_chars: int    # бюджет текста РУП (таблица на 4 года длиннее силлабуса)
    roi_cap: int
    roi_base_min: int
    roi_base_max: int
    link_check_timeout_s: float


def get_settings() -> Settings:
    provider = os.getenv("LLM_PROVIDER", "openai").strip().lower() or "openai"
    model = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    return Settings(
        provider=provider,
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        openai_model=model,
        openai_search_model=os.getenv("OPENAI_SEARCH_MODEL", model),
        openai_fallback_model=os.getenv("OPENAI_FALLBACK_MODEL", "").strip(),
        temperature=float(os.getenv("LLM_TEMPERATURE", "0.3")),
        timeout_s=float(os.getenv("LLM_TIMEOUT_S", "45")),
        max_retries=max(1, int(os.getenv("LLM_MAX_RETRIES", "3"))),
        max_syllabus_chars=int(os.getenv("MAX_SYLLABUS_CHARS", "24000")),
        max_curriculum_chars=int(os.getenv("MAX_CURRICULUM_CHARS", "40000")),
        roi_cap=int(os.getenv("ROI_CAP", "96")),
        roi_base_min=int(os.getenv("ROI_BASE_MIN", "0")),
        roi_base_max=int(os.getenv("ROI_BASE_MAX", "100")),
        link_check_timeout_s=float(os.getenv("LINK_CHECK_TIMEOUT_S", "8")),
    )


def require_configured(settings: Settings) -> None:
    """Бросает AIConfigError, если провайдер/ключ заданы некорректно."""
    if settings.provider not in SUPPORTED_PROVIDERS:
        raise AIConfigError(
            f"Неизвестный LLM_PROVIDER: {settings.provider!r} (поддерживается: {', '.join(SUPPORTED_PROVIDERS)})"
        )
    if not settings.openai_api_key:
        raise AIConfigError("OPENAI_API_KEY не задан: добавьте ключ в .env")
