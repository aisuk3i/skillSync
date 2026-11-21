"""Загрузка данных рынка труда в БД: общая логика для CLI (scripts/data_tool.py) и живого парсера hh.

  * import_vacancies       — upsert вакансий из строк формата vacancies.csv (ручной путь дата-инженера)
  * replace_source_snapshot — атомарная замена вакансий ОДНОГО источника для пары (роль, регион) (живой парсинг hh)
  * import_resources        — бесплатные материалы
  * import_professions      — каталог профессий (сфера -> профессия, параметры поиска hh)
  * refresh_aggregates      — пересчёт vacancy_skills_agg (вся БД или одна пара)

Невалидные строки не валят загрузку: попадают в Report.rejected с причиной.
"""
from __future__ import annotations

import csv
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from app.database.schema import REGION_MODES, RESOURCE_KINDS, RESOURCE_LANGS

SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
SOURCE_RE = re.compile(r"^[a-z0-9_]{2,40}$")
HH_ROLE_IDS_RE = re.compile(r"^\d+([,;|\s]+\d+)*$")
MIN_SALARY_KZT = 30_000        # меньше — почти наверняка ошибка (часовая ставка/другая валюта)
MAX_SALARY_KZT = 20_000_000    # больше — ошибка конвертации
MAX_SKILL_LEN = 60
MAX_SKILLS_PER_VACANCY = 60
TRUE = {"1", "true", "yes", "y", "да"}
FALSE = {"0", "false", "no", "n", "нет"}


@dataclass
class Report:
    name: str
    ok: int = 0
    rejected: list[tuple[int, str, dict[str, Any]]] = field(default_factory=list)  # (строка, причина, строка CSV)
    warnings: Counter = field(default_factory=Counter)

    def reject(self, line: int, reason: str, row: dict[str, Any]) -> None:
        self.rejected.append((line, reason, row))

    def print(self) -> None:
        print(f"[{self.name}] принято: {self.ok}, отклонено: {len(self.rejected)}")
        reasons = Counter(r for _, r, _ in self.rejected)
        for reason, n in reasons.most_common(10):
            print(f"    - {n} × {reason}")
        for warn, n in self.warnings.most_common():
            print(f"    ! {n} × {warn}")


# --------------------------------------------------------------------------- #
# Словари навыков
# --------------------------------------------------------------------------- #
def load_aliases(path: Optional[Path]) -> dict[str, str]:
    """CSV alias,canonical (с заголовком или без) -> {alias.lower(): canonical}. Нет файла — пустой словарь."""
    if not path or not Path(path).is_file():
        return {}
    out: dict[str, str] = {}
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if len(row) >= 2 and row[0].strip() and row[1].strip() and row[0].strip().lower() != "alias":
                out[row[0].strip().lower()] = row[1].strip()
    return out


def load_stoplist(path: Optional[Path]) -> set[str]:
    if not path or not Path(path).is_file():
        return set()
    return {ln.strip().lower() for ln in Path(path).read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.startswith("#")}


# --------------------------------------------------------------------------- #
# Нормализация и валидация
# --------------------------------------------------------------------------- #
def parse_published_at(value: str) -> str:
    """ISO 8601 (в т.ч. 'Z' и '+0600' как у hh.kz) -> 'YYYY-MM-DDTHH:MM:SS' в UTC."""
    v = value.strip().replace("Z", "+00:00")
    v = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", v)
    dt = datetime.fromisoformat(v)
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    if dt > datetime.utcnow().replace(microsecond=0) and (dt - datetime.utcnow()).days > 2:
        raise ValueError("published_at в будущем")
    return dt.replace(microsecond=0).isoformat()


def parse_bool(value: str, default: bool = True) -> bool:
    v = (value or "").strip().lower()
    if not v:
        return default
    if v in TRUE:
        return True
    if v in FALSE:
        return False
    raise ValueError(f"не булево значение: {value!r}")


def parse_salary(value: str) -> Optional[int]:
    v = re.sub(r"[\s ,]", "", value or "")
    if not v:
        return None
    return int(float(v))


def salary_fields(lo: Optional[int], hi: Optional[int]) -> tuple[Optional[int], str]:
    if lo and hi and lo > hi:
        lo, hi = hi, lo
    fmt = lambda n: f"{n:,}".replace(",", " ")  # noqa: E731
    if lo and hi:
        return (lo + hi) // 2, f"{fmt(lo)} – {fmt(hi)} ₸"
    if lo:
        return lo, f"от {fmt(lo)} ₸"
    if hi:
        return hi, f"до {fmt(hi)} ₸"
    return None, ""


def clean_skill(raw: str) -> str:
    s = re.sub(r"\s+", " ", raw.strip(" \t\r\n,;:•-–—")).strip().rstrip(".")
    if s.startswith(".") and not re.match(r"\.[A-Za-z]", s):  # ".NET" оставляем, ". Python" чистим
        s = s.lstrip(". ")
    return s


def split_skills(raw: str) -> list[str]:
    return [s for s in (clean_skill(x) for x in re.split(r"[;|\n]", raw or "")) if s]


# «Английский — B1 — Средний», «Русский — C2 — В совершенстве»: уровень языка, а не навык
_LANG_LEVEL_RE = re.compile(r"^[А-Яа-яЁёA-Za-z]+ — [ABC][12] — ")


def resolve_skills(raw_skills: list[str], aliases: dict[str, str], stop: set[str], canon: dict[str, str]) -> list[str]:
    """alias -> canonical, стоп-лист, единое написание, без дублей внутри вакансии."""
    out: list[str] = []
    seen: set[str] = set()
    for s in raw_skills:
        s = aliases.get(s.lower(), s)
        key = s.lower()
        if key in stop or len(s) > MAX_SKILL_LEN or len(s) < 2 or _LANG_LEVEL_RE.match(s):
            continue
        s = canon.get(key, s)
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out[:MAX_SKILLS_PER_VACANCY]


# --------------------------------------------------------------------------- #
# Вакансии
# --------------------------------------------------------------------------- #
@dataclass
class VacancyRow:
    id: str
    source: str
    external_id: str
    role: str
    region_mode: str
    title: str
    company: str
    city: str
    salary_kzt: Optional[int]
    salary_range_kzt: str
    url: str
    published_at: str
    is_active: bool
    skills: list[str]


def vacancy_id(source: str, role: str, region_mode: str, external_id: str) -> str:
    """Одна вакансия источника может относиться к нескольким профессиям (поиски hh пересекаются),
    поэтому роль и регион входят в ключ: снимки разных профессий не затирают друг друга."""
    return f"{source}:{role}:{region_mode}:{external_id}"


def parse_vacancy(row: dict[str, str], report: Report) -> VacancyRow:
    source = row.get("source", "").strip().lower()
    if not SOURCE_RE.match(source):
        raise ValueError("source: латиница/цифры/_, 2–40 символов (hh_kz, enbek_kz ...)")
    external_id = row.get("external_id", "").strip()
    if not external_id:
        raise ValueError("external_id пустой")
    role = row.get("role", "").strip().lower()
    if not SLUG_RE.match(role):
        raise ValueError("role: слаг в snake_case латиницей (backend, data_analyst ...)")
    region = row.get("region_mode", "").strip().lower()
    if region not in REGION_MODES:
        raise ValueError("region_mode: local или remote")
    title = row.get("title", "").strip()
    if not title:
        raise ValueError("title пустой")
    url = row.get("url", "").strip()
    if not url.startswith(("https://", "http://")):
        raise ValueError("url должен начинаться с https://")
    try:
        published = parse_published_at(row.get("published_at", ""))
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"published_at: {e}") from e
    try:
        active = parse_bool(row.get("is_active", ""), True)
    except ValueError as e:
        raise ValueError(f"is_active: {e}") from e

    lo = hi = None
    try:
        lo, hi = parse_salary(row.get("salary_from_kzt", "")), parse_salary(row.get("salary_to_kzt", ""))
    except ValueError:
        report.warnings["зарплата не число -> NULL"] += 1
    for name, v in (("lo", lo), ("hi", hi)):
        if v is not None and not (MIN_SALARY_KZT <= v <= MAX_SALARY_KZT):
            report.warnings[f"зарплата вне {MIN_SALARY_KZT}..{MAX_SALARY_KZT} KZT -> NULL (проверьте валюту)"] += 1
            if name == "lo":
                lo = None
            else:
                hi = None
    salary, salary_range = salary_fields(lo, hi)

    return VacancyRow(
        id=vacancy_id(source, role, region, external_id), source=source, external_id=external_id, role=role,
        region_mode=region, title=title[:300], company=row.get("company", "")[:200], city=row.get("city", "")[:100],
        salary_kzt=salary, salary_range_kzt=salary_range, url=url[:600], published_at=published,
        is_active=active, skills=split_skills(row.get("skills", "")),
    )


def _parse_rows(rows: list[dict[str, str]], report: Report) -> dict[str, VacancyRow]:
    parsed: dict[str, VacancyRow] = {}
    for i, row in enumerate(rows, start=2):  # строка 1 — заголовок
        try:
            v = parse_vacancy(row, report)
        except ValueError as e:
            report.reject(i, str(e), row)
            continue
        if v.id in parsed:
            report.warnings["дубликат (source, role, region_mode, external_id) — взята последняя"] += 1
        parsed[v.id] = v
    return parsed


async def _write_vacancies(conn: AsyncConnection, parsed: dict[str, VacancyRow],
                           aliases: dict[str, str], stop: set[str], report: Report) -> None:
    # единое написание навыка: самое частое среди вариантов
    forms: dict[str, Counter] = {}
    for v in parsed.values():
        for s in v.skills:
            s = aliases.get(s.lower(), s)
            forms.setdefault(s.lower(), Counter())[s] += 1
    canon = {k: c.most_common(1)[0][0] for k, c in forms.items()}

    for v in parsed.values():
        await conn.execute(text("DELETE FROM vacancy_skills WHERE vacancy_id = :id"), {"id": v.id})
        await conn.execute(text("DELETE FROM vacancies WHERE id = :id"), {"id": v.id})
        await conn.execute(
            text(
                """INSERT INTO vacancies (id, source, external_id, role, region_mode, title, company, city,
                       salary_kzt, salary_range_kzt, url, published_at, is_active)
                   VALUES (:id, :source, :external_id, :role, :region_mode, :title, :company, :city,
                       :salary_kzt, :salary_range_kzt, :url, :published_at, :is_active)"""
            ),
            {k: getattr(v, k) for k in (
                "id", "source", "external_id", "role", "region_mode", "title", "company", "city",
                "salary_kzt", "salary_range_kzt", "url", "published_at", "is_active")},
        )
        skills = resolve_skills(v.skills, aliases, stop, canon)
        if not skills:
            report.warnings["вакансия без навыков (не участвует в расчёте спроса)"] += 1
        for s in skills:
            await conn.execute(
                text("INSERT INTO vacancy_skills (vacancy_id, skill_name) VALUES (:id, :s)"),
                {"id": v.id, "s": s},
            )
        report.ok += 1


async def import_vacancies(
    engine: AsyncEngine,
    rows: list[dict[str, str]],
    aliases: Optional[dict[str, str]] = None,
    stop: Optional[set[str]] = None,
    sync_source: bool = False,
) -> Report:
    """Ручной путь: upsert вакансий из CSV. sync_source — вакансии источника, которых нет в файле, -> is_active=false."""
    aliases, stop = aliases or {}, stop or set()
    report = Report("vacancies")
    parsed = _parse_rows(rows, report)

    async with engine.begin() as conn:
        await _write_vacancies(conn, parsed, aliases, stop, report)
        if sync_source:
            for source in {v.source for v in parsed.values()}:
                ids = {v.id for v in parsed.values() if v.source == source}
                res = await conn.execute(
                    text("SELECT id FROM vacancies WHERE source = :s AND is_active = :a"), {"s": source, "a": True}
                )
                stale = [r[0] for r in res.all() if r[0] not in ids]
                for sid in stale:
                    await conn.execute(text("UPDATE vacancies SET is_active = :a WHERE id = :id"), {"a": False, "id": sid})
                if stale:
                    report.warnings[f"{source}: деактивировано вакансий, которых нет в свежем файле"] += len(stale)
    return report


async def replace_source_snapshot(
    engine: AsyncEngine,
    source: str,
    role: str,
    region_mode: str,
    rows: list[dict[str, str]],
    aliases: Optional[dict[str, str]] = None,
    stop: Optional[set[str]] = None,
    min_count: int = 3,
) -> Report:
    """Живой путь: в ОДНОЙ транзакции удаляет вакансии `source` для пары (role, region_mode), пишет свежие
    и пересчитывает агрегат пары. Данные других источников (ручная загрузка) не трогаются; БД не растёт."""
    aliases, stop = aliases or {}, stop or set()
    report = Report(f"{source}:{role}:{region_mode}")
    parsed = _parse_rows(rows, report)
    for vid, v in list(parsed.items()):
        if (v.source, v.role, v.region_mode) != (source, role, region_mode):
            report.reject(0, "строка не относится к обновляемому снимку", {"id": vid})
            del parsed[vid]
    if not parsed:  # старый снимок не стираем ради пустого/битого ответа источника
        raise ValueError(f"нет валидных вакансий для {source}/{role}/{region_mode} — снимок не заменён")

    scope = {"source": source, "role": role, "region_mode": region_mode}
    async with engine.begin() as conn:
        await conn.execute(
            text("""DELETE FROM vacancy_skills WHERE vacancy_id IN (
                        SELECT id FROM vacancies WHERE source = :source AND role = :role AND region_mode = :region_mode)"""),
            scope,
        )
        await conn.execute(
            text("DELETE FROM vacancies WHERE source = :source AND role = :role AND region_mode = :region_mode"),
            scope,
        )
        await _write_vacancies(conn, parsed, aliases, stop, report)
        await _refresh_aggregates(conn, min_count, role, region_mode)
    return report


# --------------------------------------------------------------------------- #
# Бесплатные ресурсы
# --------------------------------------------------------------------------- #
async def import_resources(engine: AsyncEngine, rows: list[dict[str, str]], check_links: bool = False,
                           link_timeout_s: float = 8.0) -> Report:
    report = Report("free_resources")
    valid: list[dict[str, str]] = []
    for i, row in enumerate(rows, start=2):
        url, title, skill = row.get("url", ""), row.get("title", ""), clean_skill(row.get("skill_name", ""))
        kind = (row.get("kind") or "course").lower()
        lang = (row.get("language") or "en").lower()
        try:
            is_free = parse_bool(row.get("is_free", ""), True)
        except ValueError as e:
            report.reject(i, f"is_free: {e}", row)
            continue
        if not url.startswith("https://"):
            report.reject(i, "url должен начинаться с https://", row)
        elif not title:
            report.reject(i, "title пустой", row)
        elif not skill:
            report.reject(i, "skill_name пустой", row)
        elif not is_free:
            report.reject(i, "ресурс не бесплатный (is_free=false) — не нужен", row)
        elif kind not in RESOURCE_KINDS:
            report.reject(i, f"kind должен быть из {RESOURCE_KINDS}", row)
        elif lang not in RESOURCE_LANGS:
            report.reject(i, f"language должен быть из {RESOURCE_LANGS}", row)
        else:
            rid = row.get("id", "").strip() or hashlib.md5(url.encode()).hexdigest()[:10]
            valid.append({"id": rid[:40], "skill_name": skill[:80], "title": title[:300], "url": url[:600],
                          "kind": kind, "language": lang})

    if check_links and valid:
        from app.services.ai.links import verify_urls

        alive = await verify_urls(sorted({r["url"] for r in valid}), link_timeout_s)
        dead = [r for r in valid if not alive.get(r["url"])]
        for r in dead:
            report.reject(0, "ссылка не открывается (HTTP-проверка)", r)
        valid = [r for r in valid if alive.get(r["url"])]

    async with engine.begin() as conn:
        for rid in {r["id"] for r in valid}:
            await conn.execute(text("DELETE FROM free_resources WHERE id = :id"), {"id": rid})
        for r in valid:
            await conn.execute(
                text(
                    """INSERT INTO free_resources (id, skill_name, title, url, kind, language, is_free)
                       VALUES (:id, :skill_name, :title, :url, :kind, :language, :is_free)"""
                ),
                {**r, "is_free": True},
            )
            report.ok += 1
    return report


# --------------------------------------------------------------------------- #
# Каталог профессий
# --------------------------------------------------------------------------- #
def split_hh_role_ids(raw: str) -> list[str]:
    return [x for x in re.split(r"[,;|\s]+", raw or "") if x]


async def import_professions(engine: AsyncEngine, rows: list[dict[str, str]]) -> Report:
    """Upsert каталога профессий по slug. Профессия без hh_role_ids и hh_query допустима (только ручные данные),
    но живой парсинг для неё невозможен — это пишется в предупреждения."""
    report = Report("professions")
    valid: dict[str, dict[str, Any]] = {}
    for i, row in enumerate(rows, start=2):
        slug = row.get("slug", "").strip().lower()
        sphere = row.get("sphere", "").strip()
        names = {k: row.get(k, "").strip() for k in ("name_ru", "name_kk", "name_en")}
        role_ids = row.get("hh_role_ids", "").strip()
        query = row.get("hh_query", "").strip()
        try:
            active = parse_bool(row.get("is_active", ""), True)
        except ValueError as e:
            report.reject(i, f"is_active: {e}", row)
            continue
        if not SLUG_RE.match(slug):
            report.reject(i, "slug: snake_case латиницей, 2–40 символов (backend, data_analyst ...)", row)
        elif not sphere:
            report.reject(i, "sphere пустая", row)
        elif not names["name_ru"]:
            report.reject(i, "name_ru пустое", row)
        elif role_ids and not HH_ROLE_IDS_RE.match(role_ids):
            report.reject(i, "hh_role_ids: числовые ID из GET /professional_roles через запятую", row)
        else:
            if not role_ids and not query:
                report.warnings["нет hh_role_ids и hh_query — живой парсинг невозможен, только ручные данные"] += 1
            if slug in valid:
                report.warnings["дубликат slug — взята последняя строка"] += 1
            valid[slug] = {"slug": slug, "sphere": sphere[:80], **{k: v[:120] for k, v in names.items()},
                           "hh_role_ids": ",".join(split_hh_role_ids(role_ids)), "hh_query": query[:500],
                           "is_active": active}

    async with engine.begin() as conn:
        for p in valid.values():
            await conn.execute(text("DELETE FROM professions WHERE slug = :slug"), {"slug": p["slug"]})
            await conn.execute(
                text(
                    """INSERT INTO professions (slug, sphere, name_ru, name_kk, name_en, hh_role_ids, hh_query, is_active)
                       VALUES (:slug, :sphere, :name_ru, :name_kk, :name_en, :hh_role_ids, :hh_query, :is_active)"""
                ),
                p,
            )
            report.ok += 1
    return report


# --------------------------------------------------------------------------- #
# Агрегат спроса на навыки
# --------------------------------------------------------------------------- #
async def _refresh_aggregates(conn: AsyncConnection, min_count: int,
                              role: Optional[str] = None, region_mode: Optional[str] = None) -> int:
    now = datetime.utcnow().replace(microsecond=0).isoformat()
    params: dict[str, Any] = {"now": now, "active": True, "min_count": min_count}
    scope_v = scope_v2 = scope_del = ""
    if role is not None and region_mode is not None:
        params.update(role=role, region_mode=region_mode)
        scope_v = " AND v.role = :role AND v.region_mode = :region_mode"
        scope_v2 = " AND v2.role = :role AND v2.region_mode = :region_mode"
        scope_del = " WHERE role = :role AND region_mode = :region_mode"
    await conn.execute(text("DELETE FROM vacancy_skills_agg" + scope_del), params)
    await conn.execute(
        text(
            f"""
            INSERT INTO vacancy_skills_agg (role, region_mode, skill_name, vacancies_count, demand_percentage, updated_at)
            SELECT v.role, v.region_mode, s.skill_name,
                   COUNT(DISTINCT v.id),
                   ROUND(100.0 * COUNT(DISTINCT v.id) / t.role_total, 1),
                   :now
            FROM vacancies v
            JOIN vacancy_skills s ON s.vacancy_id = v.id
            JOIN (
                SELECT v2.role AS role, v2.region_mode AS region_mode, COUNT(DISTINCT v2.id) AS role_total
                FROM vacancies v2 JOIN vacancy_skills s2 ON s2.vacancy_id = v2.id
                WHERE v2.is_active = :active{scope_v2}
                GROUP BY v2.role, v2.region_mode
            ) t ON t.role = v.role AND t.region_mode = v.region_mode
            WHERE v.is_active = :active{scope_v}
            GROUP BY v.role, v.region_mode, s.skill_name, t.role_total
            HAVING COUNT(DISTINCT v.id) >= :min_count
            """
        ),
        params,
    )
    n = (await conn.execute(text("SELECT COUNT(*) FROM vacancy_skills_agg" + scope_del), params)).scalar() or 0
    return int(n)


async def renormalize_skills(engine: AsyncEngine, aliases: dict[str, str], stop: set[str]) -> int:
    """Переприменяет словари навыков (алиасы, стоп-лист) к уже сохранённым vacancy_skills — без повторного
    парсинга hh. Возвращает число вакансий, у которых изменился набор навыков."""
    async with engine.begin() as conn:
        rows = (await conn.execute(text("SELECT vacancy_id, skill_name FROM vacancy_skills"))).all()
        per_vacancy: dict[str, list[str]] = {}
        forms: dict[str, Counter] = {}
        for vid, skill in rows:
            per_vacancy.setdefault(vid, []).append(skill)
            s = aliases.get(skill.lower(), skill)
            forms.setdefault(s.lower(), Counter())[s] += 1
        canon = {k: c.most_common(1)[0][0] for k, c in forms.items()}
        changed = 0
        for vid, skills in per_vacancy.items():
            new = resolve_skills(skills, aliases, stop, canon)
            if new == skills:
                continue
            changed += 1
            await conn.execute(text("DELETE FROM vacancy_skills WHERE vacancy_id = :id"), {"id": vid})
            for s in new:
                await conn.execute(text("INSERT INTO vacancy_skills (vacancy_id, skill_name) VALUES (:id, :s)"),
                                   {"id": vid, "s": s})
    return changed


async def refresh_aggregates(engine: AsyncEngine, min_count: int = 3,
                             role: Optional[str] = None, region_mode: Optional[str] = None) -> int:
    """demand_percentage = доля АКТИВНЫХ вакансий роли+региона (с указанными навыками), где навык встречается.

    Без role/region_mode пересчитывается весь агрегат. Навыки, встретившиеся реже min_count раз, — шум."""
    async with engine.begin() as conn:
        return await _refresh_aggregates(conn, min_count, role, region_mode)
