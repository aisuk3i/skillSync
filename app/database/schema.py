"""Единый источник правды о схеме БД (SQLite и PostgreSQL).

Таблицы создаются автоматически при старте API (init_db) и командой
`python -m scripts.data_tool init`. Пустые таблицы — штатная ситуация: API ответит 503
«данные рынка не загружены», а не упадёт с «no such table».

  professions         — каталог профессий «сфера -> профессия» + параметры поиска hh (заполняет дата-инженер)
  vacancies           — вакансии (одна строка = вакансия источника в паре роль+регион)
  vacancy_skills      — навыки вакансий (вакансия <-> навык)
  vacancy_skills_agg  — АГРЕГАТ спроса на навыки; пересчитывается командой `refresh`/парсером, руками не пишется
  free_resources      — бесплатные материалы для обучения (навык <-> ресурс)
  market_snapshots    — когда живой парсер последний раз обновлял пару (роль, регион, источник)
"""
from __future__ import annotations

from sqlalchemy import (
    Boolean,
    Column,
    Float,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    true,
)
from sqlalchemy.ext.asyncio import AsyncEngine

metadata = MetaData()

REGION_MODES = ("local", "remote")
RESOURCE_KINDS = ("course", "video", "docs", "book", "tutorial", "practice")
RESOURCE_LANGS = ("ru", "kk", "en")

vacancies = Table(
    "vacancies",
    metadata,
    Column("id", String(240), primary_key=True),          # "<source>:<role>:<region_mode>:<external_id>"
    Column("source", String(40), nullable=False),         # hh_kz | enbek_kz | remoteok | ...
    Column("external_id", String(120), nullable=False),
    Column("role", String(40), nullable=False),           # слаг роли: backend, frontend, data_analyst ...
    Column("region_mode", String(10), nullable=False),    # local | remote
    Column("title", String(300), nullable=False),
    Column("company", String(200), nullable=False, server_default=""),
    Column("city", String(100), nullable=False, server_default=""),
    Column("salary_kzt", Integer, nullable=True),         # середина вилки в тенге; NULL — зарплата не указана
    Column("salary_range_kzt", String(80), nullable=False, server_default=""),
    Column("url", String(600), nullable=False),
    Column("published_at", String(32), nullable=False),   # ISO 8601 UTC: 2026-11-19T10:00:00
    Column("is_active", Boolean, nullable=False, server_default=true()),
    Index("ix_vacancies_role_region", "role", "region_mode", "is_active"),
    Index("ix_vacancies_published", "published_at"),
    Index("ix_vacancies_source_role_region", "source", "role", "region_mode"),
)

vacancy_skills = Table(
    "vacancy_skills",
    metadata,
    Column("vacancy_id", String(240), nullable=False, primary_key=True),
    Column("skill_name", String(80), nullable=False, primary_key=True),
)

vacancy_skills_agg = Table(
    "vacancy_skills_agg",
    metadata,
    Column("role", String(40), primary_key=True),
    Column("region_mode", String(10), primary_key=True),
    Column("skill_name", String(80), primary_key=True),
    Column("vacancies_count", Integer, nullable=False),
    Column("demand_percentage", Float, nullable=False),   # 0..100
    Column("updated_at", String(32), nullable=False),
)

free_resources = Table(
    "free_resources",
    metadata,
    Column("id", String(40), nullable=False, primary_key=True),
    Column("skill_name", String(80), nullable=False, primary_key=True),
    Column("title", String(300), nullable=False),
    Column("url", String(600), nullable=False),
    Column("kind", String(20), nullable=False, server_default="course"),
    Column("language", String(4), nullable=False, server_default="en"),
    Column("is_free", Boolean, nullable=False, server_default=true()),
    Column("note", Text, nullable=True),
)

professions = Table(
    "professions",
    metadata,
    Column("slug", String(40), primary_key=True),          # = role в vacancies: backend, data_analyst ...
    Column("sphere", String(80), nullable=False),          # «Информационные технологии», «Финансы» ...
    Column("name_ru", String(120), nullable=False),
    Column("name_kk", String(120), nullable=False, server_default=""),
    Column("name_en", String(120), nullable=False, server_default=""),
    Column("hh_role_ids", String(200), nullable=False, server_default=""),  # ID из GET /professional_roles: "96,104"
    Column("hh_query", Text, nullable=False, server_default=""),            # параметр text= поиска hh
    Column("is_active", Boolean, nullable=False, server_default=true()),
)

market_snapshots = Table(
    "market_snapshots",
    metadata,
    Column("role", String(40), primary_key=True),
    Column("region_mode", String(10), primary_key=True),
    Column("source", String(40), primary_key=True),        # hh_kz
    Column("fetched_at", String(32), nullable=True),       # последнее УСПЕШНОЕ обновление (ISO UTC); NULL — ни разу
    Column("attempted_at", String(32), nullable=False),    # последняя попытка (успешная или нет)
    Column("status", String(10), nullable=False),          # ok | error
    Column("vacancies_count", Integer, nullable=False, server_default="0"),
    Column("error", Text, nullable=True),
)


async def init_db(engine: AsyncEngine) -> None:
    """Создаёт недостающие таблицы (существующие и их данные не трогает)."""
    async with engine.begin() as conn:
        await conn.run_sync(metadata.create_all)
