"""Локализованные служебные сообщения. Не используются для подмены ответа LLM:
только для случая, когда пробелов в навыках нет и LLM-роадмап не запрашивался."""
from __future__ import annotations

STR: dict[str, dict[str, str]] = {
    "ru": {
        "region_full": "Силлабус уже закрывает топ навыков рынка — усиль портфолио и практику собеседований.",
    },
    "kk": {
        "region_full": "Силлабус нарықтың басты дағдыларын қамтиды — портфолионы және сұхбатқа дайындықты күшейт.",
    },
    "en": {
        "region_full": "The syllabus already covers the market's top skills — strengthen your portfolio and interview practice.",
    },
}


def t(lang: str, key: str, **kw: object) -> str:
    return STR.get(lang, STR["en"])[key].format(**kw)
