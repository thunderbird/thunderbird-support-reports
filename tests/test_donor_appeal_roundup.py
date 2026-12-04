import html
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]


class DonorAppealRoundupTests(unittest.TestCase):
    def test_roundup_renders_in_november_donor_section(self):
        out = Path(tempfile.mkdtemp()) / "november_preview.html"
        subprocess.run(
            [sys.executable, "scripts/generate.py", "november", "2026",
             "--preview-html", str(out)],
            cwd=ROOT, check=True, timeout=90,
        )
        text = html.unescape(out.read_text())
        donor = text.find('id="donor"')
        thundermail = text.find('id="thundermail"')
        self.assertGreater(donor, -1)
        self.assertGreater(thundermail, donor)
        section = text[donor:thundermail]
        start = section.find('id="donor-appeal-roundup"')
        self.assertGreater(start, -1)
        self.assertIn("Donor appeal roundup", section)
        block = section[start:section.find("</ul>", start)]
        items = re.findall(r"<li>.*?</li>", block, re.S)
        self.assertEqual(len(items), 3)
        for item in items:
            self.assertRegex(item, r"\d+(\.\d)?%")


if __name__ == "__main__":
    unittest.main()
