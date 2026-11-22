"""Сквозные тесты HTTP API (app/main.py): документы (PDF/DOCX/XLSX) -> БД рынка -> AI -> кэш.

Всё изолировано: временная SQLite-БД и cache.json во временной папке, LLM подменён фейком
(в сеть не ходит), hh выключен. Синтетические вакансии существуют только внутри теста.
Запуск: ./venv/bin/python -m unittest tests.test_api -v
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import fitz  # PyMuPDF
import openpyxl
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

import app.database.db_repository as repo
import app.main as main
from app.database.ingest import import_professions, import_vacancies, refresh_aggregates
from app.database.schema import init_db
from app.schemas import AnalyzeResponse
from app.services.ai.schemas import (
    BridgeProject,
    CoveredSkillLLM,
    ElectiveGroupLLM,
    ElectivesLLM,
    ResumeBullet,
    ResumeBulletsLLM,
    RoadmapPlanLLM,
    RoadmapStepLLM,
    SyllabusAnalysisLLM,
)

SYLLABUS = (
    "Силлабус дисциплины «Основы программирования»\n"
    "Лабораторная работа 1: программирование на Python, функции и модули.\n"
    "Лабораторная работа 2: реляционные базы данных и язык SQL.\n"
    "Курсовой проект: разработка консольного приложения с хранением данных.\n"
)
WEB_RESOURCE = {"title": "Docker Docs", "url": "https://docs.docker.com/", "language": "en", "kind": "docs"}
# Рабочий учебный план: обязательные дисциплины + группа элективов КВ 1 (два варианта)
CURRICULUM_ROWS = [
    ["Семестр", "Код", "Дисциплина", "Кредиты"],
    [1, "INF101", "Основы программирования: программирование на Python, функции и модули", 5],
    [3, "DB201", "Базы данных: реляционные базы данных и язык SQL", 5],
    [5, "КВ 1", "Контейнеризация приложений в Docker", 5],
    [5, "КВ 1", "Делопроизводство на 1С", 5],
    [6, "КВ 2", "Дисциплина по выбору 2", 5],
    [8, "", "Преддипломная практика", 10],
]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

# навык -> в скольких из 10 вакансий встречается (Kubernetes 2 < min_count=3 — отбрасывается как шум)
SKILL_COUNTS = {"Python": 10, "SQL": 8, "Docker": 7, "Git": 6, "Linux": 5, "PostgreSQL": 4, "Kubernetes": 2}


def make_pdf(text: str) -> bytes:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_htmlbox(fitz.Rect(40, 40, 560, 800), "".join(f"<p>{x}</p>" for x in text.split("\n") if x))
    data = doc.tobytes()
    doc.close()
    return data


def make_xlsx(rows: list[list]) -> bytes:
    import io

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "РУП"
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def vacancy_rows(n: int = 10) -> list[dict[str, str]]:
    rows = []
    for i in range(n):
        skills = [s for s, cnt in SKILL_COUNTS.items() if i < cnt]
        rows.append({
            "source": "test_src", "external_id": str(i), "role": "backend", "region_mode": "local",
            "title": f"Python Developer {i}", "company": "Acme", "city": "Алматы",
            "salary_from_kzt": "400000", "salary_to_kzt": "600000",
            "url": f"https://example.com/vacancy/{i}", "published_at": f"2026-11-{10 + i:02d}T10:00:00+0500",
            "is_active": "true", "skills": ";".join(skills),
        })
    return rows


class FakeLLM:
    """Подставной LLM-клиент: только для тестов. Считает вызовы по задачам."""

    def __init__(self, project_hours: int = 30, fail_task: str | None = None):
        self.extra_covered: list[CoveredSkillLLM] = []
        self.extra_matched: list[str] = []
        self.calls: list[str] = []
        self.prompts: dict[str, str] = {}
        self.systems: dict[str, str] = {}
        self.web_calls: list[list[str]] = []
        self.project_hours = project_hours
        self.fail_task = fail_task

    async def generate(self, *, task, system, user, schema, model=None):
        self.calls.append(task)
        self.prompts[task] = user
        self.systems[task] = system
        if task == self.fail_task:
            raise RuntimeError(f"LLM упал на задаче {task}")
        if task == "analysis":
            return SyllabusAnalysisLLM(
                summary="Базовый курс программирования", syllabus_topics=["Python", "SQL"],
                matched_topics=["программирование на Python", "язык SQL", *self.extra_matched], outdated_topics=[],
                covered_skills=[
                    CoveredSkillLLM(skill="Python", evidence="программирование на Python, функции и модули"),
                    CoveredSkillLLM(skill="SQL", evidence="реляционные базы данных и язык SQL"),
                    *self.extra_covered,
                ],
            )
        if task == "roadmap":
            return RoadmapPlanLLM(steps=[
                RoadmapStepLLM(title="Docker", description="Собери образ", skills_covered=["Docker"],
                               hours_to_learn=12, resource_ids=[]),
                RoadmapStepLLM(title="Git", description="Веди репозиторий", skills_covered=["Git"],
                               hours_to_learn=6, resource_ids=[]),
            ], region_advice="Совет по региону")
        if task == "project":
            return BridgeProject(
                title="Сервис учёта", description="d", architecture_idea="a", tech_stack=["Python", "Docker"],
                tasks=["t1", "t2", "t3"], uses_syllabus_topics=["Python"], uses_blind_spots=["Docker", "Git"],
                estimated_hours=self.project_hours,
            )
        if task == "resume":
            return ResumeBulletsLLM(bullets=[ResumeBullet(
                original_topic="Лабораторная работа 1", hr_resume_bullet="Реализовал модули на Python",
                tools=["Python"], metric_hint="Добавь число модулей")])
        if task == "electives":
            return ElectivesLLM(groups=[
                ElectiveGroupLLM(kind="choice", semester="5", group_name="КВ 1",
                                 options=["Контейнеризация приложений в Docker", "Делопроизводство на 1С"],
                                 recommended="Контейнеризация приложений в Docker", focus="",
                                 reason="Docker требуют в 70% вакансий", market_skills=["Docker", "Ansible"]),
                # выдуманная группа: этих дисциплин в РУП нет -> должна быть отброшена
                ElectiveGroupLLM(kind="choice", semester="7", group_name="КВ 9",
                                 options=["Квантовые вычисления", "Блокчейн"], recommended="Блокчейн", focus="",
                                 reason="модно", market_skills=[]),
                # слот без вариантов: навыки только из непокрытых (Python уже покрыт -> выкинут)
                ElectiveGroupLLM(kind="slot", semester="6", group_name="Дисциплина по выбору 2", options=[],
                                 recommended="", focus="Инструменты командной разработки",
                                 reason="Git и Linux нужны в половине вакансий", market_skills=["Git", "Linux", "Python"]),
            ])
        raise AssertionError(task)

    async def find_resources(self, skills, language):
        self.web_calls.append(list(skills))
        return [WEB_RESOURCE]


class APITestBase(unittest.TestCase):
    seed = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tmp = Path(self.tmp.name)
        # NullPool: соединения не переживают event loop (сидинг и TestClient работают в разных циклах)
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{tmp / 'api.db'}", poolclass=NullPool)
        self.cache_path = tmp / "cache.json"
        self.llm = FakeLLM()

        patches = [
            mock.patch.object(repo, "engine", self.engine),
            mock.patch.object(repo, "async_session_factory",
                              async_sessionmaker(bind=self.engine, class_=AsyncSession, expire_on_commit=False)),
            mock.patch.object(main, "engine", self.engine),
            mock.patch.object(main, "CACHE_PATH", self.cache_path),
            mock.patch.dict(os.environ, {"HH_ENABLED": "false", "OPENAI_API_KEY": "test-key",
                                         "LLM_MAX_RETRIES": "1", "OPENAI_FALLBACK_MODEL": ""}),
            mock.patch("app.services.ai.engine.get_client", lambda *a, **k: self.llm),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        if self.seed:
            asyncio.run(self._seed())
        self.client = TestClient(main.app)
        self.client.__enter__()  # lifespan -> init_db
        self.addCleanup(self.client.__exit__, None, None, None)

    def tearDown(self):
        asyncio.run(self.engine.dispose())
        self.tmp.cleanup()

    async def _seed(self):
        await init_db(self.engine)
        await import_professions(self.engine, [{
            "slug": "backend", "sphere": "IT", "name_ru": "Бэкенд-разработчик",
            "name_kk": "Бэкенд әзірлеуші", "name_en": "Backend Developer", "hh_role_ids": "", "hh_query": "",
        }])
        await import_vacancies(self.engine, vacancy_rows())
        await refresh_aggregates(self.engine, min_count=3)

    def analyze(self, data: bytes | None = None, *, role="backend", region="local",
                content_type="application/pdf", filename="syllabus.pdf", document_type: str | None = None,
                extra: tuple = (), field: str = "files", language: str | None = None):
        files = [(field, (filename, data if data is not None else make_pdf(SYLLABUS), content_type))]
        files += [(field, f) for f in extra]
        form = {"target_role": role, "region_mode": region}
        if document_type:
            form["document_type"] = document_type
        if language:
            form["language"] = language
        return self.client.post("/api/analyze", files=files, data=form)


class EmptyDatabaseTests(APITestBase):
    """Свежий сервер без данных: таблицы создаются при старте, анализ честно отвечает 503."""

    seed = False

    def test_health(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["status"], "ok")

    def test_lifespan_creates_tables_and_catalog_is_empty(self):
        r = self.client.get("/api/professions")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {"spheres": []})

    def test_market_status_works_on_empty_db(self):
        r = self.client.get("/api/market/status")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["llm"]["api_key_set"], True)

    def test_analyze_without_data_is_503(self):
        r = self.analyze()
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()["error_code"], "MARKET_DATA_UNAVAILABLE")
        self.assertEqual(self.llm.calls, [])
        self.assertFalse(self.cache_path.exists())


class AnalyzeFlowTests(APITestBase):
    def test_professions_catalog_shows_ready_role(self):
        r = self.client.get("/api/professions")
        self.assertEqual(r.status_code, 200)
        [sphere] = r.json()["spheres"]
        [prof] = sphere["professions"]
        self.assertEqual((sphere["sphere"], prof["slug"]), ("IT", "backend"))
        self.assertEqual(prof["ready"], {"local": True, "remote": False})
        self.assertFalse(prof["live_parsing"])

    def test_full_analysis_then_cache_hit(self):
        pdf = make_pdf(SYLLABUS)  # один и тот же байтовый файл (PyMuPDF пишет в PDF дату и случайный ID)
        r = self.analyze(pdf, role="Backend Developer")  # название вместо slug
        self.assertEqual(r.status_code, 200, r.text)
        body = AnalyzeResponse.model_validate(r.json())

        self.assertEqual((body.target_role, body.region_mode), ("backend", "local"))
        # рынок — из БД: 10 вакансий, средняя зарплата 500 000, Kubernetes (2 вакансии) отброшен как шум
        mp = body.market_pulse
        self.assertEqual((mp.total_vacancies, mp.average_salary_kzt, mp.data_source), (10, 500000, "sql_database"))
        self.assertEqual([s.skill for s in mp.top_skills], ["Python", "SQL", "Docker", "Git", "Linux", "PostgreSQL"])
        self.assertEqual(mp.top_skills[0].demand_percentage, 100.0)
        self.assertEqual(len(mp.live_vacancies), 3)
        self.assertEqual(mp.live_vacancies[0].title, "Python Developer 9")  # самая свежая первой

        # X-Ray: Python и SQL покрыты (есть цитаты), остальное — слепые зоны
        self.assertEqual(body.syllabus_xray.blind_spots, ["Docker", "Git", "Linux", "PostgreSQL"])
        # base = (100 + 80) / (100+80+70+60+50+40) = 45
        self.assertEqual(body.base_match_score, 45)
        self.assertGreater(body.potential_match_score, body.base_match_score)
        self.assertEqual(body.total_roadmap_hours, 18)
        self.assertEqual([s.step_number for s in body.roi_roadmap], [1, 2])
        self.assertEqual(body.roi_roadmap[0].free_resources[0].platform, "docs.docker.com")
        self.assertEqual(body.roi_roadmap[0].free_resources[0].language, "English")
        self.assertEqual(body.bridge_project.estimated_hours, 30)
        self.assertEqual(body.resume_bullets[0].highlighted_keywords, ["Python"])
        # общие поля ответа: тип, файлы, вердикт и совет по региону больше не теряются
        self.assertEqual((body.document_type, body.documents, body.language), ("syllabus", ["syllabus.pdf"], "ru"))
        self.assertEqual((body.summary, body.region_advice), ("Базовый курс программирования", "Совет по региону"))
        self.assertEqual(body.elective_recommendations, [])
        self.assertNotIn("electives", self.llm.calls)  # элективы — только для РУП

        # ответ записан в кэш
        self.assertEqual(len(json.loads(self.cache_path.read_text(encoding="utf-8"))), 1)
        calls_after_first = list(self.llm.calls)

        # тот же файл + та же роль (теперь slug) -> CACHE HIT, LLM не вызывается
        r2 = self.analyze(pdf, role="backend")
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json(), r.json())
        self.assertEqual(self.llm.calls, calls_after_first)

    def test_other_file_is_cache_miss(self):
        self.assertEqual(self.analyze().status_code, 200)
        n = len(self.llm.calls)
        other = make_pdf(SYLLABUS + "Лабораторная работа 3: основы алгоритмов сортировки и поиска.\n")
        self.assertEqual(self.analyze(other).status_code, 200)
        self.assertGreater(len(self.llm.calls), n)
        self.assertEqual(len(json.loads(self.cache_path.read_text(encoding="utf-8"))), 2)

    def test_several_syllabi_are_analyzed_together(self):
        second = make_pdf("Силлабус «Веб-разработка»\nЛабораторная работа 1: REST API на Flask и контейнеризация в Docker.\n"
                          "Лабораторная работа 2: автоматические тесты и CI.\n")
        r = self.analyze(filename="programming.pdf", extra=(("web.pdf", second, "application/pdf"),))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["documents"], ["programming.pdf", "web.pdf"])
        prompt = self.llm.prompts["analysis"]
        self.assertIn("### Документ 1: programming.pdf", prompt)
        self.assertIn("### Документ 2: web.pdf", prompt)
        self.assertIn("REST API на Flask", prompt)

    def test_mime_is_not_trusted_and_legacy_field_works(self):
        r = self.analyze(content_type="application/octet-stream", field="file")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["documents"], ["syllabus.pdf"])

    def test_curriculum_xlsx_gives_elective_advice(self):
        r = self.analyze(make_xlsx(CURRICULUM_ROWS), filename="rup.xlsx", content_type=XLSX,
                         document_type="curriculum")
        self.assertEqual(r.status_code, 200, r.text)
        body = AnalyzeResponse.model_validate(r.json())
        self.assertEqual((body.document_type, body.documents), ("curriculum", ["rup.xlsx"]))
        self.assertIn("electives", self.llm.calls)
        self.assertIn("CURRICULUM RULES", self.llm.prompts["analysis"])
        self.assertIn("Контейнеризация приложений в Docker", self.llm.prompts["electives"])
        group, slot = body.elective_recommendations  # выдуманная группа КВ 9 отброшена
        self.assertEqual((group.kind, group.semester, group.group_name), ("choice", "5", "КВ 1"))
        self.assertEqual(group.recommended, "Контейнеризация приложений в Docker")
        # навыки — только из БД рынка, спрос — из вакансий (Docker в 7 из 10), Ansible (нет в БД) выброшен
        self.assertEqual([(s.skill, s.demand_percentage) for s in group.market_skills], [("Docker", 70.0)])
        self.assertEqual((slot.kind, slot.group_name, slot.options, slot.recommended),
                         ("slot", "Дисциплина по выбору 2", [], ""))
        self.assertEqual(slot.focus, "Электив, где есть: Git, Linux")  # текст слота — из данных рынка
        self.assertIn("Git нужен в 60% вакансий", slot.reason)
        self.assertEqual([s.skill for s in slot.market_skills], ["Git", "Linux"])  # Python уже покрыт

    def test_skill_from_unchosen_elective_is_not_covered(self):
        # LLM засчитал Docker по дисциплине из группы выбора КВ 1 — студент её ещё не выбрал
        self.llm.extra_covered = [CoveredSkillLLM(skill="Docker", evidence="Контейнеризация приложений в Docker")]
        self.llm.extra_matched = ["Контейнеризация приложений в Docker"]
        r = self.analyze(make_xlsx(CURRICULUM_ROWS), filename="rup.xlsx", content_type=XLSX,
                         document_type="curriculum")
        self.assertEqual(r.status_code, 200, r.text)
        xray = r.json()["syllabus_xray"]
        self.assertIn("Docker", xray["blind_spots"])
        self.assertNotIn("Контейнеризация приложений в Docker", xray["matched_topics"])
        self.assertEqual(r.json()["base_match_score"], 45)  # как без Docker: Python + SQL

    def test_unchosen_elective_not_used_in_resume(self):
        orig = self.llm.generate

        async def gen(*, task, system, user, schema, model=None):
            res = await orig(task=task, system=system, user=user, schema=schema, model=model)
            if task == "resume":
                res.bullets.append(ResumeBullet(original_topic="Контейнеризация приложений в Docker",
                                                hr_resume_bullet="Собрал(а) Docker-образ сервиса", tools=["Docker"],
                                                metric_hint=""))
            return res
        self.llm.generate = gen
        r = self.analyze(make_xlsx(CURRICULUM_ROWS), filename="rup.xlsx", content_type=XLSX,
                         document_type="curriculum")
        self.assertEqual(r.status_code, 200, r.text)
        topics = [b["academic_activity"] for b in r.json()["resume_bullets"]]
        self.assertNotIn("Контейнеризация приложений в Docker", topics)
        self.assertIn("Лабораторная работа 1", topics)

    def test_language_override(self):
        r = self.analyze(language="en")
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["language"], "en")
        self.assertIn("Output language: English", self.llm.systems["analysis"])

    def test_same_file_other_document_type_is_cache_miss(self):
        pdf = make_pdf(SYLLABUS)
        self.assertEqual(self.analyze(pdf).status_code, 200)
        self.assertEqual(self.analyze(pdf, document_type="curriculum").status_code, 200)
        self.assertEqual(len(json.loads(self.cache_path.read_text(encoding="utf-8"))), 2)

    def test_force_refresh_skips_cache_and_cache_can_be_cleared(self):
        pdf = make_pdf(SYLLABUS)
        self.assertEqual(self.analyze(pdf).status_code, 200)
        n = self.llm.calls.count("analysis")
        self.assertEqual(self.analyze(pdf).status_code, 200)            # из кэша
        self.assertEqual(self.llm.calls.count("analysis"), n)
        r = self.client.post("/api/analyze", files=[("files", ("syllabus.pdf", pdf, "application/pdf"))],
                             data={"target_role": "backend", "force_refresh": "true"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(self.llm.calls.count("analysis"), n + 1)       # force_refresh -> LLM заново
        r = self.client.delete("/api/cache")
        self.assertEqual((r.status_code, r.json()["removed"]), (200, 1))
        self.assertFalse(self.cache_path.exists())
        self.assertEqual(self.client.delete("/api/cache").json()["removed"], 0)  # пустой кэш — не ошибка

    def test_salary_sample_size_in_market_pulse(self):
        r = self.analyze()
        self.assertEqual(r.json()["market_pulse"]["vacancies_with_salary"], 10)

    def test_frontend_is_served(self):
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertIn("text/html", r.headers["content-type"])
        self.assertIn("js/api.js", r.text)
        js = self.client.get("/js/api.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("/api/analyze", js.text)
        self.assertIn("document_type", js.text)
        self.assertEqual(self.client.get("/css/styles.css").status_code, 200)
        self.assertEqual(js.headers.get("cache-control"), "no-cache")  # без залипания старого JS в браузере
        self.assertEqual(self.client.get("/health").json()["status"], "ok")  # API важнее статики

    def test_role_with_typo_and_kazakh_name(self):
        for role in ("Бекенд-разработчик", "Бэкенд әзірлеуші"):
            with self.subTest(role=role):
                r = self.analyze(role=role)
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["target_role"], "backend")

    def test_incomplete_answer_is_returned_but_not_cached(self):
        self.llm.project_hours = 0  # LLM дал нереальный проект -> bridge_project=null
        r = self.analyze()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(r.json()["bridge_project"])
        self.assertFalse(self.cache_path.exists())

    def test_corrupted_cache_file_is_ignored_and_rewritten(self):
        self.cache_path.write_text("{ это не json", encoding="utf-8")
        r = self.analyze()
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(len(json.loads(self.cache_path.read_text(encoding="utf-8"))), 1)


class AnalyzeErrorTests(APITestBase):
    def assertError(self, r, status: int, code: str):
        self.assertEqual(r.status_code, status, r.text)
        self.assertEqual(r.json()["error_code"], code)
        self.assertTrue(r.json()["detail"])

    def test_not_a_pdf_content_type(self):
        self.assertError(self.analyze(b"hello", content_type="text/plain", filename="a.txt"), 400, "INVALID_FILE_TYPE")
        self.assertEqual(self.llm.calls, [])

    def test_corrupted_pdf(self):
        self.assertError(self.analyze(b"%PDF-1.4 broken" * 20), 400, "UNREADABLE_PDF")
        self.assertEqual(self.llm.calls, [])

    def test_empty_file(self):
        self.assertError(self.analyze(b""), 400, "UNREADABLE_PDF")

    def test_pdf_without_text(self):
        doc = fitz.open()
        doc.new_page()
        self.assertError(self.analyze(doc.tobytes()), 400, "UNREADABLE_PDF")
        self.assertEqual(self.llm.calls, [])

    def test_too_large_file(self):
        big = b"%PDF-1.4\n" + b"0" * (10 * 1024 * 1024)
        self.assertError(self.analyze(big), 400, "FILE_TOO_LARGE")

    def test_unknown_role(self):
        r = self.analyze(role="повар")
        self.assertError(r, 422, "BAD_INPUT")
        self.assertIn("backend", r.json()["detail"])  # подсказывает доступные роли

    def test_role_without_data_for_region(self):
        self.assertError(self.analyze(region="remote"), 503, "MARKET_DATA_UNAVAILABLE")

    def test_invalid_region_rejected_by_validation(self):
        r = self.analyze(region="mars")
        self.assertEqual(r.status_code, 422)

    def test_missing_file(self):
        r = self.client.post("/api/analyze", data={"target_role": "backend"})
        self.assertEqual(r.status_code, 422)

    def test_curriculum_must_be_one_file(self):
        extra = (("rup2.pdf", make_pdf(SYLLABUS), "application/pdf"),)
        r = self.analyze(document_type="curriculum", extra=extra)
        self.assertError(r, 422, "BAD_INPUT")
        self.assertIn("одним файлом", r.json()["detail"])

    def test_too_many_syllabi(self):
        pdf = make_pdf(SYLLABUS)
        extra = tuple((f"s{i}.pdf", pdf, "application/pdf") for i in range(10))  # 1 + 10 = 11 > 10
        self.assertError(self.analyze(pdf, extra=extra), 422, "BAD_INPUT")
        self.assertEqual(self.llm.calls, [])

    def test_bad_file_is_rejected_before_market(self):
        # битый файл -> 400 сразу: hh не парсится, БД рынка не читается
        with mock.patch.object(main, "ensure_fresh_nonblocking") as fresh, \
                mock.patch.object(main, "fetch_market_pulse") as pulse:
            self.assertError(self.analyze(b"garbage" * 50, filename="rup.xls"), 400, "INVALID_FILE_TYPE")
        fresh.assert_not_called()
        pulse.assert_not_called()

    def test_bad_second_file_names_it_in_error(self):
        r = self.analyze(extra=(("broken.docx", b"PK\x03\x04 broken", "application/octet-stream"),))
        self.assertEqual(r.status_code, 400, r.text)
        self.assertIn("«broken.docx»", r.json()["detail"])

    def test_llm_failure_is_502_and_not_cached(self):
        self.llm.fail_task = "analysis"
        r = self.analyze()
        self.assertError(r, 502, "AI_ENGINE_ERROR")
        self.assertNotIn("LLM упал", r.text)  # внутренности сбоя наружу не отдаются
        self.assertFalse(self.cache_path.exists())

    def test_missing_api_key_is_500(self):
        # без подмены клиента: настоящий get_client без ключа -> AIConfigError -> 500 (а не заглушка)
        from app.services.ai import llm as llm_module
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": ""}), \
                mock.patch("app.services.ai.engine.get_client", llm_module.get_client):
            self.assertError(self.analyze(), 500, "AI_NOT_CONFIGURED")


class CacheKeyTests(unittest.TestCase):
    def setUp(self):
        from app.schemas import MarketPulse, SkillDemand
        self.pulse = MarketPulse(target_role="backend", region_mode="local", total_vacancies=10,
                                 average_salary_kzt=500000, top_skills=[SkillDemand(skill="Python", demand_percentage=90)],
                                 live_vacancies=[])

    def test_deterministic_and_sensitive_to_inputs(self):
        k = main._compute_cache_key
        f = [("a.pdf", b"pdf")]
        base = k(f, self.pulse, "local")
        self.assertEqual(base, k(f, self.pulse, "local", "syllabus"))
        self.assertEqual(len(base), 64)
        self.assertNotEqual(base, k([("a.pdf", b"pdf2")], self.pulse, "local"))
        self.assertNotEqual(base, k([("b.pdf", b"pdf")], self.pulse, "local"))   # имя файла есть в ответе
        self.assertNotEqual(base, k(f + [("b.pdf", b"x")], self.pulse, "local"))
        self.assertNotEqual(k([("a", b"1"), ("b", b"2")], self.pulse, "local"),
                            k([("ab", b"12")], self.pulse, "local"))          # границы файлов различимы
        self.assertNotEqual(base, k(f, self.pulse, "remote"))
        self.assertNotEqual(base, k(f, self.pulse, "local", "curriculum"))
        self.assertNotEqual(base, k(f, self.pulse, "local", "syllabus", "en"))
        changed = self.pulse.model_copy(update={"total_vacancies": 11})  # обновились данные рынка
        self.assertNotEqual(base, k(f, changed, "local"))
        with mock.patch.dict(os.environ, {"OPENAI_MODEL": "other-model"}):
            self.assertNotEqual(base, k(f, self.pulse, "local"))


if __name__ == "__main__":
    unittest.main()
