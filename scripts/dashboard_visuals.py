"""
Inline-SVG visuals for the monthly dashboard (scripts/generate.py).

Four charts, all computed from data generate.py already reads:

  trend_strip_html      six-month sparklines from data/history.json. group="top" is the CSAT / volume /
                        SUMO strip at the top of the dashboard; group="android" is the TB and K-9 Play Store
                        rating pair that lives inside the Android Reviews section; group="all" is both.
  volume_waterfall_html month-over-month Zendesk volume change by brand (YAML zendesk + prev)
  friction_bands_html   friction themes by rating band, TB (incl. beta) vs K-9 (Play Store CSVs)
  csat_funnel_html      surveyed -> rated -> Good / Bad for one CSAT (donor or Thundermail)

Rules every chart follows:
  * Inline SVG only. No CDN, no external JS, no external fonts (Inter with a system fallback).
  * Colours come from the dashboard's Bolt tokens (--color-*, --c-*), so dark / light mode
    switching just works. Bar labels use --viz-on, defined in VIZ_CSS.
  * Aggregate counts only. Any count under 5 is shown as "n<5" or rolled into "Other".
    No customer text is ever read by this module.
  * Every function returns "" when its inputs are missing, so older months still render.

Importable without side effects; no network access. The only file read is the 8-byte magic-number
check in check_listing_image_type, and nothing is ever written.
"""
import html
import math
import re
from pathlib import Path

SUPPRESS_BELOW = 5          # any displayed count under this becomes "n<5"
CHIP_BELOW = 60              # funnel Good/Bad segments narrower than this (px) get a chip row instead of inside text
SMALL_SAMPLE_BELOW = 30     # CSAT ratings under this get a small-sample caveat
EXPORT_BREAK = "2026-06"    # first month of GCS bucket exports (Jan-May were manual downloads)
MONTH_ABBR = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

VIZ_CSS = """
/* CSS REGION: dashboard visuals */
:root,[data-theme="dark"]{--viz-on:#0d0c14}[data-theme="light"]{--viz-on:#ffffff}
.viz{margin-top:var(--space-24)}.viz__title{font-size:.7rem;font-weight:700;text-transform:uppercase;letter-spacing:.1em;color:var(--chapter-color,var(--color-primary));margin:0 0 4px}.viz__sub{margin:0 0 var(--space-12);color:var(--color-text-secondary);font-size:.82rem}
.viz__card{background:var(--color-surface-raised);border:1px solid var(--color-surface-border);border-radius:var(--radius-md);padding:var(--space-16)}
.viz__grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:var(--space-12)}.viz__pair{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:var(--space-12)}
.viz__legend{display:flex;flex-wrap:wrap;gap:6px 16px;margin:0 0 var(--space-12);font-size:.72rem;color:var(--color-text-muted)}.viz__legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}
.viz__foot{margin:var(--space-12) 0 0;font-size:.72rem;line-height:1.5;color:var(--color-text-muted)}.viz__foot p{margin:3px 0}
.viz__caveat{margin-top:var(--space-12);padding:8px 12px;font-size:.78rem;border-left:3px solid var(--c-rrr);background:var(--color-surface-lower);border-radius:0 var(--radius-sm) var(--radius-sm) 0;color:var(--color-text-secondary)}
.viz svg{display:block;width:100%;height:auto}.viz svg text{font-family:Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;fill:var(--color-text-base)}.viz svg .mut{fill:var(--color-text-muted)}.viz svg .on{fill:var(--viz-on)}
.viz .f-pri{fill:var(--color-primary)}.viz .f-bad{fill:var(--color-critical)}.viz .f-good{fill:var(--color-success)}.viz .f-mid{fill:var(--c-rrr)}.viz .f-acc{fill:var(--c-android)}.viz .f-alt{fill:var(--c-k9-forum)}
.viz .s-pri{stroke:var(--color-primary)}.viz .s-acc{stroke:var(--c-android)}.viz .s-good{stroke:var(--color-success)}.viz .s-alt{stroke:var(--c-k9-forum)}.viz .s-grid{stroke:var(--color-surface-border)}.viz .s-mut{stroke:var(--color-text-muted)}
.viz .f-supp{fill:var(--color-text-muted);fill-opacity:.4}.viz svg .chip{font-weight:600}.viz svg .lbl{fill:var(--color-text-base)}
.viz--csat .viz__pair{grid-template-columns:repeat(auto-fit,minmax(260px,460px))}.viz--csat .viz__card{max-width:460px}.viz--csat svg{width:100%;max-width:420px;margin:0 auto}
.viz .derived{opacity:.55}.viz .solid{opacity:.92}
.viz .sw-pri{background:var(--color-primary)}.viz .sw-bad{background:var(--color-critical)}.viz .sw-good{background:var(--color-success)}.viz .sw-mid{background:var(--c-rrr)}.viz .sw-supp{background:var(--color-text-muted);opacity:.4}.viz .sw-derived{background:var(--color-primary);opacity:.55}
"""


# ── small helpers ─────────────────────────────────────────────────────────────

def _e(value):
    return html.escape(str(value), quote=True)


def _is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _month_label(key, show_year):
    m = int(key[5:7])
    label = MONTH_ABBR[m - 1]
    return f"{label} ’{key[2:4]}" if show_year else label


def _foot(paragraphs):
    return '<div class="viz__foot">' + "".join(f"<p>{p}</p>" for p in paragraphs if p) + "</div>"


def _wrap(title, subtitle, inner, footnotes, viz_id):
    return (
        f'<div class="viz" id="{viz_id}"><h3 class="viz__title">{_e(title)}</h3>'
        f'<p class="viz__sub">{_e(subtitle)}</p>{inner}{_foot(footnotes)}</div>'
    )


# ── 1. Six-month trend strip ──────────────────────────────────────────────────

# (title, (section, key), unit, decimals, fill class, stroke class, history path)
TREND_PANELS = [
    ("Overall CSAT", ("zendesk", "overall_csat"), "%", 1, "f-pri", "s-pri"),
    ("Donor CSAT", ("zendesk", "donor_csat"), "%", 1, "f-pri", "s-pri"),
    ("Thundermail CSAT", ("zendesk", "tbpro_csat"), "%", 1, "f-pri", "s-pri"),
    ("TB Play Store rating", ("play_store", "tb_avg_rating"), "★", 2, "f-acc", "s-acc"),
    ("K-9 Play Store rating", ("play_store", "k9_avg_rating"), "★", 2, "f-acc", "s-acc"),
    ("Zendesk ticket volume", ("zendesk", "total_tickets"), "", 0, "f-good", "s-good"),
    ("SUMO solved rate: Desktop", ("sumo", "desktop_solved_rate"), "%", 0, "f-alt", "s-alt"),
    ("SUMO solved rate: Android", ("sumo", "android_solved_rate"), "%", 0, "f-alt", "s-alt"),
]


# Which panels render where. Panels whose history section is play_store belong to the Android
# Reviews section; everything else stays in the top strip.
TREND_GROUPS = ("all", "top", "android")


def _panel_in_group(path, group):
    is_android = path[0] == "play_store"
    return group == "all" or (group == "android") == is_android


def build_trend_series(history, month_prefix, live=None, months=6):
    """Last `months` monthly records ending at month_prefix, from history.json.

    `live` overrides/adds the current month with values generate.py just computed
    ({(section, key): value}), so a month not yet written to history still renders.
    Returns [(month_key, {(section, key): value-or-None})].
    """
    history = history or {}
    keys = sorted(k for k in history if re.match(r"^\d{4}-\d{2}$", k) and k <= month_prefix)
    if month_prefix not in keys:
        keys.append(month_prefix)
    keys = keys[-months:]
    series = []
    for key in keys:
        entry = history.get(key) or {}
        vals = {}
        for _, path, *_rest in TREND_PANELS:
            section, name = path
            vals[path] = (entry.get(section) or {}).get(name)
        if key == month_prefix and live:
            for path, value in live.items():
                if value is not None:
                    vals[path] = value
        series.append((key, vals))
    return series


def trend_strip_html(series, month_prefix, group="all"):
    """Small-multiple sparklines. Dashed marker where the GCS export begins.

    group="top"     the six non-Play-Store panels (CSAT x3, Zendesk volume, SUMO x2)
    group="android" the two Play Store rating panels (TB, K-9), for the Android Reviews section
    group="all"     all eight (previous behaviour)
    Returns "" when there is too little history to draw anything.
    """
    if group not in TREND_GROUPS:
        raise ValueError(f"group must be one of {TREND_GROUPS}, got {group!r}")
    if not series or len(series) < 2:
        return ""
    keys = [k for k, _ in series]
    show_year = len({k[:4] for k in keys}) > 1
    labels = [_month_label(k, show_year) for k in keys]
    has_break = keys[0] < EXPORT_BREAK <= keys[-1]
    break_idx = next((i for i, k in enumerate(keys) if k >= EXPORT_BREAK), None) if has_break else None

    PW, PH = 320, 130
    x0, x1, y0, y1 = 14, PW - 108, 40, PH - 26
    n = len(keys)
    cells = []
    drawn = 0
    for title, path, unit, dec, fill_c, stroke_c in TREND_PANELS:
        if not _panel_in_group(path, group):
            continue
        vals = [v.get(path) for _, v in series]
        pts = [(i, float(v)) for i, v in enumerate(vals) if _is_num(v)]

        def fmt(v):
            return f"{v:.2f}★" if unit == "★" else f"{v:,.{dec}f}{unit}"

        if len(pts) < 2:
            svg = (
                f'<svg viewBox="0 0 {PW} {PH}" role="img" aria-label="{_e(title)}: not enough history">'
                f'<text x="14" y="18" font-size="13" font-weight="600">{_e(title)}</text>'
                f'<text class="mut" x="14" y="70" font-size="11">Not enough months in history</text></svg>'
            )
            cells.append(f'<div class="viz__card">{svg}</div>')
            continue
        drawn += 1
        lo, hi = min(v for _, v in pts), max(v for _, v in pts)
        if hi == lo:
            lo, hi = lo - 1, hi + 1
        pad = (hi - lo) * 0.18
        lo, hi = lo - pad, hi + pad

        def X(i):
            return x0 + (x1 - x0) * i / (n - 1)

        def Y(v):
            return y1 - (y1 - y0) * (v - lo) / (hi - lo)

        d = " ".join(("M" if k == 0 else "L") + f"{X(i):.1f},{Y(v):.1f}" for k, (i, v) in enumerate(pts))
        last_i, last_v = pts[-1]
        first_i, first_v = pts[0]
        delta = last_v - first_v
        delta_txt = (f"{delta:+.2f}" if dec == 2 else f"{delta:+,.{dec}f}") + ("" if unit in ("", "★") else " pts")
        svg = (
            f'<svg viewBox="0 0 {PW} {PH}" role="img" aria-label="{_e(title)} trend, latest {_e(fmt(last_v))}">'
            f'<text x="14" y="18" font-size="13" font-weight="600">{_e(title)}</text>'
        )
        if break_idx:
            bx = (X(break_idx - 1) + X(break_idx)) / 2
            svg += (
                f'<line x1="{bx:.1f}" y1="26" x2="{bx:.1f}" y2="{y1 + 6}" class="s-mut" '
                f'stroke-dasharray="4 3" stroke-width="1.2"/>'
            )
        svg += f'<path d="{d}" fill="none" class="{stroke_c}" stroke-width="2.2" stroke-linejoin="round"/>'
        for i, v in pts:
            svg += f'<circle cx="{X(i):.1f}" cy="{Y(v):.1f}" r="{4 if i == last_i else 2.4}" class="{fill_c}"/>'
        svg += (
            f'<text x="{X(last_i) + 10:.1f}" y="{Y(last_v) + 5:.1f}" font-size="15" font-weight="700">{_e(fmt(last_v))}</text>'
            f'<text class="mut" x="{X(last_i) + 10:.1f}" y="{Y(last_v) + 20:.1f}" font-size="10">'
            f'{_e(delta_txt)} vs {_e(labels[first_i])}</text>'
        )
        for i, lab in enumerate(labels):
            svg += f'<text class="mut" x="{X(i):.1f}" y="{PH - 8}" font-size="9" text-anchor="middle">{_e(lab)}</text>'
        svg += "</svg>"
        cells.append(f'<div class="viz__card">{svg}</div>')
    if not drawn:
        return ""

    legend = ""
    if has_break:
        legend_txt = (
            "Dashed line = June 2026, when Play Store data moved from manual Play Console downloads (Jan–May) "
            "to GCS bucket exports. It is a shared time reference here; the Play Store rating trends are in the Android Reviews section."
            if group == "top" else
            "Dashed line = June 2026 export break: Play Store data moved from manual Play Console "
            "downloads (Jan–May) to GCS bucket exports (June onward)."
        )
        legend = f'<div class="viz__legend"><span>{legend_txt}</span></div>'
    if group == "android":
        foot = [
            f"Source: data/history.json (monthly Play Store averages calculated from the review exports fetched via gcloud from the GCS bucket, {_e(labels[0])} to {_e(labels[-1])}); "
            "the current month uses the values generate.py just calculated. Each panel has its own y-scale, so compare shapes, not heights. "
            f"Change is latest vs {_e(labels[0])}.",
        ]
        if has_break:
            foot.append(
                "The GCS vs manual export change mainly affects these panels: review counts and averages may differ across the dashed line."
            )
        return _wrap(
            "Six-month Play Store rating trend",
            "Where are the monthly average ratings for Thunderbird for Android and K-9 Mail heading?",
            f'{legend}<div class="viz__grid">{"".join(cells)}</div>',
            foot, "viz-trend-android",
        )
    foot = [
        f"Source: data/history.json (monthly zendesk and sumo values, {_e(labels[0])} to {_e(labels[-1])}); "
        "the current month uses the values generate.py just read. Each panel has its own y-scale, so compare shapes, not heights. "
        f"Change is latest vs {_e(labels[0])}.",
    ]
    if has_break and group == "all":
        foot.append(
            "The GCS vs manual export change mainly affects the Play Store rating panels; review counts and averages may "
            "differ across the dashed line. CSAT, volume and SUMO panels share the marker as a common time reference."
        )
    foot.append(
        "CSAT per-month sample sizes (n) are not stored in history, so small samples (for example Thundermail CSAT) can move "
        "a lot on a few ratings. SUMO is Roland’s solved rate. Volume is all Zendesk tickets including the App Store Reviews brand."
    )
    return _wrap(
        "Six-month trend",
        "Where are CSAT, volume and SUMO solved rate heading?" if group == "top"
        else "Where are CSAT, ratings, volume and SUMO solved rate heading?",
        f'{legend}<div class="viz__grid">{"".join(cells)}</div>',
        foot, "viz-trend",
    )


# ── 2. Volume waterfall ───────────────────────────────────────────────────────

def _nice_step(span, target_ticks=5):
    raw = max(span, 1) / target_ticks
    for step in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000, 10000):
        if step >= raw:
            return step
    return 10000


def volume_brands(z, p):
    """Brand ticket counts (prev, cur) from the YAML zendesk and prev blocks.

    App Store Reviews is stored under appstore_tickets, or the legacy replies_to_low_star.
    Returns (brands, total_prev, total_cur) or None when totals are missing.
    """
    def pick(block, *names):
        for name in names:
            v = (block or {}).get(name)
            if _is_num(v):
                return v
        return None

    spec = [
        ("Donor Support", ("donor_tickets",)),
        ("Thundermail", ("tbpro_tickets",)),
        ("App Store Reviews", ("appstore_tickets", "replies_to_low_star")),
    ]
    total_cur, total_prev = pick(z, "total_tickets"), pick(p, "total_tickets")
    if total_cur is None or total_prev is None:
        return None
    brands = []
    for label, names in spec:
        cur, prev = pick(z, *names), pick(p, *names)
        if cur is not None and prev is not None:
            brands.append((label, prev, cur))
    return brands, total_prev, total_cur


def volume_waterfall_html(z, p, month_cap, prev_month_cap):
    """Stacked columns from zero: brand composition of prior and current month ticket volume.

    The axis always starts at 0, so bar heights are proportional to ticket counts. Brands
    with either side under 5 are rolled into Other (suppression). Function name kept for callers.
    """
    got = volume_brands(z or {}, p or {})
    if not got:
        return ""
    brands, total_prev, total_cur = got
    shown = [(l, a, b) for l, a, b in brands if a >= SUPPRESS_BELOW and b >= SUPPRESS_BELOW]
    rolled = len(shown) != len(brands)
    if not shown:
        return ""
    other_prev = total_prev - sum(a for _, a, _ in shown)
    other_cur = total_cur - sum(b for _, _, b in shown)
    other_derived = bool(other_prev or other_cur)

    short = {"Donor Support": "Donor", "App Store Reviews": "App Store"}
    colour = {"Donor Support": ("f-good", "sw-good", None),
              "Thundermail": ("f-pri", "sw-pri", None),
              "App Store Reviews": ("f-acc", None, "var(--c-android)")}
    series = []
    for label, a, b in shown:
        fill, sw, sw_style = colour.get(label, ("f-alt", None, "var(--c-k9-forum)"))
        series.append((label, short.get(label, label), fill, sw, sw_style, a, b))
    if other_derived:
        series.append(("Other", "Other", "f-mid", "sw-mid", None, other_prev, other_cur))

    vmax_raw = max(total_prev, total_cur)
    step = _nice_step(vmax_raw / 4)
    vmax = math.ceil(vmax_raw * 1.08 / step) * step

    W, H = 900, 380
    ml, mr, mt, mb = 70, 20, 30, 70
    bw = 170
    bar_x = {0: 250, 1: 530}  # prior month column, current month column

    def Y(v):
        return mt + (H - mt - mb) * (1 - v / vmax)

    svg = f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Ticket volume by brand, {_e(prev_month_cap)} and {_e(month_cap)}, axis from zero">'
    t = 0
    while t <= vmax:
        svg += (
            f'<line x1="{ml}" x2="{W - mr}" y1="{Y(t):.1f}" y2="{Y(t):.1f}" class="s-grid"/>'
            f'<text class="mut" x="{ml - 8}" y="{Y(t) + 4:.1f}" font-size="11" text-anchor="end">{t:,}</text>'
        )
        t += step

    for col, (col_label, col_total) in enumerate([(prev_month_cap, total_prev), (month_cap, total_cur)]):
        x = bar_x[col]
        cum = 0
        for label, sname, fill, _sw, _style, a, b in series:
            v = a if col == 0 else b
            top, bot = Y(cum + v), Y(cum)
            svg += f'<rect x="{x}" y="{top:.1f}" width="{bw}" height="{max(bot - top, 2):.1f}" rx="2" class="{fill} solid"/>'
            mid = (top + bot) / 2 + 4
            if col == 0:
                svg += (f'<text x="{x - 10}" y="{mid:.1f}" font-size="12" font-weight="600" text-anchor="end">'
                        f'{_e(sname)} {v:,}</text>')
            else:
                delta = v - a
                pct = (100.0 * delta / a) if a else 0.0
                tail = f"({delta:+,}, {pct:+.1f}%)" if label != "Other" else f"({delta:+,})"
                svg += (f'<text x="{x + bw + 10}" y="{mid:.1f}" font-size="12" font-weight="600">'
                        f'{_e(sname)} {v:,} {tail}</text>')
            cum += v
        svg += (f'<text x="{x + bw / 2:.1f}" y="{Y(cum) - 9:.1f}" font-size="14" font-weight="700" '
                f'text-anchor="middle">{col_total:,}</text>')
        svg += (f'<text x="{x + bw / 2:.1f}" y="{H - mb + 20:.1f}" font-size="12" font-weight="600" '
                f'text-anchor="middle">{_e(col_label)} total</text>')
    overall = total_cur - total_prev
    pct_all = 100.0 * overall / total_prev if total_prev else 0.0
    svg += (f'<text x="{bar_x[1] + bw / 2:.1f}" y="{H - mb + 38:.1f}" font-size="11" text-anchor="middle" class="mut">'
            f'{overall:+,} overall ({pct_all:+.1f}%)</text>')
    svg += "</svg>"

    legend_items = []
    for label, _sname, _fill, sw, sw_style, _a, _b in series:
        if sw:
            legend_items.append(f'<span><i class="{sw}"></i>{_e(label)}</span>')
        else:
            legend_items.append(f'<span><i style="background:{sw_style}"></i>{_e(label)}</span>')
    legend = '<div class="viz__legend">' + "".join(legend_items) + "</div>"
    foot = [
        "Source: this month’s YAML zendesk block and the prior-month values (data/history.json, with the YAML prev block as a fallback). "
        "Counts are aggregate Zendesk ticket volumes by brand; no ticket text.",
        "Axis starts at zero, so bar heights are proportional to ticket counts.",
    ]
    if other_derived:
        foot.append(
            "Other is derived: total minus the brands shown, so it also holds any brand not tracked in the YAML"
            + (" and any brand with a count under 5 (suppressed)." if rolled else ".")
        )
    elif rolled:
        foot.append("Brands with fewer than 5 tickets in either month are rolled into Other.")
    return _wrap(
        f"Ticket volume, {prev_month_cap} to {month_cap}",
        f"How did each brand contribute to the Zendesk total ({overall:+,} overall: {total_prev:,} → {total_cur:,})?",
        f'{legend}<div class="viz__card">{svg}</div>',
        foot, "viz-volume",
    )


# ── 3. Friction themes by rating band ─────────────────────────────────────────

BANDS = [("1-2", "1–2★", "f-bad", "sw-bad"), ("3", "3★", "f-mid", "sw-mid"), ("4-5", "4–5★", "f-good", "sw-good")]


def _band(rating):
    return "1-2" if rating <= 2 else ("3" if rating == 3 else "4-5")


def theme_band_counts(rows, themes):
    """{theme: {'TB': {band: n}, 'K9': {band: n}}} from loaded review rows.

    Rows are the dicts produced by generate.load_csv (TB already includes beta; K-9 separate),
    using the same lowercased text and the same THEMES regexes as match_themes. Counts only.
    """
    out = {}
    for theme, pattern in themes.items():
        entry = {"TB": {"1-2": 0, "3": 0, "4-5": 0}, "K9": {"1-2": 0, "3": 0, "4-5": 0}}
        for r in rows:
            app = r.get("_app")
            if app in entry and re.search(pattern, r["_text"]):
                entry[app][_band(r["_rating"])] += 1
        out[theme] = entry
    return out


def friction_bands_html(bands, month_cap, tb_count, k9_count):
    if not bands:
        return ""
    apps = [("TB", "TB"), ("K9", "K-9")]
    rows, other, rolled = [], {a: {b: 0 for b, *_ in BANDS} for a, _ in apps}, []
    ranked = sorted(bands.items(), key=lambda kv: -sum(sum(kv[1][a].values()) for a, _ in apps))
    for theme, entry in ranked:
        if all(sum(entry[a].values()) < SUPPRESS_BELOW for a, _ in apps):
            rolled.append(theme)
            for a, _ in apps:
                for b in other[a]:
                    other[a][b] += entry[a][b]
        else:
            rows.append((theme, entry))
    if rolled:
        rows.append(("Other themes", other))
    if not rows:
        return ""
    # An Other roll-up that itself has <5 total in a row is still shown as n<5 by the cell rule.

    W, ml, rh, rg, tg, top = 1000, 250, 26, 6, 22, 14
    bar_w = 470
    stub_w = 30
    maxtot = max(sum(entry[a].values()) for _, entry in rows for a, _ in apps) or 1
    sc = bar_w / maxtot
    H = top + len(rows) * (2 * rh + rg + tg) + 4
    svg = (
        f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Friction themes by rating band, TB and K-9, {_e(month_cap)}">'
    )
    y = top
    for theme, entry in rows:
        svg += f'<text x="{ml - 12}" y="{y + rh + rg / 2 + 4:.1f}" font-size="13" font-weight="600" text-anchor="end">{_e(theme)}</text>'
        if theme == "Other themes":
            svg += f'<text class="mut" x="{ml - 12}" y="{y + rh + rg / 2 + 19:.1f}" font-size="10" text-anchor="end">(themes under 5 per app)</text>'
        withheld = False
        for k, (app, app_label) in enumerate(apps):
            yy = y + k * (rh + rg)
            x = ml + 34
            svg += f'<text class="mut" x="{ml + 28}" y="{yy + rh / 2 + 4:.1f}" font-size="11" font-weight="700" text-anchor="end">{app_label}</text>'
            total = sum(entry[app].values())
            supp_labels = []
            for band, lab, cls, _sw in BANDS:
                n = entry[app][band]
                if n == 0:
                    continue
                if n < SUPPRESS_BELOW:
                    # Flat muted grey stub, no label on it; the n<5 label sits outside the bar.
                    supp_labels.append(f"{lab} n&lt;5")
                    svg += f'<rect x="{x:.1f}" y="{yy}" width="{stub_w}" height="{rh}" class="f-supp"/>'
                    x += stub_w
                else:
                    wd = n * sc
                    svg += f'<rect x="{x:.1f}" y="{yy}" width="{wd:.1f}" height="{rh}" class="{cls} solid"/>'
                    svg += f'<text class="on" x="{x + wd / 2:.1f}" y="{yy + rh / 2 + 4:.1f}" font-size="11" font-weight="700" text-anchor="middle">{n}</text>'
                    x += wd
            ty = f'{yy + rh / 2 + 4:.1f}'
            if total == 0:
                svg += f'<text class="mut" x="{x + 4:.1f}" y="{ty}" font-size="11">0 reviews</text>'
            elif total < SUPPRESS_BELOW:
                svg += f'<text class="chip" x="{x + 8:.1f}" y="{ty}" font-size="11">n&lt;5</text>'
            elif supp_labels:
                # Row total is not printed, so a suppressed band cannot be recovered by subtraction.
                withheld = True
                svg += f'<text class="chip" x="{x + 8:.1f}" y="{ty}" font-size="11">{" · ".join(supp_labels)}</text>'
            else:
                svg += f'<text class="mut" x="{x + 8:.1f}" y="{ty}" font-size="11">n={total}</text>'
        if withheld:
            svg += f'<text class="mut" x="{ml + 34}" y="{y + 2 * rh + rg + 14}" font-size="10">Totals withheld: a band is under 5.</text>'
        y += 2 * rh + rg + tg
    svg += "</svg>"

    legend = (
        '<div class="viz__legend">'
        + "".join(f'<span><i class="{sw}"></i>{lab}</span>' for _, lab, _, sw in BANDS)
        + '<span><i class="sw-supp"></i>n&lt;5 suppressed (flat grey stub, not to scale)</span></div>'
    )
    foot = [
        f"Source: {_e(month_cap)} Play Store review exports fetched from the GCS bucket via gcloud and counted by generate.py ({tb_count} TB reviews including beta, {k9_count} K-9 reviews), "
        "using the same theme patterns as the friction table above, on lowercased review text, no date filter; bands come from the star rating. "
        "Review counts only, no review text.",
        "A review can match more than one theme, so themes overlap and rows must not be summed.",
        "Suppression: any band under 5 shows as a grey stub labelled n&lt;5 beside the bar, and the row total is then withheld"
        + (f"; themes under 5 reviews in both apps ({_e(', '.join(rolled))}) are rolled into Other." if rolled else "."),
    ]
    return _wrap(
        "Friction themes by rating band",
        "How negative or positive are the reviews that mention each theme, TB vs K-9?",
        f'{legend}<div class="viz__card">{svg}</div>',
        foot, "viz-friction",
    )


# ── 4. CSAT funnel ────────────────────────────────────────────────────────────

_RE_RATED = re.compile(r"(\d+)\s+ratings?\b")
_RE_GOODBAD = re.compile(r"(\d+)\s+Good\s*,\s*(\d+)\s+Bad", re.I)
_RE_RATE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s+response\s+rate", re.I)
_RE_ALLGOOD = re.compile(r"All\s+(\d+)\s+are\s+Good", re.I)


def csat_counts(csat_pct, counts_block, texts):
    """Collect CSAT counts. Returns dict with rated/good/bad/rate/surveyed and a `derived` set.

    Order of preference: optional YAML counts block ({rated, good, bad, surveyed,
    response_rate_pct}), then numbers quoted in the note text (csat note / donor_context),
    then arithmetic from what is known. Anything computed rather than stored is listed in
    `derived` so the chart can label it.
    """
    block = counts_block if isinstance(counts_block, dict) else {}
    rated, good, bad = block.get("rated"), block.get("good"), block.get("bad")
    rate, surveyed = block.get("response_rate_pct"), block.get("surveyed")
    joined = " ".join(str(t) for t in texts if t)
    if rated is None and (m := _RE_RATED.search(joined)):
        rated = int(m.group(1))
    if good is None and bad is None and (m := _RE_GOODBAD.search(joined)):
        good, bad = int(m.group(1)), int(m.group(2))
    if good is None and (m := _RE_ALLGOOD.search(joined)):
        good = int(m.group(1))
    if rate is None and (m := _RE_RATE.search(joined)):
        rate = float(m.group(1))
    if rated is None and _is_num(good) and _is_num(bad):
        rated = good + bad  # rated is the sum of the stored Good and Bad counts
    rated = rated if _is_num(rated) else None
    derived = set()
    if rated is not None:
        if good is None and bad is not None:
            good = rated - bad
            derived.add("good")
        if bad is None and good is not None:
            bad = rated - good
            derived.add("bad")
        if good is None and bad is None and _is_num(csat_pct):
            good = round(rated * csat_pct / 100)
            bad = rated - good
            derived.update({"good", "bad"})
        if surveyed is None and _is_num(rate) and rate > 0:
            surveyed = round(rated / (rate / 100))
            derived.add("surveyed")
    return {
        "rated": rated, "good": good, "bad": bad, "rate": rate,
        "surveyed": surveyed if _is_num(surveyed) else None, "derived": derived,
    }


def csat_funnel_html(title, csat_pct, counts, source_note, note_derived=True):
    """One funnel card: surveyed → rated → Good / Bad. Returns "" when csat_pct is missing."""
    if not _is_num(csat_pct):
        return ""
    rated, good, bad = counts["rated"], counts["good"], counts["bad"]
    derived = counts["derived"]
    W, cx, maxw, bh, gap = 420, 210, 380, 44, 8
    # maxw < W: the widest bar always sits inside the viewBox, and the SVG is capped by .viz--csat CSS.

    if rated is None:
        svg = (
            f'<svg viewBox="0 0 {W} 100" role="img" aria-label="{_e(title)}: {csat_pct:g}% CSAT, sample size not stored">'
            f'<text x="{cx}" y="18" font-size="14" font-weight="700" text-anchor="middle">{_e(title)}</text>'
            f'<rect x="{cx - maxw * csat_pct / 200:.1f}" y="30" width="{maxw * csat_pct / 100:.1f}" height="{bh}" rx="4" class="f-pri derived"/>'
            f'<text class="on" x="{cx}" y="{30 + bh / 2 - 1:.1f}" font-size="14" font-weight="700" text-anchor="middle">{csat_pct:g}% CSAT</text>'
            f'<text class="on" x="{cx}" y="{30 + bh / 2 + 13:.1f}" font-size="10" text-anchor="middle">n not stored</text></svg>'
        )
        caveat = '<div class="viz__caveat">Sample size (n) is not stored for this month, so a funnel cannot be drawn. Treat the rate as directional.</div>'
        return f'<div class="viz__card">{svg}{caveat}{_foot([source_note])}</div>'

    # Layout rule: bars are centred on the left part of the card; every stage label sits OUTSIDE the bar,
    # in a column to the right, joined by a thin leader line. Good / Bad are drawn as an unlabelled split bar
    # with a row of two labelled chips below it whenever either segment is under CHIP_BELOW px wide
    # (or suppressed); only wide, unsuppressed segments carry their label inside the bar.
    cx, maxw = 130, 240
    lx = cx + maxw // 2 + 14  # label column x
    stages = []
    if counts["surveyed"] and counts["surveyed"] >= rated:
        if "surveyed" not in derived:
            surveyed_lines = [(f"n={counts['surveyed']}", True), ("Surveyed", False)]
        elif note_derived:
            surveyed_lines = [(f"n≈{counts['surveyed']} (derived)", True), ("Surveyed", False)]
        else:
            # Thundermail wording: the figure is an estimate (rated ÷ response rate), not a count.
            surveyed_lines = [(f"n≈{counts['surveyed']} (estimated)", True),
                              ("Estimated surveys:", False), ("rated ÷ response rate", False)]
        stages.append(("surveyed", counts["surveyed"], surveyed_lines))
    rated_lines = [(f"n={rated}", True), ("Rated", False)]
    if _is_num(counts["rate"]):
        rated_lines.append((f"{counts['rate']:g}% response rate", False))
    stages.append(("rated", rated, rated_lines))
    top_n = stages[0][1]
    has_split = good is not None and bad is not None

    def label_lines(lines, y):
        """Right-column label for a bar row (2 or 3 lines), vertically centred on the bar."""
        base = (y + 14, y + 27, y + 39) if len(lines) == 3 else (y + 19, y + 32)
        out = ""
        for (txt, bold), by in zip(lines, base):
            out += (f'<text class="lbl" x="{lx}" y="{by}" font-size="{14 if bold else 10}"'
                    f'{" font-weight=\"700\"" if bold else ""}>{_e(txt)}</text>')
        return out

    chips_needed = False
    split_parts = ()
    if has_split:
        split_parts = (("Good", good, "f-good", "good"), ("Bad", bad, "f-bad", "bad"))
    rated_w = max(12.0, maxw * (rated / top_n))
    if has_split:
        join = 2
        n_supp = sum(1 for _, n, _, _ in split_parts if n < SUPPRESS_BELOW)
        stub_w = min(12.0, rated_w * 0.3)
        scaled_total = sum(n for _, n, _, _ in split_parts if n >= SUPPRESS_BELOW)
        avail = rated_w - n_supp * stub_w - (len(split_parts) - 1) * join
        widths = {}
        for label, n, _, _ in split_parts:
            widths[label] = stub_w if n < SUPPRESS_BELOW else (avail * n / scaled_total if scaled_total else 0)
        chips_needed = n_supp > 0 or any(w < CHIP_BELOW for w in widths.values())

    height = 28 + len(stages) * (bh + gap) + ((bh + gap) if has_split else 0) + (24 if chips_needed else 8)
    svg = (
        f'<svg viewBox="0 0 {W} {height}" role="img" aria-label="{_e(title)} funnel">'
        + f'<text x="10" y="18" font-size="14" font-weight="700">{_e(title)}</text>'
    )
    y = 28
    if rated < SUPPRESS_BELOW:
        svg += (
            f'<rect x="{cx - 70}" y="{y}" width="140" height="{bh}" rx="4" class="f-supp"/>'
            f'<text class="chip" x="{cx}" y="{y + bh + 16}" font-size="12" text-anchor="middle">n&lt;5 ratings</text></svg>'
        )
        caveat = f'<div class="viz__caveat">Small sample: fewer than 5 ratings, so counts are suppressed. Treat {csat_pct:g}% as directional.</div>'
        return f'<div class="viz__card">{svg}{caveat}{_foot([source_note])}</div>'

    for key, n, lines in stages:
        ww = max(12.0, maxw * (n / top_n))
        cls = "f-pri derived" if key == "surveyed" else "f-pri solid"
        svg += (
            f'<rect x="{cx - ww / 2:.1f}" y="{y}" width="{ww:.1f}" height="{bh}" rx="4" class="{cls}"/>'
            f'<line class="s-mut" x1="{cx + ww / 2 + 2:.1f}" y1="{y + bh / 2}" x2="{lx - 5}" y2="{y + bh / 2}" stroke-width="1"/>'
            + label_lines(lines, y)
        )
        y += bh + gap
    if has_split:
        x = cx - rated_w / 2
        chips = []
        for label, n, cls, key in split_parts:
            suffix = " (derived)" if (key in derived and note_derived) else ""
            pct = f" · {round(100 * n / rated)}%"
            ww = widths[label]
            if n < SUPPRESS_BELOW:
                # Flat grey stub, no text on or over it; its n<5 label is in the chip row.
                svg += f'<rect x="{x:.1f}" y="{y}" width="{ww:.1f}" height="{bh}" rx="3" class="f-supp"/>'
                chips.append(("f-supp", f"{label} n&lt;5{suffix}"))
            else:
                op = "derived" if key in derived else "solid"
                svg += f'<rect x="{x:.1f}" y="{y}" width="{ww:.1f}" height="{bh}" rx="3" class="{cls} {op}"/>'
                if chips_needed:
                    chips.append((cls, f"{label} n={n}{pct}{suffix}"))
                else:
                    tag = label if ww < 80 else f"{label}{suffix}"
                    svg += (
                        f'<text class="on" x="{x + ww / 2:.1f}" y="{y + bh / 2 - 1:.1f}" font-size="14" font-weight="700" text-anchor="middle">n={n}</text>'
                        f'<text class="on" x="{x + ww / 2:.1f}" y="{y + bh / 2 + 13:.1f}" font-size="10" text-anchor="middle">{tag}</text>'
                    )
            x += ww + 2
        y += bh + gap
        if chips_needed:
            cxp = 10.0
            for cls, txt in chips:
                plain = html.unescape(txt)
                svg += (
                    f'<rect x="{cxp:.1f}" y="{y + 1}" width="10" height="10" rx="2" class="{cls}"/>'
                    f'<text class="chip" x="{cxp + 15:.1f}" y="{y + 10}" font-size="11">{txt}</text>'
                )
                cxp += 15 + len(plain) * 11 * 0.62 + 18
    svg += "</svg>"

    caveat = ""
    if rated < SMALL_SAMPLE_BELOW:
        caveat = (
            f'<div class="viz__caveat">Small sample: only n={rated} ratings (under {SMALL_SAMPLE_BELOW}). '
            f"One rating moves CSAT by about {100 / rated:.1f} pts, so treat {csat_pct:g}% as directional.</div>"
        )
    notes = [source_note]
    if derived and note_derived:
        pieces = {"surveyed": "surveyed (rated ÷ response rate; the rate is a rounded whole percent, so ± a few)",
                  "good": "Good", "bad": "Bad"}
        notes.append("Derived, not stored: " + ", ".join(pieces[k] for k in ("surveyed", "good", "bad") if k in derived) + ".")
    notes.append("Flat grey bars are suppressed counts under 5 and are not to scale.")
    return f'<div class="viz__card">{svg}{caveat}{_foot(notes)}</div>'


def csat_funnel_section(title, csat_pct, counts, source_note, heading, omit_if_counts_missing=False, note_derived=True):
    """Funnel card wrapped in the shared container. With omit_if_counts_missing, a funnel that
    cannot be drawn (no rated n) returns "" so the panel, note and caveat are all omitted."""
    if omit_if_counts_missing and (not isinstance(counts, dict) or counts.get("rated") is None):
        return ""
    return csat_funnels_block([csat_funnel_html(title, csat_pct, counts, source_note, note_derived=note_derived)],
                              heading=heading, derived_legend=note_derived)


def csat_funnels_block(cards_html, heading="CSAT funnel", legend=True, derived_legend=True):
    """Wrap one or more funnel cards in the shared .viz container."""
    cards = [c for c in cards_html if c]
    if not cards:
        return ""
    leg = (
        '<div class="viz__legend">' + ('<span><i class="sw-derived"></i>Derived (not stored)</span>' if derived_legend else "") +
        '<span><i class="sw-pri"></i>Stored</span><span><i class="sw-good"></i>Good</span>'
        '<span><i class="sw-bad"></i>Bad</span><span><i class="sw-supp"></i>n&lt;5 suppressed</span></div>'
        if legend else ""
    )
    return f'<div class="viz viz--csat"><h3 class="viz__title">{_e(heading)}</h3>{leg}<div class="viz__pair">{"".join(cards)}</div></div>'


# ── 5. Play listing screenshot type check ─────────────────────────────────────

_MAGIC = {
    ".png": (b"\x89PNG", "PNG"),
    ".jpg": (b"\xff\xd8\xff", "JPEG"),
    ".jpeg": (b"\xff\xd8\xff", "JPEG"),
}
_SNIFF = (("PNG", b"\x89PNG"), ("JPEG", b"\xff\xd8\xff"))


def check_listing_image_type(path):
    """Raise ValueError if a listing screenshot's first bytes do not match its extension.

    PNG starts with 89 50 4E 47, JPEG with FF D8 FF. A JPEG saved as .png makes the browser show
    the alt text instead of the image. Reads the first 8 bytes only and never writes or renames.
    .webp and other extensions are not checked. Returns None when the file is fine.
    """
    path = Path(path)
    wanted = _MAGIC.get(path.suffix.lower())
    if wanted is None:
        return
    magic, kind = wanted
    with open(path, "rb") as fh:
        head = fh.read(8)
    if head.startswith(magic):
        return
    actual = next((name for name, sig in _SNIFF if head.startswith(sig)), "an unrecognised format")
    raise ValueError(
        f"Listing screenshot {path.name} has a {path.suffix} extension but contains {actual} data, "
        f"so browsers will not show it. It must be re-saved as a real {kind} (or given the matching extension)."
    )
