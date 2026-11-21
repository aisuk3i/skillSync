"""Асинхронный репозиторий данных рынка труда (Market Pulse, фича 3 + навыки и ресурсы для AI).

Роли НЕ зашиты в код: каталог профессий (таблица professions, названия ru/kk/en) + роли, по которым
в БД уже есть данные. Неизвестная роль не превращается молча в другую: RoleNotFoundError (ValueError -> HTTP 422).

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
from app.services.market.config import get_market_settings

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
    """Роли нет ни в каталоге профессий, ни в данных (ни по slug, ни по названию, ни по похожему написанию)."""


def _slug(value: str) -> str:
    return value.strip().lower().replace("-", "_").replace(" ", "_")


def _normalize_region(region_mode: str) -> str:
    """Нормализует режим региона к 'local' или 'remote'."""
    return "remote" if region_mode.strip().lower() == "remote" else "local"


def match_role(user_input: str, catalog: dict[str, list[str]]) -> str | None:
    """Ввод пользователя -> slug. catalog: slug -> названия (ru/kk/en).

    Порядок: slug -> точное название (без учёта регистра) -> похожее написание slug или названия."""
    q = " ".join(user_input.strip().lower().split())
    if not q:
        return None
    slug = _slug(q)
    if slug in catalog:
        return slug
    by_name: dict[str, str] = {}
    for s, names in catalog.items():
        for n in [s.replace("_", " "), *names]:
            key = " ".join((n or "").strip().lower().split())
            if key:
                by_name.setdefault(key, s)
    if q in by_name:
        return by_name[q]
    close = difflib.get_close_matches(slug, list(catalog), n=1, cutoff=0.75)
    if close:
        return close[0]
    close = difflib.get_close_matches(q, list(by_name), n=1, cutoff=0.75)
    return by_name[close[0]] if close else None


async def role_catalog() -> dict[str, list[str]]:
    """slug -> названия: активные профессии каталога + роли, по которым уже есть агрегат (ручная загрузка)."""
    catalog: dict[str, list[str]] = {}
    try:
        async with async_session_factory() as session:
            rows = await session.execute(
                text("SELECT slug, name_ru, name_kk, name_en FROM professions WHERE is_active = :a"), {"a": True}
            )
            for r in rows.mappings().all():
                catalog[r["slug"]] = [r["name_ru"], r["name_kk"], r["name_en"]]
            rows = await session.execute(text("SELECT DISTINCT role FROM vacancy_skills_agg"))
            for (role,) in rows.all():
                if role:
                    catalog.setdefault(role, [])
    except Exception as exc:  # БД не подключена / таблицы нет
        logger.warning("Каталог ролей недоступен: %s", exc)
    return catalog


async def list_roles() -> list[str]:
    """Все доступные роли (slug)."""
    return sorted(await role_catalog())


async def resolve_role(target_role: str) -> str:
    """Приводит ввод пользователя к существующей роли (slug или название на ru/kk/en, с опечатками)."""
    catalog = await role_catalog()
    if not catalog:
        raise MarketDataUnavailableError(
            "Нет ни каталога профессий, ни данных рынка в БД: дата-инженер должен загрузить professions.csv "
            "(живой парсинг hh) или vacancies.csv (ручная загрузка)."
        )
    role = match_role(target_role, catalog)
    if role is None:
        raise RoleNotFoundError(f"Роль '{target_role}' не найдена. Доступные роли: {', '.join(sorted(catalog))}")
    return role


async def list_professions() -> dict[str, Any]:
    """Каталог для фронтенда: сферы -> профессии + готовность данных по регионам.

    Роли, у которых есть данные, но нет записи в каталоге (ручная загрузка), идут со sphere=""."""
    market = get_market_settings()
    min_skills = settings.min_skills_for_analysis
    async with async_session_factory() as session:
        profs = (await session.execute(
            text("""SELECT slug, sphere, name_ru, name_kk, name_en, hh_role_ids, hh_query
                    FROM professions WHERE is_active = :a ORDER BY sphere, name_ru"""), {"a": True}
        )).mappings().all()
        agg = (await session.execute(
            text("SELECT role, region_mode, COUNT(*) AS n FROM vacancy_skills_agg GROUP BY role, region_mode")
        )).mappings().all()
    ready = {(r["role"], r["region_mode"]) for r in agg if int(r["n"]) >= min_skills}

    def item(slug: str, names: tuple[str, str, str], live: bool) -> dict[str, Any]:
        return {
            "slug": slug, "name_ru": names[0], "name_kk": names[1], "name_en": names[2],
            "live_parsing": live,  # данные подтянутся с hh при первом анализе
            "ready": {m: (slug, m) in ready for m in ("local", "remote")},
        }

    spheres: dict[str, list[dict[str, Any]]] = {}
    for p in profs:
        live = market.hh_enabled and bool((p["hh_role_ids"] or "").strip() or (p["hh_query"] or "").strip())
        spheres.setdefault(p["sphere"], []).append(item(p["slug"], (p["name_ru"], p["name_kk"], p["name_en"]), live))
    known = {p["slug"] for p in profs}
    for role in sorted({r for r, _ in ready} - known):
        spheres.setdefault("", []).append(item(role, (role, "", ""), False))
    return {"spheres": [{"sphere": s, "professions": items} for s, items in spheres.items()]}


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
                               COALESCE(ROUND(AVG(salary_kzt)), 0) AS average_salary_kzt,
                               COUNT(salary_kzt) AS vacancies_with_salary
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
            vacancies_with_salary=int(stats["vacancies_with_salary"] or 0),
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
            prof_count = (await session.execute(
                text("SELECT COUNT(*) FROM professions WHERE is_active = :a"), {"a": True})).scalar() or 0
            snaps = (await session.execute(
                text("""SELECT role, region_mode, source, fetched_at, attempted_at, status, vacancies_count, error
                        FROM market_snapshots ORDER BY role, region_mode""")
            )).mappings().all()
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
        res_count = prof_count = 0
        snaps = []
    market = get_market_settings()
    return {
        "database_ok": error is None,
        "error": error,
        "min_skills_required": min_skills,
        "free_resources": int(res_count),
        "professions": int(prof_count),
        "datasets": rows,
        "hh": {
            "enabled": market.hh_enabled,
            "token_set": bool(market.hh_api_token),
            "ttl_hours": market.ttl_hours,
            "snapshots": [dict(s) for s in snaps],
        },
    }
