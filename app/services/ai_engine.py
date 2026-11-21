"""Адаптер: AI Engine (пакет app/services/ai) -> контракт AnalyzeResponse из app/schemas.py.

main.py вызывает generate_ai_analysis(...) и получает готовый AnalyzeResponse
(ИИ-часть + market_pulse из БД). Подставных ответов нет: если LLM не смог сгенерировать
пет-проект, bridge_project=null (остальные фичи отдаются), критичные фичи при сбое -> AIEngineError.
"""
from __future__ import annotations

import logging
from typing import Optional, Sequence, Union
from urllib.parse import urlparse

from app.database.db_repository import fetch_ai_skills, fetch_free_resources
from app.schemas import (
    AnalyzeResponse,
    BridgeProject,
    ElectiveRecommendation,
    FreeResource,
    MarketPulse,
    ResumeBullet,
    RoadmapStep,
    SkillDemand,
    SyllabusXRay,
)
from app.services.ai import AIConfigError, AIEngineError, generate_ai_insights  # noqa: F401  (реэкспорт для main.py)
from app.services.ai.schemas import AIResponseSchema

logger = logging.getLogger("skillsync.ai")

_LANG_NAMES = {"ru": "Русский", "kk": "Қазақша", "en": "English"}


def _platform(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return (host[4:] if host.startswith("www.") else host) or "web"


def _to_analyze_response(
    ai: AIResponseSchema, market_pulse: MarketPulse, target_role: str, region_mode: str,
    documents: Sequence[str] = (),
) -> AnalyzeResponse:
    bp = ai.bridge_project
    if bp is None:
        logger.warning("Пет-проект (фича 4) не сгенерирован LLM — bridge_project=null, остальные фичи отданы")

    roadmap = [
        RoadmapStep(
            step_number=i,
            skill_name=", ".join(st.skills_covered),
            why_needed=st.description,
            hours_required=max(1, st.hours_to_learn),
            roi_boost=float(st.roi_boost),
            free_resources=[
                FreeResource(
                    title=r.title,
                    platform=_platform(r.url),
                    url=r.url,
                    language=_LANG_NAMES.get(r.language, r.language),
                )
                for r in st.resources
            ],
        )
        for i, st in enumerate(ai.roadmap, 1)
    ]

    bridge = None if bp is None else BridgeProject(
        project_title=bp.title,
        concept_summary=f"{bp.description} {bp.architecture_idea}".strip(),
        bridged_academic_skills=bp.uses_syllabus_topics,
        new_market_skills=bp.uses_blind_spots,
        tech_stack=bp.tech_stack,
        technical_specification=bp.tasks,
        estimated_hours=bp.estimated_hours,
    )

    return AnalyzeResponse(
        target_role=target_role,
        document_type=ai.document_type,
        documents=list(documents),
        language=ai.language,
        summary=ai.summary,
        region_mode=region_mode,  # type: ignore[arg-type]
        base_match_score=float(ai.base_match_score),
        potential_match_score=float(ai.projected_match_score),
        total_roadmap_hours=ai.total_hours,
        syllabus_xray=SyllabusXRay(
            matched_topics=ai.matched_topics,
            outdated_topics=ai.outdated_topics,
            blind_spots=ai.blind_spots,
        ),
        roi_roadmap=roadmap,
        market_pulse=market_pulse,
        region_advice=ai.region_advice,
        bridge_project=bridge,
        resume_bullets=[
            ResumeBullet(
                academic_activity=b.original_topic,
                xyz_bullet=b.hr_resume_bullet,
                highlighted_keywords=b.tools,
            )
            for b in ai.resume_bullets
        ],
        elective_recommendations=[
            ElectiveRecommendation(
                kind=e.kind,
                semester=e.semester,
                group_name=e.group_name,
                options=e.options,
                recommended=e.recommended,
                focus=e.focus,
                reason=e.reason,
                market_skills=[SkillDemand(skill=s.name, demand_percentage=s.demand_percentage)
                               for s in e.market_skills],
            )
            for e in ai.electives
        ],
    )


async def generate_ai_analysis(
    documents: Union[str, Sequence[tuple[str, str]]],
    market_pulse: MarketPulse,
    target_role: str,
    region_mode: str,
    document_type: str = "syllabus",
    language: Optional[str] = None,
) -> AnalyzeResponse:
    """Фичи 1, 2, 4, 5, 6 (+ элективы для РУП) — через AI Engine; фича 3 (market_pulse) — из БД как есть.

    documents — текст или [(имя файла, текст), ...].

    Роль и навыки берутся из данных БД: role_key — это роль, которую реально
    нашёл репозиторий (market_pulse.target_role), а не сырой ввод пользователя."""
    role_key = market_pulse.target_role
    # топ-20 навыков для сравнения с силлабусом; ошибка БД не маскируется подменой данных
    skill_models = await fetch_ai_skills(role_key, region_mode)
    free_resources = await fetch_free_resources()

    # SkillDemand из app/schemas использует поле `skill` — движок понимает этот алиас.
    skills = [s.model_dump() for s in skill_models]
    ai = await generate_ai_insights(
        documents,
        skills,
        region_mode,
        target_role=role_key.replace("_", " "),
        free_resources=free_resources,
        document_type=document_type,
        language=language,
    )
    names = [] if isinstance(documents, str) else [name for name, _ in documents]
    return _to_analyze_response(ai, market_pulse, role_key, region_mode, names)
