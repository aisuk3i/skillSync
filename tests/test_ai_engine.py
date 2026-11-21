"""Тесты AI-движка с подставным LLM-клиентом (только для тестов, в рабочем коде заглушек нет).

Запуск: ./venv/bin/python -m unittest tests.test_ai_engine -v   (или pytest)
"""
from __future__ import annotations

import asyncio
import os
import unittest
from unittest import mock

from app.services.ai import AIConfigError, AIEngineError, generate_ai_insights
from app.services.ai.config import get_settings, require_configured
from app.services.ai.engine import _finalize_project
from app.services.ai.links import normalize_url, only_cited, only_cited_hosts, status_ok, verify_urls
from app.services.ai.llm import get_client
from app.services.ai.roi import RawStep, compute_roi
from app.services.ai.schemas import (
    BridgeProject,
    CoveredSkillLLM,
    ResumeBullet,
    ResumeBulletsLLM,
    RoadmapPlanLLM,
    RoadmapStepLLM,
    SkillDemand,
    SyllabusAnalysisLLM,
)

SYLLABUS = (
    "Курс: Основы программирования\n"
    "Лабораторная работа 1: программирование на Python, функции и модули\n"
    "Лабораторная работа 2: реляционные базы данных и язык SQL\n"
    "Курсовой проект: разработка консольного приложения\n"
)
SKILLS = [
    {"skill": "Python", "demand_percentage": 80},
    {"skill": "Docker", "demand_percentage": 60},
    {"skill": "SQL", "demand_percentage": 50},
    {"skill": "Git", "demand_percentage": 40},
]
WEB_RESOURCE = {"title": "Docker Docs", "url": "https://docs.docker.com/", "language": "en", "kind": "docs"}


class FakeClient:
    """Возвращает заранее заданные ответы по имени задачи."""

    def __init__(self, project_hours: int = 30, steps: list[RoadmapStepLLM] | None = None):
        self.web_calls: list[list[str]] = []
        self._project_hours = project_hours
        self._steps = steps if steps is not None else [
            RoadmapStepLLM(title="Docker", description="Собери образ", skills_covered=["Docker"],
                           hours_to_learn=12, resource_ids=[]),
            RoadmapStepLLM(title="Git", description="Веди репозиторий", skills_covered=["Git"],
                           hours_to_learn=6, resource_ids=["bogus-id"]),
        ]

    async def generate(self, *, task, system, user, schema, model=None):
        if task == "analysis":
            return SyllabusAnalysisLLM(
                summary="ok", syllabus_topics=["Python", "SQL"],
                matched_topics=["программирование на Python", "язык SQL"], outdated_topics=[],
                covered_skills=[
                    CoveredSkillLLM(skill="Python", evidence="программирование на Python, функции и модули"),
                    CoveredSkillLLM(skill="SQL", evidence="реляционные базы данных и язык SQL"),
                    CoveredSkillLLM(skill="Git", evidence="цитаты нет в силлабусе вообще"),  # галлюцинация
                ],
            )
        if task == "roadmap":
            return RoadmapPlanLLM(steps=self._steps, region_advice="Совет по региону")
        if task == "project":
            return BridgeProject(
                title="Сервис", description="d", architecture_idea="a", tech_stack=["Python"],
                tasks=["t1", "t2", "t3"], uses_syllabus_topics=["Python"], uses_blind_spots=["Docker", "Git"],
                estimated_hours=self._project_hours,
            )
        if task == "resume":
            return ResumeBulletsLLM(bullets=[ResumeBullet(
                original_topic="Лабораторная работа 1", hr_resume_bullet="Реализовал модули на Python",
                tools=["Python"], metric_hint="Добавь число модулей")])
        raise AssertionError(task)

    async def find_resources(self, skills, language):
        self.web_calls.append(list(skills))
        return [WEB_RESOURCE]


def run(coro):
    return asyncio.run(coro)


class EngineTests(unittest.TestCase):
    def test_full_pipeline(self):
        client = FakeClient()
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test"}):
            ai = run(generate_ai_insights(SYLLABUS, SKILLS, "local", target_role="backend", client=client))

        self.assertEqual(ai.language, "ru")
        # Git: LLM заявил покрытие без цитаты -> отброшено -> слепая зона
        self.assertEqual(sorted(ai.blind_spots), ["Docker", "Git"])
        # base = (80+50)/230 = 56.5 -> 57
        self.assertEqual(ai.base_match_score, 57)
        self.assertEqual(ai.projected_match_score, ai.base_match_score + sum(s.roi_boost for s in ai.roadmap))
        self.assertLessEqual(ai.projected_match_score, 96)
        self.assertEqual(ai.total_hours, sum(s.hours_to_learn for s in ai.roadmap))
        self.assertEqual({s.hours_to_learn for s in ai.roadmap}, {12, 6})
        # каталога БД нет -> ссылки пришли из веб-поиска для каждого шага
        self.assertEqual(len(client.web_calls), 2)
        for step in ai.roadmap:
            self.assertEqual([r.url for r in step.resources], [WEB_RESOURCE["url"]])
        self.assertEqual(ai.bridge_project.estimated_hours, 30)
        self.assertEqual(len(ai.resume_bullets), 1)

    def test_db_catalog_has_priority_over_web(self):
        rows = [{"id": "g1", "title": "Pro Git", "url": "https://git-scm.com/book", "language": "en",
                 "kind": "book", "keywords": ["Git"]}]
        client = FakeClient()
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test"}):
            ai = run(generate_ai_insights(SYLLABUS, SKILLS, "local", client=client, free_resources=rows))
        git_step = next(s for s in ai.roadmap if s.skills_covered == ["Git"])
        self.assertEqual(git_step.resources[0].url, "https://git-scm.com/book")
        self.assertEqual(client.web_calls, [["Docker"]])  # веб-поиск только там, где в БД пусто

    def test_no_usable_steps_is_error_not_fake_roadmap(self):
        bad = [RoadmapStepLLM(title="x", description="y", skills_covered=["NoSuchSkill"],
                              hours_to_learn=10, resource_ids=[])]
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test"}):
            with self.assertRaises(AIEngineError):
                run(generate_ai_insights(SYLLABUS, SKILLS, "local", client=FakeClient(steps=bad)))

    def test_project_hours_out_of_range_rejected(self):
        res = BridgeProject(title="t", description="d", architecture_idea="a", tech_stack=[],
                            tasks=["1", "2", "3"], uses_syllabus_topics=[], uses_blind_spots=[],
                            estimated_hours=0)
        self.assertIsNone(_finalize_project(res, [], []))

    def test_bad_roadmap_is_retried_with_feedback_and_fallback_model(self):
        class Flaky(FakeClient):
            def __init__(self):
                super().__init__()
                self.roadmap_calls = []

            async def generate(self, *, task, system, user, schema, model=None):
                if task == "roadmap":
                    self.roadmap_calls.append((user, model))
                    if len(self.roadmap_calls) == 1:  # первый ответ — мусорные навыки
                        return RoadmapPlanLLM(steps=[RoadmapStepLLM(
                            title="x", description="y", skills_covered=["Nonexistent"],
                            hours_to_learn=5, resource_ids=[])], region_advice="r")
                return await super().generate(task=task, system=system, user=user, schema=schema, model=model)

        client = Flaky()
        env = {"OPENAI_API_KEY": "test", "OPENAI_FALLBACK_MODEL": "backup-model"}
        with mock.patch.dict(os.environ, env):
            ai = run(generate_ai_insights(SYLLABUS, SKILLS, "local", client=client))
        self.assertEqual(len(client.roadmap_calls), 2)
        self.assertNotIn("REJECTED", client.roadmap_calls[0][0])
        self.assertIn("REJECTED", client.roadmap_calls[1][0])
        self.assertEqual(client.roadmap_calls[1][1], "backup-model")
        self.assertEqual(len(ai.roadmap), 2)

    def test_evidence_tolerates_case_endings(self):
        from app.services.ai.engine import _evidence_ok
        tokens = {"лабораторная", "работа", "базами", "данных", "sql"}
        self.assertTrue(_evidence_ok("лабораторной работы по данным sql", tokens))
        self.assertFalse(_evidence_ok("kubernetes helm charts", tokens))


class DocumentsAndElectivesTests(unittest.TestCase):
    def test_combine_documents_fair_share_and_headers(self):
        from app.services.ai.engine import combine_documents
        short, long_ = "Короткий силлабус по SQL", "Длинный силлабус по Python. " * 400
        out = combine_documents([("a.pdf", short), ("b.pdf", long_)], 1000)
        self.assertIn("### Документ 1: a.pdf\n" + short, out)   # короткий целиком
        self.assertIn("### Документ 2: b.pdf", out)
        self.assertIn("[...]", out)                              # длинный обрезан (начало + конец)
        self.assertLess(len(out), 1100)
        # один документ — без заголовков, как раньше
        self.assertEqual(combine_documents([("a.pdf", short)], 1000), short)
        self.assertEqual(combine_documents(short, 1000), short)

    def test_finalize_electives_keeps_only_real_groups(self):

        from app.services.ai.engine import _finalize_electives, _validate_electives
        from app.services.ai.roi import SkillIndex
        from app.services.ai.schemas import ElectiveGroupLLM, ElectivesLLM

        rup = "5 | КВ 1 | Контейнеризация приложений в Docker | 5\n5 | КВ 1 | Делопроизводство на 1С | 5\n"
        index = SkillIndex([SkillDemand(name="Docker", demand_percentage=70), SkillDemand(name="SQL", demand_percentage=50)])
        good = ElectiveGroupLLM(kind="choice", semester=" 5 ", group_name="КВ 1",
                                options=["Контейнеризация приложений в Docker", "Делопроизводство на 1С"],
                                recommended="контейнеризация приложений в docker", focus="", reason="Docker нужен",
                                market_skills=["docker", "Ansible"])
        invented = good.model_copy(update={"options": ["Квантовые вычисления", "Блокчейн"], "recommended": "Блокчейн"})
        one_left = good.model_copy(update={"options": ["Контейнеризация приложений в Docker", "Астрология"]})
        res = _finalize_electives(ElectivesLLM(groups=[good, invented, one_left, good]), rup, index)
        self.assertEqual(len(res), 1)  # выдуманная, «один реальный вариант» и дубль — отброшены
        g = res[0]
        self.assertEqual((g.semester, g.recommended), ("5", "Контейнеризация приложений в Docker"))
        self.assertEqual([(s.name, s.demand_percentage) for s in g.market_skills], [("Docker", 70)])
        self.assertEqual(_finalize_electives(RuntimeError("boom"), rup, index), [])
        with self.assertRaises(ValueError):
            _validate_electives(ElectivesLLM(groups=[good.model_copy(update={"recommended": "Что-то третье"})]))

    def test_mandatory_disciplines_are_not_elective_options(self):
        # таблица РУП: два семестра в одной строке, слот «Дисциплина по выбору 3» без вариантов
        from app.services.ai.engine import _finalize_electives
        from app.services.ai.roi import SkillIndex
        from app.services.ai.schemas import ElectiveGroupLLM, ElectivesLLM
        rup = "\n".join([
            "ВК | CSCI1218 | Машинное обучение 2 | БД | 5 | ВК | CSCI1220 | Компьютерное зрение | ПД | 5",
            "ВК | CSE345 | Обработка естественного языка | БД | 5 | КВ | Дисциплина по выбору 3 | БД | 5",
            "Всего | 30",
        ] + ["ВК | X | Прочая дисциплина | 5"] * 15 + ["ВК | Y | Компьютерное зрение для роботов | 5"])
        fake = ElectiveGroupLLM(kind="choice", semester="6", group_name="Дисциплина по выбору 3",
                                options=["Обработка естественного языка", "Компьютерное зрение", "Машинное обучение 2"],
                                recommended="Обработка естественного языка", focus="", reason="r", market_skills=[])
        index = SkillIndex([SkillDemand(name="Python", demand_percentage=50)])
        self.assertEqual(_finalize_electives(ElectivesLLM(groups=[fake]), rup, index), [])

    def test_slots_need_document_label_and_open_gaps(self):

        from app.services.ai.engine import _finalize_electives, _focus_slots_on_gaps, _validate_electives
        from app.services.ai.roi import SkillIndex
        from app.services.ai.schemas import ElectiveGroupLLM, ElectivesLLM

        rup = "5 | КВ | Дисциплина по выбору 1 | 5\n6 | КВ | Дисциплина по выбору 2 | 5\n"
        sk = {n: SkillDemand(name=n, demand_percentage=p) for n, p in (("Docker", 70), ("SQL", 50), ("Git", 40))}
        index = SkillIndex(list(sk.values()))

        def slot(name, skills):
            return ElectiveGroupLLM(kind="slot", semester="5", group_name=name, options=[], recommended="",
                                    focus="MLOps", reason="r", market_skills=skills)
        res = ElectivesLLM(groups=[slot("Дисциплина по выбору 1", ["Git", "Docker", "Unknown"]),
                                   slot("Дисциплина по выбору 2", ["Docker", "SQL"]),
                                   slot("Элективный модуль 99", ["Git"]),   # нет в документе
                                   slot("Дисциплина по выбору 1", ["Git"])])  # дубль
        _validate_electives(res)  # слоту recommended не нужен
        out = _finalize_electives(res, rup, index)
        self.assertEqual([e.group_name for e in out], ["Дисциплина по выбору 1", "Дисциплина по выбору 2"])
        self.assertEqual([s.name for s in out[0].market_skills], ["Docker", "Git"])  # по спросу, Unknown выброшен
        # SQL уже покрыт; Docker занят первым слотом -> второй слот без навыков отбрасывается
        focused = _focus_slots_on_gaps(out, {"sql": sk["SQL"]})
        self.assertEqual([(e.group_name, [s.name for s in e.market_skills]) for e in focused],
                         [("Дисциплина по выбору 1", ["Docker", "Git"])])

    def test_curriculum_pipeline_calls_electives_only_for_curriculum(self):
        from app.services.ai.schemas import ElectivesLLM

        class Client(FakeClient):
            tasks: list[str] = []

            async def generate(self, *, task, system, user, schema, model=None):
                self.tasks.append(task)
                if task == "electives":
                    return ElectivesLLM(groups=[])
                return await super().generate(task=task, system=system, user=user, schema=schema, model=model)

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "k"}):
            c = Client()
            ai = run(generate_ai_insights(SYLLABUS, SKILLS, "local", client=c, document_type="curriculum"))
            self.assertIn("electives", c.tasks)
            self.assertEqual((ai.document_type, ai.electives), ("curriculum", []))
            c2 = Client()
            c2.tasks = []
            run(generate_ai_insights(SYLLABUS, SKILLS, "local", client=c2))
            self.assertNotIn("electives", c2.tasks)
            with self.assertRaises(ValueError):
                run(generate_ai_insights(SYLLABUS, SKILLS, "local", client=c2, document_type="diploma"))


class CurriculumRowsTests(unittest.TestCase):
    RUP = "\n".join([
        "ВК | CSE345 | Обработка естественного языка | БД | 5 | КВ | Дисциплина по выбору 3 | БД | 5",
        "UC | CSCI1217 | Machine Learning 1 | S | 6",
        "5 | КВ1 | Разработка серверных приложений на Spring Boot | 5",
        "КВ 2: Контейнеризация и Docker / Мультимедийные технологии",
        "3 | DB201 | Базы данных и SQL | 6",
    ])

    def test_component_marks(self):
        from app.services.ai.engine import _Rows
        rows = _Rows(self.RUP)
        self.assertTrue(rows.only_mandatory("Обработка естественного языка"))
        self.assertTrue(rows.only_mandatory("Machine Learning 1"))
        self.assertTrue(rows.only_elective("Разработка серверных приложений на Spring Boot"))
        self.assertTrue(rows.only_elective("Контейнеризация и Docker"))
        # без пометок — ни то ни другое (не трогаем)
        self.assertFalse(rows.only_elective("Базы данных и SQL"))
        self.assertFalse(rows.only_mandatory("Базы данных и SQL"))
        self.assertFalse(rows.only_elective("Квантовые вычисления"))

    def test_multi_cell_values_and_discipline_names(self):
        from app.services.ai.engine import _Rows
        rows = _Rows(self.RUP + "\nВК | CSCI1221 | Проектирование систем искусственного интеллекта | ПД | 5"
                     "\nОК | MAT1245 | Математический анализ 1 | БД | 5\nКВ | Алгоритмы на графах | 5")
        self.assertTrue(rows.only_mandatory("CSCI1221 | Проектирование систем искусственного интеллекта"))
        self.assertTrue(rows.mandatory_discipline_named("Математический анализ"))
        self.assertTrue(rows.mandatory_discipline_named("Machine Learning"))   # «Machine Learning 1»
        self.assertFalse(rows.mandatory_discipline_named("Алгоритмы на графах"))  # строка «по выбору»
        self.assertFalse(rows.mandatory_discipline_named("SQL"))                # короткое имя не проверяем
        self.assertFalse(rows.mandatory_discipline_named("Базы данных"))         # «Базы данных и SQL» — не то же

    def test_semester_from_table_headers(self):
        from app.services.ai.engine import _Rows
        rows = _Rows("\n".join([
            "3 | 5 семестр | 6 семестр",
            "КВ | Дисциплина по выбору 1 | ООД | 5 | 3 | Экзамен | ОК | HUM1102 | Философия | ООД | 5",
            "ВК | CSE345 | Обработка естественного языка | БД | 5 | 3 | Экзамен | КВ | Дисциплина по выбору 3 | БД | 5",
            "4 | 7th semester",
            "EC | Elective discipline 6 | S | 5 | 3 | Exam",
            "5 | КВ1 | Spring Boot | 5",
        ]))
        self.assertEqual(rows.semester_of("Дисциплина по выбору 1"), "5")
        self.assertEqual(rows.semester_of("Дисциплина по выбору 3"), "6")
        self.assertEqual(rows.semester_of("Elective discipline 6"), "7")
        self.assertIsNone(rows.semester_of("Дисциплина по выбору 10"))
        self.assertIsNone(_Rows("5 | КВ1 | Spring Boot | 5").semester_of("КВ1"))  # заголовка нет — решает модель

    def test_slot_text_is_built_from_market_data(self):
        from app.services.ai.engine import _Rows, _ground_elective
        from app.services.ai.schemas import ElectiveRecommendation
        e = ElectiveRecommendation(kind="slot", semester="3", group_name="Дисциплина по выбору 1", options=[],
                                   recommended="", focus="управление проектами", reason="что-то общее",
                                   market_skills=[SkillDemand(name="PyTorch", demand_percentage=45.5)])
        g = _ground_elective(e, _Rows("3 | 5 семестр | 6 семестр\nКВ | Дисциплина по выбору 1 | 5"), "ru")
        self.assertEqual(g.semester, "5")
        self.assertEqual(g.focus, "Электив, где есть: PyTorch")
        self.assertTrue(g.reason.startswith("PyTorch нужен в 46% вакансий"))

    def test_invented_percentages_dropped_from_resume(self):
        from app.services.ai.engine import _finalize_bullets
        res = ResumeBulletsLLM(bullets=[
            ResumeBullet(original_topic="ML 1", hr_resume_bullet="Разработал(а) модель, достигнув точности 85%",
                         tools=["Python"], metric_hint=""),
            ResumeBullet(original_topic="Практика", hr_resume_bullet="Покрыл(а) тестами 30% кода сервиса",
                         tools=[], metric_hint=""),
            ResumeBullet(original_topic="БД", hr_resume_bullet="Спроектировал(а) схему БД на 5 таблиц",
                         tools=["SQL"], metric_hint=""),
        ])
        out = _finalize_bullets(res, "Практика: покрытие тестами не менее 30 % кода")
        self.assertEqual([b.original_topic for b in out], ["Практика", "БД"])


class TranslatedSheetsTests(unittest.TestCase):
    def test_keeps_answer_language_and_extra_sheets(self):
        from app.services.ai.engine import drop_translated_sheets
        ru = "=== Лист: РУП ===\n" + "ВК | Базы данных и проектирование информационных систем | 5\n" * 20
        kk = "=== Лист: ЖОЖ ===\n" + "ЖК | Деректер қоры және ақпараттық жүйелерді жобалау | 5\n" * 20
        en = "=== Лист: WC ===\n" + "UC | Databases and information systems design course | 5\n" * 20
        catalog = "=== Лист: Elective catalog ===\n" + "EC | Big Data processing with Apache Spark | 5\n" * 4
        out = drop_translated_sheets(en + ru + kk + catalog, "ru")
        self.assertIn("=== Лист: РУП ===", out)
        self.assertNotIn("=== Лист: ЖОЖ ===", out)
        self.assertNotIn("=== Лист: WC ===", out)
        self.assertIn("Elective catalog", out)  # не перевод (другой размер) — остаётся
        self.assertEqual(drop_translated_sheets(ru, "ru"), ru)  # один лист — без изменений
        self.assertEqual(drop_translated_sheets(en + kk, "ru"), en + kk)  # нет листа на языке ответа


class LanguageTests(unittest.TestCase):
    RU = "Рабочий учебный план: машинное обучение, базы данных и анализ данных на Python.\n"
    KK = "Жұмыс оқу жоспары: машиналық оқыту, деректер қоры және Python тілінде деректерді талдау.\n"
    EN = "Working curriculum: machine learning, databases and data analysis with Python.\n"

    def test_single_language(self):
        from app.services.ai.language import detect_language
        self.assertEqual(detect_language(self.RU * 5), "ru")
        self.assertEqual(detect_language(self.KK * 5), "kk")
        self.assertEqual(detect_language(self.EN * 5), "en")
        self.assertEqual(detect_language(self.RU * 5 + "from flask import Flask, jsonify\n"), "ru")

    def test_multilingual_curriculum_prefers_majority_then_russian(self):
        from app.services.ai.language import detect_language
        self.assertEqual(detect_language((self.EN + self.RU + self.KK) * 5), "ru")  # три листа одного РУП
        self.assertEqual(detect_language(self.KK * 9 + self.RU), "kk")               # явное большинство
        self.assertEqual(detect_language(self.EN * 9 + self.KK * 2), "en")


class RoiTests(unittest.TestCase):
    def test_zero_hours_step_skipped_and_no_hardcoded_fallback(self):
        skills = [SkillDemand(name="Docker", demand_percentage=60)]
        with self.assertRaises(ValueError):
            compute_roi(skills, [], [RawStep("t", "d", ["Docker"], 0)])

    def test_boosts_sum_within_cap(self):
        skills = [SkillDemand(name=n, demand_percentage=p) for n, p in (("A", 70), ("B", 30), ("C", 20))]
        res = compute_roi(skills, [skills[0]], [RawStep("t", "d", ["B"], 5), RawStep("u", "d", ["C"], 7)], cap=96)
        self.assertLessEqual(res.projected_match_score, 96)
        self.assertEqual(res.projected_match_score, res.base_match_score + sum(s.roi_boost for s in res.steps))


class ConfigAndLinkTests(unittest.TestCase):
    def test_no_key_raises_config_error_not_mock(self):
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "", "LLM_PROVIDER": "openai"}):
            with self.assertRaises(AIConfigError):
                get_client()

    def test_unknown_provider_rejected(self):
        with mock.patch.dict(os.environ, {"LLM_PROVIDER": "mock", "OPENAI_API_KEY": "k"}):
            with self.assertRaises(AIConfigError):
                require_configured(get_settings())

    def test_only_cited_ignores_utm_and_www(self):
        self.assertEqual(normalize_url("https://www.Example.com/a/?utm_source=openai"), "example.com/a")
        kept = only_cited(["https://example.com/a", "https://fake.dev/x"], ["https://www.example.com/a?utm_source=openai"])
        self.assertEqual(kept, ["https://example.com/a"])


class LinkCheckTests(unittest.TestCase):
    def test_status_rules(self):
        for ok in (200, 301, 403, 429):
            self.assertTrue(status_ok(ok), ok)
        for bad in (404, 410, 500, 503):
            self.assertFalse(status_ok(bad), bad)

    def test_verify_urls_with_mock_transport(self):
        import httpx

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response({"/ok": 200, "/blocked": 403, "/gone": 404}[request.url.path])

        urls = ["https://a.dev/ok", "https://a.dev/blocked", "https://a.dev/gone", "http://a.dev/ok"]
        res = asyncio.run(verify_urls(urls, 3, transport=httpx.MockTransport(handler)))
        self.assertEqual(res, {urls[0]: True, urls[1]: True, urls[2]: False, urls[3]: False})

    def test_cited_urls_include_search_sources(self):
        from types import SimpleNamespace as NS
        from app.services.ai.llm import _cited_urls
        resp = NS(output=[
            NS(type="web_search_call", action=NS(sources=[NS(url="https://docs.docker.com/get-started/"), NS(url=None)])),
            NS(type="message", content=[NS(annotations=[NS(type="url_citation", url="https://git-scm.com/book/ru/v2")])]),
        ])
        self.assertEqual(_cited_urls(resp), ["https://docs.docker.com/get-started/", "https://git-scm.com/book/ru/v2"])

    def test_host_level_match(self):
        kept = only_cited_hosts(["https://docs.docker.com/get-started/", "https://evil.dev/x"],
                                ["https://docs.docker.com/?utm_source=openai"])
        self.assertEqual(kept, ["https://docs.docker.com/get-started/"])


if __name__ == "__main__":
    unittest.main()
