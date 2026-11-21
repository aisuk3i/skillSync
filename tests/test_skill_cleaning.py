"""Нормализация навыков: .NET не теряет точку, уровни языков и стоп-слова отбрасываются."""
import unittest

from app.database.ingest import clean_skill, resolve_skills


class SkillCleaning(unittest.TestCase):
    def test_dotnet_keeps_leading_dot(self):
        self.assertEqual(clean_skill(".NET"), ".NET")
        self.assertEqual(clean_skill("Node.js"), "Node.js")
        self.assertEqual(clean_skill("Python."), "Python")
        self.assertEqual(clean_skill(" . Git"), "Git")

    def test_language_levels_and_stoplist(self):
        out = resolve_skills(["Python", "Английский — B1 — Средний", "Русский — C2 — В совершенстве", "Активные продажи"],
                             {}, {"активные продажи"}, {})
        self.assertEqual(out, ["Python"])


if __name__ == "__main__":
    unittest.main()
