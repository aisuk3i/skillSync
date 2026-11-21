"""Тесты живого парсинга рынка: клиент hh (httpx.MockTransport, в сеть не ходит), свежесть снимков, поиск роли.

Запуск: ./venv/bin/python -m unittest tests.test_market -v
Синтетические вакансии существуют только внутри тестов.
"""
from __future__ import annotations

import asyncio
import dataclasses
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.database.db_repository import match_role
from app.database.ingest import import_professions, import_vacancies
from app.database.schema import init_db
from app.services.market import (HHClient, HHUnavailableError, ProfessionQuery, ensure_fresh,
                                 ensure_fresh_nonblocking, get_market_settings)
from app.services.market import freshness
from app.services.market.hh_client import to_kzt, vacancy_to_row


def settings(**kw):
    base = dataclasses.replace(
        get_market_settings(), hh_enabled=True, hh_api_token="", hh_user_agent="SkillSync-test/1.0",
        hh_area_id="40", hh_host="hh.kz", hh_remote_params="work_format=REMOTE", hh_max_vacancies=100,
        hh_rps=1000, hh_fetch_timeout_s=5, ttl_hours=24, retry_after_min=10, min_skill_count=1,
        skill_aliases_path=Path("/nonexistent/aliases.csv"), skill_stoplist_path=Path("/nonexistent/stop.txt"),
    )
    return dataclasses.replace(base, **kw)


RATES = {"currency": [{"code": "RUR", "rate": 1.0}, {"code": "KZT", "rate": 5.0}, {"code": "USD", "rate": 0.01}]}


def card(vid, skills=("Python", "Docker"), **kw):
    c = {
        "id": str(vid), "name": f"Python Developer {vid}", "alternate_url": f"https://hh.kz/vacancy/{vid}",
        "employer": {"name": "Acme"}, "area": {"name": "Алматы"}, "published_at": "2026-11-18T10:00:00+0300",
        "archived": False, "key_skills": [{"name": s} for s in skills],
        "salary": {"from": 500000, "to": 700000, "currency": "KZT"},
    }
    c.update(kw)
    return c


class HHMock:
    """Мини-hh: /dictionaries, /vacancies (2 страницы), /vacancies/{id}. Пишет все запросы."""

    def __init__(self, cards, per_page=2, status=None):
        self.cards = {c["id"]: c for c in cards}
        self.per_page = per_page
        self.status = status or {}   # path -> status code
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path in self.status:
            return httpx.Response(self.status[path], json={"errors": [{"type": "forbidden", "value": "captcha_required"}]})
        if path == "/dictionaries":
            return httpx.Response(200, json=RATES)
        if path == "/vacancies":
            page = int(request.url.params.get("page", "0"))
            ids = list(self.cards)
            chunk = ids[page * self.per_page:(page + 1) * self.per_page]
            pages = (len(ids) + self.per_page - 1) // self.per_page
            return httpx.Response(200, json={"items": [{"id": i} for i in chunk], "pages": pages, "found": len(ids)})
        vid = path.rsplit("/", 1)[-1]
        if vid in self.cards:
            return httpx.Response(200, json=self.cards[vid])
        return httpx.Response(404, json={})


PROF = ProfessionQuery(slug="backend", hh_role_ids=("96", "104"), hh_query="Python OR Django")


class HHClientTests(unittest.TestCase):
    def fetch(self, mock, region="local", **kw):
        client = HHClient(settings(**kw), transport=httpx.MockTransport(mock))
        return asyncio.run(client.fetch_vacancies(PROF, region))

    def test_maps_cards_and_paginates(self):
        mock = HHMock([
            card(1),
            card(2, salary={"from": 100000, "to": None, "currency": "RUR"}),   # RUR -> KZT по курсу hh
            card(3, archived=True, salary=None),
            card(4, alternate_url=""),                                       # без ссылки — пропускается
        ])
        rows = {r["external_id"]: r for r in self.fetch(mock)}
        self.assertEqual(set(rows), {"1", "2", "3"})
        self.assertEqual(rows["1"]["skills"], "Python;Docker")
        self.assertEqual((rows["1"]["salary_from_kzt"], rows["1"]["salary_to_kzt"]), ("500000", "700000"))
        self.assertEqual((rows["2"]["salary_from_kzt"], rows["2"]["salary_to_kzt"]), ("500000", ""))
        self.assertEqual((rows["3"]["is_active"], rows["3"]["salary_from_kzt"]), ("false", ""))
        self.assertEqual(rows["1"]["source"], "hh_kz")
        searches = [r for r in mock.requests if r.url.path == "/vacancies"]
        self.assertEqual(len(searches), 2)  # 4 карточки по 2 на страницу
        q = parse_qs(urlparse(str(searches[0].url)).query)
        self.assertEqual(q["professional_role"], ["96", "104"])
        self.assertEqual((q["area"], q["text"], q["host"]), (["40"], ["Python OR Django"], ["hh.kz"]))
        self.assertNotIn("work_format", q)
        self.assertEqual(searches[0].headers["HH-User-Agent"], "SkillSync-test/1.0")
        self.assertNotIn("Authorization", searches[0].headers)

    def test_remote_filter_token_and_limit(self):
        mock = HHMock([card(i) for i in range(1, 6)])
        rows = self.fetch(mock, region="remote", hh_api_token="tok", hh_max_vacancies=3)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(r["region_mode"] == "remote" for r in rows))
        search = next(r for r in mock.requests if r.url.path == "/vacancies")
        q = parse_qs(urlparse(str(search.url)).query)
        self.assertEqual(q["work_format"], ["REMOTE"])
        self.assertNotIn("area", q)  # удалёнка — по всем регионам (HH_REMOTE_AREA_ID пуст)
        self.assertEqual(search.headers["Authorization"], "Bearer tok")

    def test_access_denied_and_rate_limit_raise(self):
        with self.assertRaises(HHUnavailableError) as ctx:
            self.fetch(HHMock([card(1)], status={"/vacancies": 403}))
        self.assertIn("HH_API_TOKEN", str(ctx.exception))
        with self.assertRaises(HHUnavailableError):
            self.fetch(HHMock([card(1), card(2)], status={"/vacancies/2": 429}))

    def test_currency_helpers(self):
        rates = {"RUR": 1.0, "KZT": 5.0, "USD": 0.01}
        self.assertEqual(to_kzt(1000, "USD", rates), 500000)
        self.assertIsNone(to_kzt(1000, "EUR", rates))      # курса нет — не выдумываем
        self.assertIsNone(vacancy_to_row({"id": "1", "name": "", "alternate_url": "x"}, "backend", "local", {}))


class FakeSource:
    def __init__(self, rows=None, error=None, delay=0.0):
        self.rows, self.error, self.delay, self.calls = rows or [], error, delay, 0

    async def fetch_vacancies(self, profession, region_mode):
        self.calls += 1
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return [dict(r, role=profession.slug, region_mode=region_mode) for r in self.rows]


def hh_rows(ids, skills="Python;Docker"):
    return [vacancy_to_row(card(i, skills=tuple(skills.split(";"))), "backend", "local", {}) for i in ids]


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.tmp.name) / 't.db'}")

        async def prep():
            await init_db(self.engine)
            await import_professions(self.engine, [
                {"slug": "backend", "sphere": "IT", "name_ru": "Бэкенд", "hh_role_ids": "96", "hh_query": ""},
                {"slug": "manual", "sphere": "IT", "name_ru": "Ручная", "hh_role_ids": "", "hh_query": ""},
            ])
        asyncio.run(prep())

    def tearDown(self):
        asyncio.run(self.engine.dispose())
        self.tmp.cleanup()

    def q(self, sql):
        async def go():
            async with self.engine.connect() as c:
                return (await c.execute(text(sql))).all()
        return asyncio.run(go())

    def ensure(self, src, **kw):
        s = kw.pop("settings", settings())
        return asyncio.run(ensure_fresh(kw.pop("role", "backend"), "local", engine=self.engine, source=src,
                                        settings=s, **kw))

    def test_refresh_then_fresh_from_cache(self):
        src = FakeSource(hh_rows([1, 2, 3]))
        self.assertEqual(self.ensure(src).status, "refreshed")
        self.assertEqual(self.ensure(src).status, "fresh")
        self.assertEqual(src.calls, 1)
        agg = dict(self.q("SELECT skill_name, demand_percentage FROM vacancy_skills_agg WHERE role='backend'"))
        self.assertEqual(agg, {"Python": 100.0, "Docker": 100.0})
        self.assertEqual(self.q("SELECT status, vacancies_count FROM market_snapshots")[0], ("ok", 3))

    def test_concurrent_requests_parse_once(self):
        src = FakeSource(hh_rows([1, 2]), delay=0.05)

        async def both():
            return await asyncio.gather(*(ensure_fresh("backend", "local", engine=self.engine, source=src,
                                                       settings=settings()) for _ in range(2)))
        statuses = sorted(r.status for r in asyncio.run(both()))
        self.assertEqual(statuses, ["fresh", "refreshed"])
        self.assertEqual(src.calls, 1)

    def test_replace_keeps_manual_sources_and_drops_old_hh(self):
        asyncio.run(import_vacancies(self.engine, [dict(hh_rows([99])[0], source="enbek_kz")]))
        self.ensure(FakeSource(hh_rows([1, 2, 3])))
        self.ensure(FakeSource(hh_rows([4])), force=True)
        by_source = dict(self.q("SELECT source, COUNT(*) FROM vacancies GROUP BY source"))
        self.assertEqual(by_source, {"enbek_kz": 1, "hh_kz": 1})
        self.assertEqual(self.q("SELECT COUNT(*) FROM vacancy_skills")[0][0], 4)  # 2 навыка × 2 вакансии

    def test_failure_keeps_old_data_and_backs_off(self):
        self.ensure(FakeSource(hh_rows([1, 2])))
        fetched_before = self.q("SELECT fetched_at FROM market_snapshots")[0][0]
        bad = FakeSource(error=HHUnavailableError("hh отказал в доступе (403)"))
        res = self.ensure(bad, force=True)
        self.assertEqual(res.status, "failed")
        self.assertIn("403", res.detail)
        self.assertEqual(self.q("SELECT COUNT(*) FROM vacancies")[0][0], 2)
        self.assertEqual(self.q("SELECT status, fetched_at FROM market_snapshots")[0], ("error", fetched_before))
        # снимок устарел, но после ошибки hh не дёргаем до HH_RETRY_AFTER_MIN
        self.assertEqual(self.ensure(bad, settings=settings(ttl_hours=0)).status, "backoff")
        self.assertEqual(bad.calls, 1)

    def test_empty_answer_and_timeout_do_not_wipe_data(self):
        self.ensure(FakeSource(hh_rows([1, 2])))
        self.assertEqual(self.ensure(FakeSource([]), force=True).status, "failed")
        slow = FakeSource(hh_rows([3]), delay=0.5)
        self.assertEqual(self.ensure(slow, force=True, settings=settings(hh_fetch_timeout_s=0.05)).status, "failed")
        self.assertEqual(self.q("SELECT COUNT(*) FROM vacancies")[0][0], 2)

    def test_disabled_and_not_configured_do_not_call_hh(self):
        src = FakeSource(hh_rows([1]))
        self.assertEqual(self.ensure(src, settings=settings(hh_enabled=False)).status, "disabled")
        self.assertEqual(self.ensure(src, role="manual").status, "not_configured")
        self.assertEqual(self.ensure(src, role="unknown").status, "not_configured")
        self.assertEqual(src.calls, 0)


class NonBlockingFreshnessTests(FreshnessTests):
    """stale-while-revalidate: данные есть — анализ не ждёт парсинг hh."""

    def nb(self, src, **kw):
        async def go():
            res = await ensure_fresh_nonblocking("backend", "local", engine=self.engine, source=src,
                                                 settings=kw.get("settings", settings()))
            again = await ensure_fresh_nonblocking("backend", "local", engine=self.engine, source=src,
                                                   settings=kw.get("settings", settings()))
            await asyncio.gather(*list(freshness._background.values()))
            return res, again
        return asyncio.run(go())

    def test_no_data_waits_for_parsing(self):
        src = FakeSource(hh_rows([1, 2]))
        res, again = self.nb(src)
        self.assertEqual((res.status, again.status), ("refreshed", "fresh"))
        self.assertEqual(src.calls, 1)

    def test_stale_data_refreshes_in_background_once(self):
        self.ensure(FakeSource(hh_rows([1, 2])))
        src = FakeSource(hh_rows([3, 4, 5]), delay=0.05)
        res, again = self.nb(src, settings=settings(ttl_hours=0))
        self.assertEqual((res.status, again.status), ("refreshing", "refreshing"))
        self.assertEqual(src.calls, 1)  # второй запрос не запустил второй парсинг
        self.assertEqual(self.q("SELECT COUNT(*) FROM vacancies WHERE is_active = 1")[0][0], 3)
        self.assertEqual(freshness._background, {})

    def test_fresh_and_disabled_do_not_call_hh(self):
        self.ensure(FakeSource(hh_rows([1, 2])))
        src = FakeSource(hh_rows([3]))
        self.assertEqual(self.nb(src)[0].status, "fresh")
        self.assertEqual(self.nb(src, settings=settings(hh_enabled=False))[0].status, "disabled")
        self.assertEqual(src.calls, 0)


class MatchRoleTests(unittest.TestCase):
    CATALOG = {
        "backend": ["Бэкенд-разработчик", "Бэкенд әзірлеуші", "Backend developer"],
        "data_analyst": ["Аналитик данных", "Деректер талдаушысы", "Data analyst"],
        "devops": [],  # роль только из данных (ручная загрузка)
    }

    def test_slug_names_and_typos(self):
        m = lambda s: match_role(s, self.CATALOG)  # noqa: E731
        self.assertEqual(m("backend"), "backend")
        self.assertEqual(m("Data Analyst"), "data_analyst")
        self.assertEqual(m("аналитик  данных"), "data_analyst")
        self.assertEqual(m("Деректер талдаушысы"), "data_analyst")
        self.assertEqual(m("бэкенд-разработчик"), "backend")
        self.assertEqual(m("Бекенд-разработчик"), "backend")    # опечатка
        self.assertEqual(m("dev ops"), "devops")
        self.assertIsNone(m("повар"))
        self.assertIsNone(m("  "))


if __name__ == "__main__":
    unittest.main()
