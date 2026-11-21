"""HTML-парсер hh.kz (app/services/market/hh_html_client.py). В сеть не ходит: httpx.MockTransport.
Запуск: ./venv/bin/python -m unittest tests.test_hh_html -v
"""
from __future__ import annotations

import asyncio
import dataclasses
import json
import unittest
from unittest import mock

import httpx

from app.services.market import HHHtmlClient, HHUnavailableError, ProfessionQuery, get_market_settings
from app.services.market.hh_html_client import parse_salary, parse_search_ids, parse_vacancy

PROF = ProfessionQuery(slug="backend", hh_role_ids=(), hh_query="python")
RATES = {"USD": 500.0}


def serp(ids):
    items = "".join(f'<a data-qa="serp-item__title" href="https://almaty.hh.kz/vacancy/{i}?query=x&amp;y=1">t</a>' for i in ids)
    return f"<html><body>{items}</body></html>"


def card(title="Python Dev", salary="", skills=("Python", "SQL")):
    ld = {"@type": "JobPosting", "title": title, "datePosted": "2026-11-17T10:00:00+03:00",
          "hiringOrganization": {"name": "Acme"}, "jobLocation": {"address": {"addressLocality": "Астана"}}}
    sal = f'<div data-qa="vacancy-salary"><span>{salary}</span></div>' if salary else ""
    sk = "".join(f'<li data-qa="skills-element"><div>{s}</div></li>' for s in skills)
    return f'<script type="application/ld+json">{json.dumps(ld)}</script>{sal}<ul>{sk}</ul>'


from app.services.market.hh_client import _RateLimiter as _SlowLimiter  # noqa: E402 — настоящий лимитер


def settings(**kw):
    return dataclasses.replace(get_market_settings(), **{"hh_rps": 1000, "hh_max_vacancies": 40, **kw})


def run(handler, region="local", **kw):
    client = HHHtmlClient(settings(**kw), transport=httpx.MockTransport(handler))
    return asyncio.run(client.fetch_vacancies(PROF, region))


class Parsing(unittest.TestCase):
    def test_ids_dedup_and_order(self):
        self.assertEqual(parse_search_ids(serp([3, 1, 3, 2])), ["3", "1", "2"])

    def test_salary_variants(self):
        self.assertEqual(parse_salary("от 1 100 000 до 1 700 000 ₸ за месяц на руки"), (1100000, 1700000, "KZT"))
        self.assertEqual(parse_salary("от 4 000 до 6 000 $ за месяц"), (4000, 6000, "USD"))
        self.assertEqual(parse_salary("до 300 000 ₸"), (None, 300000, "KZT"))
        self.assertEqual(parse_salary("з/п не указана"), (None, None, ""))

    def test_vacancy_row(self):
        row = parse_vacancy(card(salary="от 4 000 до 6 000 $ за месяц"), "7", "backend", "local", RATES)
        self.assertEqual((row["title"], row["company"], row["city"]), ("Python Dev", "Acme", "Астана"))
        self.assertEqual((row["salary_from_kzt"], row["salary_to_kzt"]), ("2000000", "3000000"))
        self.assertEqual(row["skills"], "Python;SQL")
        self.assertEqual(row["url"], "https://hh.kz/vacancy/7")

    def test_html_entities_decoded(self):
        row = parse_vacancy(card(title="Data Scientist (Trust &amp; Safety)"), "7", "backend", "local", RATES)
        self.assertEqual(row["title"], "Data Scientist (Trust & Safety)")

    def test_unknown_currency_rate_leaves_salary_empty(self):
        row = parse_vacancy(card(salary="от 100 €"), "7", "backend", "local", RATES)
        self.assertEqual(row["salary_from_kzt"], "")

    def test_no_json_ld_is_skipped(self):
        self.assertIsNone(parse_vacancy("<html></html>", "7", "backend", "local", RATES))


class Client(unittest.TestCase):
    def setUp(self):
        # HTML-клиент ограничивает себя 1 rps — в тестах ускоряем, чтобы не ждать реальные секунды
        from app.services.market import hh_html_client
        fast = hh_html_client._RateLimiter
        patcher = mock.patch.object(hh_html_client, "_RateLimiter", lambda rps: fast(200))
        patcher.start()
        self.addCleanup(patcher.stop)

    def handler(self, status=200, pages=((1, 2),)):
        def h(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/search/vacancy":
                page = int(request.url.params["page"])
                return httpx.Response(200, text=serp(pages[page])) if page < len(pages) else httpx.Response(404)
            return httpx.Response(status, text=card(title=f"V{request.url.path[-1]}"))
        return h

    def test_happy_path_and_pagination(self):
        rows = run(self.handler(pages=((1, 2), (3,))))
        self.assertEqual([r["external_id"] for r in rows], ["1", "2", "3"])

    def test_search_params_local_vs_remote(self):
        seen = []

        def h(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/search/vacancy":
                seen.append(dict(request.url.params))
                return httpx.Response(200, text=serp([1]) if request.url.params["page"] == "0" else "<html></html>")
            return httpx.Response(200, text=card())
        run(h, hh_area_id="40", hh_remote_area_id="")
        run(h, region="remote", hh_area_id="40", hh_remote_area_id="", hh_remote_params="work_format=REMOTE")
        local, remote = seen[0], seen[-1]
        self.assertEqual(local.get("area"), "40")
        self.assertNotIn("order_by", local)  # сортировка hh по релевантности
        self.assertNotIn("area", remote)
        self.assertEqual(remote.get("work_format"), "REMOTE")

    def test_deadline_returns_partial_rows(self):
        from app.services.market import hh_html_client

        def h(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/search/vacancy":
                ids = range(1, 21) if request.url.params["page"] == "0" else ()
                return httpx.Response(200, text=serp(ids) if ids else "<html></html>")
            return httpx.Response(200, text=card(title=f"V{request.url.path.rsplit('/', 1)[-1]}"))

        # 20 rps и дедлайн 0.4 с: успеваем часть карточек, остальное пропускаем без ошибки
        with mock.patch.object(hh_html_client, "DEADLINE_MARGIN_S", 0.0), \
                mock.patch.object(hh_html_client, "_RateLimiter", lambda rps: _SlowLimiter(20)):
            rows = run(h, hh_max_vacancies=20, hh_fetch_timeout_s=0.4)
        self.assertGreater(len(rows), 0)
        self.assertLess(len(rows), 20)

    def test_captcha_mid_cards_keeps_collected_rows(self):
        hits = []

        def h(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/search/vacancy":
                ids = range(1, 21) if request.url.params["page"] == "0" else ()
                return httpx.Response(200, text=serp(ids) if ids else "<html></html>")
            vid = int(request.url.path.rsplit("/", 1)[-1])
            hits.append(vid)
            return httpx.Response(403) if vid > 12 else httpx.Response(200, text=card(title=f"V{vid}"))

        rows = run(h, hh_max_vacancies=20)
        self.assertGreaterEqual(len(rows), 10)
        self.assertLess(len(hits), 20)  # после капчи остальные карточки не запрашивались
        with self.assertRaises(HHUnavailableError):  # собрано слишком мало — честная ошибка
            run(lambda r: h(r) if r.url.path == "/search/vacancy" or int(r.url.path.rsplit("/", 1)[-1]) > 12
                else httpx.Response(403), hh_max_vacancies=20)

    def test_403_is_unavailable(self):
        with self.assertRaises(HHUnavailableError):
            run(self.handler(status=403))

    def test_layout_change_detected(self):
        def h(request):
            return httpx.Response(200, text="<html>нет карточек</html>")
        with self.assertRaises(HHUnavailableError):
            run(h)

    def test_network_failure(self):
        def h(request):
            raise httpx.ConnectError("boom", request=request)
        with self.assertRaises(HHUnavailableError):
            run(h)


if __name__ == "__main__":
    unittest.main()
