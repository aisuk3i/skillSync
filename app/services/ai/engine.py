"""generate_ai_insights — главная функция Backend 1.

Пайплайн (2 стадии, внутри стадий вызовы идут параллельно):

  Стадия 1:  [Блок 1: рентген]  ||  [Блок 6: резюме XYZ]
                       |
  Постобработка: проверка цитат-доказательств -> covered / blind_spots
                 (РУП: навык, подтверждённый только строкой «по выбору» (КВ/ТК/EC), ещё не изучен -> blind spot)
                       |
  Стадия 2:  [Блок 2+5: роадмап + регион]  ||  [Блок 4: пет-проект]  ||  [Блок 7: элективы — только РУП]
                       |
  Детерминированный ROI (roi.py) + сборка AIResponseSchema

Критичные фичи (№1, №2, №5) при сбое поднимают AIEngineError.
Фича №4 при сбое возвращается как None (адаптер превращает это в ошибку), №6 и элективы — пустой список.
Подставных/шаблонных ответов нет.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any, Callable, Iterable, Optional, Sequence, Union

from .config import Settings, get_settings
from .errors import AIEngineError
from .i18n import t
from .language import detect_language
from .llm import LLMClient, get_client
from .prompts import block_1, block_2_5, block_4, block_6, block_7
from .resources import ResourceCatalog
from .roi import RawStep, SkillIndex, compute_roi, norm
from .schemas import (
    AIResponseSchema,
    BridgeProject,
    ElectiveRecommendation,
    ElectivesLLM,
    Resource,
    ResumeBullet,
    ResumeBulletsLLM,
    RoadmapPlanLLM,
    RoadmapStep,
    SkillDemand,
    SyllabusAnalysisLLM,
)

log = logging.getLogger("ai_engine")

MAX_SKILLS = 25
MAX_BLIND_SPOTS_IN_RESPONSE = 10
MAX_RESUME_BULLETS = 6
MAX_ELECTIVE_GROUPS = 12
MAX_SLOT_SKILLS = 3  # слот «Дисциплина по выбору N» нацеливаем на 1–3 навыка, остальные — другим слотам
DOCUMENT_TYPES = ("syllabus", "curriculum")

# Документы на вход: одна строка текста или [(имя файла, текст), ...]
Documents = Union[str, Sequence[tuple[str, str]]]


MIN_PROJECT_HOURS = 1
MAX_PROJECT_HOURS = 300


# --------------------------------------------------------------------------- #
# Подготовка входа
# --------------------------------------------------------------------------- #
def prepare_syllabus(text: str, max_chars: int) -> str:
    """Схлопывает пробелы; слишком длинный текст режет, оставляя начало и конец."""
    text = re.sub(r"[ \t\u00a0]+", " ", text or "")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if len(text) <= max_chars:
        return text
    head = int(max_chars * 0.7)
    tail = max_chars - head
    return text[:head] + "\n[...]\n" + text[-tail:]


def combine_documents(docs: Documents, max_chars: int) -> str:
    """Несколько документов -> один текст в бюджете max_chars.

    Каждому документу — честная доля бюджета (короткий отдаёт неиспользованное остальным),
    длинный режется prepare_syllabus (начало + конец). При >1 документе — заголовки «### Документ N: имя»."""
    if isinstance(docs, str):
        return prepare_syllabus(docs, max_chars)
    items = [(name, prepare_syllabus(text, 10 ** 9)) for name, text in docs]
    items = [(n, t) for n, t in items if t]
    if not items:
        return ""
    if len(items) == 1:
        return prepare_syllabus(items[0][1], max_chars)
    headers = [f"### Документ {i}: {name}" for i, (name, _) in enumerate(items, 1)]
    left = max(0, max_chars - sum(len(h) + 3 for h in headers))
    share: dict[int, int] = {}
    pending = len(items)
    for i in sorted(range(len(items)), key=lambda k: len(items[k][1])):
        share[i] = min(len(items[i][1]), left // pending)
        left -= share[i]
        pending -= 1
    return "\n\n".join(f"{h}\n{prepare_syllabus(t, share[i])}" for i, (h, (_, t)) in enumerate(zip(headers, items)))


_SHEET_SPLIT = re.compile(r"(?m)^(?==== Лист: )")


def drop_translated_sheets(text: str, lang: str) -> str:
    """Книга Excel, где одни и те же таблицы продублированы на нескольких языках (листы-переводы:
    одинаковое число строк ±10%, длина ±30%) -> оставляем листы на языке ответа. Другие листы
    (например, каталог элективов) не трогаем. Подходящего листа нет — текст как есть."""
    parts = _SHEET_SPLIT.split(text)
    sheets = [p for p in parts if p.startswith("=== Лист: ")]
    if len(sheets) < 2:
        return text
    langs = [detect_language(p) for p in sheets]
    keep_ref = [p for p, lg in zip(sheets, langs) if lg == lang]
    if not keep_ref or len(set(langs)) < 2:
        return text

    def translation_of_kept(p: str) -> bool:
        n, size = len(p.splitlines()), len(p)
        return any(abs(n - len(k.splitlines())) <= 0.1 * len(k.splitlines()) and abs(size - len(k)) <= 0.3 * len(k)
                   for k in keep_ref)

    out = [p for p in parts if not p.startswith("=== Лист: ")]  # текст до первого листа
    dropped = 0
    for p, lg in zip(sheets, langs):
        if lg == lang or not translation_of_kept(p):
            out.append(p)
        else:
            dropped += 1
    if dropped:
        log.info("dropped %d translated sheet(s), kept language=%s", dropped, lang)
    return "".join(out)


def coerce_skills(raw: Iterable[Any]) -> list[SkillDemand]:
    """Принимает SkillDemand / dict / объект с атрибутами. Дубликаты убирает,
    сортирует по спросу, обрезает до MAX_SKILLS."""
    seen: dict[str, SkillDemand] = {}
    for item in raw or []:
        if isinstance(item, SkillDemand):
            sd = item
        elif isinstance(item, dict):
            sd = SkillDemand.model_validate(item)
        else:
            sd = SkillDemand.model_validate(
                {k: getattr(item, k) for k in ("name", "skill", "skill_name", "demand_percentage",
                                                "percentage", "demand") if hasattr(item, k)}
            )
        key = norm(sd.name)
        if key and (key not in seen or sd.demand_percentage > seen[key].demand_percentage):
            seen[key] = sd
    out = sorted(seen.values(), key=lambda s: s.demand_percentage, reverse=True)
    return out[:MAX_SKILLS]


def _evidence_ok(evidence: str, text_tokens: set[str]) -> bool:
    """Цитата считается подтверждённой, если >= 80% её слов есть в силлабусе.

    Слова сравниваются по основе (первые 4 буквы), чтобы падежные окончания в русском/казахском
    («базы данных» / «базами данных») не приводили к ложному отбрасыванию навыка."""
    toks = re.findall(r"\w+", evidence.lower())
    if not toks:
        return False
    stems = {tk[:4] for tk in text_tokens if len(tk) >= 4}
    hit = sum(1 for tk in toks if tk in text_tokens or (len(tk) >= 4 and tk[:4] in stems))
    return hit / len(toks) >= 0.8


# --------------------------------------------------------------------------- #
# Вызов LLM с таймаутом, ретраями и проверкой смысла ответа
# --------------------------------------------------------------------------- #
async def _call(client: LLMClient, settings: Settings, task: str, prompts: tuple[str, str], schema,
                validate: Optional[Callable[[Any], None]] = None):
    """Вызов LLM. `validate(res)` бросает ValueError, если ответ формально валиден, но непригоден
    (например, шаги роадмапа не из списка навыков): тогда запрос повторяется с описанием ошибки.
    Начиная со 2-й попытки используется OPENAI_FALLBACK_MODEL (если задана)."""
    system, user = prompts
    last: Exception | None = None
    feedback = ""
    for attempt in range(1, settings.max_retries + 1):
        t0 = time.perf_counter()
        model = settings.openai_fallback_model if attempt > 1 and settings.openai_fallback_model else None
        try:
            res = await asyncio.wait_for(
                client.generate(task=task, system=system, user=user + feedback, schema=schema, model=model),
                timeout=settings.timeout_s,
            )
            if validate is not None:
                validate(res)
            log.info("ai task=%s ok attempt=%d %.2fs", task, attempt, time.perf_counter() - t0)
            return res
        except Exception as e:  # noqa: BLE001 — сетевые/валидационные/квотные ошибки провайдеров
            last = e
            log.warning("ai task=%s failed attempt=%d/%d after %.2fs: %r",
                        task, attempt, settings.max_retries, time.perf_counter() - t0, e)
            if isinstance(e, ValueError):
                feedback = (f"\n\nYOUR PREVIOUS ANSWER WAS REJECTED: {e}. "
                            "Fix exactly this problem and follow all rules above.")
            if attempt < settings.max_retries:
                await asyncio.sleep(min(1.5 * attempt, 4.0))
    raise AIEngineError(f"LLM task '{task}' failed after {settings.max_retries} attempts: {last!r}") from last


def _validate_analysis(res: SyllabusAnalysisLLM) -> None:
    if not res.summary.strip():
        raise ValueError("summary is empty")


def _make_roadmap_validator(blind: list[SkillDemand], index: SkillIndex) -> Callable[[RoadmapPlanLLM], None]:
    allowed = [s.name for s in blind]

    def validate(res: RoadmapPlanLLM) -> None:
        usable = 0
        for st in res.steps:
            if st.hours_to_learn <= 0:
                continue
            if any(index.resolve(n) and norm(index.resolve(n).name) in {norm(a) for a in allowed}
                   for n in st.skills_covered):
                usable += 1
        if usable == 0:
            raise ValueError("no step has hours_to_learn >= 1 and skills_covered copied EXACTLY from BLIND SPOTS: "
                             + ", ".join(allowed[:10]))

    return validate


def _validate_electives(res: ElectivesLLM) -> None:
    for g in res.groups:
        if g.kind == "choice" and norm(g.recommended) not in {norm(o) for o in g.options}:
            raise ValueError(f"group {g.group_name!r}: recommended must be copied EXACTLY from its options")


def _validate_project(res: BridgeProject) -> None:
    if not res.title.strip():
        raise ValueError("title is empty")
    if len([x for x in res.tasks if x and x.strip()]) < 3:
        raise ValueError("tasks must contain at least 3 non-empty items")
    if not (MIN_PROJECT_HOURS <= res.estimated_hours <= MAX_PROJECT_HOURS):
        raise ValueError(f"estimated_hours must be a realistic integer between {MIN_PROJECT_HOURS} and {MAX_PROJECT_HOURS}")


# --------------------------------------------------------------------------- #
# Главная функция
# --------------------------------------------------------------------------- #
async def generate_ai_insights(
    syllabus_text: Documents,
    top_skills: Iterable[Any],
    region_mode: str,
    *,
    target_role: Optional[str] = None,
    city: Optional[str] = None,
    free_resources: Optional[Iterable[Any]] = None,
    language: Optional[str] = None,
    client: Optional[LLMClient] = None,
    document_type: str = "syllabus",
) -> AIResponseSchema:
    """Фичи №1, №2, №4, №5, №6 + советы по элективам (для РУП).

    syllabus_text  — текст документа или [(имя файла, текст), ...] (после app/services/documents.py)
    document_type  — "syllabus" (1..N силлабусов) | "curriculum" (рабочий учебный план)
    top_skills     — топ навыков роли из БД (demand_percentage = % вакансий)
    region_mode    — "local" | "remote"
    free_resources — (опц.) строки таблицы free_resources из БД; если по навыку шага ресурса нет —
                     ссылки ищет веб-поиск (проверенные URL)
    language       — (опц.) принудительный язык ответа; по умолчанию = язык силлабуса
    """
    settings = get_settings()
    if region_mode not in ("local", "remote"):
        raise ValueError(f"region_mode must be 'local' or 'remote', got {region_mode!r}")
    if document_type not in DOCUMENT_TYPES:
        raise ValueError(f"document_type must be one of {DOCUMENT_TYPES}, got {document_type!r}")
    curriculum = document_type == "curriculum"
    skills = coerce_skills(top_skills)
    if not skills:
        raise ValueError("top_skills is empty: нечего сравнивать с силлабусом")
    text = combine_documents(syllabus_text, settings.max_curriculum_chars if curriculum else settings.max_syllabus_chars)
    if not text:
        raise ValueError("syllabus_text is empty")

    lang = language if language in ("ru", "kk", "en") else detect_language(text)
    text = drop_translated_sheets(text, lang)  # РУП с листами ru/kk/en: модели — только лист на языке ответа
    role = (target_role or "the target role").strip()
    catalog = ResourceCatalog.from_external(free_resources or [])
    client = client or get_client(settings)  # AIConfigError (нет ключа) — это AIEngineError
    index = SkillIndex(skills)
    t_start = time.perf_counter()

    # ---------------- Стадия 1: анализ || резюме ----------------------------- #
    analysis_res, resume_res = await asyncio.gather(
        _call(client, settings, "analysis", block_1(lang, role, skills, text, document_type), SyllabusAnalysisLLM,
              _validate_analysis),
        _call(client, settings, "resume", block_6(lang, text, document_type), ResumeBulletsLLM),
        return_exceptions=True,
    )
    if isinstance(analysis_res, BaseException):
        raise analysis_res if isinstance(analysis_res, AIEngineError) else AIEngineError(str(analysis_res))
    analysis: SyllabusAnalysisLLM = analysis_res

    text_tokens = set(re.findall(r"\w+", text.lower()))
    rows = _Rows(text)
    elective_option = rows.only_elective if curriculum else (lambda _v: False)

    # Подтверждаем covered_skills цитатами из документа (защита от галлюцинаций).
    # РУП: элективы ещё не выбраны — навык, доказанный только дисциплиной по выбору, не считается изученным.
    covered: dict[str, SkillDemand] = {}
    for cs in analysis.covered_skills:
        sk = index.resolve(cs.skill)
        if not (sk and _evidence_ok(cs.evidence, text_tokens)):
            log.info("covered_skill dropped (no evidence): %r / %r", cs.skill, cs.evidence)
        elif elective_option(cs.evidence):
            log.info("covered_skill dropped (only an elective option): %r / %r", cs.skill, cs.evidence)
        else:
            covered[norm(sk.name)] = sk
    if curriculum:
        # навык, совпадающий с названием обязательной дисциплины РУП («Математический анализ 1»), уже изучается
        for sk in skills:
            if norm(sk.name) not in covered and rows.mandatory_discipline_named(sk.name):
                log.info("covered_skill added (mandatory discipline of the same name): %r", sk.name)
                covered[norm(sk.name)] = sk
    covered_list = list(covered.values())
    blind = [s for s in skills if norm(s.name) not in covered]  # уже по убыванию спроса
    blind3 = blind[:3] if blind else skills[:3]
    matched = [m for m in _dedupe(analysis.matched_topics) if not elective_option(m)][:12]

    # ---------------- Стадия 2: роадмап+регион || пет-проект --------------- #
    roadmap_coro = (
        _call(client, settings, "roadmap",
              block_2_5(lang, role, region_mode, city, covered_list, blind,
                        catalog.for_prompt([s.name for s in blind], lang)),
              RoadmapPlanLLM, _make_roadmap_validator(blind, index))
        if blind else _noop()
    )
    electives_coro = (
        _call(client, settings, "electives", block_7(lang, role, skills, blind, text), ElectivesLLM,
              _validate_electives)
        if curriculum else _noop()
    )
    plan_res, project_res, electives_res = await asyncio.gather(
        roadmap_coro,
        _call(client, settings, "project", block_4(lang, role, matched, blind3), BridgeProject, _validate_project),
        electives_coro,
        return_exceptions=True,
    )
    electives = [_ground_elective(e, rows, lang)
                 for e in _focus_slots_on_gaps(_finalize_electives(electives_res, text, index, rows), covered)] \
        if curriculum else []
    if isinstance(plan_res, BaseException):
        raise plan_res if isinstance(plan_res, AIEngineError) else AIEngineError(str(plan_res))

    # ---------------- ROI (детерминированно) ------------------------------- #
    raw_steps: list[RawStep] = []
    region_advice = t(lang, "region_full")
    if plan_res is not None:
        region_advice = plan_res.region_advice.strip() or region_advice
        raw_steps = [
            RawStep(title=s.title.strip(), description=s.description.strip(),
                    skills_covered=list(s.skills_covered), hours_to_learn=int(s.hours_to_learn or 0),
                    resource_ids=list(s.resource_ids))
            for s in plan_res.steps
        ]
    try:
        roi = compute_roi(
            skills, covered_list, raw_steps,
            cap=settings.roi_cap, base_min=settings.roi_base_min, base_max=settings.roi_base_max,
        )
    except ValueError as e:
        raise AIEngineError(str(e)) from e

    # Ресурсы: БД-каталог, а если по навыкам шага там пусто — веб-поиск с проверкой ссылок
    step_names = [[s.name for s in st.skills] for st in roi.steps]
    resources_per_step = await asyncio.gather(*(
        _step_resources(client, catalog, lang, names, st.resource_ids)
        for st, names in zip(roi.steps, step_names)
    ))
    roadmap: list[RoadmapStep] = [
        RoadmapStep(
            id=f"step_{i}", title=st.title, description=st.description, skills_covered=names,
            hours_to_learn=st.hours_to_learn, roi_boost=st.roi_boost, resources=res,
        )
        for i, (st, names, res) in enumerate(zip(roi.steps, step_names, resources_per_step), 1)
    ]

    # ---------------- Пет-проект и резюме: проверка и мягкая деградация ---- #
    bridge = _finalize_project(project_res, blind3, matched)
    bullets = _finalize_bullets(resume_res, text)
    if curriculum:  # невыбранные элективы в резюме не пишем
        bullets = [b for b in bullets if not rows.only_elective(b.original_topic)]

    log.info("ai total=%.2fs lang=%s doc=%s covered=%d blind=%d steps=%d electives=%d base=%d projected=%d",
             time.perf_counter() - t_start, lang, document_type, len(covered_list), len(blind), len(roadmap),
             len(electives), roi.base_match_score, roi.projected_match_score)

    return AIResponseSchema(
        language=lang,
        document_type=document_type,  # type: ignore[arg-type]
        summary=analysis.summary.strip(),
        matched_topics=matched,
        outdated_topics=_dedupe(analysis.outdated_topics)[:5],
        blind_spots=[s.name for s in blind[:MAX_BLIND_SPOTS_IN_RESPONSE]],
        base_match_score=roi.base_match_score,
        projected_match_score=roi.projected_match_score,
        total_hours=roi.total_hours,
        roadmap=roadmap,
        bridge_project=bridge,
        region_mode=region_mode,
        region_advice=region_advice,
        resume_bullets=bullets,
        electives=electives,
    )


# --------------------------------------------------------------------------- #
# Помощники
# --------------------------------------------------------------------------- #
async def _noop():
    return None


async def _step_resources(client: LLMClient, catalog: ResourceCatalog, lang: str,
                          names: list[str], resource_ids: list[str]) -> list[Resource]:
    """Ресурсы шага: сначала БД-каталог, затем веб-поиск. Нет ссылок — шаг без ресурсов (честно)."""
    items = [x for x in (catalog.get(rid) for rid in resource_ids) if x] or catalog.search(names, lang, limit=2)
    if not items:
        try:
            items = await client.find_resources(names, lang)
        except Exception as e:  # noqa: BLE001 — явный сбой внешнего API: шаг остаётся без ссылок
            log.warning("web resource search failed for %s: %r", names, e)
            items = []
    seen: set[str] = set()
    out: list[Resource] = []
    for x in items:
        if x["url"] in seen:
            continue
        seen.add(x["url"])
        out.append(Resource(title=x["title"], url=x["url"], language=x["language"], kind=x["kind"]))
        if len(out) == 3:
            break
    return out


def _dedupe(items: Iterable[str]) -> list[str]:
    seen, out = set(), []
    for x in items or []:
        x = (x or "").strip()
        k = x.lower()
        if x and k not in seen:
            seen.add(k)
            out.append(x)
    return out


def _finalize_project(res, blind3: list[SkillDemand], matched: list[str]) -> Optional[BridgeProject]:
    """Деградация: сбой/мусор -> None. Гарантируем, что стек содержит 3 слепые зоны из БД."""
    if res is None or isinstance(res, BaseException):
        log.error("bridge project unavailable: %r", res)
        return None
    tasks = [x.strip() for x in res.tasks if x and x.strip()]
    if not res.title.strip() or len(tasks) < 3:
        log.error("bridge project rejected: empty title or <3 tasks")
        return None
    if not (MIN_PROJECT_HOURS <= res.estimated_hours <= MAX_PROJECT_HOURS):
        log.error("bridge project rejected: estimated_hours=%r out of range", res.estimated_hours)
        return None
    stack = _dedupe(res.tech_stack)
    have = {norm(x) for x in stack}
    for s in blind3:
        if norm(s.name) not in have:
            stack.append(s.name)
    return BridgeProject(
        title=res.title.strip(),
        description=res.description.strip(),
        architecture_idea=res.architecture_idea.strip(),
        tech_stack=stack,
        tasks=tasks[:8],
        uses_syllabus_topics=_dedupe(res.uses_syllabus_topics)[:5] or matched[:3],
        uses_blind_spots=[s.name for s in blind3],
        estimated_hours=res.estimated_hours,
    )


_PERCENT = re.compile(r"(\d+(?:[.,]\d+)?)\s*%")


def _finalize_bullets(res, source_text: str = "") -> list[ResumeBullet]:
    """Дубли и пункты с выдуманными процентами («точность 85%», которой нет в документе) отбрасываются."""
    if res is None or isinstance(res, BaseException):
        log.error("resume bullets unavailable: %r", res)
        return []
    known_percents = {p.replace(",", ".") for p in _PERCENT.findall(source_text)}
    out, seen = [], set()
    for b in res.bullets:
        text = b.hr_resume_bullet.strip()
        if not text or text.lower() in seen:
            continue
        invented = {p.replace(",", ".") for p in _PERCENT.findall(text)} - known_percents
        if invented:
            log.info("resume bullet dropped (invented %s%%): %r", ", ".join(sorted(invented)), text)
            continue
        seen.add(text.lower())
        out.append(ResumeBullet(original_topic=b.original_topic.strip(), hr_resume_bullet=text,
                                tools=_dedupe(b.tools), metric_hint=b.metric_hint.strip()))
        if len(out) == MAX_RESUME_BULLETS:
            break
    return out


# Пометки компонента в строках РУП Казахстана (ru / kk / en):
#   обязательные: ОК, ВК (вузовский), МК, ЖК, RC, UC;  по выбору: КВ, ТК, EC (+ номер: «КВ1», «КВ 3»)
_ELECTIVE_MARK = re.compile(r"^(кв|тк|ec)\d*$")
_ELECTIVE_PREFIX = re.compile(r"^(кв|тк|ec)\d+")          # «КВ 1: Django / Java EE» в одной ячейке
_ELECTIVE_WORDS = ("повыбору", "elective", "таңдау", "элективн")
_MANDATORY_MARKS = {"ок", "вк", "мк", "жк", "rc", "uc"}


_SEMESTER = re.compile(r"(\d{1,2})\s*(?:-?(?:й|ый|ой|th|st|nd|rd))?\s*(?:семестр|semester)", re.I)


class _Rows:
    """Строки документа как таблица («a | b | c»): по пометкам рядом с дисциплиной видно, обязательная она
    или по выбору. Нужна для РУП: модель путает обязательные курсы с вариантами элективов."""

    def __init__(self, text: str):
        self._lines = [ln for ln in text.splitlines() if ln.strip()]
        self._rows = [[norm(c) for c in ln.split("|")] for ln in self._lines]

    def semester_of(self, label: str) -> Optional[str]:
        """Семестр строки с меткой по ближайшему заголовку «N семестр» выше. Заголовок с двумя семестрами
        («3 | 5 семестр | 6 семестр») — левая половина строки первый семестр, правая — второй.
        Нет заголовка / метки — None (оставляем то, что сказала модель)."""
        q = norm(label or "")
        if not q:
            return None
        current: list[str] = []
        for ln, cells in zip(self._lines, self._rows):
            found = _SEMESTER.findall(ln)
            if found:
                current = found
                continue
            idx = next((i for i, c in enumerate(cells)
                        if c == q or (c.startswith(q) and not c[len(q):len(q) + 1].isdigit())), None)
            if idx is None or not current:
                continue
            return current[0] if len(current) == 1 else current[min(int(idx >= len(cells) / 2), len(current) - 1)]
        return None

    def _marks(self, value: str) -> list[Optional[str]]:
        """Пометки всех вхождений value. Значение из нескольких ячеек («CSCI1221 | Название») — по каждой ячейке."""
        parts = [p for p in (value or "").split("|") if norm(p)]
        if len(parts) > 1:
            return [m for p in parts for m in self._marks(p)]
        q = norm(value or "")
        out: list[Optional[str]] = []
        if not q:
            return out
        for cells in self._rows:
            i = next((k for k, c in enumerate(cells) if q in c), None)
            if i is None:
                continue
            mark = None
            if _ELECTIVE_PREFIX.match(cells[i]) or any(w in cells[i] for w in _ELECTIVE_WORDS):
                mark = "elective"
            for c in reversed(cells[max(0, i - 2):i]):  # компонент и код стоят перед названием
                if mark:
                    break
                if _ELECTIVE_MARK.match(c) or any(w in c for w in _ELECTIVE_WORDS):
                    mark = "elective"
                elif c in _MANDATORY_MARKS:
                    mark = "mandatory"
            out.append(mark)
        return out

    def only_elective(self, value: str) -> bool:
        marks = self._marks(value)
        return bool(marks) and all(m == "elective" for m in marks)

    def only_mandatory(self, value: str) -> bool:
        if len([p for p in (value or "").split("|") if norm(p)]) > 1:  # хоть одна ячейка — обязательная строка
            return any(self.only_mandatory(p) for p in value.split("|") if norm(p))
        marks = self._marks(value)
        return bool(marks) and all(m == "mandatory" for m in marks)

    def mandatory_discipline_named(self, skill: str, min_len: int = 6) -> bool:
        """Есть обязательная дисциплина с названием навыка (допускается номер: «Machine Learning 2»).
        Короткие имена (SQL, Go, R) не проверяем — слишком легко совпасть случайно."""
        q = norm(skill or "")
        if len(q) < min_len:
            return False
        for cells in self._rows:
            for i, c in enumerate(cells):
                if c == q or (c.startswith(q) and len(c) - len(q) <= 2 and c[len(q):].isdigit()):
                    before = cells[max(0, i - 2):i]
                    if any(b in _MANDATORY_MARKS for b in before):
                        return True
        return False


def _ground_elective(e: ElectiveRecommendation, rows: "_Rows", lang: str) -> ElectiveRecommendation:
    """Семестр — из заголовков таблицы РУП (модель путает год и семестр). Для слота текст строится из данных:
    навыки и их спрос из вакансий hh — так он всегда совпадает с назначенными навыками."""
    update: dict[str, Any] = {"semester": rows.semester_of(e.group_name) or e.semester}
    if e.kind == "slot" and e.market_skills:
        names = ", ".join(s.name for s in e.market_skills)
        demand = ", ".join(t(lang, "skill_demand", skill=s.name, pct=f"{s.demand_percentage:.0f}")
                           for s in e.market_skills)
        update["focus"] = t(lang, "slot_focus", skills=names)
        update["reason"] = t(lang, "slot_reason", demand=demand)
    return e.model_copy(update=update)


def _focus_slots_on_gaps(electives: list[ElectiveRecommendation],
                         covered: dict[str, SkillDemand]) -> list[ElectiveRecommendation]:
    """Слоты «Дисциплина по выбору N» нацеливаем только на непокрытые навыки, каждый навык — в одном слоте."""
    used: set[str] = set(covered)
    out: list[ElectiveRecommendation] = []
    for e in electives:
        if e.kind != "slot":
            out.append(e)
            continue
        gaps = [s for s in e.market_skills if norm(s.name) not in used][:MAX_SLOT_SKILLS]
        if not gaps:
            log.info("elective slot dropped (its skills are already covered or used): %r", e.group_name)
            continue
        used.update(norm(s.name) for s in gaps)
        out.append(e.model_copy(update={"market_skills": gaps}))
    return out


ELECTIVE_OPTION_WINDOW = 12  # вариант электива должен стоять в пределах N строк после метки группы


def _near_label(option: str, label: str, lines: list[str], window: int = ELECTIVE_OPTION_WINDOW) -> bool:
    """Вариант стоит рядом с меткой группы (та же строка или следующие `window` строк).

    Защита от «вариантов», которые на самом деле — обязательные дисциплины из других строк РУП.
    Метки нет в тексте (LLM её переформулировал) — проверку не применяем, остаётся проверка по тексту."""
    lk, ok = norm(label), norm(option)
    hits = [i for i, ln in enumerate(lines) if lk and lk in ln]
    if not hits:
        return True
    return any(ok in ln for i in hits for ln in lines[i:i + window + 1])


def _finalize_electives(res, text: str, index: SkillIndex, rows: Optional[_Rows] = None) -> list[ElectiveRecommendation]:
    """Только реальные группы выбора: варианты подтверждаются текстом РУП (и стоят рядом с меткой группы),
    рекомендованный — один из них, навыки — из БД рынка (спрос из вакансий, а не от LLM). Сбой LLM -> []."""
    text_tokens = set(re.findall(r"\w+", text.lower()))
    lines = [norm(ln) for ln in text.splitlines()]
    rows = rows or _Rows(text)
    if res is None or isinstance(res, BaseException):
        if res is not None:
            log.error("electives unavailable: %r", res)
        return []
    out: list[ElectiveRecommendation] = []
    seen: set[tuple[str, ...]] = set()
    for g in res.groups:
        skills: dict[str, SkillDemand] = {}
        for name in g.market_skills:
            sk = index.resolve(name)
            if sk:
                skills.setdefault(norm(sk.name), sk)
        ranked = sorted(skills.values(), key=lambda x: x.demand_percentage, reverse=True)
        if g.kind == "slot":
            # в РУП только «Дисциплина по выбору N»: слот должен реально быть в документе и вести к навыкам рынка
            key = ("slot", g.semester.strip(), norm(g.group_name))
            if not g.group_name.strip() or not _evidence_ok(g.group_name, text_tokens) or not ranked or key in seen:
                log.info("elective slot dropped (not in document / no market skills / duplicate): %r", g.group_name)
                continue
            seen.add(key)
            out.append(ElectiveRecommendation(
                kind="slot", semester=g.semester.strip(), group_name=g.group_name.strip(), options=[],
                recommended="", focus=g.focus.strip(), reason=g.reason.strip(), market_skills=ranked,
            ))
            if len(out) == MAX_ELECTIVE_GROUPS:
                break
            continue
        # вариант должен быть в тексте, стоять рядом с меткой группы и не быть обязательной дисциплиной (ОК/ВК/UC...)
        options = [o for o in _dedupe(g.options)
                   if _evidence_ok(o, text_tokens) and _near_label(o, g.group_name, lines)
                   and not rows.only_mandatory(o)]
        rec = next((o for o in options if norm(o) == norm(g.recommended)), None)
        if len(options) < 2 or rec is None:
            log.info("elective group dropped (options not in document / recommended not among them): %r", g.group_name)
            continue
        key = tuple(sorted(norm(o) for o in options))
        if key in seen:
            continue
        seen.add(key)
        out.append(ElectiveRecommendation(
            kind="choice",
            semester=g.semester.strip(),
            group_name=g.group_name.strip() or "Элективы",
            options=options,
            recommended=rec,
            reason=g.reason.strip(),
            market_skills=ranked,
        ))
        if len(out) == MAX_ELECTIVE_GROUPS:
            break
    return out
