"""Тесты загрузчика данных (временная SQLite-БД, синтетические строки существуют только в тесте)."""
from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.database.schema import init_db
from scripts.data_tool import (
    check,
    import_professions,
    import_resources,
    import_vacancies,
    parse_published_at,
    refresh_aggregates,
    salary_fields,
)


def vac(i, skills, **kw):
    row = {
        "source": "hh_kz", "external_id": str(i), "role": "backend", "region_mode": "local",
        "title": "Python Developer", "company": "Acme", "city": "Алматы",
        "salary_from_kzt": "400000", "salary_to_kzt": "600000",
        "url": f"https://hh.kz/vacancy/{i}", "published_at": "2026-11-18T10:00:00+0600",
        "is_active": "true", "skills": skills,
    }
    row.update(kw)
    return row


class DataToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.tmp.name) / 't.db'}")

    def tearDown(self):
        asyncio.run(self.engine.dispose())
        self.tmp.cleanup()

    def run_async(self, coro):
        return asyncio.run(coro)

    def scalar(self, sql, **params):
        async def go():
            async with self.engine.connect() as c:
                return (await c.execute(text(sql), params)).all()
        return self.run_async(go())

    def test_import_normalizes_and_aggregates(self):
        async def go():
            await init_db(self.engine)
            rows = [
                vac(1, "Python; Docker; SQL; Teamwork"),
                vac(2, "python; docker"),                # другое написание -> одно канонич. имя
                vac(3, "Python;PostgreSQL"),
                vac(4, "Python", is_active="false"),     # не участвует в расчёте
                vac(5, "", title=""),                    # отклонена: пустой title
                vac(6, "Go", role="Back End"),           # отклонена: некорректный слаг роли
                vac(7, "Python", salary_from_kzt="12", salary_to_kzt=""),  # зарплата мусорная -> NULL
            ]
            rep = await import_vacancies(self.engine, rows, aliases={"postgresql": "SQL"}, stop={"teamwork"})
            self.assertEqual(rep.ok, 5)
            self.assertEqual(len(rep.rejected), 2)
            return await refresh_aggregates(self.engine, min_count=1)

        self.run_async(go())
        agg = {r[0]: r[1] for r in self.scalar("SELECT skill_name, demand_percentage FROM vacancy_skills_agg")}
        # активные с навыками: 1,2,3,7 => 4 шт.; Python во всех 4 => 100; Docker 2/4 => 50; SQL (1 и 3) => 50
        self.assertEqual(agg["Python"], 100.0)
        self.assertEqual(agg["Docker"], 50.0)
        self.assertEqual(agg["SQL"], 50.0)
        self.assertNotIn("Teamwork", agg)
        self.assertNotIn("PostgreSQL", agg)
        sal = {r[0]: (r[1], r[2]) for r in self.scalar("SELECT external_id, salary_kzt, salary_range_kzt FROM vacancies")}
        self.assertEqual(sal["1"], (500000, "400 000 – 600 000 ₸"))
        self.assertEqual(sal["7"], (None, ""))
        pub = self.scalar("SELECT published_at FROM vacancies WHERE id = 'hh_kz:backend:local:1'")[0][0]
        self.assertEqual(pub, "2026-11-18T04:00:00")  # +06:00 -> UTC

    def test_reimport_is_idempotent_and_sync_deactivates(self):
        async def go():
            await init_db(self.engine)
            await import_vacancies(self.engine, [vac(1, "Python"), vac(2, "Python")])
            await import_vacancies(self.engine, [vac(1, "Python; Git")], sync_source=True)

        self.run_async(go())
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM vacancies")[0][0], 2)
        active = {r[0] for r in self.scalar("SELECT id FROM vacancies WHERE is_active = 1")}
        self.assertEqual(active, {"hh_kz:backend:local:1"})
        skills = {r[0] for r in self.scalar(
            "SELECT skill_name FROM vacancy_skills WHERE vacancy_id = 'hh_kz:backend:local:1'")}
        self.assertEqual(skills, {"Python", "Git"})

    def test_same_vacancy_in_two_roles_is_kept_for_both(self):
        """Поиски разных профессий на hh пересекаются: вакансия должна считаться в обеих."""
        async def go():
            await init_db(self.engine)
            await import_vacancies(self.engine, [vac(1, "Python"), vac(1, "Python", role="data_engineer")])

        self.run_async(go())
        roles = {r[0] for r in self.scalar("SELECT role FROM vacancies WHERE external_id = '1'")}
        self.assertEqual(roles, {"backend", "data_engineer"})

    def test_professions_validation(self):
        async def go():
            await init_db(self.engine)
            return await import_professions(self.engine, [
                {"slug": "backend", "sphere": "IT", "name_ru": "Бэкенд-разработчик", "name_kk": "", "name_en": "Backend developer",
                 "hh_role_ids": "96", "hh_query": "Python OR Java", "is_active": "true"},
                {"slug": "manual_only", "sphere": "IT", "name_ru": "Только ручные данные", "hh_role_ids": "", "hh_query": ""},
                {"slug": "Bad Slug", "sphere": "IT", "name_ru": "x"},
                {"slug": "no_sphere", "sphere": "", "name_ru": "x"},
                {"slug": "bad_ids", "sphere": "IT", "name_ru": "x", "hh_role_ids": "96,abc"},
            ])

        rep = self.run_async(go())
        self.assertEqual((rep.ok, len(rep.rejected)), (2, 3))
        self.assertEqual(sum(rep.warnings.values()), 1)  # manual_only: живой парсинг невозможен
        self.assertEqual(self.scalar("SELECT hh_role_ids FROM professions WHERE slug = 'backend'")[0][0], "96")

    def test_resources_validation(self):
        async def go():
            await init_db(self.engine)
            return await import_resources(self.engine, [
                {"id": "r1", "skill_name": "Docker", "title": "Docker Docs", "url": "https://docs.docker.com/", "kind": "docs", "language": "en", "is_free": "true"},
                {"id": "r1", "skill_name": "Kubernetes", "title": "Docker Docs", "url": "https://docs.docker.com/", "kind": "docs", "language": "en", "is_free": "true"},
                {"id": "r2", "skill_name": "Git", "title": "Paid", "url": "https://x.com/", "kind": "course", "language": "en", "is_free": "false"},
                {"id": "r3", "skill_name": "Git", "title": "HTTP only", "url": "http://x.com/", "kind": "course", "language": "en", "is_free": "true"},
                {"id": "r4", "skill_name": "Git", "title": "Bad lang", "url": "https://x.com/", "kind": "course", "language": "de", "is_free": "true"},
            ])

        rep = self.run_async(go())
        self.assertEqual((rep.ok, len(rep.rejected)), (2, 3))
        self.assertEqual(self.scalar("SELECT COUNT(DISTINCT id) FROM free_resources")[0][0], 1)

    def test_check_fails_on_empty_and_small_data(self):
        async def go():
            await init_db(self.engine)
            empty = await check(self.engine)
            await import_vacancies(self.engine, [vac(1, "Python")])
            await refresh_aggregates(self.engine, 1)
            small = await check(self.engine)
            return empty, small

        self.assertEqual(self.run_async(go()), (1, 1))

    def test_renormalize_applies_new_dictionaries_to_stored_skills(self):
        from app.database.ingest import renormalize_skills

        async def go():
            await init_db(self.engine)
            await import_vacancies(self.engine, [vac(1, "ML; Python; IT"), vac(2, "Machine Learning; Python")])
            changed = await renormalize_skills(self.engine, {"ml": "Machine Learning"}, {"it"})
            await refresh_aggregates(self.engine, min_count=2)
            return changed
        self.assertEqual(self.run_async(go()), 1)  # изменилась только вакансия 1
        agg = dict(self.scalar("SELECT skill_name, vacancies_count FROM vacancy_skills_agg"))
        self.assertEqual(agg, {"Machine Learning": 2, "Python": 2})

    def test_helpers(self):
        self.assertEqual(parse_published_at("2026-11-18T10:00:00Z"), "2026-11-18T10:00:00")
        self.assertEqual(salary_fields(500000, None), (500000, "от 500 000 ₸"))
        self.assertEqual(salary_fields(600000, 400000)[0], 500000)


if __name__ == "__main__":
    unittest.main()
