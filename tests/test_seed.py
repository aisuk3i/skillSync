import unittest

from scripts.seed import _salary_bounds


class SalaryBoundsTest(unittest.TestCase):
    def test_formats_match_importer_output(self):
        cases = {
            "1 000 000 – 1 200 000 ₸": ("1000000", "1200000"),
            "от 500 000 ₸": ("500000", ""),
            "до 900 000 ₸": ("", "900000"),
            "": ("", ""),
            None: ("", ""),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(_salary_bounds(text), expected)


if __name__ == "__main__":
    unittest.main()
