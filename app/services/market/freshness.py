"""Свежесть данных рынка: при анализе профессии подтянуть вакансии с hh.kz, если снимок устарел.

ensure_fresh(role, region_mode) — блокирующий вариант (warm, первый анализ профессии):
  HH_ENABLED=false / профессии нет в каталоге / нет параметров hh -> ничего не делаем (данные из БД)
  снимок hh моложе MARKET_TTL_HOURS                                -> ничего не делаем
  недавно была неудачная попытка (HH_RETRY_AFTER_MIN)               -> не долбим hh, работаем на том, что есть
  иначе: парсинг hh -> replace_source_snapshot (только источник hh_kz этой пары) -> market_snapshots

ensure_fresh_nonblocking(role, region_mode) — для /api/analyze (stale-while-revalidate):
  данных пары в БД нет  -> ждём ensure_fresh (без данных отвечать нечем)
  данные есть, снимок устарел -> обновляем в фоне, анализ сразу идёт по текущим данным

Сбой hh никогда не роняет запрос: остаются старый снимок hh и/или ручная загрузка дата-инженера.
Если в БД пусто совсем — дальше честный 503 (MarketDataUnavailableError).
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional, Protocol

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.database.ingest import load_aliases, load_stoplist, replace_source_snapshot, split_hh_role_ids

from .config import MarketSettings, get_market_settings
from .hh_client import HH_SOURCE, HHClient, HHUnavailableError, ProfessionQuery
from .hh_html_client import HHHtmlClient

log = logging.getLogger("skillsync.market")

# Lock на (event loop, роль, регион): два одновременных запроса одной профессии не парсят hh дважды.
_locks: dict[tuple[int, str, str], asyncio.Lock] = {}
# Фоновые обновления (stale-while-revalidate): ссылка на задачу держится, пока она не завершится
_background: dict[tuple[int, str, str], "asyncio.Task[FreshnessResult]"] = {}


class VacancySource(Protocol):
    async def fetch_vacancies(self, profession: ProfessionQuery, region_mode: str) -> list[dict[str, str]]: ...


@dataclass(frozen=True)
class FreshnessResult:
    status: str        # disabled | not_configured | fresh | backoff | refreshed | failed | refreshing
    detail: str = ""
    vacancies: int = 0


def _now() -> datetime:
    return datetime.utcnow().replace(microsecond=0)


def _age_hours(iso: Optional[str]) -> float:
    if not iso:
        return float("inf")
    return (_now() - datetime.fromisoformat(iso)).total_seconds() / 3600


async def get_profession_query(engine: AsyncEngine, slug: str) -> Optional[ProfessionQuery]:
    async with engine.connect() as conn:
        row = (await conn.execute(
            text("SELECT slug, hh_role_ids, hh_query FROM professions WHERE slug = :slug AND is_active = :a"),
            {"slug": slug, "a": True},
        )).mappings().first()
    if row is None:
        return None
    return ProfessionQuery(slug=row["slug"], hh_role_ids=tuple(split_hh_role_ids(row["hh_role_ids"] or "")),
                           hh_query=(row["hh_query"] or "").strip())


async def read_snapshot(engine: AsyncEngine, role: str, region_mode: str, source_name: str = HH_SOURCE) -> Optional[dict[str, Any]]:
    async with engine.connect() as conn:
        row = (await conn.execute(
            text("SELECT * FROM market_snapshots WHERE role = :r AND region_mode = :m AND source = :s"),
            {"r": role, "m": region_mode, "s": source_name},
        )).mappings().first()
    return dict(row) if row else None


async def _write_snapshot(engine: AsyncEngine, role: str, region_mode: str, prev: Optional[dict[str, Any]], *,
                          source_name: str = HH_SOURCE, ok: bool, count: int = 0, error: Optional[str] = None) -> None:
    now = _now().isoformat()
    params = {
        "r": role, "m": region_mode, "s": source_name, "attempted_at": now,
        "fetched_at": now if ok else (prev or {}).get("fetched_at"),
        "status": "ok" if ok else "error",
        "count": count if ok else int((prev or {}).get("vacancies_count") or 0),
        "error": None if ok else (error or "")[:1000],
    }
    async with engine.begin() as conn:
        await conn.execute(
            text("DELETE FROM market_snapshots WHERE role = :r AND region_mode = :m AND source = :s"), params)
        await conn.execute(
            text("""INSERT INTO market_snapshots (role, region_mode, source, fetched_at, attempted_at, status,
                                                  vacancies_count, error)
                    VALUES (:r, :m, :s, :fetched_at, :attempted_at, :status, :count, :error)"""),
            params,
        )


def _skip_reason(snap: Optional[dict[str, Any]], settings: MarketSettings) -> Optional[FreshnessResult]:
    if snap and _age_hours(snap.get("fetched_at")) < settings.ttl_hours:
        return FreshnessResult("fresh", f"снимок hh от {snap['fetched_at']} UTC", int(snap["vacancies_count"] or 0))
    if snap and snap.get("status") == "error" and _age_hours(snap.get("attempted_at")) * 60 < settings.retry_after_min:
        return FreshnessResult("backoff", f"недавняя ошибка hh: {snap.get('error')}")
    return None


def _default_source(settings: MarketSettings) -> VacancySource:
    return HHHtmlClient(settings) if settings.hh_mode == "html" else HHClient(settings)


async def _has_market_data(engine: AsyncEngine, role: str, region_mode: str) -> bool:
    async with engine.connect() as conn:
        n = (await conn.execute(
            text("SELECT COUNT(*) FROM vacancy_skills_agg WHERE role = :r AND region_mode = :m"),
            {"r": role, "m": region_mode},
        )).scalar()
    return bool(n)


async def ensure_fresh_nonblocking(
    role: str,
    region_mode: str,
    *,
    engine: Optional[AsyncEngine] = None,
    source: Optional[VacancySource] = None,
    settings: Optional[MarketSettings] = None,
) -> FreshnessResult:
    """Данных пары нет — ждём парсинг; есть, но устарели — обновляем в фоне и не задерживаем ответ."""
    settings = settings or get_market_settings()
    if not settings.hh_enabled:
        return FreshnessResult("disabled", "HH_ENABLED=false — используются данные, загруженные вручную")
    if engine is None:
        from app.database.db_repository import engine as default_engine

        engine = default_engine

    if not await _has_market_data(engine, role, region_mode):
        return await ensure_fresh(role, region_mode, engine=engine, source=source, settings=settings)

    profession = await get_profession_query(engine, role)
    if profession is None or not profession.searchable:
        return FreshnessResult("not_configured", f"у профессии '{role}' нет параметров поиска hh в каталоге")
    if (skip := _skip_reason(await read_snapshot(engine, role, region_mode), settings)):
        return skip

    key = (id(asyncio.get_running_loop()), role, region_mode)
    if key not in _background:
        task = asyncio.create_task(ensure_fresh(role, region_mode, engine=engine, source=source, settings=settings))
        _background[key] = task

        def _done(t: "asyncio.Task[FreshnessResult]") -> None:
            _background.pop(key, None)
            if not t.cancelled() and t.exception() is not None:
                log.error("hh %s/%s: фоновое обновление упало: %r", role, region_mode, t.exception())

        task.add_done_callback(_done)
    return FreshnessResult("refreshing", "снимок hh устарел — обновляется в фоне, ответ по текущим данным")


async def ensure_fresh(
    role: str,
    region_mode: str,
    *,
    engine: Optional[AsyncEngine] = None,
    source: Optional[VacancySource] = None,
    settings: Optional[MarketSettings] = None,
    force: bool = False,
) -> FreshnessResult:
    settings = settings or get_market_settings()
    if not settings.hh_enabled:
        return FreshnessResult("disabled", "HH_ENABLED=false — используются данные, загруженные вручную")
    if engine is None:
        from app.database.db_repository import engine as default_engine

        engine = default_engine

    profession = await get_profession_query(engine, role)
    if profession is None or not profession.searchable:
        return FreshnessResult("not_configured", f"у профессии '{role}' нет параметров поиска hh в каталоге")

    if not force and (skip := _skip_reason(await read_snapshot(engine, role, region_mode), settings)):
        return skip

    key = (id(asyncio.get_running_loop()), role, region_mode)
    async with _locks.setdefault(key, asyncio.Lock()):
        snap = await read_snapshot(engine, role, region_mode)  # пока ждали lock, другой запрос мог обновить
        if not force and (skip := _skip_reason(snap, settings)):
            return skip

        source = source or _default_source(settings)
        try:
            # HTML-клиент сам укладывается в HH_FETCH_TIMEOUT_S (отдаёт то, что успел); wait_for — страховка
            rows = await asyncio.wait_for(source.fetch_vacancies(profession, region_mode),
                                          timeout=settings.hh_fetch_timeout_s * 1.25)
            if not rows:
                raise HHUnavailableError("hh вернул 0 вакансий по параметрам профессии — старые данные сохранены")
            report = await replace_source_snapshot(
                engine, HH_SOURCE, role, region_mode, rows,
                aliases=load_aliases(settings.skill_aliases_path),
                stop=load_stoplist(settings.skill_stoplist_path),
                min_count=settings.min_skill_count,
            )
        except (HHUnavailableError, ValueError, asyncio.TimeoutError) as e:
            reason = str(e) or f"таймаут {settings.hh_fetch_timeout_s * 1.25:g} с"
            log.warning("hh %s/%s: обновление не удалось (%s) — работаем на данных из БД", role, region_mode, reason)
            await _write_snapshot(engine, role, region_mode, snap, ok=False, error=reason)
            return FreshnessResult("failed", reason)

        await _write_snapshot(engine, role, region_mode, snap, ok=True, count=report.ok)
        log.info("hh %s/%s: снимок обновлён, вакансий=%d, отклонено=%d",
                 role, region_mode, report.ok, len(report.rejected))
        return FreshnessResult("refreshed", "", report.ok)
