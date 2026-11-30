import re
import sys
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import dashboard_visuals as viz


def _svgs(markup):
    return re.findall(r"<svg\b.*?</svg>", markup, flags=re.S)


def _assert_valid_svg(testcase, markup):
    svgs = _svgs(markup)
    testcase.assertTrue(svgs)
    for svg in svgs:
        ET.fromstring(svg)  # well-formed
    testcase.assertNotIn("http", " ".join(svgs).replace("http://www.w3.org", ""))


def _rows():
    rows = []
    for app, rating, text in (
        [("TB", 1, "push notifications broken")] * 6
        + [("TB", 3, "sync is slow")] * 2
        + [("TB", 5, "love the push sync")] * 5
        + [("K9", 2, "crash on start")] * 2
        + [("K9", 4, "great app")] * 7
    ):
        rows.append({"_app": app, "_rating": rating, "_text": text})
    return rows


class FrictionBandTests(unittest.TestCase):
    def test_band_counts_by_app_and_rating(self):
        bands = viz.theme_band_counts(_rows(), {"Push": r"push|sync", "Crash": r"crash"})
        self.assertEqual(bands["Push"]["TB"], {"1-2": 6, "3": 2, "4-5": 5})
        self.assertEqual(bands["Push"]["K9"], {"1-2": 0, "3": 0, "4-5": 0})
        self.assertEqual(bands["Crash"]["K9"]["1-2"], 2)

    def test_chart_suppresses_small_cells_and_withholds_total(self):
        bands = viz.theme_band_counts(_rows(), {"Push": r"push|sync", "Crash": r"crash"})
        out = viz.friction_bands_html(bands, "October", 13, 9)
        _assert_valid_svg(self, out)
        self.assertIn("n&lt;5", out)
        self.assertIn("total withheld", out)  # 2 of TB Push is a suppressed band
        self.assertIn("Other themes", out)  # Crash has <5 in both apps
        self.assertNotIn("crash on start", out)

    def test_empty_input_renders_nothing(self):
        self.assertEqual(viz.friction_bands_html(None, "October", 0, 0), "")
        self.assertEqual(viz.friction_bands_html({}, "October", 0, 0), "")


class VolumeWaterfallTests(unittest.TestCase):
    def test_deltas_add_up_and_labels_present(self):
        z = {"total_tickets": 991, "donor_tickets": 417, "tbpro_tickets": 421, "appstore_tickets": 153}
        p = {"total_tickets": 1001, "donor_tickets": 344, "tbpro_tickets": 489, "appstore_tickets": 168}
        out = viz.volume_waterfall_html(z, p, "October", "September")
        _assert_valid_svg(self, out)
        for text in ("+73", "-68", "-15", "1,001", "991", "Donor Support"):
            self.assertIn(text, out)
        self.assertNotIn("Other (derived)", out)

    def test_untracked_remainder_becomes_derived_other(self):
        z = {"total_tickets": 120, "donor_tickets": 50, "tbpro_tickets": 40, "appstore_tickets": 10}
        p = {"total_tickets": 100, "donor_tickets": 40, "tbpro_tickets": 40, "appstore_tickets": 10}
        out = viz.volume_waterfall_html(z, p, "May", "April")
        self.assertIn("Other (derived)", out)

    def test_brand_under_five_is_rolled_into_other(self):
        z = {"total_tickets": 100, "donor_tickets": 60, "tbpro_tickets": 37, "appstore_tickets": 3}
        p = {"total_tickets": 100, "donor_tickets": 50, "tbpro_tickets": 46, "appstore_tickets": 4}
        out = viz.volume_waterfall_html(z, p, "May", "April")
        self.assertNotIn("App Store Reviews", out)
        self.assertIn("incl. n&lt;5", out)

    def test_missing_totals_render_nothing(self):
        self.assertEqual(viz.volume_waterfall_html({"donor_tickets": 3}, {}, "May", "April"), "")


class TrendStripTests(unittest.TestCase):
    HISTORY = {
        f"2026-{m:02d}": {
            "zendesk": {"overall_csat": 80 + m, "donor_csat": 70 + m, "tbpro_csat": 90, "total_tickets": 500 + m},
            "play_store": {"tb_avg_rating": 3.5 + m / 100, "k9_avg_rating": 3.4},
            "sumo": {"desktop_solved_rate": 60, "android_solved_rate": 65},
        }
        for m in range(1, 11)
    }

    def test_six_months_with_june_break(self):
        series = viz.build_trend_series(self.HISTORY, "2026-10")
        self.assertEqual([k for k, _ in series], ["2026-05", "2026-06", "2026-07", "2026-08", "2026-09", "2026-10"])
        out = viz.trend_strip_html(series, "2026-10")
        _assert_valid_svg(self, out)
        self.assertIn("Dashed line = June 2026 export break", out)
        self.assertEqual(out.count("<svg"), 8)

    def test_month_missing_from_history_uses_live_values(self):
        series = viz.build_trend_series(self.HISTORY, "2026-11", {("zendesk", "total_tickets"): 777})
        self.assertEqual(series[-1][0], "2026-11")
        self.assertEqual(series[-1][1][("zendesk", "total_tickets")], 777)

    def test_no_break_marker_when_all_months_after_june(self):
        series = viz.build_trend_series(self.HISTORY, "2026-10", months=3)
        self.assertNotIn("Dashed line", viz.trend_strip_html(series, "2026-10"))

    def test_sparse_history_does_not_crash(self):
        self.assertEqual(viz.trend_strip_html(viz.build_trend_series({}, "2026-10"), "2026-10"), "")


class CsatFunnelTests(unittest.TestCase):
    def test_counts_parsed_and_surveyed_derived(self):
        c = viz.csat_counts(76.5, None, ["Donor CSAT 76.5% on 17 ratings (13 Good, 4 Bad; 37% response rate)"])
        self.assertEqual((c["rated"], c["good"], c["bad"], c["rate"]), (17, 13, 4, 37.0))
        self.assertEqual(c["surveyed"], 46)
        self.assertEqual(c["derived"], {"surveyed"})

    def test_all_good_note(self):
        c = viz.csat_counts(100, None, ["100% on 51 ratings (52% response rate). All 51 are Good."])
        self.assertEqual((c["rated"], c["good"], c["bad"]), (51, 51, 0))
        self.assertIn("bad", c["derived"])

    def test_yaml_counts_block_wins_and_is_not_derived(self):
        c = viz.csat_counts(80, {"rated": 40, "good": 32, "bad": 8, "surveyed": 90}, ["12 ratings"])
        self.assertEqual((c["rated"], c["surveyed"], c["derived"]), (40, 90, set()))

    def test_funnel_shows_n_on_every_bar_and_small_sample_caveat(self):
        c = viz.csat_counts(76.5, None, ["76.5% on 17 ratings (13 Good, 4 Bad; 37% response rate)"])
        out = viz.csat_funnel_html("Donor CSAT", 76.5, c, "Source: test")
        _assert_valid_svg(self, out)
        for text in ("n≈46 (derived)", "n=17", "n=13", "n&lt;5", "Small sample", "Derived, not stored"):
            self.assertIn(text, out)

    def test_no_small_sample_caveat_at_thirty_or_more(self):
        c = viz.csat_counts(90, {"rated": 40, "good": 36, "bad": 4, "surveyed": 90}, [])
        self.assertNotIn("Small sample", viz.csat_funnel_html("X", 90, c, "s"))

    def test_missing_n_is_labelled_not_invented(self):
        c = viz.csat_counts(94.8, None, [None])
        out = viz.csat_funnel_html("Thundermail CSAT", 94.8, c, "Source: test")
        self.assertIn("n not stored", out)
        self.assertEqual(viz.csat_funnel_html("X", None, c, "s"), "")

    def test_fewer_than_five_ratings_suppressed(self):
        c = viz.csat_counts(100, {"rated": 3, "good": 3, "bad": 0}, [])
        out = viz.csat_funnel_html("X", 100, c, "s")
        self.assertIn("n&lt;5 ratings", out)
        self.assertNotIn("n=3", out)


if __name__ == "__main__":
    unittest.main()
