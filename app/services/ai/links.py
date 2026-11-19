"""Проверка ссылок на ресурсы: LLM не может выдать URL, которого не было в результатах поиска
или который не открывается."""
from __future__ import annotations

import asyncio
import logging
from typing import Iterable
from urllib.parse import urlsplit

import httpx

log = logging.getLogger("ai_links")

# Обычный браузерный UA: часть сайтов (Cloudflare и т.п.) режет «ботовые» User-Agent.
_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
       "Chrome/124.0 Safari/537.36")
# Сайт ответил, но не пускает автоматические запросы: страница существует, ссылка валидна.
_BOT_BLOCK = {401, 403, 429, 999}


def status_ok(code: int) -> bool:
    """Ссылка считается рабочей при 2xx/3xx и при «блокировке ботов»; битой — 404/410/5xx и прочие 4xx."""
    return code < 400 or code in _BOT_BLOCK


def normalize_url(url: str) -> str:
    """Ключ для сравнения ссылок: без схемы, www, query/fragment и завершающего '/'."""
    p = urlsplit(url.strip())
    host = p.netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    return f"{host}{p.path.rstrip('/')}".lower()


def is_https(url: str) -> bool:
    return urlsplit(url.strip()).scheme == "https"


def only_cited(urls: Iterable[str], cited: Iterable[str]) -> list[str]:
    """Оставляет только те URL, что реально встретились в цитатах веб-поиска."""
    allowed = {normalize_url(c) for c in cited}
    return [u for u in urls if normalize_url(u) in allowed]


def host_of(url: str) -> str:
    return normalize_url(url).split("/", 1)[0]


def only_cited_hosts(urls: Iterable[str], cited: Iterable[str]) -> list[str]:
    """Мягкий режим: URL с домена, который реально был в цитатах поиска (путь может отличаться).
    Существование страницы затем подтверждает HTTP-проверка."""
    hosts = {host_of(c) for c in cited}
    return [u for u in urls if host_of(u) in hosts]


async def _alive(client: httpx.AsyncClient, url: str) -> bool:
    try:
        resp = await client.head(url)
        if status_ok(resp.status_code):
            return True
        # многие сайты не поддерживают HEAD (405/404) — повторяем GET
        async with client.stream("GET", url) as get_resp:
            ok = status_ok(get_resp.status_code)
            if not ok:
                log.info("link dead: %s -> HTTP %s", url, get_resp.status_code)
            return ok
    except httpx.HTTPError as e:
        log.info("link dead: %s -> %r", url, e)
        return False


async def verify_urls(urls: list[str], timeout_s: float,
                      transport: httpx.AsyncBaseTransport | None = None) -> dict[str, bool]:
    """HTTP-проверка: https и рабочий статус (редиректы разрешены). transport — для тестов."""
    unique = list(dict.fromkeys(urls))
    async with httpx.AsyncClient(
        follow_redirects=True, timeout=timeout_s, headers={"User-Agent": _UA}, transport=transport
    ) as client:
        results = await asyncio.gather(
            *(_alive(client, u) if is_https(u) else _false() for u in unique)
        )
    return dict(zip(unique, results))


async def _false() -> bool:
    return False
