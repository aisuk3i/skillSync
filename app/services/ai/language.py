"""Определение языка документов: ru / kk / en. Без внешних зависимостей.

Документ может быть многоязычным (РУП часто содержит одни и те же таблицы на ru/kk/en листах):
язык считается по строкам, побеждает большинство; если явного большинства нет, но русский
заметен — отвечаем по-русски. Фронтенд может задать язык явно (поле language в /api/analyze)."""
from __future__ import annotations

import re
from collections import Counter
from typing import Optional

KK_SPECIFIC = set("әғқңөұүһіӘҒҚҢӨҰҮҺІ")
_KK_WORDS = {
    "және", "мен", "бойынша", "туралы", "пәні", "пән", "дәріс", "зертханалық",
    "жұмыс", "тақырып", "негіздері", "кіріспе", "апта", "оқу", "білім",
}
_WORD = re.compile(r"[^\W\d_]+", re.UNICODE)

LANGUAGE_NAMES = {"ru": "Russian", "kk": "Kazakh", "en": "English"}


MIN_LINE_LETTERS = 20  # короткие строки (коды, числа, «Экзамен») язык не определяют
MAJORITY = 0.6         # доля букв, начиная с которой язык считается основным
MIN_RU_SHARE = 0.2     # многоязычный документ без явного большинства -> ru, если русского не меньше 20%


def detect_language(text: str, default: str = "ru") -> str:
    """Возвращает 'ru' | 'kk' | 'en' — по большинству строк документа (вес строки = число букв)."""
    if not text or not text.strip():
        return default
    weights: Counter[str] = Counter()
    for line in text.splitlines():
        letters = sum(1 for ch in line if ch.isalpha())
        if letters >= MIN_LINE_LETTERS and (lang := _classify(line)):
            weights[lang] += letters
    if not weights:
        return _classify(text) or default
    total = sum(weights.values())
    lang, top = weights.most_common(1)[0]
    if top / total >= MAJORITY:
        return lang
    return "ru" if weights["ru"] / total >= MIN_RU_SHARE else lang


def _classify(text: str) -> Optional[str]:
    """Язык фрагмента: kk — если доля казахских букв (ә ғ қ ң ө ұ ү һ і) среди кириллицы >= 3%
    или встречается >= 3 характерных казахских слов; en — если латиницы заметно больше, чем кириллицы;
    иначе ru. None — букв нет."""
    cyr = lat = kk = 0
    for ch in text:
        low = ch.lower()
        if "а" <= low <= "я" or low == "ё" or ch in KK_SPECIFIC:
            cyr += 1
            if ch in KK_SPECIFIC:
                kk += 1
        elif "a" <= low <= "z":
            lat += 1
    if cyr == 0 and lat == 0:
        return None
    if lat > cyr * 1.5:
        return "en"
    words = [w.lower() for w in _WORD.findall(text)]
    kk_words = sum(1 for w in words if w in _KK_WORDS)
    if cyr and (kk / cyr >= 0.03 or kk_words >= 3):
        return "kk"
    return "ru"
