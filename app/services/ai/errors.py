"""Исключения AI-движка (вынесены отдельно, чтобы не было циклических импортов)."""
from __future__ import annotations


class AIEngineError(RuntimeError):
    """Критичный сбой AI-части (после всех ретраев)."""


class AIConfigError(AIEngineError):
    """AI-движок не настроен (нет ключа, неизвестный провайдер)."""


class LLMError(RuntimeError):
    """Ошибка конкретного вызова LLM (пустой ответ, отказ модели)."""
