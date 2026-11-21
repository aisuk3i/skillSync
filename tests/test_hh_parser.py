"""Дополнительные пограничные случаи парсера hh.kz (app/services/market/hh_client.py).

hh подменён httpx.MockTransport — в сеть тесты не ходят. Базовые сценарии — в tests/test_market.py.
Запуск: ./venv/bin/python -m unittest tests.test_hh_parser -v
"""
from __future__ import annotations

import asyncio
import dataclasses
import tempfile
import unittest
from pathlib import Path

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.database.ingest import import_professions
from app.database.schema import init_db
from app.services.market import HHClient, HHUnavailableError, ProfessionQuery, ensure_fresh, get_market_settings
from app.services.market.hh_client import to_kzt, vacancy_to_row

PROF = ProfessionQuery(slug="backend", hh_role_ids=("96",), hh_query="")
RATES = {"currency": [{"code": "RUR", "rate": 1.0}, {"code": "KZT", "rate": 5.0}, {"code": "USD", "rate": 0.01}]}


def settings(**kw):
    base = dict(hh_enabled=True, hh_rps=1000, hh_max_vacancies=100, hh_fetch_timeout_s=5,
                ttl_hours=24, retry_after_min=10, min_skill_count=1,
                skill_aliases_path=Path("/nonexistent/a.csv"), skill_stoplist_path=Path("/nonexistent/s.txt"))
    return dataclasses.replace(get_market_settings(), **{**base, **kw})


def card(vid, **kw):
    c = {"id": str(vid), "name": f"Backend Developer {vid}", "alternate_url": f"https://hh.kz/vacancy/{vid}",
         "employer": {"name": " Acme "}, "area": {"name": "Астана"}, "published_at": "2026-11-18T10:00:00+0300",
         "key_skills": [{"name": "Python"}, {"name": "SQL"}]}
    c.update(kw)
    return c


def hh(n_cards=5, *, pages=None, card_status=None, network_fail=(), html_cards=()):
    """Фейковый hh: n_cards вакансий одной страницей (или pages — список списков id)."""
    card_status = card_status or {}
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append(path)
        if path == "/dictionaries":
            return httpx.Response(200, json=RATES)
        if path == "/vacancies":
            plan = pages or [list(range(1, n_cards + 1))]
            page = int(request.url.params["page"])
            return httpx.Response(200, json={"items": [{"id": str(i)} for i in plan[page]], "pages": len(plan)})
        vid = int(path.rsplit("/", 1)[-1])
        if vid in network_fail:
            raise httpx.ConnectError("connection reset", request=request)
        if vid in card_status:
            return httpx.Response(card_status[vid], json={})
        if vid in html_cards:
            return httpx.Response(200, text="<html>Подтвердите, что вы не робот</html>")
        return httpx.Response(200, json=card(vid))

    handler.seen = seen  # type: ignore[attr-defined]
    return handler


def fetch(handler, region="local", **kw):
    return asyncio.run(HHClient(settings(**kw), transport=httpx.MockTransport(handler)).fetch_vacancies(PROF, region))


class CardMappingTests(unittest.TestCase):
    def test_full_card(self):
        row = vacancy_to_row(card(7, salary={"from": 1000, "to": 2000, "currency": "USD"}), "backend", "remote",
                             {"RUR": 1.0, "KZT": 5.0, "USD": 0.01})
        self.assertEqual(row["external_id"], "7")
        self.assertEqual((row["role"], row["region_mode"]), ("backend", "remote"))
        self.assertEqual((row["company"], row["city"]), ("Acme", "Астана"))  # пробелы обрезаны
        self.assertEqual((row["salary_from_kzt"], row["salary_to_kzt"]), ("500000", "1000000"))
        self.assertEqual(row["skills"], "Python;SQL")
        self.assertEqual(row["is_active"], "true")

    def test_salary_range_has_priority_over_salary(self):
        row = vacancy_to_row(card(1, salary_range={"from": 300000, "to": None, "currency": "KZT"},
                                  salary={"from": 1, "to": 2, "currency": "KZT"}), "b", "local", {})
        self.assertEqual((row["salary_from_kzt"], row["salary_to_kzt"]), ("300000", ""))

    def test_unknown_or_missing_currency_gives_no_salary(self):
        for salary in ({"from": 5000, "currency": None}, {"from": 5000, "currency": "EUR"}, {"from": 0, "currency": "KZT"}):
            with self.subTest(salary=salary):
                row = vacancy_to_row(card(1, salary=salary), "b", "local", {"RUR": 1.0, "KZT": 5.0})
                self.assertEqual(row["salary_from_kzt"], "")

    def test_blank_and_broken_skills_dropped(self):
        row = vacancy_to_row(card(1, key_skills=[{"name": "  "}, {"name": None}, {}, {"name": " Docker "}]),
                             "b", "local", {})
        self.assertEqual(row["skills"], "Docker")
        self.assertEqual(vacancy_to_row(card(1, key_skills=None), "b", "local", {})["skills"], "")

    def test_missing_required_fields(self):
        for kw in ({"id": None}, {"name": "   "}, {"alternate_url": None}):
            with self.subTest(kw=kw):
                self.assertIsNone(vacancy_to_row(card(1, **kw), "b", "local", {}))

    def test_numeric_id_and_null_nested(self):
        row = vacancy_to_row(card(1, id=12345, employer=None, area=None), "b", "local", {})
        self.assertEqual((row["external_id"], row["company"], row["city"]), ("12345", "", ""))

    def test_to_kzt(self):
        self.assertIsNone(to_kzt(None, "KZT", {}))
        self.assertIsNone(to_kzt("", "KZT", {}))
        self.assertEqual(to_kzt(250000, "kzt", {}), 250000)          # регистр валюты не важен
        self.assertIsNone(to_kzt(100, "USD", {"USD": 0.01}))         # нет курса KZT — не выдумываем


class FetchTests(unittest.TestCase):
    def test_duplicates_across_pages_removed(self):
        rows = fetch(hh(pages=[[1, 2, 3], [3, 2, 4]]))
        self.assertEqual(sorted(r["external_id"] for r in rows), ["1", "2", "3", "4"])

    def test_removed_vacancy_404_is_skipped(self):
        rows = fetch(hh(5, card_status={2: 404}))
        self.assertEqual(sorted(r["external_id"] for r in rows), ["1", "3", "4", "5"])

    def test_few_network_failures_are_tolerated(self):
        self.assertEqual(len(fetch(hh(10, network_fail={3, 7}))), 8)

    def test_majority_network_failures_raise(self):
        with self.assertRaises(HHUnavailableError) as ctx:
            fetch(hh(10, network_fail=set(range(1, 7))))
        self.assertIn("сеть", str(ctx.exception))

    def test_unauthorized_card_aborts(self):
        with self.assertRaises(HHUnavailableError) as ctx:
            fetch(hh(5, card_status={3: 401}))
        self.assertIn("401", str(ctx.exception))

    def test_empty_search(self):
        self.assertEqual(fetch(hh(0)), [])

    def test_not_searchable_profession(self):
        client = HHClient(settings(), transport=httpx.MockTransport(hh(1)))
        with self.assertRaises(HHUnavailableError):
            asyncio.run(client.fetch_vacancies(ProfessionQuery("x", (), ""), "local"))

    def test_max_vacancies_limits_detail_requests(self):
        handler = hh(10)
        self.assertEqual(len(fetch(handler, hh_max_vacancies=4)), 4)
        self.assertEqual(sum(1 for p in handler.seen if p.startswith("/vacancies/")), 4)


class FreshnessWithRealClientTests(unittest.TestCase):
    """ensure_fresh + настоящий HHClient на фейковом транспорте: любой сбой hh не роняет анализ и не стирает данные."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.tmp.name) / 't.db'}")

        async def prep():
            await init_db(self.engine)
            await import_professions(self.engine, [
                {"slug": "backend", "sphere": "IT", "name_ru": "Бэкенд", "hh_role_ids": "96", "hh_query": ""}])
        asyncio.run(prep())

    def tearDown(self):
        asyncio.run(self.engine.dispose())
        self.tmp.cleanup()

    def ensure(self, handler, force=False):
        source = HHClient(settings(), transport=httpx.MockTransport(handler))
        return asyncio.run(ensure_fresh("backend", "local", engine=self.engine, source=source,
                                        settings=settings(), force=force))

    def count(self):
        async def go():
            async with self.engine.connect() as c:
                return (await c.execute(text("SELECT COUNT(*) FROM vacancies"))).scalar()
        return asyncio.run(go())

    def test_refresh_writes_vacancies_and_aggregate(self):
        res = self.ensure(hh(5))
        self.assertEqual((res.status, res.vacancies), ("refreshed", 5))
        self.assertEqual(self.count(), 5)

    def test_html_instead_of_json_is_handled_as_failure(self):
        self.ensure(hh(3))
        res = self.ensure(hh(3, html_cards={2}), force=True)
        self.assertEqual(res.status, "failed")
        self.assertEqual(self.count(), 3)  # старый снимок не стёрт


if __name__ == "__main__":
    unittest.main()
