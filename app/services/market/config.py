"""Настройки живого парсинга рынка (hh.kz). Читаются из окружения при каждом вызове — в тестах их можно менять."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:  # .env необязателен
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name, "").strip().lower()
    return default if not v else v in {"1", "true", "yes", "y", "on"}


def _rates(raw: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for part in raw.split(","):
        k, _, v = part.partition("=")
        try:
            out[k.strip().upper()] = float(v)
        except ValueError:
            continue
    return out


@dataclass(frozen=True)
class MarketSettings:
    hh_enabled: bool
    hh_mode: str               # 'html' — парсинг страниц hh.kz без токена, 'api' — api.hh.ru
    hh_fx_kzt: dict            # курсы для html-режима: тенге за 1 единицу валюты
    hh_api_base: str
    hh_host: str               # сайт для ссылок alternate_url (hh.kz)
    hh_user_agent: str         # обязателен для hh: «Приложение/версия (контакт)»
    hh_api_token: str          # токен приложения dev.hh.ru (необязателен)
    hh_area_id: str            # 40 = Казахстан (режим local)
    hh_remote_area_id: str     # регион для режима remote; пусто — удалёнка по всем регионам hh
    hh_remote_params: str      # query-строка фильтра удалёнки, напр. "work_format=REMOTE"
    hh_max_vacancies: int      # сколько свежих вакансий брать на пару (роль, регион)
    hh_rps: float              # не больше N запросов в секунду
    hh_request_timeout_s: float
    hh_fetch_timeout_s: float  # общий лимит на парсинг одной пары, дальше — работаем на том, что есть в БД
    ttl_hours: float           # сколько часов снимок считается свежим
    retry_after_min: float     # пауза после неудачной попытки, чтобы не долбить упавший hh каждым запросом
    min_skill_count: int       # навык реже N вакансий — шум (как --min-count у data_tool)
    skill_aliases_path: Path
    skill_stoplist_path: Path


def get_market_settings() -> MarketSettings:
    return MarketSettings(
        hh_enabled=_bool("HH_ENABLED", True),  # false — только данные, загруженные дата-инженером
        hh_mode=os.getenv("HH_MODE", "html").strip().lower() or "html",
        hh_fx_kzt=_rates(os.getenv("HH_FX_KZT", "USD=500,EUR=550,RUR=5.5")),
        hh_api_base=os.getenv("HH_API_BASE", "https://api.hh.ru").rstrip("/"),
        hh_host=os.getenv("HH_HOST", "hh.kz").strip(),
        hh_user_agent=os.getenv("HH_USER_AGENT", "SkillSync/1.0").strip() or "SkillSync/1.0",
        hh_api_token=os.getenv("HH_API_TOKEN", "").strip(),
        hh_area_id=os.getenv("HH_AREA_ID", "40").strip(),
        hh_remote_area_id=os.getenv("HH_REMOTE_AREA_ID", "").strip(),
        hh_remote_params=os.getenv("HH_REMOTE_PARAMS", "work_format=REMOTE").strip(),
        hh_max_vacancies=max(1, int(os.getenv("HH_MAX_VACANCIES", "50"))),
        hh_rps=max(0.1, float(os.getenv("HH_RPS", "4"))),
        hh_request_timeout_s=float(os.getenv("HH_REQUEST_TIMEOUT_S", "10")),
        hh_fetch_timeout_s=float(os.getenv("HH_FETCH_TIMEOUT_S", "60")),
        ttl_hours=float(os.getenv("MARKET_TTL_HOURS", "24")),
        retry_after_min=float(os.getenv("HH_RETRY_AFTER_MIN", "10")),
        min_skill_count=max(1, int(os.getenv("MARKET_MIN_SKILL_COUNT", "2"))),  # 2: рынки РК маленькие (10–20 вакансий)
        skill_aliases_path=Path(os.getenv("SKILL_ALIASES_PATH", "data/skill_aliases.csv")),
        skill_stoplist_path=Path(os.getenv("SKILL_STOPLIST_PATH", "data/skill_stoplist.txt")),
    )
