import copy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import generate  # noqa: E402


class K9FatalTests(unittest.TestCase):
    def test_preview_exits_when_k9_fetch_fails_and_no_cache(self):
        history = copy.deepcopy(generate.load_history(ROOT))
        history.get("2026-11", {}).pop("k9_discourse", None)
        out = Path(tempfile.mkdtemp()) / "november_preview.html"
        argv = ["generate.py", "november", "2026", "--preview-html", str(out)]
        with mock.patch.object(generate, "fetch_k9_discourse", return_value=None), \
                mock.patch.object(generate, "load_history", return_value=history), \
                mock.patch.object(sys, "argv", argv):
            with self.assertRaises(SystemExit) as ctx:
                generate.main()
        message = str(ctx.exception.code)
        self.assertNotIn(message, ("0", "None"))
        self.assertIn("K-9 Discourse fetch failed", message)
        self.assertIn("November 2026", message)
        self.assertFalse(out.exists())

    def test_cached_value_is_used_when_fetch_fails(self):
        history = {"2026-11": {"k9_discourse": {
            "total_topics": 10, "solved_pct": 10, "unanswered_pct": 50, "themes": {"Sync": 3},
        }}}
        with mock.patch.object(generate, "fetch_k9_discourse", return_value=None):
            k9 = generate.resolve_k9_discourse(history, "2026-11", "November", "2026")
        self.assertEqual(k9["total_topics"], 10)
        self.assertEqual(k9["top_themes"], [("Sync", 3)])


if __name__ == "__main__":
    unittest.main()
