"""Парсер hh.kz по HTML без API/токена (запасной путь, когда api.hh.ru отдаёт 403).

Тот же интерфейс, что у HHClient: fetch_vacancies(profession, region_mode) -> строки vacancies.csv.
Опираемся только на устойчивые атрибуты: data-qa="..." и JSON-LD (JobPosting) — css-классы hh содержат
хеш версии и ломаются. Любой отказ (капча/403/429/5xx/сеть/смена вёрстки) -> HHUnavailableError.
Укладывается в HH_FETCH_TIMEOUT_S: к дедлайну новые карточки не запрашиваются, отдаётся то, что успели.
Капча посреди карточек: запросы сразу прекращаются; собрано >= MIN_PARTIAL_ROWS — отдаём собранное.
Ограничение: сайт hh не разрешает автоматический сбор без договорённости — держите низкий HH_RPS.
"""
from __future__ import annotations

import asyncio
import html as htmllib
import json
import logging
import re
from typing import Any, Optional
from urllib.parse import parse_qsl

import httpx

from .config import MarketSettings
from .hh_client import HH_SOURCE, HHUnavailableError, ProfessionQuery, _RateLimiter

log = logging.getLogger("skillsync.hh.html")

BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
PAGE_SIZE = 20  # hh отдаёт 20 карточек на страницу, items_on_page игнорирует
DEADLINE_MARGIN_S = 5.0  # запас до HH_FETCH_TIMEOUT_S на разбор и запись в БД
MIN_PARTIAL_ROWS = 10    # капча посреди карточек: столько уже собранных вакансий достаточно, чтобы их сохранить

_ID_RE = re.compile(r'data-qa="serp-item__title"[^>]*?href="[^"]*?/vacancy/(\d+)')
_LD_RE = re.compile(r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>', re.S)
_SKILL_RE = re.compile(r'data-qa="skills-element"[^>]*>(.*?)</li>', re.S)
_SALARY_RE = re.compile(r'data-qa="vacancy-salary"[^>]*>(.*?)</div>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_NUM_RE = re.compile(r"(от|до)\s*((?:\d[\d\s  ]*))", re.I)
_CURRENCY = {"₸": "KZT", "$": "USD", "₽": "RUR", "€": "EUR", "тенге": "KZT", "руб": "RUR"}


class _DeadlineReached(Exception):
    """Время на парсинг вышло — карточку не запрашиваем."""


def _text(fragment: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(_TAG_RE.sub(" ", fragment))).strip()


def parse_search_ids(page_html: str) -> list[str]:
    """id вакансий со страницы выдачи (порядок сохраняется, без дублей)."""
    return list(dict.fromkeys(_ID_RE.findall(page_html)))


def parse_salary(raw: str) -> tuple[Optional[int], Optional[int], str]:
    """'от 4 000 до 6 000 $ за месяц ...' -> (4000, 6000, 'USD'). Не распознали — (None, None, '')."""
    t = raw.replace(" ", " ").replace(" ", " ")
    cur = next((code for sym, code in _CURRENCY.items() if sym in t.lower()), "")
    lo = hi = None
    for kind, num in _NUM_RE.findall(t):
        value = int(re.sub(r"\D", "", num) or 0) or None
        if kind.lower() == "от":
            lo = value
        else:
            hi = value
    if lo is None and hi is None and cur:  # «500 000 ₸» без от/до
        m = re.search(r"\d[\d ]*", t)
        lo = hi = int(re.sub(r"\D", "", m.group(0))) if m else None
    return lo, hi, cur


def to_kzt_static(amount: Optional[int], currency: str, rates: dict[str, float]) -> Optional[int]:
    """rates: сколько тенге в 1 единице валюты. Курса нет — зарплату не выдумываем."""
    if not amount:
        return None
    if currency == "KZT":
        return amount
    r = rates.get(currency)
    return int(round(amount * r)) if r else None


def parse_vacancy(page_html: str, vid: str, role: str, region_mode: str, rates: dict[str, float]) -> Optional[dict[str, str]]:
    """Карточка вакансии (HTML) -> строка vacancies.csv. Нет JSON-LD или названия — None."""
    posting: dict[str, Any] = {}
    for raw in _LD_RE.findall(page_html):
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "JobPosting":
            posting = data
            break
    title = htmllib.unescape(posting.get("title") or "").strip()  # в JSON-LD hh бывает «Trust &amp; Safety»
    if not title:
        return None
    address = ((posting.get("jobLocation") or {}).get("address") or {}) if isinstance(posting.get("jobLocation"), dict) else {}
    m = _SALARY_RE.search(page_html)
    lo, hi, cur = parse_salary(_text(m.group(1))) if m else (None, None, "")
    lo_kzt, hi_kzt = to_kzt_static(lo, cur, rates), to_kzt_static(hi, cur, rates)
    skills = [s for s in (_text(x) for x in _SKILL_RE.findall(page_html)) if s]
    return {
        "source": HH_SOURCE,
        "external_id": vid,
        "role": role,
        "region_mode": region_mode,
        "title": title,
        "company": htmllib.unescape((posting.get("hiringOrganization") or {}).get("name") or "").strip(),
        "city": htmllib.unescape(address.get("addressLocality") or "").strip(),
        "salary_from_kzt": str(lo_kzt) if lo_kzt else "",
        "salary_to_kzt": str(hi_kzt) if hi_kzt else "",
        "url": f"https://hh.kz/vacancy/{vid}",
        "published_at": posting.get("datePosted") or "",
        "is_active": "true",  # в поисковой выдаче только активные
        "skills": ";".join(dict.fromkeys(skills)),
    }


class HHHtmlClient:
    def __init__(self, settings: MarketSettings, transport: Optional[httpx.AsyncBaseTransport] = None):
        self._s = settings
        self._transport = transport

    async def fetch_vacancies(self, profession: ProfessionQuery, region_mode: str) -> list[dict[str, str]]:
        if not profession.searchable:
            raise HHUnavailableError(f"для профессии '{profession.slug}' не заданы hh_role_ids/hh_query")
        limiter = _RateLimiter(min(self._s.hh_rps, 1.0))  # HTML hh банит капчей уже при ~2 rps
        headers = {"User-Agent": BROWSER_UA, "Accept-Language": "ru-RU,ru;q=0.9", "Accept": "text/html"}
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(1.0, self._s.hh_fetch_timeout_s - DEADLINE_MARGIN_S)
        async with httpx.AsyncClient(base_url=f"https://{self._s.hh_host}", headers=headers, follow_redirects=True,
                                     timeout=self._s.hh_request_timeout_s, transport=self._transport) as client:
            ids = await self._search_ids(client, limiter, profession, region_mode)
            rows = await self._cards(client, limiter, ids, profession.slug, region_mode, deadline)
        log.info("hh-html %s/%s: id=%d, строк=%d%s", profession.slug, region_mode, len(ids), len(rows),
                 " (дедлайн — часть карточек пропущена)" if len(rows) < len(ids) and loop.time() >= deadline else "")
        return rows

    async def _get(self, client: httpx.AsyncClient, limiter: _RateLimiter, path: str,
                   params: Optional[list[tuple[str, str]]] = None, deadline: float = float("inf")) -> Optional[str]:
        await limiter.wait()
        if asyncio.get_running_loop().time() >= deadline:
            raise _DeadlineReached
        try:
            r = await client.get(path, params=params)
        except httpx.HTTPError as e:
            raise HHUnavailableError(f"сеть: {e!r}") from e
        if r.status_code == 404:
            return None
        if r.status_code in (401, 403, 429) or "captcha" in str(r.url).lower():
            raise HHUnavailableError(f"hh заблокировал HTML-запрос ({r.status_code}) — капча/лимит, уменьшите HH_RPS")
        if r.status_code >= 400:
            raise HHUnavailableError(f"hh ответил {r.status_code}")
        return r.text

    def _search_params(self, profession: ProfessionQuery, region_mode: str, page: int) -> list[tuple[str, str]]:
        params = [("page", str(page))]  # сортировка по умолчанию — по релевантности (меньше шума в навыках)
        area = self._s.hh_remote_area_id if region_mode == "remote" else self._s.hh_area_id
        if area:
            params.append(("area", area))
        params += [("professional_role", rid) for rid in profession.hh_role_ids]
        if profession.hh_query:
            params.append(("text", profession.hh_query))
        if region_mode == "remote":
            params += parse_qsl(self._s.hh_remote_params)
        return params

    async def _search_ids(self, client: httpx.AsyncClient, limiter: _RateLimiter,
                          profession: ProfessionQuery, region_mode: str) -> list[str]:
        ids: list[str] = []
        page, max_pages = 0, -(-self._s.hh_max_vacancies // PAGE_SIZE)
        while page < max_pages and len(ids) < self._s.hh_max_vacancies:
            body = await self._get(client, limiter, "/search/vacancy", self._search_params(profession, region_mode, page))
            found = parse_search_ids(body) if body else []
            if not found:
                if page == 0 and body and "serp-item" not in body:
                    raise HHUnavailableError("на странице выдачи нет карточек — hh изменил вёрстку или показал капчу")
                break
            ids += found
            page += 1
        return list(dict.fromkeys(ids))[: self._s.hh_max_vacancies]

    async def _cards(self, client: httpx.AsyncClient, limiter: _RateLimiter, ids: list[str],
                     role: str, region_mode: str, deadline: float = float("inf")) -> list[dict[str, str]]:
        failures: list[HHUnavailableError] = []
        abort = asyncio.Event()
        sem = asyncio.Semaphore(4)
        loop = asyncio.get_running_loop()
        skipped = 0

        async def one(vid: str) -> Optional[dict[str, str]]:
            nonlocal skipped
            if abort.is_set():
                return None
            async with sem:
                if abort.is_set():  # пока ждали очередь, hh показал капчу — больше не стучимся
                    return None
                if loop.time() >= deadline:  # время вышло: отдаём то, что уже собрали
                    skipped += 1
                    return None
                try:
                    body = await self._get(client, limiter, f"/vacancy/{vid}", deadline=deadline)
                except _DeadlineReached:
                    skipped += 1
                    return None
                except HHUnavailableError as e:
                    failures.append(e)
                    if not str(e).startswith("сеть"):
                        abort.set()
                    return None
            return parse_vacancy(body, vid, role, region_mode, self._s.hh_fx_kzt) if body else None

        rows = [r for r in await asyncio.gather(*(one(v) for v in ids)) if r]
        if abort.is_set():
            if len(rows) >= MIN_PARTIAL_ROWS:
                log.warning("hh-html %s/%s: %s — сохраняю уже собранные вакансии (%d из %d)",
                            role, region_mode, failures[0], len(rows), len(ids))
                return rows
            raise failures[0]
        if failures and len(failures) * 2 > len(ids) - skipped:
            raise failures[0]
        return rows
