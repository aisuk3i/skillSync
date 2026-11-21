"""Клиент HeadHunter API: поиск вакансий профессии + детальные карточки (там лежат key_skills).

Отдаёт строки в формате data_templates/vacancies.csv, поэтому дальше работает тот же загрузчик,
что и для ручных CSV (app/database/ingest.py). Документация API: https://github.com/hhru/api
Любой отказ hh (401/403/капча/429/5xx/сеть) -> HHUnavailableError: вызывающий код работает на данных из БД.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Optional
from urllib.parse import parse_qsl

import httpx

from .config import MarketSettings

log = logging.getLogger("skillsync.hh")

HH_SOURCE = "hh_kz"
PER_PAGE = 100


class HHUnavailableError(RuntimeError):
    """hh API недоступен или отказал (нет токена, капча, лимит запросов, сбой сети)."""


@dataclass(frozen=True)
class ProfessionQuery:
    slug: str
    hh_role_ids: tuple[str, ...]
    hh_query: str

    @property
    def searchable(self) -> bool:
        return bool(self.hh_role_ids or self.hh_query)


class _RateLimiter:
    """Не чаще rps запросов в секунду (общий на один парсинг)."""

    def __init__(self, rps: float):
        self._interval = 1.0 / rps
        self._lock = asyncio.Lock()
        self._next = 0.0

    async def wait(self) -> None:
        async with self._lock:
            now = asyncio.get_running_loop().time()
            if self._next > now:
                await asyncio.sleep(self._next - now)
            self._next = max(now, self._next) + self._interval


def to_kzt(amount: Any, currency: Optional[str], rates: dict[str, float]) -> Optional[int]:
    """Перевод зарплаты в тенге по курсам из GET /dictionaries (rate = единиц валюты за 1 RUR)."""
    if amount in (None, ""):
        return None
    cur = (currency or "").upper()
    if cur == "KZT":
        return int(amount)
    if rates.get(cur) and rates.get("KZT"):
        return int(round(float(amount) / rates[cur] * rates["KZT"]))
    return None  # курса нет — зарплату не выдумываем


def vacancy_to_row(v: dict[str, Any], role: str, region_mode: str, rates: dict[str, float]) -> Optional[dict[str, str]]:
    """Детальная карточка hh -> строка vacancies.csv. Без id/названия/ссылки — None."""
    vid, title, url = str(v.get("id") or ""), (v.get("name") or "").strip(), v.get("alternate_url") or ""
    if not (vid and title and url):
        return None
    salary = v.get("salary_range") or v.get("salary") or {}
    lo = to_kzt(salary.get("from"), salary.get("currency"), rates)
    hi = to_kzt(salary.get("to"), salary.get("currency"), rates)
    return {
        "source": HH_SOURCE,
        "external_id": vid,
        "role": role,
        "region_mode": region_mode,
        "title": title,
        "company": ((v.get("employer") or {}).get("name") or "").strip(),
        "city": ((v.get("area") or {}).get("name") or "").strip(),
        "salary_from_kzt": str(lo) if lo else "",
        "salary_to_kzt": str(hi) if hi else "",
        "url": url,
        "published_at": v.get("published_at") or "",
        "is_active": "false" if v.get("archived") else "true",
        "skills": ";".join(s["name"].strip() for s in (v.get("key_skills") or []) if (s.get("name") or "").strip()),
    }


def _error_text(r: httpx.Response) -> str:
    try:
        errors = r.json().get("errors")
        if errors:
            return ", ".join(str(e.get("value") or e.get("type")) for e in errors)[:200]
    except Exception:  # noqa: BLE001 — тело может быть не JSON
        pass
    return r.text[:200]


class HHClient:
    def __init__(self, settings: MarketSettings, transport: Optional[httpx.AsyncBaseTransport] = None):
        self._s = settings
        self._transport = transport

    def _headers(self) -> dict[str, str]:
        h = {"HH-User-Agent": self._s.hh_user_agent, "User-Agent": self._s.hh_user_agent}
        if self._s.hh_api_token:
            h["Authorization"] = f"Bearer {self._s.hh_api_token}"
        return h

    async def fetch_vacancies(self, profession: ProfessionQuery, region_mode: str) -> list[dict[str, str]]:
        if not profession.searchable:
            raise HHUnavailableError(f"для профессии '{profession.slug}' не заданы hh_role_ids/hh_query")
        limiter = _RateLimiter(self._s.hh_rps)
        async with httpx.AsyncClient(base_url=self._s.hh_api_base, headers=self._headers(),
                                     timeout=self._s.hh_request_timeout_s, transport=self._transport) as client:
            rates = await self._currency_rates(client, limiter)
            ids = await self._search_ids(client, limiter, profession, region_mode)
            cards = await self._details(client, limiter, ids)
        rows = [r for r in (vacancy_to_row(c, profession.slug, region_mode, rates) for c in cards) if r]
        log.info("hh %s/%s: найдено id=%d, карточек=%d, строк=%d", profession.slug, region_mode,
                 len(ids), len(cards), len(rows))
        return rows

    async def _get(self, client: httpx.AsyncClient, limiter: _RateLimiter, path: str,
                   params: Optional[list[tuple[str, str]]] = None) -> Optional[dict[str, Any]]:
        await limiter.wait()
        try:
            r = await client.get(path, params=params)
        except httpx.HTTPError as e:
            raise HHUnavailableError(f"сеть: {e!r}") from e
        if r.status_code == 404:
            return None
        if r.status_code in (401, 403):
            raise HHUnavailableError(
                f"hh отказал в доступе ({r.status_code}: {_error_text(r)}) — нужен HH_API_TOKEN или капча")
        if r.status_code == 429:
            raise HHUnavailableError("hh ограничил частоту запросов (429) — уменьшите HH_RPS")
        if r.status_code >= 400:
            raise HHUnavailableError(f"hh ответил {r.status_code}: {_error_text(r)}")
        return r.json()

    async def _currency_rates(self, client: httpx.AsyncClient, limiter: _RateLimiter) -> dict[str, float]:
        data = await self._get(client, limiter, "/dictionaries") or {}
        return {str(c["code"]).upper(): float(c["rate"]) for c in data.get("currency", [])
                if c.get("code") and c.get("rate")}

    def _search_params(self, profession: ProfessionQuery, region_mode: str, page: int) -> list[tuple[str, str]]:
        params = [("per_page", str(PER_PAGE)), ("page", str(page))]  # сортировка по релевантности
        area = self._s.hh_remote_area_id if region_mode == "remote" else self._s.hh_area_id
        if area:
            params.append(("area", area))
        if self._s.hh_host:
            params.append(("host", self._s.hh_host))
        params += [("professional_role", rid) for rid in profession.hh_role_ids]
        if profession.hh_query:
            params.append(("text", profession.hh_query))
        if region_mode == "remote":
            params += parse_qsl(self._s.hh_remote_params)
        return params

    async def _search_ids(self, client: httpx.AsyncClient, limiter: _RateLimiter,
                          profession: ProfessionQuery, region_mode: str) -> list[str]:
        ids: list[str] = []
        page, pages = 0, 1
        while page < pages and len(ids) < self._s.hh_max_vacancies:
            data = await self._get(client, limiter, "/vacancies", self._search_params(profession, region_mode, page))
            if not data:
                break
            ids += [str(it["id"]) for it in data.get("items", []) if it.get("id")]
            pages = int(data.get("pages") or 0)
            page += 1
        return list(dict.fromkeys(ids))[: self._s.hh_max_vacancies]

    async def _details(self, client: httpx.AsyncClient, limiter: _RateLimiter, ids: list[str]) -> list[dict[str, Any]]:
        """Карточки параллельно (темп держит limiter). Отказ доступа/лимит — прерываем всё;
        единичные сетевые сбои пропускаем, но если упала больше половины — считаем hh недоступным."""
        failures: list[HHUnavailableError] = []
        abort = asyncio.Event()

        async def one(vid: str) -> Optional[dict[str, Any]]:
            if abort.is_set():
                return None
            try:
                return await self._get(client, limiter, f"/vacancies/{vid}")
            except HHUnavailableError as e:
                failures.append(e)
                if not str(e).startswith("сеть"):
                    abort.set()
                return None

        cards = [c for c in await asyncio.gather(*(one(v) for v in ids)) if c]
        if abort.is_set() or (failures and len(failures) * 2 > len(ids)):
            raise failures[0]
        return cards
