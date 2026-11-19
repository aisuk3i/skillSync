"""Strict Pydantic v2 schemas for all 6 SkillSync AI features."""

from typing import Literal, Optional
from pydantic import BaseModel, Field


class SyllabusXRay(BaseModel):
    """Фича 1: «Рентген силлабуса» — аудит академической программы против рынка."""

    matched_topics: list[str] = Field(
        ...,
        description="Актуальные темы и технологии из силлабуса, которые реально востребованы работодателями.",
    )
    outdated_topics: list[str] = Field(
        ...,
        description="Устаревшие подходы, фреймворки или академические темы с низким спросом на рынке.",
    )
    blind_spots: list[str] = Field(
        ...,
        description="Критические навыки, инструменты и практики, которых нет в силлабусе, но они обязательны в вакансиях.",
    )


class FreeResource(BaseModel):
    """Бесплатный образовательный ресурс для закрытия пробела (Фича 5: фокус на бесплатные курсы)."""

    title: str = Field(..., description="Название курса, документа или практикума.")
    platform: str = Field(
        ...,
        description="Платформа размещения (например: Skills.enbek.kz, Stepik, YouTube, официальная документация).",
    )
    url: str = Field(..., description="Прямая ссылка на бесплатный ресурс.")
    language: str = Field(..., description="Язык обучения (Русский / Қазақша / English).")


class RoadmapStep(BaseModel):
    """Фича 2: Калькулятор ROI — конкретный шаг дообучения с оценкой прироста шансов."""

    step_number: int = Field(..., ge=1, description="Порядковый номер шага в роадмапе.")
    skill_name: str = Field(..., description="Название осваиваемого навыка или технологии.")
    why_needed: str = Field(
        ...,
        description="Обоснование важности навыка на основе анализа реальных вакансий.",
    )
    hours_required: int = Field(
        ...,
        ge=1,
        description="Оценка трудозатрат в часах на освоение до уровня Junior/Trainee.",
    )
    roi_boost: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="Прогнозируемый прирост процента соответствия рынку (в процентных пунктах) после закрытия шага.",
    )
    free_resources: list[FreeResource] = Field(
        default_factory=list,
        description="Подборка строго бесплатных ресурсов для прохождения этого шага.",
    )


class SkillDemand(BaseModel):
    """Частотность навыка в выборке вакансий рынка."""

    skill: str = Field(..., description="Название технологии или навыка.")
    demand_percentage: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="Доля вакансий (в %), в которых требуется данный навык.",
    )


class LiveVacancy(BaseModel):
    """Реальная релевантная вакансия из базы данных рынка труда."""

    title: str = Field(..., description="Название позиции.")
    company: str = Field(..., description="Название компании-работодателя.")
    city: str = Field(..., description="Город или формат работы (Алматы, Астана, Удалённо).")
    salary_range_kzt: str = Field(..., description="Зарплатная вилка в тенге (KZT).")
    url: str = Field(..., description="Живая ссылка на вакансию (hh.kz / карьерный портал).")


class MarketPulse(BaseModel):
    """Фича 3: «Пульс рынка» — реальная аналитика из SQL-базы вакансий."""

    target_role: str = Field(..., description="Целевая IT-роль (backend, frontend, data_analyst).")
    region_mode: Literal["local", "remote"] = Field(
        ...,
        description="Режим регионального фильтра: local (рынок РК) или remote (удалёнка).",
    )
    total_vacancies: int = Field(
        ...,
        ge=0,
        description="Общее количество активных вакансий по выбранной роли и региону.",
    )
    average_salary_kzt: int = Field(
        ...,
        ge=0,
        description="Средняя предлагаемая зарплата по рынку в тенге (KZT).",
    )
    top_skills: list[SkillDemand] = Field(
        ...,
        description="Топ востребованных навыков с процентом упоминания в вакансиях.",
    )
    live_vacancies: list[LiveVacancy] = Field(
        ...,
        description="Подборка актуальных живых вакансий со ссылками на hh.kz.",
    )
    data_source: str = Field(
        default="sql_database",
        description="Источник рыночных данных (всегда sql_database).",
    )


class BridgeProject(BaseModel):
    """Фича 4: Генератор «Пет-проекта под вакансию» на стыке университетской базы и стека рынка."""

    project_title: str = Field(..., description="Название пет-проекта для портфолио и GitHub.")
    concept_summary: str = Field(
        ...,
        description="Краткая концепция продукта, объединяющая академическую базу силлабуса и требования вакансий.",
    )
    bridged_academic_skills: list[str] = Field(
        ...,
        description="Навыки из силлабуса, которые лежат в основе архитектуры проекта.",
    )
    new_market_skills: list[str] = Field(
        ...,
        description="Новые рыночные технологии из blind_spots, внедряемые в проект.",
    )
    tech_stack: list[str] = Field(..., description="Полный рекомендуемый стек технологий.")
    technical_specification: list[str] = Field(
        ...,
        description="Пошаговое техническое задание (MVP-фичи и архитектурные требования).",
    )
    estimated_hours: int = Field(
        ...,
        ge=1,
        description="Ориентировочное время реализации MVP в часах.",
    )


class ResumeBullet(BaseModel):
    """Фича 6: «Переводчик академического опыта в резюме» по формуле Google XYZ."""

    academic_activity: str = Field(
        ...,
        description="Исходная лабораторная работа, курсовая или тема из силлабуса.",
    )
    xyz_bullet: str = Field(
        ...,
        description="Готовая формулировка для резюме по формуле: Достиг [X], измеренного через [Y], за счёт [Z].",
    )
    highlighted_keywords: list[str] = Field(
        ...,
        description="Ключевые ATS-слова для автоматического скрининга резюме.",
    )


class AnalyzeResponse(BaseModel):
    """Единый контракт ответа API, объединяющий все 6 фич SkillSync AI."""

    target_role: str = Field(..., description="Выбранная целевая роль.")
    region_mode: Literal["local", "remote"] = Field(
        ...,
        description="Выбранный режим региона (local / remote) — Фича 5.",
    )
    base_match_score: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="Текущий процент соответствия силлабуса требованиям рынка (Фича 2).",
    )
    potential_match_score: float = Field(
        ...,
        ge=0.0,
        le=100.0,
        description="Потенциальный процент соответствия после прохождения роадмапа (Фича 2).",
    )
    total_roadmap_hours: int = Field(
        ...,
        ge=0,
        description="Суммарное количество часов на закрытие всех пробелов (Фича 2).",
    )
    syllabus_xray: SyllabusXRay = Field(
        ...,
        description="Фича 1: Рентген силлабуса.",
    )
    roi_roadmap: list[RoadmapStep] = Field(
        ...,
        description="Фича 2 и 5: Персонализированный ROI-роадмап с бесплатными курсами.",
    )
    market_pulse: MarketPulse = Field(
        ...,
        description="Фича 3: Пульс рынка труда из БД вакансий.",
    )
    bridge_project: Optional[BridgeProject] = Field(
        default=None,
        description="Фича 4: ТЗ пет-проекта. null — если LLM не смог сгенерировать валидный проект (остальные фичи при этом готовы).",
    )
    resume_bullets: list[ResumeBullet] = Field(
        ...,
        description="Фича 6: Перевод академического опыта в резюме по формуле XYZ.",
    )
