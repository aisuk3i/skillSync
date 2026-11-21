"""Схемы данных AI-движка.

Две группы:
  1. *LLM-схемы (суффикс LLM) — то, что модель возвращает через Structured Outputs.
     Намеренно простые: без default-значений и Optional — так их принимает OpenAI (strict json_schema).
     Любой ответ LLM валидируется этими схемами (extra="forbid").
  2. Публичный контракт движка: AIResponseSchema (то, что возвращает generate_ai_insights).
     Финальный ответ API (AnalyzeResponse) собирает адаптер app/services/ai_engine.py
     из AIResponseSchema + MarketPulse (app/schemas.py).
"""
from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

RegionMode = Literal["local", "remote"]
DocumentType = Literal["syllabus", "curriculum"]  # силлабус(ы) | рабочий учебный план
Lang = Literal["ru", "kk", "en"]
ResourceKind = Literal["course", "video", "docs", "book", "tutorial", "practice"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------- #
# Вход от data-инженера
# --------------------------------------------------------------------------- #
class SkillDemand(BaseModel):
    """Навык из БД: demand_percentage — в скольких % вакансий он встречается."""

    model_config = ConfigDict(extra="ignore")

    name: str
    demand_percentage: float = Field(ge=0, le=100)

    @model_validator(mode="before")
    @classmethod
    def _aliases(cls, v: Any) -> Any:
        """Терпимость к разным именам полей в SQL-слое."""
        if isinstance(v, dict):
            v = dict(v)
            if "name" not in v:
                for k in ("skill", "skill_name", "title"):
                    if k in v:
                        v["name"] = v[k]
                        break
            if "demand_percentage" not in v:
                for k in ("percentage", "demand", "share", "percent"):
                    if k in v:
                        v["demand_percentage"] = v[k]
                        break
        return v


# --------------------------------------------------------------------------- #
# LLM-схемы (Structured Outputs)
# --------------------------------------------------------------------------- #
class CoveredSkillLLM(_Strict):
    skill: str          # точное имя навыка из списка рынка
    evidence: str       # дословная цитата из силлабуса (<= 15 слов)


class SyllabusAnalysisLLM(_Strict):  # Блок 1 — Фича №1
    summary: str
    syllabus_topics: list[str]
    matched_topics: list[str]
    outdated_topics: list[str]
    covered_skills: list[CoveredSkillLLM]


class RoadmapStepLLM(_Strict):  # Блок 2 + Блок 5 — Фичи №2, №5
    title: str
    description: str
    skills_covered: list[str]
    hours_to_learn: int
    resource_ids: list[str]


class RoadmapPlanLLM(_Strict):
    steps: list[RoadmapStepLLM]
    region_advice: str


class BridgeProject(_Strict):  # Блок 4 — Фича №4 (используется и как LLM-схема, и как публичная)
    title: str
    description: str
    architecture_idea: str
    tech_stack: list[str]
    tasks: list[str]
    uses_syllabus_topics: list[str]
    uses_blind_spots: list[str]
    estimated_hours: int  # оценка LLM: часы на MVP одним студентом


class ResumeBullet(_Strict):  # Блок 6 — Фича №6
    original_topic: str
    hr_resume_bullet: str
    tools: list[str]
    metric_hint: str


class ResumeBulletsLLM(_Strict):
    bullets: list[ResumeBullet]


ElectiveKind = Literal["choice", "slot"]  # choice — варианты перечислены в РУП; slot — только «Дисциплина по выбору N»


class ElectiveGroupLLM(_Strict):  # Блок 7 — элективы (только РУП)
    kind: ElectiveKind
    semester: str            # как в документе: "5", "3 курс"; "" — не указан
    group_name: str          # "КВ 3", "Дисциплина по выбору 3" ... — дословно из РУП
    options: list[str]       # choice: альтернативные дисциплины — дословно из РУП; slot: []
    recommended: str         # choice: одна из options; slot: ""
    focus: str               # slot: какое направление искать в каталоге элективов; choice: ""
    reason: str
    market_skills: list[str]  # точные имена навыков рынка (choice — даёт recommended; slot — стоит закрыть)


class ElectivesLLM(_Strict):
    groups: list[ElectiveGroupLLM]


class WebResourceLLM(_Strict):  # веб-поиск бесплатных материалов по навыку
    skill: str
    title: str
    url: str
    language: Lang
    kind: ResourceKind
    is_free: bool


class WebResourcesLLM(_Strict):
    resources: list[WebResourceLLM]


# --------------------------------------------------------------------------- #
# Публичный контракт
# --------------------------------------------------------------------------- #
class Resource(BaseModel):
    title: str
    url: str
    language: str
    kind: str
    is_free: bool = True


class RoadmapStep(BaseModel):
    id: str
    title: str
    description: str
    skills_covered: list[str]
    hours_to_learn: int
    roi_boost: int  # в процентных пунктах; фронтенд просто суммирует отмеченные
    resources: list[Resource]


class ElectiveRecommendation(BaseModel):
    """Совет по элективу РУП: choice — какой из перечисленных вариантов выбрать;
    slot — в РУП только «Дисциплина по выбору N»: какое направление искать и какие навыки рынка закрыть."""

    kind: ElectiveKind = "choice"
    semester: str
    group_name: str
    options: list[str]
    recommended: str
    focus: str = ""
    reason: str
    market_skills: list[SkillDemand]  # спрос — из вакансий hh в БД, не от LLM


class AIResponseSchema(BaseModel):
    """Фичи №1, №2, №4, №5, №6 + советы по элективам (режим РУП)."""

    language: Lang
    document_type: DocumentType = "syllabus"
    summary: str
    # Фича №1
    matched_topics: list[str]
    outdated_topics: list[str]
    blind_spots: list[str]
    # Фича №2
    base_match_score: int
    projected_match_score: int
    total_hours: int
    roadmap: list[RoadmapStep]
    # Фича №4
    bridge_project: Optional[BridgeProject] = None
    # Фича №5
    region_mode: RegionMode
    region_advice: str
    # Фича №6
    resume_bullets: list[ResumeBullet] = Field(default_factory=list)
    # Элективы (только document_type="curriculum")
    electives: list[ElectiveRecommendation] = Field(default_factory=list)
