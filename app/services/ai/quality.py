"""Автопроверки качества ответа AI-движка (язык, платные ресурсы, лимиты ROI, ссылки).

Пока нигде не вызывается: заготовка для будущих eval-прогонов на реальных силлабусах."""
from __future__ import annotations

import re
from typing import Iterable, Optional

from .language import detect_language
from .roi import norm

PAID_RE = re.compile(r"(?<!бес)платн|\bbootcamp|\bsubscription|\bпремиум|\bақылы|\bтөлемді", re.IGNORECASE)


def quality_report(resp, skills: Iterable, expected_lang: Optional[str] = None,
                   cap: int = 98, allowed_urls: Optional[set[str]] = None) -> list[str]:
    """Возвращает список проблем; пустой список = всё хорошо."""
    issues: list[str] = []
    skills = list(skills)
    skill_keys = {norm(s.name) for s in skills}

    if expected_lang and resp.language != expected_lang:
        issues.append(f"language={resp.language}, ожидался {expected_lang}")

    # Фича №2: математика ROI
    boosts = [s.roi_boost for s in resp.roadmap]
    total = resp.base_match_score + sum(boosts)
    if not (0 <= resp.base_match_score <= 100):
        issues.append(f"base_match_score вне 0..100: {resp.base_match_score}")
    if total > cap:
        issues.append(f"base + sum(roi_boost) = {total} > {cap}")
    if total != resp.projected_match_score:
        issues.append(f"projected_match_score={resp.projected_match_score} != base+sum={total}")
    if any(b < 0 for b in boosts):
        issues.append("отрицательный roi_boost")
    if any(s.hours_to_learn <= 0 for s in resp.roadmap):
        issues.append("hours_to_learn <= 0")
    if resp.total_hours != sum(s.hours_to_learn for s in resp.roadmap):
        issues.append("total_hours не равен сумме часов шагов")
    in_steps = [norm(k) for s in resp.roadmap for k in s.skills_covered]
    if len(in_steps) != len(set(in_steps)):
        issues.append("навык встречается в нескольких шагах роадмапа")
    if any(k not in skill_keys for k in in_steps):
        issues.append("в роадмапе есть навык не из БД")
    if resp.blind_spots and not resp.roadmap:
        issues.append("есть blind_spots, но роадмап пуст")

    # Фича №1
    if any(norm(b) not in skill_keys for b in resp.blind_spots):
        issues.append("blind_spots содержит навык не из БД")

    # Фича №4
    bp = resp.bridge_project
    if bp is None:
        issues.append("bridge_project отсутствует")
    else:
        stack = {norm(x) for x in bp.tech_stack}
        missing = [b for b in bp.uses_blind_spots if norm(b) not in stack]
        if missing:
            issues.append(f"в tech_stack нет слепых зон: {missing}")
        if len(bp.tasks) < 3:
            issues.append("в ТЗ меньше 3 задач")

    # Фича №5: только бесплатное, только из каталога
    texts = [resp.region_advice, resp.summary] + [s.description for s in resp.roadmap]
    if bp:
        texts += [bp.description, bp.architecture_idea] + bp.tasks
    for tx in texts:
        if PAID_RE.search(tx or ""):
            issues.append(f"упоминание платного: {tx[:60]!r}")
    for s in resp.roadmap:
        for r in s.resources:
            if allowed_urls is not None and r.url not in allowed_urls:
                issues.append(f"ресурс не из каталога: {r.url}")
            if not r.url.startswith("https://"):
                issues.append(f"небезопасный URL: {r.url}")

    # Фича №6
    if not resp.resume_bullets:
        issues.append("resume_bullets пуст")
    for b in resp.resume_bullets:
        if len(b.hr_resume_bullet.split()) > 45:
            issues.append(f"слишком длинный пункт резюме: {b.hr_resume_bullet[:40]!r}")

    # язык текста ответа (мягкая проверка, только для длинного связного текста)
    if expected_lang and len(resp.region_advice) > 60:
        got = detect_language(resp.region_advice)
        if got != expected_lang:
            issues.append(f"region_advice на языке {got}, ожидался {expected_lang}")
    return issues
