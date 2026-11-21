"""Стартовые данные рынка для деплоя: выгрузка из БД в CSV и автозагрузка в пустую БД.

    python -m scripts.seed export      # skillsync.db -> data/seed/professions.csv + vacancies.csv (коммитятся в git)
    python -m scripts.seed if-empty    # создать таблицы; если вакансий нет — загрузить data/seed/* (иначе ничего)

`if-empty` вызывается при старте контейнера (Dockerfile): свежий сервер сразу получает данные и не зависит от капчи hh.
Существующие данные не трогаются.
"""
from __future__ import annotations

import asyncio
import csv
import re
import sqlite3
import sys
from pathlib import Path
from typing import Optional

from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
SEED_DIR = ROOT / "data" / "seed"
PROFESSIONS = SEED_DIR / "professions.csv"
VACANCIES = SEED_DIR / "vacancies.csv"

PROF_COLS = ["slug", "sphere", "name_ru", "name_kk", "name_en", "hh_role_ids", "hh_query", "is_active"]
VAC_COLS = ["source", "external_id", "role", "region_mode", "title", "company", "city",
            "salary_from_kzt", "salary_to_kzt", "url", "published_at", "is_active", "skills"]


def _salary_bounds(range_text: Optional[str]) -> tuple[str, str]:
    """«1 000 – 2 000 ₸» / «от 1 000 ₸» / «до 2 000 ₸» -> (from, to) для data_tool import."""
    nums = [re.sub(r"\D", "", n) for n in re.findall(r"\d[\d\s]*", range_text or "")]
    nums = [n for n in nums if n]
    if not nums:
        return "", ""
    if (range_text or "").startswith("до"):
        return "", nums[0]
    if (range_text or "").startswith("от") or len(nums) == 1:
        return nums[0], ""
    return nums[0], nums[1]


def export(db_path: Path) -> None:
    if not db_path.is_file():
        raise SystemExit(f"БД не найдена: {db_path}")
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    SEED_DIR.mkdir(parents=True, exist_ok=True)

    profs = [dict(r) for r in con.execute(
        "SELECT slug, sphere, name_ru, name_kk, name_en, hh_role_ids, hh_query, is_active FROM professions ORDER BY slug")]
    with open(PROFESSIONS, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, PROF_COLS)
        w.writeheader()
        for p in profs:
            w.writerow({**p, "is_active": "true" if p["is_active"] else "false"})

    skills: dict[str, list[str]] = {}
    for r in con.execute("SELECT vacancy_id, skill_name FROM vacancy_skills ORDER BY vacancy_id, skill_name"):
        skills.setdefault(r["vacancy_id"], []).append(r["skill_name"])
    rows = con.execute(
        "SELECT id, source, external_id, role, region_mode, title, company, city, salary_range_kzt, url, "
        "published_at, is_active FROM vacancies ORDER BY role, region_mode, id").fetchall()
    with open(VACANCIES, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, VAC_COLS)
        w.writeheader()
        for r in rows:
            lo, hi = _salary_bounds(r["salary_range_kzt"])
            w.writerow({
                "source": r["source"], "external_id": r["external_id"], "role": r["role"], "region_mode": r["region_mode"],
                "title": r["title"], "company": r["company"], "city": r["city"], "salary_from_kzt": lo, "salary_to_kzt": hi,
                "url": r["url"], "published_at": r["published_at"], "is_active": "true" if r["is_active"] else "false",
                "skills": ";".join(skills.get(r["id"], [])),
            })
    con.close()
    print(f"выгружено: профессий {len(profs)}, вакансий {len(rows)} -> {SEED_DIR}")


async def _vacancy_count() -> int:
    from app.database.db_repository import engine
    from app.database.schema import init_db

    await init_db(engine)
    try:
        async with engine.connect() as conn:
            return int((await conn.execute(text("SELECT COUNT(*) FROM vacancies"))).scalar() or 0)
    finally:
        await engine.dispose()


def if_empty() -> int:
    if asyncio.run(_vacancy_count()) > 0:
        print("seed: в БД уже есть вакансии — загрузка пропущена")
        return 0
    if not (PROFESSIONS.is_file() and VACANCIES.is_file()):
        print(f"seed: БД пуста, но файлов {SEED_DIR} нет — запускаем без данных (рынок подтянется с hh.kz)")
        return 0
    from scripts import data_tool

    print("seed: БД пуста — загружаю стартовые данные")
    data_tool.main(["import", "--professions", str(PROFESSIONS), "--vacancies", str(VACANCIES)])
    return 0  # код check ("не все пары готовы") не должен мешать старту сервера


def main(argv: Optional[list[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["export"]:
        from app.config import settings

        export(ROOT / "skillsync.db" if "sqlite" not in settings.database_url else
               Path(settings.database_url.split("///", 1)[1]))
        return 0
    if argv[:1] == ["if-empty"]:
        return if_empty()
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
