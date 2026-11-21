"""Локализованные служебные сообщения. Не подменяют ответ LLM выдуманным содержимым:
region_full — когда пробелов нет и роадмап не запрашивался; slot_* — описание слота электива,
собранное из реальных данных (навыки и их спрос в вакансиях hh)."""
from __future__ import annotations

STR: dict[str, dict[str, str]] = {
    "ru": {
        "region_full": "Программа обучения уже закрывает топ навыков рынка — усиль портфолио и практику собеседований.",
        "slot_focus": "Электив, где есть: {skills}",
        "slot_reason": "{demand}. В обязательных дисциплинах плана этого нет — ищи в каталоге элективов курс, где это проходят.",
        "skill_demand": "{skill} нужен в {pct}% вакансий",
    },
    "kk": {
        "region_full": "Оқу бағдарламасы нарықтың басты дағдыларын қамтиды — портфолионы және сұхбатқа дайындықты күшейт.",
        "slot_focus": "Мына дағдылар өтілетін электив: {skills}",
        "slot_reason": "{demand}. Жоспардың міндетті пәндерінде бұл жоқ — элективтер каталогынан осыны өтетін курсты таңда.",
        "skill_demand": "{skill} вакансиялардың {pct}%-ында керек",
    },
    "en": {
        "region_full": "Your study program already covers the market's top skills — strengthen your portfolio and interview practice.",
        "slot_focus": "An elective that covers: {skills}",
        "slot_reason": "{demand}. The plan's mandatory disciplines do not cover this — pick a course from the elective catalog that does.",
        "skill_demand": "{skill} is required in {pct}% of vacancies",
    },
}


def t(lang: str, key: str, **kw: object) -> str:
    return STR.get(lang, STR["en"])[key].format(**kw)
