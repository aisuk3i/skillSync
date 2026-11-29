"""Полнота английского перевода фронтенда: каждый русский текст из frontend/js/*.js
(он же ключ SS.t / SS.tp) должен иметь перевод в frontend/js/i18n-en.js с теми же {плейсхолдерами}.

Запуск: ./venv/bin/python -m unittest tests.test_frontend_i18n -v   (или pytest)
"""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

JS_DIR = Path(__file__).resolve().parent.parent / "frontend" / "js"
DICT_FILE = JS_DIR / "i18n-en.js"

_CYR = re.compile(r"[А-Яа-яЁё]")
_STR = re.compile(r'"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'')
_PAIR = re.compile(r'"((?:[^"\\\n]|\\.)*)"\s*:\s*"((?:[^"\\\n]|\\.)*)"')
_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def _strip_comments(src: str) -> str:
    src = re.sub(r"/\*.*?\*/", "", src, flags=re.S)
    return "\n".join(re.sub(r"(^|\s)//.*$", r"\1", line) for line in src.split("\n"))


def _unescape(lit: str, quote: str) -> str:
    return json.loads(f'"{lit}"') if quote == '"' else lit.replace("\\'", "'")


def _used_keys() -> dict[str, str]:
    """Русские строковые литералы кода -> файл, где встретились."""
    used: dict[str, str] = {}
    for path in sorted(JS_DIR.glob("*.js")):
        if path == DICT_FILE:
            continue
        for line in _strip_comments(path.read_text(encoding="utf-8")).split("\n"):
            for m in _STR.finditer(line):
                dq, sq = m.group(1), m.group(2)
                lit = _unescape(dq, '"') if dq is not None else _unescape(sq, "'")
                if _CYR.search(lit):
                    used.setdefault(lit, path.name)
    return used


def _dictionary() -> dict[str, str]:
    text = _strip_comments(DICT_FILE.read_text(encoding="utf-8"))
    return {_unescape(k, '"'): _unescape(v, '"') for k, v in _PAIR.findall(text)}


class FrontendI18nTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.used = _used_keys()
        cls.en = _dictionary()

    def test_dictionary_is_parsed(self) -> None:
        self.assertGreater(len(self.used), 100)
        self.assertGreater(len(self.en), 100)

    def test_every_russian_text_has_translation(self) -> None:
        missing = [f"{f}: {k}" for k, f in self.used.items() if k not in self.en]
        self.assertEqual(missing, [], "нет английского перевода (добавьте в frontend/js/i18n-en.js)")

    def test_no_stale_translations(self) -> None:
        stale = [k for k in self.en if k not in self.used]
        self.assertEqual(stale, [], "переводы, которых нет в коде (удалите из frontend/js/i18n-en.js)")

    def test_placeholders_match(self) -> None:
        bad = [k for k, v in self.en.items() if set(_PLACEHOLDER.findall(k)) != set(_PLACEHOLDER.findall(v))]
        self.assertEqual(bad, [], "набор {плейсхолдеров} в переводе отличается от оригинала")

    def test_translations_are_english(self) -> None:
        cyr = [k for k, v in self.en.items() if _CYR.search(v)]
        self.assertEqual(cyr, [], "в английском переводе остались русские буквы")

    def test_plural_forms(self) -> None:
        for k, v in self.en.items():
            if "|" in k:
                self.assertEqual(len(k.split("|")), 3, k)
                self.assertIn(len(v.split("|")), (2, 3), f"{k!r} -> {v!r}")


if __name__ == "__main__":
    unittest.main()
