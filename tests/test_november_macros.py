import html
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]

TITLES = [
    "User hitting max mailbox/folder limit",
    "How do I migrate past emails?",
    "Aliases: Delete alias address, use identity instead in Desktop",
    "Outbound email to Outlook, Yahoo, and Proton failing",
    "Technical: POP3 not supported",
    "Billing: Cancel or delete past grace period, no refund",
    "Privacy & Compliance: GDPR, request processed / completed",
    "Privacy & Compliance: GDPR, extension notification",
    "Privacy & Compliance: GDPR, invocation received, delete / remove data",
]


class NovemberMacrosTests(unittest.TestCase):
    def test_preview_lists_each_macro_once(self):
        out = Path(tempfile.mkdtemp()) / "november_preview.html"
        subprocess.run(
            [sys.executable, "scripts/generate.py", "november", "2026",
             "--preview-html", str(out)],
            cwd=ROOT, check=True, timeout=90,
        )
        text = html.unescape(out.read_text())
        donor = text.find('id="donor"')
        thundermail = text.find('id="thundermail"')
        android = text.find('id="android"')
        self.assertGreater(thundermail, donor)
        section = text[thundermail:android]
        self.assertIn("New knowledge", section)
        self.assertNotIn("Macros created", text)
        self.assertIn("Does Thundermail support POP3", section)
        for title in TITLES:
            self.assertEqual(text.count(title), 1, title)
            self.assertEqual(section.count(title), 1, title)
        self.assertNotIn("InfraUpgrade", text)
        self.assertNotIn("Infra upgrade", text)
        for status in ("No KB yet", "covered", "partial"):
            self.assertNotIn(status, section[section.find("New knowledge"):])

    def test_sumo_new_knowledge_is_empty(self):
        out = Path(tempfile.mkdtemp()) / "november_preview.html"
        subprocess.run(
            [sys.executable, "scripts/generate.py", "november", "2026",
             "--preview-html", str(out)],
            cwd=ROOT, check=True, timeout=90,
        )
        text = html.unescape(out.read_text())
        empty = "No Thunderbird for Android articles were new or substantially rewritten this month"
        desktop = text.find('id="sumo-desktop"')
        android_sumo = text.find('id="sumo-android"')
        k9 = text.find('id="k9-forum"')
        thundermail = text.find('id="thundermail"')
        reviews = text.find('id="android"')
        self.assertIn("New knowledge", text[thundermail:reviews])
        desktop_chunk = text[desktop:android_sumo]
        android_chunk = text[android_sumo:k9]
        # Desktop has Roland's November article; Android has none, so it shows the empty line.
        self.assertIn("New Email Address", desktop_chunk)
        self.assertNotIn(empty, desktop_chunk)
        self.assertIn(empty, android_chunk)
        self.assertNotIn(empty, text[thundermail:reviews])
