"""Загрузка и проверка данных рынка труда для SkillSync AI.

    python -m scripts.data_tool init                         # создать таблицы (безопасно, данные не трогает)
    python -m scripts.data_tool import [--professions P.csv] [--vacancies V.csv] [--resources R.csv]
                                       [--aliases A.csv] [--stoplist S.txt]
                                       [--sync-source] [--check-links] [--min-count 2]
    python -m scripts.data_tool warm [--role backend] [--region local|remote|all] [--force]
                                                             # спарсить hh заранее (перед демо)
    python -m scripts.data_tool purge --source habr_career  # удалить вакансии источника + пересчитать агрегат
    python -m scripts.data_tool refresh [--min-count 2]      # переприменить словари навыков + пересчитать агрегат
    python -m scripts.data_tool check                        # отчёт: готово ли для анализа (код выхода 1 — нет)

Алиасы/стоп-лист по умолчанию берутся из SKILL_ALIASES_PATH / SKILL_STOPLIST_PATH (data/skill_aliases.csv,
data/skill_stoplist.txt) — те же файлы использует живой парсер hh.
Форматы файлов: docs/DATA_ENGINEER_BRIEF.md и data_templates/*.
Невалидные строки не валят загрузку: они пропускаются и пишутся в <файл>.rejected.csv с причиной.
"""
from __future__ import annotations

import argparse
import os
import asyncio
import csv
import sys
from pathlib import Path
from typing import Optional

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.database.ingest import (  # noqa: F401 — реэкспорт для тестов и обратной совместимости
    Report,
    VacancyRow,
    clean_skill,
    import_professions,
    import_resources,
    import_vacancies,
    load_aliases,
    load_stoplist,
    parse_bool,
    parse_published_at,
    parse_salary,
    parse_vacancy,
    refresh_aggregates,
    renormalize_skills,
    replace_source_snapshot,
    resolve_skills,
    salary_fields,
    split_skills,
)
from app.database.schema import REGION_MODES, init_db


# --------------------------------------------------------------------------- #
# Файлы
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


def _print_report(path: Path, rep: Report) -> None:
    rep.print()
    if (out := write_rejected(path, rep)):
        print(f"    отклонённые строки: {out}")


# --------------------------------------------------------------------------- #
# Проверка готовности
# --------------------------------------------------------------------------- #
async def check(engine: AsyncEngine, min_vacancies: int = 30, min_skills: int = 10) -> int:
    """Печатает отчёт. Возвращает 0, если есть хотя бы один готовый набор и нет блокеров."""
    blockers, warnings = 0, 0
    async with engine.connect() as conn:
        professions = (await conn.execute(text(
            "SELECT COUNT(*), SUM(CASE WHEN hh_role_ids <> '' OR hh_query <> '' THEN 1 ELSE 0 END) "
            "FROM professions WHERE is_active = :a"), {"a": True})).one()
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

    print(f"Каталог профессий: {professions[0] or 0} активных, с параметрами поиска hh: {professions[1] or 0}")
    if not vac:
        print("✗ В таблице vacancies нет активных вакансий (запустите `warm` или загрузите vacancies.csv).")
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
# Прогрев: живой парсинг hh заранее
# --------------------------------------------------------------------------- #
async def warm(engine: AsyncEngine, role: Optional[str], region: str, force: bool) -> int:
    from app.services.market import ensure_fresh, get_market_settings

    settings = get_market_settings()
    if not settings.hh_enabled:
        print("✗ HH_ENABLED=false — парсинг hh выключен. Включите HH_ENABLED=true или загрузите import --vacancies.")
        return 1
    if role:
        roles = [role]
    else:
        async with engine.connect() as conn:
            roles = [r[0] for r in (await conn.execute(text(
                "SELECT slug FROM professions WHERE is_active = :a AND (hh_role_ids <> '' OR hh_query <> '') "
                "ORDER BY slug"), {"a": True})).all()]
    if not roles:
        print("✗ В каталоге нет профессий с hh_role_ids/hh_query (import --professions professions.csv).")
        return 1
    regions = REGION_MODES if region == "all" else (region,)
    failed = 0
    for r in roles:
        for m in regions:
            res = await ensure_fresh(r, m, engine=engine, settings=settings, force=force)
            ok = res.status in ("refreshed", "fresh")
            failed += not ok
            print(f"{'✓' if ok else '✗'} {r:<18} {m:<7} {res.status:<10} вакансий={res.vacancies:<5} {res.detail}")
            if "заблокировал" in (res.detail or ""):
                print("⚠ hh показал капчу — останавливаюсь, чтобы не продлевать блокировку. "
                      "Повторите warm через 30+ минут (свежие пары пропускаются).")
                return 1
            if res.status == "refreshed":  # пауза между парами: HTML-парсинг hh банит за частые запросы
                await asyncio.sleep(float(os.getenv("HH_PAIR_PAUSE_S", "20")))
    return 1 if failed else 0


# --------------------------------------------------------------------------- #
# Удаление источника (например, старых данных другого сайта)
# --------------------------------------------------------------------------- #
async def purge(engine: AsyncEngine, source: str, min_count: int) -> int:
    scope = {"s": source}
    async with engine.begin() as conn:
        n = (await conn.execute(text("SELECT COUNT(*) FROM vacancies WHERE source = :s"), scope)).scalar() or 0
        await conn.execute(text(
            "DELETE FROM vacancy_skills WHERE vacancy_id IN (SELECT id FROM vacancies WHERE source = :s)"), scope)
        await conn.execute(text("DELETE FROM vacancies WHERE source = :s"), scope)
        await conn.execute(text("DELETE FROM market_snapshots WHERE source = :s"), scope)
    print(f"Источник '{source}': удалено вакансий {n}")
    print(f"vacancy_skills_agg пересчитан: {await refresh_aggregates(engine, min_count)} строк")
    return 0


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
async def _main(args: argparse.Namespace) -> int:
    from app.database.db_repository import engine
    from app.services.market import get_market_settings

    await init_db(engine)
    if getattr(args, "min_count", None) is None and hasattr(args, "min_count"):
        args.min_count = get_market_settings().min_skill_count  # один порог шума и у CLI, и у живого парсера
    code = 0
    if args.cmd == "init":
        print("Таблицы созданы/проверены.")
    elif args.cmd == "import":
        ms = get_market_settings()
        aliases = load_aliases(args.aliases or ms.skill_aliases_path)
        stop = load_stoplist(args.stoplist or ms.skill_stoplist_path)
        if args.professions:
            _print_report(args.professions, await import_professions(engine, read_csv(args.professions)))
        if args.vacancies:
            _print_report(args.vacancies,
                          await import_vacancies(engine, read_csv(args.vacancies), aliases, stop, args.sync_source))
        if args.resources:
            _print_report(args.resources, await import_resources(engine, read_csv(args.resources), args.check_links))
        if args.vacancies and not args.no_refresh:
            print(f"vacancy_skills_agg пересчитан: {await refresh_aggregates(engine, args.min_count)} строк")
        code = await check(engine) if args.vacancies else 0
    elif args.cmd == "warm":
        code = await warm(engine, args.role, args.region, args.force)
    elif args.cmd == "purge":
        code = await purge(engine, args.source, args.min_count)
    elif args.cmd == "refresh":
        ms = get_market_settings()
        changed = await renormalize_skills(engine, load_aliases(ms.skill_aliases_path), load_stoplist(ms.skill_stoplist_path))
        print(f"словари навыков переприменены: изменено вакансий {changed}")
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
    imp.add_argument("--professions", type=Path, help="CSV каталога профессий (сфера -> профессия, параметры hh)")
    imp.add_argument("--vacancies", type=Path)
    imp.add_argument("--resources", type=Path)
    imp.add_argument("--aliases", type=Path, help="CSV: alias,canonical (по умолчанию SKILL_ALIASES_PATH)")
    imp.add_argument("--stoplist", type=Path, help="TXT: по одному нежелательному навыку на строку (по умолчанию SKILL_STOPLIST_PATH)")
    imp.add_argument("--sync-source", action="store_true", help="вакансии источника, которых нет в файле, → is_active=false")
    imp.add_argument("--check-links", action="store_true", help="проверить HTTP-доступность ссылок ресурсов")
    imp.add_argument("--no-refresh", action="store_true")
    imp.add_argument("--min-count", type=int, default=None, help="по умолчанию MARKET_MIN_SKILL_COUNT (2)")
    wrm = sub.add_parser("warm")
    wrm.add_argument("--role", help="slug одной профессии (по умолчанию — все с параметрами hh)")
    wrm.add_argument("--region", choices=[*REGION_MODES, "all"], default="all")
    wrm.add_argument("--force", action="store_true", help="игнорировать TTL и паузу после ошибки")
    prg = sub.add_parser("purge")
    prg.add_argument("--source", required=True, help="источник вакансий, напр. habr_career")
    prg.add_argument("--min-count", type=int, default=None, help="по умолчанию MARKET_MIN_SKILL_COUNT (2)")
    ref = sub.add_parser("refresh")
    ref.add_argument("--min-count", type=int, default=None, help="по умолчанию MARKET_MIN_SKILL_COUNT (2)")
    sub.add_parser("check")
    args = p.parse_args(argv)
    if args.cmd == "import" and not (args.professions or args.vacancies or args.resources):
        p.error("укажите --professions, --vacancies и/или --resources")
    return asyncio.run(_main(args))


if __name__ == "__main__":
    sys.exit(main())
