"""Клиент LLM (OpenAI) со Structured Outputs.

  * generate()       — chat.completions.parse(response_format=<Pydantic-класс>): ответ строго по схеме
  * find_resources() — Responses API + web_search: ищет РЕАЛЬНЫЕ бесплатные материалы по навыкам;
                       в ответ попадают только URL из цитат поиска, которые открываются по HTTP.

Заглушек нет: при сбое API поднимается исключение, а не подставной ответ.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel

from .config import Settings, get_settings, require_configured
from .errors import LLMError
from .links import only_cited, only_cited_hosts, verify_urls
from .prompts import block_web_resources
from .schemas import WebResourcesLLM

log = logging.getLogger("ai_llm")

T = TypeVar("T", bound=BaseModel)


class LLMClient(Protocol):
    async def generate(self, *, task: str, system: str, user: str, schema: type[T],
                       model: str | None = None) -> T: ...

    async def find_resources(self, skills: list[str], language: str) -> list[dict[str, Any]]: ...


def _cited_urls(resp: Any) -> list[str]:
    """URL, которые реально видел веб-поиск: источники web_search_call (include=web_search_call.action.sources)
    и аннотации url_citation. При structured output аннотаций обычно нет — остаются источники поиска."""
    urls: list[str] = []
    for item in getattr(resp, "output", None) or []:
        if getattr(item, "type", None) == "web_search_call":
            for src in getattr(getattr(item, "action", None), "sources", None) or []:
                if getattr(src, "url", None):
                    urls.append(src.url)
            continue
        if getattr(item, "type", None) != "message":
            continue
        for part in getattr(item, "content", None) or []:
            for ann in getattr(part, "annotations", None) or []:
                if getattr(ann, "type", None) == "url_citation" and getattr(ann, "url", None):
                    urls.append(ann.url)
    return urls


class OpenAIClient:
    def __init__(self, settings: Settings):
        require_configured(settings)
        from openai import AsyncOpenAI

        self._settings = settings
        self._client = AsyncOpenAI(api_key=settings.openai_api_key, timeout=settings.timeout_s, max_retries=2)
        self._model = settings.openai_model
        self._search_model = settings.openai_search_model
        self._temperature = settings.temperature

    async def generate(self, *, task: str, system: str, user: str, schema: type[T],
                       model: str | None = None) -> T:
        model = model or self._model
        kwargs: dict[str, Any] = {}
        # reasoning-модели (gpt-5*, o*) не принимают temperature
        if not re.match(r"^(gpt-5|o\d)", model):
            kwargs["temperature"] = self._temperature
        resp = await self._client.beta.chat.completions.parse(
            model=model,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format=schema,
            **kwargs,
        )
        msg = resp.choices[0].message
        if getattr(msg, "refusal", None):
            raise LLMError(f"OpenAI отказался отвечать: {msg.refusal}")
        if msg.parsed is None:
            raise LLMError(f"OpenAI вернул пустой ответ для задачи {task}")
        return msg.parsed

    async def find_resources(self, skills: list[str], language: str) -> list[dict[str, Any]]:
        """Веб-поиск бесплатных материалов. Возвращает только проверенные ссылки."""
        system, user = block_web_resources(language, skills)
        resp = await self._client.responses.parse(
            model=self._search_model,
            input=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            tools=[{"type": "web_search"}],
            include=["web_search_call.action.sources"],
            text_format=WebResourcesLLM,
        )
        parsed = resp.output_parsed
        if parsed is None:
            raise LLMError("Веб-поиск ресурсов вернул пустой ответ")

        free = [r for r in parsed.resources if r.is_free]
        cited_all = _cited_urls(resp)
        cited = set(only_cited((r.url for r in free), cited_all))
        mode = "exact"
        if not cited and free and cited_all:  # путь не совпал с цитатой — сверяем по домену (+ HTTP-проверка)
            cited, mode = set(only_cited_hosts((r.url for r in free), cited_all)), "host"
        candidates = [r for r in free if r.url in cited]
        alive = await verify_urls([r.url for r in candidates], self._settings.link_check_timeout_s)
        result = [
            {"title": r.title.strip(), "url": r.url.strip(), "language": r.language, "kind": r.kind, "skill": r.skill}
            for r in candidates
            if alive.get(r.url) and r.title.strip()
        ]
        # воронка отсева: по ней видно, на каком этапе пропадают ссылки
        log.info(
            "web resources %s: model=%d free=%d citations=%d cited_match(%s)=%d alive=%d",
            skills, len(parsed.resources), len(free), len(cited_all), mode, len(candidates), len(result),
        )
        if parsed.resources and not result:
            log.warning("web resources %s: все ссылки отсеяны. model_urls=%s citations=%s",
                        skills, [r.url for r in parsed.resources][:5], cited_all[:5])
        return result


def get_client(settings: Settings | None = None) -> LLMClient:
    s = settings or get_settings()
    require_configured(s)
    return OpenAIClient(s)
