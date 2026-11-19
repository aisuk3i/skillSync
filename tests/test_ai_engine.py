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

    def test_host_level_match(self):
        kept = only_cited_hosts(["https://docs.docker.com/get-started/", "https://evil.dev/x"],
                                ["https://docs.docker.com/?utm_source=openai"])
        self.assertEqual(kept, ["https://docs.docker.com/get-started/"])


if __name__ == "__main__":
    unittest.main()
