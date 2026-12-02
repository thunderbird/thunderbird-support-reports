import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import featureos_snapshot as fos


def post(i, votes, status="Incoming"):
    return {
        "id": i,
        "slug": f"idea-{i}",
        "title": f"Idea {i}",
        "votes_count": votes,
        "custom_status": {"title": status},
        "updated_at": "2026-12-01T00:00:00Z",
    }


def paged(pages):
    """Return a fake fetch_page(page) serving `pages`, then empty; records calls."""
    calls = []

    def fetch(page):
        calls.append(page)
        return pages[page - 1] if page <= len(pages) else []

    fetch.calls = calls
    return fetch


class PagingTests(unittest.TestCase):
    def test_paging_stops_on_empty_page(self):
        fetch = paged([[post(1, 1), post(2, 2)], [post(3, 3)]])
        ideas = fos.fetch_featureos_ideas(fetch_page=fetch, sleep=lambda _: None)
        self.assertEqual(len(ideas), 3)
        self.assertEqual(fetch.calls, [1, 2, 3])  # page 3 was empty, nothing after

    def test_sorted_by_votes_descending_across_pages(self):
        fetch = paged([[post(1, 5), post(2, 1)], [post(3, 9), post(4, 5)]])
        ideas = fos.fetch_featureos_ideas(fetch_page=fetch, sleep=lambda _: None)
        self.assertEqual([i["votes"] for i in ideas], [9, 5, 5, 1])

    def test_output_shape_and_duplicate_posts_dropped(self):
        fetch = paged([[post(1, 4, "Landed!")], [post(1, 4, "Landed!")]])
        ideas = fos.fetch_featureos_ideas(fetch_page=fetch, sleep=lambda _: None)
        self.assertEqual(
            ideas,
            [{"slug": "idea-1", "title": "Idea 1", "votes": 4,
              "status": "Landed!", "updated_at": "2026-12-01T00:00:00Z"}],
        )

    def test_failure_returns_none_not_partial(self):
        def fetch(page):
            if page == 2:
                raise FileNotFoundError
            return [post(1, 1)]

        self.assertIsNone(fos.fetch_featureos_ideas(fetch_page=fetch, sleep=lambda _: None))


class VoteSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        (Path(self.tmp.name) / "data").mkdir()
        self.hist = Path(self.tmp.name) / "data" / "history.json"
        self.hist.write_text(json.dumps({"2026-10": {"keep": 1}, "featureos_status": {"x": 1}}))
        self.ideas = [
            {"slug": "a", "title": "A", "votes": 7, "status": "Incoming", "updated_at": ""},
            {"slug": "b", "title": "B", "votes": 2, "status": None, "updated_at": ""},
        ]

    def test_snapshot_shape_and_existing_keys_untouched(self):
        ts = "2026-12-02T14:00:00Z"
        history, entry = fos.capture_vote_snapshot(self.tmp.name, ideas=self.ideas, captured_at=ts)
        saved = json.loads(self.hist.read_text())
        self.assertEqual(saved["2026-10"], {"keep": 1})
        self.assertEqual(saved["featureos_status"], {"x": 1})
        self.assertEqual(len(saved["featureos_votes"]), 1)
        cap = saved["featureos_votes"][0]
        self.assertEqual(cap["date"], "2026-12-02")
        self.assertEqual(cap["captured_at"], ts)
        self.assertEqual(
            cap["ideas"][0],
            {"slug": "a", "votes": 7, "status": "Incoming", "captured_at": ts},
        )
        self.assertEqual(len(cap["ideas"]), 2)

    def test_same_day_capture_replaces(self):
        fos.capture_vote_snapshot(self.tmp.name, ideas=self.ideas, captured_at="2026-12-02T08:00:00Z")
        newer = [dict(self.ideas[0], votes=9)]
        fos.capture_vote_snapshot(self.tmp.name, ideas=newer, captured_at="2026-12-02T20:00:00Z")
        fos.capture_vote_snapshot(self.tmp.name, ideas=self.ideas, captured_at="2026-12-03T08:00:00Z")
        caps = json.loads(self.hist.read_text())["featureos_votes"]
        self.assertEqual([c["date"] for c in caps], ["2026-12-02", "2026-12-03"])
        self.assertEqual(caps[0]["captured_at"], "2026-12-02T20:00:00Z")
        self.assertEqual(caps[0]["ideas"][0]["votes"], 9)

    def test_failed_fetch_writes_nothing(self):
        before = self.hist.read_text()
        orig = fos.fetch_featureos_ideas
        fos.fetch_featureos_ideas = lambda: None
        try:
            _, entry = fos.capture_vote_snapshot(self.tmp.name)
        finally:
            fos.fetch_featureos_ideas = orig
        self.assertIsNone(entry)
        self.assertEqual(self.hist.read_text(), before)


if __name__ == "__main__":
    unittest.main()
