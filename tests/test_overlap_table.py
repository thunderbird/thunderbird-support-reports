import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import generate as gen

GENERATE_SRC = (Path(__file__).parents[1] / "scripts" / "generate.py").read_text(encoding="utf-8")


class OverlapTableWordingTests(unittest.TestCase):
    def test_singular_and_plural_mentions(self):
        self.assertEqual(gen._mentions_label(1, 1), "1 negative · 1 mention")
        self.assertEqual(gen._mentions_label(25, 40), "25 negative · 40 mentions")
        self.assertEqual(gen._mentions_label(0, 0), "0 negative · 0 mentions")

    def test_no_neg_abbreviation_in_rendered_values(self):
        for text in (gen._mentions_label(1, 1), gen._mentions_label(25, 40),
                     gen._normalize_mentions_text("25 neg · 40 mentions"),
                     gen._normalize_mentions_text("1 neg · 1 mentions")):
            self.assertNotIn("neg ·", text)
        self.assertEqual(gen._normalize_mentions_text("1 neg · 1 mentions"), "1 negative · 1 mention")
        self.assertEqual(gen._normalize_mentions_text("25 neg · 40 mentions"), "25 negative · 40 mentions")

    def test_both_branches_use_helper_and_no_abbreviation_in_source(self):
        self.assertNotIn("neg · ", GENERATE_SRC.replace("negative ·", ""))
        self.assertIn("_mentions_label(vals.get(", GENERATE_SRC)
        self.assertIn("_normalize_mentions_text(row.get(", GENERATE_SRC)

    def test_css_keeps_numeric_columns_on_one_line(self):
        self.assertIn(".overlap-table th{white-space:nowrap}", GENERATE_SRC.replace("{{", "{").replace("}}", "}"))


if __name__ == "__main__":
    unittest.main()
