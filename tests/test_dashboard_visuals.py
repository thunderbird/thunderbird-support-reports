import re
import sys
import tempfile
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
        self.assertIn("Totals withheld", out)  # 2 of TB Push is a suppressed band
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
        self.assertIn("Other is derived", out)

    def test_brand_under_five_is_rolled_into_other(self):
        z = {"total_tickets": 100, "donor_tickets": 60, "tbpro_tickets": 37, "appstore_tickets": 3}
        p = {"total_tickets": 100, "donor_tickets": 50, "tbpro_tickets": 46, "appstore_tickets": 4}
        out = viz.volume_waterfall_html(z, p, "May", "April")
        self.assertNotIn("App Store Reviews", out)
        self.assertIn("suppressed", out)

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
        self.assertEqual(out.count("<svg"), 8)  # group="all" keeps the original eight panels

    def test_top_group_has_six_panels_and_no_play_store(self):
        series = viz.build_trend_series(self.HISTORY, "2026-10")
        out = viz.trend_strip_html(series, "2026-10", group="top")
        _assert_valid_svg(self, out)
        self.assertEqual(out.count("<svg"), 6)
        for title in ("Overall CSAT", "Donor CSAT", "Thundermail CSAT", "Zendesk ticket volume",
                      "SUMO solved rate: Desktop", "SUMO solved rate: Android"):
            self.assertIn(title, out)
        self.assertNotIn("Play Store rating", " ".join(_svgs(out)))  # no rating panel (the legend may mention Play Store)
        self.assertIn("Dashed line = June 2026", out)

    def test_android_group_has_only_tb_and_k9_rating_panels_with_break(self):
        series = viz.build_trend_series(self.HISTORY, "2026-10")
        out = viz.trend_strip_html(series, "2026-10", group="android")
        _assert_valid_svg(self, out)
        self.assertEqual(out.count("<svg"), 2)
        self.assertIn("TB Play Store rating", out)
        self.assertIn("K-9 Play Store rating", out)
        self.assertIn("Dashed line = June 2026 export break", out)
        self.assertIn('id="viz-trend-android"', out)
        self.assertNotIn("CSAT", out)
        self.assertNotIn("SUMO", out)

    def test_android_group_without_play_store_history_renders_nothing(self):
        history = {k: {"zendesk": v["zendesk"], "sumo": v["sumo"]} for k, v in self.HISTORY.items()}
        series = viz.build_trend_series(history, "2026-10")
        self.assertEqual(viz.trend_strip_html(series, "2026-10", group="android"), "")
        self.assertEqual(viz.trend_strip_html(viz.build_trend_series({}, "2026-10"), "2026-10", group="android"), "")
        self.assertEqual(viz.trend_strip_html(series, "2026-10", group="top").count("<svg"), 6)

    def test_android_group_uses_live_current_month_values(self):
        series = viz.build_trend_series(
            {}, "2026-10", {("play_store", "tb_avg_rating"): 4.01, ("play_store", "k9_avg_rating"): 3.2})
        # One month only: not enough to draw a trend, and must not crash.
        self.assertEqual(viz.trend_strip_html(series, "2026-10", group="android"), "")

    def test_unknown_group_is_rejected(self):
        with self.assertRaises(ValueError):
            viz.trend_strip_html(viz.build_trend_series(self.HISTORY, "2026-10"), "2026-10", group="bottom")

    def test_month_missing_from_history_uses_live_values(self):
        series = viz.build_trend_series(self.HISTORY, "2026-11", {("zendesk", "total_tickets"): 777})
        self.assertEqual(series[-1][0], "2026-11")
        self.assertEqual(series[-1][1][("zendesk", "total_tickets")], 777)

    def test_no_break_marker_when_all_months_after_june(self):
        series = viz.build_trend_series(self.HISTORY, "2026-10", months=3)
        self.assertNotIn("Dashed line", viz.trend_strip_html(series, "2026-10"))

    def test_sparse_history_does_not_crash(self):
        self.assertEqual(viz.trend_strip_html(viz.build_trend_series({}, "2026-10"), "2026-10"), "")


class TrendPlacementTests(unittest.TestCase):
    """generate.py wiring: Play Store rating panels live in the Android section, not the top strip."""

    GENERATE = (Path(__file__).parents[1] / "scripts" / "generate.py").read_text(encoding="utf-8")

    def test_generate_requests_top_and_android_groups(self):
        self.assertIn('viz.trend_strip_html(trend_series, month_prefix, group="top")', self.GENERATE)
        self.assertIn('viz.trend_strip_html(trend_series, month_prefix, group="android")', self.GENERATE)
        self.assertIn("android_body += rating_trend_chart", self.GENERATE)

    def test_rendered_page_layout(self):
        # Rebuild the two fragments the way generate.py does and check where each lands.
        series = viz.build_trend_series(TrendStripTests.HISTORY, "2026-10")
        top = viz.trend_strip_html(series, "2026-10", group="top")
        android = viz.trend_strip_html(series, "2026-10", group="android")
        page = f'<section id="ribbon">{top}</section><section id="android">{android}</section>'
        ribbon, android_section = page.split('<section id="android">')
        self.assertNotIn("Play Store rating", " ".join(_svgs(ribbon)))
        self.assertEqual(ribbon.count("<svg"), 6)
        self.assertIn("TB Play Store rating", android_section)
        self.assertIn("K-9 Play Store rating", android_section)
        self.assertNotIn("Overall CSAT", android_section)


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


def _all_markup_clean_of_hatch(testcase, markup):
    for banned in ("<pattern", "patternFill", "pattern-fill", "url(#", "hatch", "patternTransform"):
        testcase.assertNotIn(banned, markup)


class NoHatchTests(unittest.TestCase):
    def _friction(self):
        bands = viz.theme_band_counts(_rows(), {"Push": r"push|sync", "Crash": r"crash"})
        return viz.friction_bands_html(bands, "October", 13, 9)

    def test_friction_has_no_hatch_pattern(self):
        _all_markup_clean_of_hatch(self, self._friction())

    def test_csat_funnels_have_no_hatch_pattern(self):
        small = viz.csat_counts(76.5, None, ["76.5% on 17 ratings (13 Good, 4 Bad; 37% response rate)"])
        tiny = viz.csat_counts(100, {"rated": 3, "good": 3, "bad": 0}, [])
        cards = [viz.csat_funnel_html("A", 76.5, small, "s"), viz.csat_funnel_html("B", 100, tiny, "s")]
        _all_markup_clean_of_hatch(self, viz.csat_funnels_block(cards))
        _all_markup_clean_of_hatch(self, viz.VIZ_CSS)

    def test_suppressed_cells_use_flat_grey_class(self):
        out = self._friction()
        self.assertIn('class="f-supp"', out)
        self.assertIn(".viz .f-supp{fill:var(--color-text-muted)", viz.VIZ_CSS)
        # No text is drawn on a grey stub: every n<5 label is a separate text element.
        self.assertRegex(out, r'class="chip"[^>]*>(?:[^<]*n&lt;5)')
        small = viz.csat_counts(76.5, None, ["76.5% on 17 ratings (13 Good, 4 Bad; 37% response rate)"])
        funnel = viz.csat_funnel_html("Donor", 76.5, small, "s")
        self.assertIn('class="f-supp"', funnel)
        self.assertIn("Bad n&lt;5", funnel)

    def test_totals_withheld_note_appears_once_per_theme(self):
        rows = [{"_app": a, "_rating": r, "_text": "push"} for a, r in
                [("TB", 1)] * 8 + [("TB", 3)] * 2 + [("K9", 1)] * 8 + [("K9", 5)] * 2]
        bands = viz.theme_band_counts(rows, {"Push": r"push"})
        out = viz.friction_bands_html(bands, "October", 10, 10)
        self.assertEqual(out.count("Totals withheld"), 1)  # both apps withheld, one note
        self.assertNotIn("total withheld", out)


class CsatFunnelSizeTests(unittest.TestCase):
    def _svg(self, counts_block):
        c = viz.csat_counts(76.5, counts_block, ["76.5% on 17 ratings (13 Good, 4 Bad; 37% response rate)"] if counts_block is None else [])
        return _svgs(viz.csat_funnel_html("Donor", 76.5, c, "s"))[0]

    def test_bars_stay_inside_the_viewbox_and_top_bar_is_capped(self):
        for block in (None, {"rated": 40, "good": 36, "bad": 4}, {"rated": 40, "good": 20, "bad": 20, "surveyed": 90}):
            svg = self._svg(block)
            vb = [float(v) for v in re.search(r'viewBox="([^"]+)"', svg).group(1).split()]
            width = vb[2]
            rects = [(float(x), float(w)) for x, w in re.findall(r'<rect x="([\d.]+)"[^>]*width="([\d.]+)"', svg)]
            self.assertTrue(rects)
            for x, w in rects:
                self.assertGreaterEqual(x, 0)
                self.assertLessEqual(x + w, width)
            self.assertLess(max(w for _, w in rects), width)  # top bar narrower than the card
            self.assertLessEqual(width, 460)  # no wider than a regular chart panel

    def test_css_caps_funnel_card_and_svg(self):
        self.assertIn(".viz--csat .viz__card{max-width:460px}", viz.VIZ_CSS)
        self.assertIn(".viz--csat svg{width:100%;max-width:420px", viz.VIZ_CSS)

    def test_light_and_dark_label_tokens_exist(self):
        self.assertIn('[data-theme="light"]{--viz-on:#ffffff}', viz.VIZ_CSS)
        self.assertIn("--viz-on:#0d0c14", viz.VIZ_CSS)


def _boxes(svg):
    """Rect boxes and estimated text boxes (x0, y0, x1, y1, text, cls) from a funnel SVG."""
    import html as _html
    rects = [(float(x), float(y), float(x) + float(w), float(y) + float(h), cls)
             for x, y, w, h, cls in re.findall(r'<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)"[^>]*class="([^"]*)"', svg)]
    texts = []
    for m in re.finditer(r'<text class="(\w+)" x="([\d.]+)" y="([\d.]+)" font-size="(\d+)"([^>]*)>([^<]*)</text>', svg):
        cls, x, y, fs, rest, txt = m.groups()
        x, y, fs = float(x), float(y), float(fs)
        w = len(_html.unescape(txt)) * fs * 0.62  # conservative width estimate
        x0 = x - w / 2 if "middle" in rest else x
        texts.append((x0, y - fs * 0.8, x0 + w, y + fs * 0.2, _html.unescape(txt), cls))
    return rects, texts


def _overlap(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


class ThundermailMissingCountsTests(unittest.TestCase):
    SENTENCE_BITS = ("Sample size (n) is not stored", "cannot be drawn", "Treat the rate as directional", "n not stored")

    def test_thundermail_omits_panel_and_sentence_when_counts_missing(self):
        c = viz.csat_counts(94.8, None, [None])
        out = viz.csat_funnel_section("Thundermail CSAT", 94.8, c, "s", "Thundermail CSAT funnel", omit_if_counts_missing=True)
        self.assertEqual(out, "")

    def test_thundermail_with_counts_still_draws(self):
        c = viz.csat_counts(97.9, None, ["47 Good, 1 Bad"])
        out = viz.csat_funnel_section("Thundermail CSAT", 97.9, c, "s", "Thundermail CSAT funnel", omit_if_counts_missing=True)
        self.assertIn("n=48", out)
        for bit in self.SENTENCE_BITS:
            self.assertNotIn(bit, out)

    def test_default_behaviour_unchanged_for_other_callers(self):
        c = viz.csat_counts(94.8, None, [None])
        out = viz.csat_funnel_section("Donor", 94.8, c, "s", "Donor CSAT funnel")
        self.assertIn("Sample size (n) is not stored", out)


class ThundermailNoDerivedTextTests(unittest.TestCase):
    def _tm(self):
        c = viz.csat_counts(97.9, {"rated": 48, "good": 47, "bad": 1, "response_rate_pct": 33.8}, [])
        self.assertIn("surveyed", c["derived"])
        return viz.csat_funnel_section("Thundermail CSAT", 97.9, c, "Source: test", "Thundermail CSAT funnel",
                                       omit_if_counts_missing=True, note_derived=False)

    def test_thundermail_section_omits_derived_and_directional_text(self):
        out = self._tm()
        self.assertIn("n=48", out)
        self.assertIn("n≈142 (estimated)", out)
        for banned in ("Derived", "(derived)", "Derived, not stored", "directional", "not stored"):
            self.assertNotIn(banned, out)

    def test_thundermail_surveyed_caption_says_estimated_not_derived(self):
        out = self._tm()
        self.assertIn("n≈142 (estimated)", out)
        self.assertIn("Estimated surveys:", out)
        self.assertIn("rated ÷ response rate", out)
        self.assertNotIn("derived", re.sub(r'class="[^"]*"', "", out).lower())

    def test_donor_default_keeps_derived_legend_and_footnote(self):
        c = viz.csat_counts(76.9, {"rated": 13, "good": 10, "bad": 3, "response_rate_pct": 9.8}, [])
        out = viz.csat_funnel_section("Donor", 76.9, c, "s", "Donor CSAT funnel")
        self.assertIn("Derived (not stored)", out)
        self.assertIn("Derived, not stored: surveyed", out)
        self.assertIn("n≈133 (derived)", out)
        self.assertIn("as directional", out)

    def test_methodology_sentence_not_generated_any_more(self):
        src = (Path(__file__).parents[1] / "scripts" / "usage_support_load.py").read_text()
        self.assertNotIn("contact rate is directional", src)


class CsatFunnelOverlapTests(unittest.TestCase):
    DONOR = ({"rated": 13, "good": 10, "bad": 3, "response_rate_pct": 9.8}, 76.9)
    TM = ({"rated": 48, "good": 47, "bad": 1, "response_rate_pct": 33.8}, 97.9)

    def _svg(self, case):
        block, pct = case
        c = viz.csat_counts(pct, block, [])
        return _svgs(viz.csat_funnel_html("CSAT", pct, c, "s"))[0]

    def test_no_label_overlaps_a_bar_or_another_label(self):
        for case in (self.DONOR, self.TM):
            svg = self._svg(case)
            width = float(re.search(r'viewBox="0 0 ([\d.]+)', svg).group(1))
            rects, texts = _boxes(svg)
            self.assertTrue(texts)
            for t in texts:
                self.assertLessEqual(t[2], width, t[4])
                self.assertGreaterEqual(t[0], 0, t[4])
                for r in rects:
                    self.assertFalse(_overlap(t, r), f"{t[4]!r} overlaps a bar")
            for i, a in enumerate(texts):
                for b in texts[i + 1:]:
                    self.assertFalse(_overlap(a, b), f"{a[4]!r} overlaps {b[4]!r}")

    def test_narrow_segments_use_chip_row_with_counts_and_outside_n_lt_5(self):
        svg = self._svg(self.DONOR)
        self.assertIn("Good n=10 · 77%", svg)
        self.assertIn("Bad n&lt;5", svg)
        self.assertIn("9.8% response rate", svg)
        self.assertIn('class="f-supp"', svg)
        self.assertNotIn('class="on"', svg)  # nothing is drawn inside a bar
        svg_tm = self._svg(self.TM)
        self.assertIn("Bad n&lt;5", svg_tm)  # 1 bad is suppressed
        self.assertIn("Good n=47 · 98%", svg_tm)
        self.assertIn("33.8% response rate", svg_tm)

    def test_wide_unsuppressed_segments_keep_inside_labels(self):
        c = viz.csat_counts(60, {"rated": 100, "good": 60, "bad": 40, "surveyed": 120}, [])
        svg = _svgs(viz.csat_funnel_html("X", 60, c, "s"))[0]
        self.assertIn('class="on"', svg)
        rects, texts = _boxes(svg)
        for t in (t for t in texts if t[5] == "on"):
            self.assertTrue(any(r[0] <= t[0] and t[2] <= r[2] and r[1] <= t[1] and t[3] <= r[3] for r in rects), t[4])


class ListingImageTypeTests(unittest.TestCase):
    PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
    JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 8

    def _write(self, name, data):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: [f.unlink() for f in d.iterdir()] and d.rmdir() if d.exists() else None)
        path = d / name
        path.write_bytes(data)
        return path

    def test_matching_files_pass(self):
        self.assertIsNone(viz.check_listing_image_type(self._write("a.png", self.PNG)))
        self.assertIsNone(viz.check_listing_image_type(self._write("b.jpg", self.JPEG)))
        self.assertIsNone(viz.check_listing_image_type(self._write("c.JPEG", self.JPEG)))

    def test_jpeg_with_png_extension_raises_naming_the_file(self):
        path = self._write("october-play-console.png", self.JPEG)
        with self.assertRaises(ValueError) as ctx:
            viz.check_listing_image_type(path)
        msg = str(ctx.exception)
        self.assertIn("october-play-console.png", msg)
        self.assertIn("JPEG", msg)
        self.assertIn("re-saved", msg)

    def test_png_with_jpg_extension_raises(self):
        with self.assertRaises(ValueError):
            viz.check_listing_image_type(self._write("x.jpg", self.PNG))

    def test_check_does_not_modify_the_file(self):
        path = self._write("y.png", self.JPEG)
        before = (path.read_bytes(), path.stat().st_mtime_ns)
        with self.assertRaises(ValueError):
            viz.check_listing_image_type(path)
        self.assertEqual((path.read_bytes(), path.stat().st_mtime_ns), before)
        self.assertEqual([p.name for p in path.parent.iterdir()], ["y.png"])

    def test_generate_wires_check_with_nov_2026_cutoff(self):
        gen = TrendPlacementTests.GENERATE
        self.assertIn("viz.check_listing_image_type(shot_path)", gen)
        self.assertIn(">= (2026, 11)", gen)


if __name__ == "__main__":
    unittest.main()
