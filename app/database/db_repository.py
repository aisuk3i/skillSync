"""Асинхронный репозиторий данных рынка труда (Market Pulse, фича 3 + навыки и ресурсы для AI).

Роли НЕ зашиты в код. Список ролей берётся из SQL (DISTINCT role). Неизвестная роль
не превращается молча в другую: поднимается RoleNotFoundError (ValueError -> HTTP 422 в main.py).

Подставных данных нет: если БД недоступна или пуста, поднимается MarketDataUnavailableError (HTTP 503).

Ожидаемая схема SQL (data-инженер подтверждает имена колонок):
  vacancies(id, role, region_mode, salary_kzt, title, company, city, salary_range_kzt, url, published_at)
  vacancy_skills_agg(role, region_mode, skill_name, demand_percentage)   # demand_percentage: 0..100
  free_resources(id, skill_name, title, url, kind, language, is_free)    # language: ru | kk | en
"""
from __future__ import annotations

import difflib
import logging
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.exceptions import MarketDataUnavailableError
from app.schemas import LiveVacancy, MarketPulse, SkillDemand

logger = logging.getLogger("skillsync.db")


# Асинхронный движок SQLAlchemy для подключения к PostgreSQL или SQLite
engine = create_async_engine(settings.database_url, echo=False, future=True)
async_session_factory = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)

PULSE_TOP_SKILLS = 6       # сколько навыков показываем в «Пульсе рынка»
AI_TOP_SKILLS = 20         # сколько навыков отдаём ИИ для сравнения с силлабусом


class RoleNotFoundError(ValueError):
    """Роли нет в БД (ни точного совпадения, ни синонима, ни похожего написания)."""


# Синонимы применяются только если целевая роль реально существует в данных.
_ALIASES = {
    "backend_developer": "backend",
    "python": "backend",
    "frontend_developer": "frontend",
    "react": "frontend",
    "data": "data_analyst",
    "analyst": "data_analyst",
}


def _slug(value: str) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_")


def _normalize_region(region_mode: str) -> str:
    """Нормализует режим региона к 'local' или 'remote'."""
    return "remote" if region_mode.strip().lower() == "remote" else "local"


async def list_roles() -> list[str]:
    """Все доступные роли: SQL (DISTINCT role)."""
    roles: set[str] = set()
    try:
        async with async_session_factory() as session:
            rows = await session.execute(text("SELECT DISTINCT role FROM vacancy_skills_agg"))
            roles |= {r[0] for r in rows.all() if r[0]}
    except Exception as exc:  # БД не подключена / таблицы нет
        logger.warning("Список ролей из SQL недоступен: %s", exc)
    return sorted(roles)


async def resolve_role(target_role: str) -> str:
    """Приводит ввод пользователя к существующей роли: точное совпадение -> синоним -> похожее написание."""
    roles = await list_roles()
    if not roles:
        raise MarketDataUnavailableError(
            "Данные рынка труда ещё не загружены в БД (таблица vacancy_skills_agg пуста или недоступна)."
        )
    slug = _slug(target_role)
    if slug in roles:
        return slug
    alias = _ALIASES.get(slug)
    if alias in roles:
        return alias
    close = difflib.get_close_matches(slug, roles, n=1, cutoff=0.75)
    if close:
        return close[0]
    raise RoleNotFoundError(f"Роль '{target_role}' не найдена. Доступные роли: {', '.join(roles)}")


async def _sql_top_skills(session: AsyncSession, role: str, region: str, limit: int) -> list[SkillDemand]:
    rows = (
        await session.execute(
            text(
                """
                SELECT skill_name, demand_percentage
                FROM vacancy_skills_agg
                WHERE role = :role AND region_mode = :region_mode
                ORDER BY demand_percentage DESC
                LIMIT :limit
                """
            ),
            {"role": role, "region_mode": region, "limit": limit},
        )
    ).mappings().all()
    return [
        SkillDemand(skill=str(r["skill_name"]), demand_percentage=min(100.0, max(0.0, float(r["demand_percentage"]))))
        for r in rows
    ]


async def fetch_market_pulse(target_role: str, region_mode: str) -> MarketPulse:
    """Фича 3: статистика рынка по роли и региону из SQL. Нет данных -> MarketDataUnavailableError (503)."""
    role_key = await resolve_role(target_role)  # RoleNotFoundError не глотаем
    region_key = _normalize_region(region_mode)
    params = {"role": role_key, "region_mode": region_key}

    try:
        async with async_session_factory() as session:
            stats = (
                await session.execute(
                    text(
                        """
                        SELECT COUNT(id) AS total_vacancies,
                               COALESCE(ROUND(AVG(salary_kzt)), 0) AS average_salary_kzt
                        FROM vacancies
                        WHERE role = :role AND region_mode = :region_mode AND is_active = :active
                        """
                    ),
                    {**params, "active": True},
                )
            ).mappings().one()
            if not stats["total_vacancies"]:
                raise ValueError("No vacancies found in SQL database for given filters")

            skills = await _sql_top_skills(session, role_key, region_key, PULSE_TOP_SKILLS)
            if not skills:
                raise ValueError("No skills found in SQL database for given filters")

            vac_rows = (
                await session.execute(
                    text(
                        """
                        SELECT title, company, city, salary_range_kzt, url
                        FROM vacancies
                        WHERE role = :role AND region_mode = :region_mode AND is_active = :active
                        ORDER BY published_at DESC
                        LIMIT 3
                        """
                    ),
                    {**params, "active": True},
                )
            ).mappings().all()

        return MarketPulse(
            target_role=role_key,
            region_mode=region_key,  # type: ignore[arg-type]
            total_vacancies=int(stats["total_vacancies"]),
            average_salary_kzt=int(stats["average_salary_kzt"] or 0),
            top_skills=skills,
            live_vacancies=[
                LiveVacancy(
                    title=str(r["title"] or ""),
                    company=str(r["company"] or ""),
                    city=str(r["city"] or ""),
                    salary_range_kzt=str(r["salary_range_kzt"] or ""),
                    url=str(r["url"] or ""),
                )
                for r in vac_rows
            ],
            data_source="sql_database",
        )
    except Exception as exc:
        raise MarketDataUnavailableError(
            f"Нет данных рынка в БД для роли '{role_key}' ({region_key}): {exc}"
        ) from exc


async def fetch_ai_skills(target_role: str, region_mode: str, limit: int = AI_TOP_SKILLS) -> list[SkillDemand]:
    """Топ-N навыков роли для сравнения с силлабусом (ИИ нужно больше, чем показывается в «Пульсе»)."""
    role_key = await resolve_role(target_role)
    region_key = _normalize_region(region_mode)
    reason = "в БД нет навыков для этой роли и региона"
    try:
        async with async_session_factory() as session:
            skills = await _sql_top_skills(session, role_key, region_key, limit)
        if len(skills) >= settings.min_skills_for_analysis:
            return skills
        reason = (
            f"в БД только {len(skills)} навыков для роли и региона, "
            f"нужно минимум {settings.min_skills_for_analysis}: данных мало для честного сравнения"
        )
    except Exception as exc:
        reason = str(exc)
    raise MarketDataUnavailableError(f"Нет навыков рынка для роли '{role_key}' ({region_key}): {reason}")


async def fetch_free_resources(limit: int = 5000) -> list[dict[str, Any]]:
    """Бесплатные материалы из таблицы free_resources (одна строка = навык + ресурс).

    Строки с одним id схлопываются, навыки идут в keywords. Нет таблицы/данных — пустой список:
    тогда ссылки подбирает веб-поиск (с проверкой URL)."""
    try:
        async with async_session_factory() as session:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT id, skill_name, title, url, kind, language
                        FROM free_resources
                        WHERE is_free = :is_free
                        LIMIT :limit
                        """
                    ),
                    {"is_free": True, "limit": limit},
                )
            ).mappings().all()
    except Exception as exc:
        logger.info("Таблица free_resources недоступна (%s): ссылки найдёт веб-поиск", exc)
        return []

    merged: dict[str, dict[str, Any]] = {}
    for r in rows:
        rid = str(r["id"])
        item = merged.setdefault(rid, {
            "id": rid, "title": r["title"], "url": r["url"],
            "kind": r["kind"] or "course", "language": r["language"] or "en", "keywords": [],
        })
        if r["skill_name"]:
            item["keywords"].append(str(r["skill_name"]))
    return list(merged.values())

async def market_status() -> dict[str, Any]:
    """Сводка по данным в БД: что загружено и можно ли по этому строить анализ.

    Нужна дата-инженеру (проверка загрузки) и фронтенду (список доступных ролей/регионов)."""
    min_skills = settings.min_skills_for_analysis
    rows: list[dict[str, Any]] = []
    error: str | None = None
    try:
        async with async_session_factory() as session:
            vac = (
                await session.execute(
                    text(
                        """
                        SELECT role, region_mode, COUNT(id) AS vacancies
                        FROM vacancies WHERE is_active = :active
                        GROUP BY role, region_mode
                        """
                    ),
                    {"active": True},
                )
            ).mappings().all()
            agg = (
                await session.execute(
                    text(
                        """
                        SELECT role, region_mode, COUNT(skill_name) AS skills
                        FROM vacancy_skills_agg GROUP BY role, region_mode
                        """
                    )
                )
            ).mappings().all()
            res_count = (await session.execute(text("SELECT COUNT(DISTINCT id) FROM free_resources"))).scalar() or 0
        skills_by_key = {(r["role"], r["region_mode"]): int(r["skills"]) for r in agg}
        keys = {(r["role"], r["region_mode"]) for r in vac} | set(skills_by_key)
        vac_by_key = {(r["role"], r["region_mode"]): int(r["vacancies"]) for r in vac}
        for role, region in sorted(keys):
            skills = skills_by_key.get((role, region), 0)
            rows.append({
                "role": role,
                "region_mode": region,
                "vacancies": vac_by_key.get((role, region), 0),
                "skills": skills,
                "ready": skills >= min_skills and vac_by_key.get((role, region), 0) > 0,
            })
    except Exception as exc:
        error = str(exc)
        res_count = 0
    return {
        "database_ok": error is None,
        "error": error,
        "min_skills_required": min_skills,
        "free_resources": int(res_count),
        "datasets": rows,
    }
