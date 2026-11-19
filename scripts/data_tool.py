"""Загрузка и проверка данных рынка труда для SkillSync AI.

    python -m scripts.data_tool init                         # создать таблицы (безопасно, данные не трогает)
    python -m scripts.data_tool import --vacancies V.csv --resources R.csv [--aliases A.csv] [--stoplist S.txt]
                                       [--sync-source] [--check-links] [--min-count 3]
    python -m scripts.data_tool refresh [--min-count 3]      # пересчитать vacancy_skills_agg
    python -m scripts.data_tool check                        # отчёт: готово ли для анализа (код выхода 1 — нет)

Форматы файлов: docs/DATA_ENGINEER_BRIEF.md и data_templates/*.csv.
Невалидные строки не валят загрузку: они пропускаются и пишутся в <файл>.rejected.csv с причиной.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.database.schema import REGION_MODES, RESOURCE_KINDS, RESOURCE_LANGS, init_db

SLUG_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")
SOURCE_RE = re.compile(r"^[a-z0-9_]{2,40}$")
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
# Чтение файлов
# --------------------------------------------------------------------------- #
def read_csv(path: Path) -> list[dict[str, str]]:
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        sample = f.read(4096)
        f.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f, dialect=dialect)]


def write_rejected(path: Path, report: Report) -> Optional[Path]:
    if not report.rejected:
        return None
    out = path.with_suffix(path.suffix + ".rejected.csv")
    cols = sorted({k for _, _, row in report.rejected for k in row})
    with open(out, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["line", "reason", *cols])
        for line, reason, row in report.rejected:
            w.writerow([line, reason, *(row.get(c, "") for c in cols)])
    return out


def load_aliases(path: Optional[Path]) -> dict[str, str]:
    """CSV alias,canonical (с заголовком или без) -> {alias.lower(): canonical}."""
    if not path:
        return {}
    out: dict[str, str] = {}
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.reader(f):
            if len(row) >= 2 and row[0].strip() and row[1].strip() and row[0].strip().lower() != "alias":
                out[row[0].strip().lower()] = row[1].strip()
    return out


def load_stoplist(path: Optional[Path]) -> set[str]:
    if not path:
        return set()
    return {ln.strip().lower() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")}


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
    v = value.strip().lower()
    if not v:
        return default
    if v in TRUE:
        return True
    if v in FALSE:
        return False
    raise ValueError(f"не булево значение: {value!r}")


def parse_salary(value: str) -> Optional[int]:
    v = re.sub(r"[\s ,]", "", value or "")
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
    return re.sub(r"\s+", " ", raw.strip(" \t\r\n.,;:•-–—")).strip()


def split_skills(raw: str) -> list[str]:
    return [s for s in (clean_skill(x) for x in re.split(r"[;|\n]", raw or "")) if s]


def resolve_skills(raw_skills: list[str], aliases: dict[str, str], stop: set[str], canon: dict[str, str]) -> list[str]:
    """alias -> canonical, стоп-лист, единое написание, без дублей внутри вакансии."""
    out: list[str] = []
    seen: set[str] = set()
    for s in raw_skills:
        s = aliases.get(s.lower(), s)
        key = s.lower()
        if key in stop or len(s) > MAX_SKILL_LEN or len(s) < 2:
            continue
        s = canon.get(key, s)
        if key not in seen:
            seen.add(key)
            out.append(s)
    return out[:MAX_SKILLS_PER_VACANCY]


# --------------------------------------------------------------------------- #
# Импорт вакансий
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
        id=f"{source}:{external_id}", source=source, external_id=external_id, role=role, region_mode=region,
        title=title[:300], company=row.get("company", "")[:200], city=row.get("city", "")[:100],
        salary_kzt=salary, salary_range_kzt=salary_range, url=url[:600], published_at=published,
        is_active=active, skills=split_skills(row.get("skills", "")),
    )


async def import_vacancies(
    engine: AsyncEngine,
    rows: list[dict[str, str]],
    aliases: Optional[dict[str, str]] = None,
    stop: Optional[set[str]] = None,
    sync_source: bool = False,
) -> Report:
    aliases, stop = aliases or {}, stop or set()
    report = Report("vacancies")
    parsed: dict[str, VacancyRow] = {}
    for i, row in enumerate(rows, start=2):  # строка 1 — заголовок
        try:
            v = parse_vacancy(row, report)
        except ValueError as e:
            report.reject(i, str(e), row)
            continue
        if v.id in parsed:
            report.warnings["дубликат (source, external_id) в файле — взята последняя"] += 1
        parsed[v.id] = v

    # единое написание навыка: самое частое среди вариантов
    forms: dict[str, Counter] = {}
    for v in parsed.values():
        for s in v.skills:
            s = aliases.get(s.lower(), s)
            forms.setdefault(s.lower(), Counter())[s] += 1
    canon = {k: c.most_common(1)[0][0] for k, c in forms.items()}

    async with engine.begin() as conn:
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

        if sync_source:
            for source in {v.source for v in parsed.values()}:
                ids = [v.id for v in parsed.values() if v.source == source]
                res = await conn.execute(
                    text("SELECT id FROM vacancies WHERE source = :s AND is_active = :a"), {"s": source, "a": True}
                )
                stale = [r[0] for r in res.all() if r[0] not in set(ids)]
                for sid in stale:
                    await conn.execute(text("UPDATE vacancies SET is_active = :a WHERE id = :id"), {"a": False, "id": sid})
                if stale:
                    report.warnings[f"{source}: деактивировано вакансий, которых нет в свежем файле"] += len(stale)
    return report


# --------------------------------------------------------------------------- #
# Импорт бесплатных ресурсов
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
# Агрегат спроса на навыки
# --------------------------------------------------------------------------- #
async def refresh_aggregates(engine: AsyncEngine, min_count: int = 3) -> int:
    """demand_percentage = доля АКТИВНЫХ вакансий роли+региона (с указанными навыками), где навык встречается.

    Навыки, встретившиеся реже min_count раз, отбрасываются как шум."""
    now = datetime.utcnow().replace(microsecond=0).isoformat()
    async with engine.begin() as conn:
        await conn.execute(text("DELETE FROM vacancy_skills_agg"))
        await conn.execute(
            text(
                """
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
                    WHERE v2.is_active = :active
                    GROUP BY v2.role, v2.region_mode
                ) t ON t.role = v.role AND t.region_mode = v.region_mode
                WHERE v.is_active = :active
                GROUP BY v.role, v.region_mode, s.skill_name, t.role_total
                HAVING COUNT(DISTINCT v.id) >= :min_count
                """
            ),
            {"now": now, "active": True, "min_count": min_count},
        )
        n = (await conn.execute(text("SELECT COUNT(*) FROM vacancy_skills_agg"))).scalar() or 0
    return int(n)


# --------------------------------------------------------------------------- #
# Проверка готовности
# --------------------------------------------------------------------------- #
async def check(engine: AsyncEngine, min_vacancies: int = 30, min_skills: int = 10) -> int:
    """Печатает отчёт. Возвращает 0, если есть хотя бы один готовый набор и нет блокеров."""
    blockers, warnings = 0, 0
    async with engine.connect() as conn:
        vac = (await conn.execute(text(
            "SELECT role, region_mode, COUNT(id) n, COUNT(salary_kzt) with_salary FROM vacancies "
            "WHERE is_active = :a GROUP BY role, region_mode ORDER BY role, region_mode"), {"a": True})).mappings().all()
        with_skills = {(r[0], r[1]): r[2] for r in (await conn.execute(text(
            "SELECT v.role, v.region_mode, COUNT(DISTINCT v.id) FROM vacancies v JOIN vacancy_skills s ON s.vacancy_id=v.id "
            "WHERE v.is_active = :a GROUP BY v.role, v.region_mode"), {"a": True})).all()}
        agg = {(r[0], r[1]): r[2] for r in (await conn.execute(text(
            "SELECT role, region_mode, COUNT(*) FROM vacancy_skills_agg GROUP BY role, region_mode"))).all()}
        res_skills = {str(r[0]).lower() for r in (await conn.execute(text("SELECT DISTINCT skill_name FROM free_resources"))).all()}
        res_total = (await conn.execute(text("SELECT COUNT(DISTINCT id) FROM free_resources"))).scalar() or 0
        newest = (await conn.execute(text("SELECT MAX(published_at) FROM vacancies WHERE is_active = :a"), {"a": True})).scalar()
        top = (await conn.execute(text(
            "SELECT role, region_mode, skill_name, demand_percentage FROM vacancy_skills_agg ORDER BY demand_percentage DESC"))).all()

    if not vac:
        print("✗ В таблице vacancies нет активных вакансий.")
        return 1
    print(f"Новейшая вакансия: {newest}")
    for r in vac:
        key = (r["role"], r["region_mode"])
        ws, n_skills = with_skills.get(key, 0), agg.get(key, 0)
        top_skills = [f"{t[2]} {t[3]:.0f}%" for t in top if (t[0], t[1]) == key][:20]
        covered = sum(1 for t in top if (t[0], t[1]) == key and str(t[2]).lower() in res_skills)
        problems = []
        if r["n"] < min_vacancies:
            problems.append(f"вакансий {r['n']} < {min_vacancies}")
        if ws < r["n"] * 0.6:
            problems.append(f"только {ws} из {r['n']} вакансий имеют навыки (нужно ≥60%)")
        if n_skills < min_skills:
            problems.append(f"навыков в агрегате {n_skills} < {min_skills} (запустите refresh?)")
        blockers += bool(problems and n_skills < min_skills)
        warnings += bool(problems)
        mark = "✓" if not problems else "✗"
        print(f"{mark} {r['role']:<18} {r['region_mode']:<7} вакансий={r['n']:<5} с зарплатой={r['with_salary']:<5} "
              f"с навыками={ws:<5} навыков={n_skills:<3} ресурсы для топ-навыков: {covered}/{min(len(top_skills), 20)}")
        for p in problems:
            print(f"      ! {p}")
        if top_skills:
            print(f"      топ: {', '.join(top_skills[:8])}")
    print(f"free_resources: {res_total} ресурсов, навыков с ресурсами: {len(res_skills)}")
    if res_total == 0:
        print("  ! ресурсов в БД нет — ссылки будет искать веб-поиск (медленнее и менее стабильно)")
    return 1 if blockers or warnings else 0


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
async def _main(args: argparse.Namespace) -> int:
    from app.database.db_repository import engine

    await init_db(engine)
    code = 0
    if args.cmd == "init":
        print("Таблицы созданы/проверены.")
    elif args.cmd == "import":
        aliases, stop = load_aliases(args.aliases), load_stoplist(args.stoplist)
        if args.vacancies:
            rep = await import_vacancies(engine, read_csv(args.vacancies), aliases, stop, args.sync_source)
            rep.print()
            if (out := write_rejected(args.vacancies, rep)):
                print(f"    отклонённые строки: {out}")
        if args.resources:
            rep = await import_resources(engine, read_csv(args.resources), args.check_links)
            rep.print()
            if (out := write_rejected(args.resources, rep)):
                print(f"    отклонённые строки: {out}")
        if args.vacancies and not args.no_refresh:
            print(f"vacancy_skills_agg пересчитан: {await refresh_aggregates(engine, args.min_count)} строк")
        code = await check(engine) if args.vacancies else 0
    elif args.cmd == "refresh":
        print(f"vacancy_skills_agg пересчитан: {await refresh_aggregates(engine, args.min_count)} строк")
    elif args.cmd == "check":
        code = await check(engine)
    await engine.dispose()
    return code


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    imp = sub.add_parser("import")
    imp.add_argument("--vacancies", type=Path)
    imp.add_argument("--resources", type=Path)
    imp.add_argument("--aliases", type=Path, help="CSV: alias,canonical")
    imp.add_argument("--stoplist", type=Path, help="TXT: по одному нежелательному навыку на строку (soft skills)")
    imp.add_argument("--sync-source", action="store_true", help="вакансии источника, которых нет в файле, → is_active=false")
    imp.add_argument("--check-links", action="store_true", help="проверить HTTP-доступность ссылок ресурсов")
    imp.add_argument("--no-refresh", action="store_true")
    imp.add_argument("--min-count", type=int, default=3)
    ref = sub.add_parser("refresh")
    ref.add_argument("--min-count", type=int, default=3)
    sub.add_parser("check")
    args = p.parse_args(argv)
    if args.cmd == "import" and not (args.vacancies or args.resources):
        p.error("укажите --vacancies и/или --resources")
    return asyncio.run(_main(args))


if __name__ == "__main__":
    sys.exit(main())
