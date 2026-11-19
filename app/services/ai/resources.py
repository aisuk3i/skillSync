"""Белый список бесплатных ресурсов (Фича №5).

LLM никогда не выдаёт URL сам: он выбирает `id` из каталога, а ссылку подставляет код.
Поэтому галлюцинированных или платных ссылок в ответе быть не может.

Источник каталога — таблица free_resources из БД (db_repository.fetch_free_resources).
Если таблица пуста или в ней нет подходящего ресурса, ссылки ищет веб-поиск (llm.find_resources);
встроенных/захардкоженных ссылок нет.
"""
from __future__ import annotations

import hashlib
from typing import Any, Iterable, Optional

from .roi import norm


class ResourceCatalog:
    def __init__(self, items: list[dict[str, Any]]):
        self.items = items
        self._by_id = {i["id"]: i for i in items}

    # ---- конструкторы ---------------------------------------------------- #
    @classmethod
    def from_external(cls, rows: Iterable[Any]) -> "ResourceCatalog":
        items: list[dict[str, Any]] = []
        for r in rows:
            d = r if isinstance(r, dict) else getattr(r, "__dict__", {})
            url = str(d.get("url") or "").strip()
            title = str(d.get("title") or d.get("name") or "").strip()
            if not url.startswith("http") or not title:
                continue
            if d.get("is_free") is False:  # платное — не берём
                continue
            kws = d.get("keywords") or d.get("skills") or d.get("skill") or d.get("topic") or []
            if isinstance(kws, str):
                kws = [kws]
            rid = str(d.get("id") or hashlib.md5(url.encode()).hexdigest()[:10])
            items.append({
                "id": rid, "title": title, "url": url,
                "kind": str(d.get("kind") or d.get("type") or "course"),
                "language": str(d.get("language") or "en"),
                "keywords": [str(k).lower() for k in kws],
            })
        return cls(items)

    # ---- доступ ---------------------------------------------------------- #
    def get(self, rid: str) -> Optional[dict[str, Any]]:
        return self._by_id.get(rid)

    @staticmethod
    def _matches(item: dict[str, Any], skill: str) -> bool:
        s = norm(skill)
        if not s:
            return False
        for kw in item["keywords"]:
            k = norm(kw)
            if k and (k == s or (len(k) >= 4 and k in s) or (len(s) >= 4 and s in k)):
                return True
        return False

    def search(self, skills: Iterable[str], language: str, limit: int = 2) -> list[dict[str, Any]]:
        skills = list(skills)
        scored = []
        for it in self.items:
            hits = sum(1 for s in skills if self._matches(it, s))
            if hits:
                lang_bonus = 1 if it["language"] == language else 0
                scored.append((hits, lang_bonus, it))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [x[2] for x in scored[:limit]]

    def for_prompt(self, blind_skills: Iterable[str], language: str, max_items: int = 30) -> str:
        """Компактный список для промпта: сначала релевантные недостающим навыкам."""
        blind = list(blind_skills)
        relevant = self.search(blind, language, limit=max_items)
        ids = {i["id"] for i in relevant}
        rest = [i for i in self.items if i["id"] not in ids]
        chosen = (relevant + rest)[:max_items]
        return "\n".join(
            f"- {i['id']} | {i['title']} | lang={i['language']} | topics={', '.join(i['keywords'][:5])}"
            for i in chosen
        )
