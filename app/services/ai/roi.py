"""Калькулятор окупаемости времени (Фича №2).

Идея: LLM НЕ придумывает проценты. Он только решает:
  * какие навыки из топа рынка студент уже покрывает (с цитатой-доказательством),
  * как сгруппировать недостающие навыки в шаги роадмапа и сколько часов это займёт.
Все проценты считает этот модуль детерминированно из demand_percentage (SQL data-инженера):

  base_match_score = доля суммарного спроса, закрытая студентом (clamp base_min..base_max)
  gap              = cap - base_match_score                      (cap по умолчанию 96)
  roi_boost(шаг)   = gap * спрос_навыков_шага / спрос_всех_недостающих_навыков

Поэтому base + sum(roi_boost) <= cap ВСЕГДА, а проценты пропорциональны реальному
спросу рынка. Модуль не зависит от pydantic: принимает любые объекты с атрибутами
`name` и `demand_percentage`.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

MIN_STEP_HOURS = 2    # защитные границы оценки LLM, не подстановка значений
MAX_STEP_HOURS = 120


def norm(name: str) -> str:
    """'Node.js' -> 'nodejs', 'C++' -> 'c++', 'REST API' -> 'restapi'."""
    return re.sub(r"[^\w#+]+", "", name.lower())


class SkillIndex:
    """Сопоставление имён навыков из ответа LLM с каноническими именами из БД."""

    def __init__(self, skills: Sequence[Any]):
        self.skills = list(skills)
        self._by_norm = {norm(s.name): s for s in self.skills}

    def resolve(self, name: str):
        n = norm(name)
        if not n:
            return None
        if n in self._by_norm:
            return self._by_norm[n]
        close = difflib.get_close_matches(n, list(self._by_norm), n=1, cutoff=0.88)
        return self._by_norm[close[0]] if close else None


@dataclass
class RawStep:
    """Шаг роадмапа в том виде, как его предложил LLM."""

    title: str
    description: str
    skills_covered: list[str]
    hours_to_learn: int
    resource_ids: list[str] = field(default_factory=list)


@dataclass
class RoiStep:
    title: str
    description: str
    skills: list[Any]
    hours_to_learn: int
    roi_boost: int
    resource_ids: list[str]


@dataclass
class RoiResult:
    base_match_score: int
    projected_match_score: int
    total_hours: int
    steps: list[RoiStep]
    covered: list[Any]
    blind_spots: list[Any]  # недостающие навыки, по убыванию спроса


def _clamp(x: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, x))


def _largest_remainder(raw: list[float], target: int) -> list[int]:
    """Раскладывает raw на целые так, чтобы сумма была ровно target."""
    floors = [int(x) for x in raw]
    rem = target - sum(floors)
    order = sorted(range(len(raw)), key=lambda i: raw[i] - floors[i], reverse=True)
    for i in order[: max(0, rem)]:
        floors[i] += 1
    return floors


def compute_roi(
    skills: Sequence[Any],
    covered: Iterable[Any],
    raw_steps: Sequence[RawStep],
    *,
    cap: int = 96,
    base_min: int = 0,
    base_max: int = 100,
) -> RoiResult:
    """Raises ValueError, если есть недостающие навыки, но LLM не дал ни одного пригодного шага."""
    index = SkillIndex(skills)
    covered_keys = {norm(s.name) for s in covered}
    covered_list = [s for s in skills if norm(s.name) in covered_keys]
    uncovered = sorted(
        (s for s in skills if norm(s.name) not in covered_keys),
        key=lambda s: s.demand_percentage,
        reverse=True,
    )

    total_w = sum(max(0.0, s.demand_percentage) for s in skills)
    covered_w = sum(max(0.0, s.demand_percentage) for s in covered_list)
    unc_w = sum(max(0.0, s.demand_percentage) for s in uncovered)
    raw_base = round(100 * covered_w / total_w) if total_w > 0 else 0
    base = _clamp(raw_base, base_min, base_max)
    gap = max(0, cap - base) if uncovered else 0

    # 1. Привязываем навыки к шагам: каждый недостающий навык — максимум в одном шаге.
    claimed: set[str] = set()
    prepared: list[tuple[RawStep, list[Any]]] = []
    for st in raw_steps:
        if st.hours_to_learn <= 0:  # оценка времени обязательна, догадываться не будем
            continue
        picked = []
        for name in st.skills_covered:
            sk = index.resolve(name)
            if sk is None:
                continue
            k = norm(sk.name)
            if k in covered_keys or k in claimed:
                continue
            claimed.add(k)
            picked.append(sk)
        if picked:
            prepared.append((st, picked))

    # 2. Подставных шагов нет: без пригодного плана от LLM ошибка, а не выдуманный роадмап.
    if not prepared and uncovered:
        raise ValueError("LLM не вернул ни одного пригодного шага роадмапа (навыки из БД + часы > 0)")

    if not prepared or gap == 0 or unc_w <= 0:
        steps = [
            RoiStep(st.title, st.description, picked, _hours(st, picked), 0, st.resource_ids)
            for st, picked in prepared
        ]
        return RoiResult(base, base, sum(s.hours_to_learn for s in steps), steps,
                         covered_list, uncovered)

    # 3. Проценты: пропорционально спросу, целые числа, сумма <= gap.
    raw_boosts = [
        gap * sum(max(0.0, s.demand_percentage) for s in picked) / unc_w
        for _, picked in prepared
    ]
    target = min(round(sum(raw_boosts)), gap)
    boosts = _largest_remainder(raw_boosts, target)
    # у каждого шага минимум +1, если у него есть положительный вес (забираем у самого большого)
    for i, b in enumerate(boosts):
        if b == 0 and raw_boosts[i] > 0.05:
            j = max(range(len(boosts)), key=lambda k: boosts[k])
            if boosts[j] > 1:
                boosts[j] -= 1
                boosts[i] = 1

    steps = [
        RoiStep(st.title, st.description, picked, _hours(st, picked), b, st.resource_ids)
        for (st, picked), b in zip(prepared, boosts)
    ]
    # самые «окупаемые» шаги (boost / час) идут первыми
    steps.sort(key=lambda s: (s.roi_boost / s.hours_to_learn, s.roi_boost), reverse=True)
    projected = base + sum(s.roi_boost for s in steps)
    assert projected <= cap, (projected, cap)
    return RoiResult(base, projected, sum(s.hours_to_learn for s in steps), steps,
                     covered_list, uncovered)


def _hours(st: RawStep, _picked: list[Any] | None = None) -> int:
    return _clamp(int(st.hours_to_learn), MIN_STEP_HOURS, MAX_STEP_HOURS)
