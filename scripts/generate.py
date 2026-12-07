"""
Monthly report generator — month-agnostic.
Usage: uv run scripts/generate.py <month> <year>
Example: uv run scripts/generate.py april 2026
Safe HTML preview: uv run scripts/generate.py april 2026 --preview-html /tmp/april.html

Reads data/<month>_<year>.yaml for manual inputs.
Analyzes Play Store CSVs automatically.
Generates: reports/monthly/<year>/<month>.md, .html, .csv, _analysis.json
Also writes redirect stubs at lisa/<year>/ so circulating old URLs keep working.
"""
# /// script
# requires-python = ">=3.11"
# dependencies = ["pyyaml"]
# ///

import sys, json, csv, re, os, math, ssl, html, subprocess, urllib.request, urllib.error, urllib.parse
from pathlib import Path
from collections import Counter, defaultdict


def _esc(s):
    """HTML-escape a value before embedding it in the dashboard. Used for any
    externally-sourced text (forum usernames, Mozilla Connect idea titles, etc.)
    to prevent stored XSS on the published GitHub Pages dashboard."""
    return html.escape(str(s), quote=True)


def _mentions_label(neg, total):
    """Overlap-table Play Store value, e.g. '25 negative · 40 mentions' ('1 mention' when singular)."""
    neg, total = int(neg or 0), int(total or 0)
    return f"{neg} negative · {total} {'mention' if total == 1 else 'mentions'}"


def _normalize_mentions_text(text):
    """Apply the same wording to hand-written overlap rows: 'neg ·' -> 'negative ·', '1 mentions' -> '1 mention'."""
    text = re.sub(r"\bneg\b(?=\s*·)", "negative", str(text))
    return re.sub(r"\b1 mentions\b", "1 mention", text)


def lede_parts(lede):
    """Split a lede into a headline sentence and scan lines.

    Accepts a prose string, a markdown block whose lines start with "- ",
    a list of lines (first item is the headline when it is not a bullet),
    or {headline, lines}. A bullet lede must stay a list — never one paragraph.
    """
    if isinstance(lede, dict):
        headline = str(lede.get("headline") or "").strip()
        lines = [str(item).strip() for item in (lede.get("lines") or []) if str(item).strip()]
        return headline, lines
    if isinstance(lede, list):
        items = [str(item).strip().removeprefix("- ").strip() for item in lede if str(item).strip()]
        if not items:
            return "", []
        return items[0], items[1:]
    text = str(lede or "").replace("\r\n", "\n").strip()
    if not text:
        return "", []
    prose, lines = [], []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("- "):
            lines.append(line[2:].strip())
        else:
            prose.append(line)
    if lines:
        return " ".join(prose), lines
    return text, []


def lede_markdown(lede):
    """Markdown lede: one headline, then a bullet list when scan lines exist."""
    headline, lines = lede_parts(lede)
    if not lines:
        return headline
    bullets = "\n".join(f"- {line}" for line in lines)
    return f"{headline}\n\n{bullets}" if headline else bullets


def lede_html(lede):
    """Dashboard lede. Bullet copy renders as a scan list, not one <p>."""
    headline, lines = lede_parts(lede)
    parts = []
    if headline:
        parts.append(f"<p>{_esc(headline)}</p>")
    if lines:
        items = "".join(f"<li>{_esc(line)}</li>" for line in lines)
        parts.append(f'<ul class="scan-list">{items}</ul>')
    return "".join(parts)

try:
    import yaml
except ImportError:
    sys.exit("PyYAML not found. Run: uv add pyyaml")

PAGES_ORIGIN = 'https://thunderbird.github.io/thunderbird-support-reports'
GH_BLOB_ORIGIN = 'https://github.com/thunderbird/thunderbird-support-reports/blob/main'
MONTHLY_REL = 'reports/monthly'
LEGACY_STUB_MARKER = 'This report moved'
FROZEN_REPORTS = {('2026', 'august')}


def validate_newsletter_config(config, strict=True):
    """Keep future runs from publishing a structurally complete but generic newsletter."""
    narrative = config.get('narrative') or {}
    required = {
        'narrative.lede': narrative.get('lede'),
        'narrative.dashboard_headline': narrative.get('dashboard_headline'),
        'narrative.masthead_highlights': narrative.get('masthead_highlights'),
        'narrative.donor_context': narrative.get('donor_context') or (narrative.get('esr_framing') or {}).get('donor_context'),
        'narrative.overlap_notes': narrative.get('overlap_notes'),
        'narrative.roland_desktop': narrative.get('roland_desktop') or (narrative.get('sumo_desktop_signal') or narrative.get('roland_desktop')),
        'narrative.roland_android': narrative.get('roland_android') or (narrative.get('sumo_android_signal') or narrative.get('roland_android')),
        'narrative.github_alignment': narrative.get('github_alignment'),
        'methodology_notes': config.get('methodology_notes'),
    }
    missing = [name for name, value in required.items() if not value]
    if not missing:
        return
    message = (
        "Newsletter YAML is missing qualitative fields:\n  "
        + "\n  ".join(missing)
        + "\nFill these before publishing; see .claude/skills/report/SKILL.md."
    )
    if strict:
        sys.exit(message)
    print("  Preview warning: " + message.replace("\n", "\n  "))


def donor_appeal_roundup(narrative):
    """Return (title, basis, items) for the optional Donor Care roundup note.

    Aggregate counts only. Months without narrative.donor_appeal_roundup return
    ("", "", []) so other months render exactly as before.
    """
    block = (narrative or {}).get('donor_appeal_roundup') or {}
    items = []
    for entry in block.get('items') or []:
        if isinstance(entry, dict) and entry.get('theme'):
            items.append(entry)
    if not items:
        return "", "", []
    return (block.get('title') or 'Donor appeal roundup',
            str(block.get('basis') or '').strip(), items)


def monthly_out_dir(base, year):
    return Path(base) / MONTHLY_REL / str(year)


def monthly_pages_url(year, filename):
    return f'{PAGES_ORIGIN}/{MONTHLY_REL}/{year}/{filename}'


def monthly_blob_url(year, filename):
    return f'{GH_BLOB_ORIGIN}/{MONTHLY_REL}/{year}/{filename}'


def _extra_search_dirs(base, year):
    """Current-cycle extras live under reports/monthly; archived extras stay in lisa/."""
    y = str(year)
    return [Path(base) / MONTHLY_REL / y, Path(base) / 'lisa' / y]


def _find_extra(base, year, name):
    for d in _extra_search_dirs(base, year):
        path = d / name
        if path.exists():
            return path
    return None


def _extra_blob_url(base, year, name):
    path = _find_extra(base, year, name)
    if path is None:
        return monthly_blob_url(year, name)
    return f'{GH_BLOB_ORIGIN}/{path.relative_to(base).as_posix()}'


def write_lisa_redirects(base, year, month, month_cap):
    """Leave tiny stubs at the old lisa/<year>/ URLs without overwriting archives."""
    lisa_dir = Path(base) / 'lisa' / str(year)
    lisa_dir.mkdir(parents=True, exist_ok=True)
    rel_html = f'../../{MONTHLY_REL}/{year}/{month}.html'
    rel_md = f'../../{MONTHLY_REL}/{year}/{month}.md'
    pages = monthly_pages_url(year, f'{month}.html')
    html = (
        '<!DOCTYPE html>\n'
        '<html lang="en">\n'
        '<head>\n'
        '<meta charset="utf-8">\n'
        f'<meta http-equiv="refresh" content="0;url={rel_html}">\n'
        f'<link rel="canonical" href="{pages}">\n'
        f'<title>{month_cap} {year} report moved</title>\n'
        '</head>\n'
        '<body>\n'
        f'<p>{LEGACY_STUB_MARKER} to '
        f'<a href="{rel_html}">{MONTHLY_REL}/{year}/{month}.html</a>.</p>\n'
        '</body>\n'
        '</html>\n'
    )
    md = (
        f'# {month_cap} {year} — moved\n\n'
        f'{LEGACY_STUB_MARKER} to [`{MONTHLY_REL}/{year}/{month}.md`]({rel_md}).\n\n'
        f'Dashboard: {pages}\n'
    )
    for path, content in (
        (lisa_dir / f'{month}.html', html),
        (lisa_dir / f'{month}.md', md),
    ):
        if path.exists():
            existing = path.read_text(encoding='utf-8', errors='replace')
            if LEGACY_STUB_MARKER not in existing:
                print(f'  skip legacy stub (existing full file): {path}')
                continue
        path.write_text(content)
        print(f'✓ Legacy redirect: {path}')


MONTH_NUMS = {
    'january':'01','february':'02','march':'03','april':'04',
    'may':'05','june':'06','july':'07','august':'08',
    'september':'09','october':'10','november':'11','december':'12',
}

THEMES = {
    'Push / Notification Sync':    r'notif|push|sync|synchroni|fetch|delayed|15.min',
    'Crashes & Freezes':           r'crash|absturz|crasha|force.close|freeze|app.*stop|angehalten',
    'Stuck Outbox / Send Failure': r'outbox|stuck.*send|send.*fail|sending.*error|cannot.*send',
    'Spam Filter Absent':          r'spam|junk|no.*filter|missing.*filter',
    'Calendar Missing':            r'calend|kalend|agenda|ical|caldav',
    'QR / Settings Import':        r'qr.cod|import.*sett|setting.*import',
    'Email Headers / Print':       r'header|kopf|mail.*head|drucken|print.*mail',
}

WIN_THEMES = {
    'UI / Design Praise':      r'beauti|clean|design|ui|interface|look.*great|nice.*look|modern',
    'Speed / Performance':     r'fast|quick|speed|snappy|light|perform|responsive',
    'Privacy / Open Source':   r'privacy|open.source|foss|no.*track|respect.*privacy',
    'Setup / Ease of Use':     r'easy.*setup|easy to use|simple.*setup|quick.*setup|intuitive',
    'Reliability / Stability': r'reliable|stable|solid|works.*great|never.*crash|dependable',
}

K9_DISCOURSE_THEMES = {
    'Crashes & Freezes':  r'crash|restart|freeze|hang|stop',
    'Sync / Fetch':       r'sync|fetch|imap|receive|deliver',
    'Notifications':      r'notif|push|alert|badge',
    'Attachments':        r'attach|file|download|upload',
    'Setup / Accounts':   r'setup|account|password|cert|login|configur',
    'Update regression':  r'v17|v18|v\d\d|after.*update|new.*version|since.*update',
}

LANG_NAMES = {
    'en':'English','de':'German','it':'Italian','es':'Spanish','fr':'French',
    'ru':'Russian','ja':'Japanese','pl':'Polish','pt':'Portuguese','nl':'Dutch',
    'el':'Greek','zh-Hans':'Chinese (Simplified)','tr':'Turkish','ar':'Arabic','id':'Indonesian',
}

DEVICE_MAP = {
    'e3q':'Samsung Galaxy S24 Ultra','pa3q':'Samsung Galaxy S25 Ultra',
    'e1s':'Samsung Galaxy S24','e1q':'Samsung Galaxy S24+',
    'a12s':'Samsung Galaxy A12s','a16x':'Samsung Galaxy A16 5G',
    'OP611FL1':'OnePlus 11','shiba':'Google Pixel 8','cuscoi':'Google Pixel 9',
    'sweet':'Xiaomi Redmi Note 10 Pro','cancunf':'Motorola Moto G52',
    'm1s':'Samsung Galaxy S22 Ultra','a55x':'Samsung Galaxy A55','scout':'Fairphone 5',
    'panther':'Google Pixel 7','cheetah':'Google Pixel 7 Pro',
    'bluejay':'Google Pixel 6a','oriole':'Google Pixel 6',
}

def _decode_device(codename):
    return DEVICE_MAP.get(codename, codename) if codename else None

from pii_redact import paraphrase_review, redact, redact_sumo_title
import dashboard_visuals as viz


def _best_quote(rows, pattern, max_len=160):
    """Pick the most on-topic negative review — scored by keyword density, 1-2★ preferred."""
    pool = [r for r in rows if r['_rating'] <= 2 and len(r['_raw_text']) > 40] \
        or [r for r in rows if r['_rating'] <= 3 and len(r['_raw_text']) > 40]
    if not pool:
        return None
    def score(r):
        hits = len(re.findall(pattern, r['_text']))
        return hits / math.sqrt(max(len(r['_text'].split()), 1))
    pool.sort(key=score, reverse=True)
    return paraphrase_review(pool[0]['_raw_text'], max_len=max_len)

def deep_analyze_themes(all_rows, themes):
    """Qualitative detail per friction theme: best quote, top devices, top languages."""
    result = {}
    for theme, pattern in themes.items():
        matches = [r for r in all_rows if re.search(pattern, r['_text'])]
        neg = [r for r in matches if r['_rating'] <= 3]
        pool = neg or matches

        quote = _best_quote(pool, pattern)

        devices = Counter(
            _decode_device(r['_device']) for r in pool if r.get('_device')
        ).most_common(3)
        device_str = ', '.join(f'{d} ({c})' for d, c in devices if d) or None

        langs = Counter(
            r['_lang'] for r in pool if r['_lang'] and r['_lang'] != 'unknown'
        ).most_common(3)
        lang_str = ', '.join(LANG_NAMES.get(l, l) for l, _ in langs) or None

        result[theme] = {'quote': quote, 'devices': device_str, 'languages': lang_str}
    return result

# ── Mozilla Connect Android ideas ────────────────────────────────────────────

def fetch_connect_android_ideas():
    """Scrape top Thunderbird for Android ideas from Mozilla Connect (sorted by kudos)."""
    import re as _re
    url = ('https://connect.mozilla.org/t5/ideas/idb-p/ideas/'
           'label-name/thunderbird%20android/tab/most-kudoed')
    try:
        ctx = ssl.create_default_context()
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36'
        })
        with urllib.request.urlopen(req, timeout=15, context=ctx) as r:
            html = r.read().decode('utf-8', errors='replace')
    except Exception as e:
        print(f'  Mozilla Connect Android fetch failed: {e}')
        return []
    blocks = _re.findall(
        r'data-lia-message-uid=\"\d+\".*?'
        r'href=\"(/t5/ideas/[^\"]+/idi-p/\d+)\"[^>]*>\s*([^\n<]+?)\s*\n.*?'
        r'itemprop=\"upvoteCount\"[^>]*>\s*(\d+)\s*<',
        html, _re.DOTALL
    )
    ideas = []
    for path, title, kudos in blocks:
        title = title.strip()
        for ent, rep in [('&quot;','"'),('&amp;','&'),('&lt;','<'),('&gt;','>'),('&#39;',"'")]:
            title = title.replace(ent, rep)
        ideas.append({'url': f'https://connect.mozilla.org{path}', 'title': title, 'kudos': int(kudos)})
    ideas.sort(key=lambda x: -x['kudos'])
    return ideas[:15]


# ── SUMO top contributors ─────────────────────────────────────────────────────

def fetch_sumo_contributors(year, month_num, product='desktop', top_n=5):
    """Fetch top answer contributors from Roland's concatenated SUMO answers CSV."""
    import base64 as _b64, io as _io, subprocess as _sp, urllib.request as _ur
    fname = f'{year}-{month_num}-sumo-{product}-answers.csv'
    path = f'repos/thunderbird/thunderbird-metrics-and-reports/contents/CONCATENATED_FILES/{product.upper()}/{fname}'
    try:
        result = _sp.run(['gh', 'api', path], capture_output=True, text=True, check=True)
        payload = json.loads(result.stdout)
        if payload.get('content'):
            data = _b64.b64decode(payload['content']).decode('utf-8', errors='replace')
        else:
            # File too large for contents API — fall back to raw download URL
            raw_url = payload['download_url']
            with _ur.urlopen(raw_url) as resp:
                data = resp.read().decode('utf-8', errors='replace')
        rows = list(csv.DictReader(_io.StringIO(data)))
    except Exception as e:
        print(f'  SUMO {product} contributors fetch failed: {e}')
        return []
    valid = [r for r in rows if r.get('is_spam', 'True') == 'False' and r.get('creator')]
    counts = Counter(r['creator'] for r in valid)
    # Only include contributors with 3+ answers
    return [(u, c) for u, c in counts.most_common(top_n * 3) if c >= 3][:top_n]


# ── K-9 Discourse ────────────────────────────────────────────────────────────

def fetch_k9_discourse(month_prefix):
    """Fetch K-9 Discourse Support topics for the given month from the public API."""
    import json as _json
    year, mon = month_prefix.split('-')
    start = f"{year}-{mon}-01"
    m = int(mon)
    end = f"{year}-{m+1:02d}-01" if m < 12 else f"{int(year)+1}-01-01"
    url = (f"https://forum.k9mail.app/search.json"
           f"?q=after%3A{start}+before%3A{end}+order%3Acreated")
    try:
        ctx = ssl.create_default_context()
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=10, context=ctx) as r:
            data = _json.loads(r.read())
    except Exception as e:
        print(f"  K-9 Discourse fetch failed: {e}")
        return None
    topics = data.get('topics') or []
    total = len(topics)
    if total == 0:
        return None
    solved     = sum(1 for t in topics if t.get('has_accepted_answer'))
    unanswered = sum(1 for t in topics if t.get('reply_count', 1) == 0)
    themes = {}
    for name, pat in K9_DISCOURSE_THEMES.items():
        hits = [t for t in topics if re.search(pat, t.get('title', '').lower())]
        if hits:
            themes[name] = len(hits)
    top_themes = sorted(themes.items(), key=lambda x: -x[1])
    # Top contributors: only count reply posts (post_number > 1); skip bots and question askers
    SYSTEM_USERS = {'system', 'discobot'}
    contrib_counts = Counter(
        p.get('username') for p in data.get('posts', [])
        if p.get('username') and p.get('username') not in SYSTEM_USERS
        and p.get('post_number', 1) > 1
    )
    top_contributors = contrib_counts.most_common(5)
    return {
        'total_topics': total,
        'solved': solved,
        'solved_pct': round(solved / total * 100),
        'unanswered': unanswered,
        'unanswered_pct': round(unanswered / total * 100),
        'top_themes': top_themes,
        'top_contributors': top_contributors,
    }


def resolve_k9_discourse(history, month_prefix, month_cap, year):
    """Live K-9 Discourse data, else cached history.json value; fatal if neither exists."""
    k9 = fetch_k9_discourse(month_prefix)
    if k9:
        print(f"  K-9 Forum: {k9['total_topics']} topics · {k9['solved_pct']}% resolved · {k9['unanswered_pct']}% unanswered")
        return k9
    cached = (history or {}).get(month_prefix, {}).get('k9_discourse')
    if cached and cached.get('total_topics'):
        print(f"  K-9 Forum: using cached data from history.json ({cached['total_topics']} topics)")
        return {
            'total_topics':     cached['total_topics'],
            'solved':           round(cached['total_topics'] * cached.get('solved_pct', 0) / 100),
            'solved_pct':       cached.get('solved_pct', 0),
            'unanswered':       round(cached['total_topics'] * cached.get('unanswered_pct', 0) / 100),
            'unanswered_pct':   cached.get('unanswered_pct', 0),
            'top_themes':       list(cached.get('themes', {}).items()),
            'top_contributors': [],
        }
    sys.exit(
        f"K-9 Discourse fetch failed for {month_cap} {year} ({month_prefix}) and no cached "
        "value exists in data/history.json; K-9 forum data is required, so the report cannot be generated."
    )


# ── History ───────────────────────────────────────────────────────────────────

def load_history(base):
    path = base / 'data' / 'history.json'
    if not path.exists():
        return {}
    return json.loads(path.read_text())

def _month_keys(history):
    return sorted(k for k in history if re.match(r'^\d{4}-\d{2}$', k))

def prev_from_history(history, month_prefix):
    """Return the most recent month's data before month_prefix."""
    keys = [k for k in _month_keys(history) if k < month_prefix]
    if not keys:
        return {}
    return history[keys[-1]]

def history_neg_from_history(history, month_prefix, themes):
    """Return the 2 most recent prior months' negative counts; caller appends current month."""
    keys = [k for k in _month_keys(history) if k < month_prefix][-2:]
    result = {}
    for theme in themes:
        result[theme] = [history[k]['friction_neg'].get(theme, 0) for k in keys]
    return result

def idea_votes_snapshot(config):
    """Return {title: votes} for all ideas in the YAML."""
    ideas = config.get('tbpro_ideas', {})
    snapshot = {}
    for key in ('new_this_month', 'top_alltime', 'in_flight', 'landed'):
        for idea in ideas.get(key, []):
            snapshot[idea['title']] = idea['votes']
    return snapshot

def idea_mom_delta(title, votes, prev_snapshot):
    """Return MoM vote delta string, or '' if no prior data."""
    if not prev_snapshot or title not in prev_snapshot:
        return ''
    delta = votes - prev_snapshot[title]
    if delta > 0:
        return f' (+{delta} this month)'
    if delta < 0:
        return f' ({delta} this month)'
    return ''

def idea_status_class(status):
    """Map FeatureOS custom_status.title to a CSS modifier class."""
    if not status:
        return 'idea-status'
    s = status.strip()
    if s == 'In flight':
        return 'idea-status idea-status--flight'
    if s == 'On the roadmap':
        return 'idea-status idea-status--roadmap'
    if s in {'Landed!', 'Landed'}:
        return 'idea-status idea-status--landed'
    if s in {'No for now', 'By design', 'Off-topic'}:
        return 'idea-status idea-status--declined'
    if s == 'Exploring the Idea':
        return 'idea-status idea-status--exploring'
    if s == 'Great idea; not yet':
        return 'idea-status idea-status--review'
    return 'idea-status idea-status--review'

def idea_status_html(status):
    """Return HTML span for FeatureOS status, or em dash if missing."""
    if not status:
        return '<span class="tbl-muted">—</span>'
    cls = idea_status_class(status)
    return f'<span class="{cls}">{_esc(status)}</span>'

# Display-only titles for FeatureOS ideas whose raw title reads badly. Keyed by URL slug.
IDEA_TITLE_OVERRIDES = {
    'https-ideas-tb-pro-add-sso-with-our-thundermail-com-account':
        'SSO for Ideas board with Thundermail account',
}


def _display_idea_title(m):
    slug = str(m.get('url') or '').rstrip('/').rsplit('/', 1)[-1]
    return IDEA_TITLE_OVERRIDES.get(slug, m.get('title') or '')


def build_status_moves_html(status_moves_block, month_cap):
    """Thundermail status moves — YAML manual, auto snapshot diff, or both."""
    if not status_moves_block or not status_moves_block.get('moves'):
        return ''
    moves = sorted(status_moves_block['moves'], key=lambda m: m.get('date', ''), reverse=True)
    rows = []
    for m in moves:
        status_span = idea_status_html(m.get('status'))
        note = f' · <span class="tbl-muted">{_esc(m["note"])}</span>' if m.get('note') else ''
        rows.append(
            f'<li><span class="tbl-muted" style="font-variant-numeric:tabular-nums">{_esc(m.get("date", ""))}</span>'
            f' · {status_span} · <a href="{_esc(m["url"])}" target="_blank" style="color:var(--text)">'
            f'{_esc(_display_idea_title(m))}</a> · <strong>{m.get("votes", "")}</strong> votes{note}</li>'
        )
    # FeatureOS has no status-change audit log. Keep that note in code only; do not print it.
    return f'''
<h3 style="margin-top:1.25rem">Status moves · {month_cap}</h3>
<ul style="list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:.35rem;font-size:.82rem">
  {"".join(rows)}
</ul>
'''

_QUARTERLY_STATUS_ORDER = (
    'On the roadmap',
    'Exploring the Idea',
    'Great idea; not yet',
    'In flight',
    'Landed!',
    'No for now',
    'Open for discussion',
)

def build_kb_articles_html(articles):
    """New Thundermail help-center articles, linked on support.tb.pro. Entries need a title and url."""
    rows = [a for a in (articles or []) if a.get('title') and a.get('url')]
    if not rows:
        return ''
    def _item(a):
        mark = '*' if a.get('note') else ''
        return f'<li><a href="{_esc(a["url"])}" target="_blank" rel="noopener">{_esc(a["title"])}</a>{mark}</li>'
    items = ''.join(_item(a) for a in rows)
    notes = list(dict.fromkeys(a['note'] for a in rows if a.get('note')))
    foot = ''.join(f'<p class="footnote">*{_esc(n)}</p>' for n in notes)
    return f'<div class="panel"><div class="panel__title">Articles</div><ul class="scan-list">{items}</ul>{foot}</div>'


def _knowledge_rows(entries):
    """Titles from a list of strings or {title, url} dicts. Blank rows are dropped."""
    rows = []
    for entry in entries or []:
        if isinstance(entry, str):
            title, url = entry.strip(), ''
        elif isinstance(entry, dict):
            title = str(entry.get('title') or '').strip()
            url = str(entry.get('url') or '').strip()
        else:
            continue
        if title:
            rows.append((title, url))
    return rows


_RECAP_CSS = (
    '.recap-list{list-style:none;margin:0;padding:0;counter-reset:recap;'
    'display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}'
    '.recap-list li{counter-increment:recap;position:relative;background:var(--color-surface-base);'
    'border:1px solid var(--color-surface-border);border-radius:var(--radius-md);'
    'padding:14px 16px 14px 48px;line-height:1.5}'
    '.recap-list li::before{content:counter(recap,decimal-leading-zero);position:absolute;left:14px;top:14px;'
    'font-family:var(--font-mono);font-size:.8rem;color:var(--color-primary);font-weight:700}'
)


def build_recap_section(element_id, heading, items):
    """Recap chapter (What's new / What's coming next) as numbered cards. Items are plain text, escaped."""
    cards = "".join(f"<li>{_esc(item)}</li>" for item in items)
    return (
        f'<section class="chapter" id="{_esc(element_id)}" data-filter-target="all">'
        f'<style>{_RECAP_CSS}</style>'
        '<div class="panel">'
        f'<h2 class="chapter__title">{_esc(heading)}</h2>'
        f'<ol class="recap-list">{cards}</ol>'
        '</div></section>'
    )


def build_macros_html(macros, articles=None):
    """Thundermail New knowledge: help articles, then macro titles by product."""
    kb_html = build_kb_articles_html(articles or [])
    groups = ()
    if isinstance(macros, dict):
        groups = (
            ('Thundermail', macros.get('thundermail') or []),
            ('Thunderbird', macros.get('thunderbird') or []),
        )
    blocks = []
    for label, titles in groups:
        items = [title for title, _url in _knowledge_rows(titles)]
        if not items:
            continue
        lis = ''.join(f'<li>{_esc(title)}</li>' for title in items)
        blocks.append(
            f'<div class="muted" style="font-weight:600;margin-top:.5rem">{_esc(label)}</div><ul class="scan-list">{lis}</ul>'
        )
    macro_html = (
        f'<div class="panel"><div class="panel__title">Macros</div>{"".join(blocks)}</div>' if blocks else ''
    )
    if not kb_html and not macro_html:
        return ''
    intro = (
        '<p class="muted">The content we\'re building comes from what we learn in tickets and community '
        'iteration, to improve the Thunderbird experience across the ecosystem.</p>'
    )
    return (
        '<h3 class="tm-subhead" id="tm-knowledge">New knowledge</h3>'
        + intro
        + kb_html
        + macro_html
    )


def build_sumo_knowledge_html(entries, element_id, platform="Thunderbird"):
    """Desktop or mobile SUMO articles. An empty list is an explicit empty line, not invented rows."""
    rows = _knowledge_rows(entries)
    if rows:
        lis = ''.join(
            f'<li><a href="{_esc(url)}" target="_blank" rel="noopener">{_esc(title)}</a></li>'
            if url else f'<li>{_esc(title)}</li>'
            for title, url in rows
        )
        body = f'<ul class="scan-list">{lis}</ul>'
    else:
        body = f'<ul class="scan-list"><li>No {_esc(platform)} articles were new or substantially rewritten this month</li></ul>'
    return (
        f'<h3 class="tm-subhead" id="{_esc(element_id)}">New knowledge</h3>'
        f'<div class="panel">{body}</div>'
    )


def build_quarterly_review_html(quarterly_review):
    """Jul quarterly review status moves — separate from inferrable monthly moves."""
    if not quarterly_review or not quarterly_review.get('moves'):
        return ''
    date_label = 'Jul 1'
    raw_date = quarterly_review.get('date', '')
    if raw_date and len(raw_date) >= 10:
        _MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
                   'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')
        try:
            y, m, d = (int(raw_date[:4]), int(raw_date[5:7]), int(raw_date[8:10]))
            date_label = f'{_MONTHS[m - 1]} {d}'
        except (ValueError, IndexError):
            date_label = raw_date

    by_status = {s: [] for s in _QUARTERLY_STATUS_ORDER}
    allowed = set(_QUARTERLY_STATUS_ORDER)
    for move in quarterly_review['moves']:
        status = move.get('status') or ''
        if status not in allowed:
            continue
        by_status[status].append(move)

    rows_html = []
    for status in _QUARTERLY_STATUS_ORDER:
        moves = by_status.get(status) or []
        if not moves:
            continue
        moves.sort(key=lambda m: (-(m.get('votes') or 0), m.get('title', '')))
        for i, m in enumerate(moves):
            status_cell = (
                f'<td class="tbl-strong" rowspan="{len(moves)}">{_esc(status)}</td>' if i == 0 else ''
            )
            rows_html.append(
                f'<tr>{status_cell}<td><a href="{_esc(m["url"])}" target="_blank">{_esc(m["title"])}</a></td>'
                f'<td class="num">{_esc(m.get("votes", ""))}</td></tr>'
            )
    table_html = (
        '<div class="panel"><table><thead><tr><th>Status</th><th>Idea</th><th class="num">Votes</th></tr></thead>'
        f'<tbody>{"".join(rows_html)}</tbody></table></div>'
    )
    note = quarterly_review.get('note', '')
    note_html = f'<p class="footnote">{_esc(note)}</p>' if note else ''

    footnote = quarterly_review.get('footnote', '')
    footnote_html = ''
    if footnote:
        footnote_html = (
            f'<p class="footnote" style="margin-top:.75rem">{_esc(footnote)} '
            f'See <a href="https://support.tb.pro/hc/en-us/articles/51206861883027-How-We-Handle-Ideas" '
            f'target="_blank">How We Handle Ideas</a>.</p>'
        )
    facilitator = quarterly_review.get('facilitator', 'Lisa (LJ)')
    move_count = sum(len(by_status.get(s) or []) for s in _QUARTERLY_STATUS_ORDER)
    intro = quarterly_review.get('intro') or (
        f'First public quarterly ideas review — {move_count} ideas on the agenda. '
        f'{facilitator} updated statuses from Open for discussion with public comments.'
    )
    return f'''
<p class="tbl-sub">{_esc(intro)}</p>
{table_html}
{note_html}
{footnote_html}
'''

def build_shipped_ideas_html(ideas):
    """Landed + in-flight FeatureOS ideas for the Thundermail dashboard section."""
    landed = ideas.get('landed', [])
    in_flight = ideas.get('in_flight', [])
    if not landed and not in_flight:
        return ''

    def _idea_li(idea):
        status_span = idea_status_html(idea.get('status'))
        return (
            f'<li>'
            f'<a class="idea-row__title" href="{_esc(idea["url"])}" target="_blank">{_esc(idea["title"])}</a>'
            f'<span class="idea-row__votes"><strong>{idea["votes"]}</strong> votes</span>'
            f'{status_span}'
            f'</li>'
        )

    landed_items = ''.join(_idea_li(i) for i in sorted(landed, key=lambda x: -x['votes']))
    flight_items = ''.join(_idea_li(i) for i in sorted(in_flight, key=lambda x: -x['votes']))
    return f'''
<h3 style="margin-top:1.25rem">Shipped &amp; in flight</h3>
<div class="two-col">
  <div class="box">
    <h3 style="font-size:.85rem;margin-bottom:.5rem">Landed ({len(landed)})</h3>
    <ul class="idea-row-list">
      {landed_items or '<li class="idea-row-list__empty">None</li>'}
    </ul>
  </div>
  <div class="box">
    <h3 style="font-size:.85rem;margin-bottom:.5rem">In flight ({len(in_flight)})</h3>
    <ul class="idea-row-list">
      {flight_items or '<li class="idea-row-list__empty">None</li>'}
    </ul>
  </div>
</div>
'''

def csat_basis(z, key):
    """Raw Zendesk figure. Month-over-month change and history use this, so both months are on the same basis."""
    raw = z.get(f"{key}_raw")
    return raw if raw is not None else z.get(key)


def csat_raw_note(z, key):
    raw = z.get(f"{key}_raw")
    return f" (raw {raw}%)" if raw is not None else ""


def append_to_history(base, month_prefix, month_cap, year, analysis, config):
    path = base / 'data' / 'history.json'
    history = json.loads(path.read_text()) if path.exists() else {}
    z = config.get('zendesk', {})
    sumo = config.get('sumo', {})
    history[month_prefix] = {
        'month': month_cap,
        'year': int(year),
        'play_store': {
            'tb_count': analysis['tb_count'],
            'k9_count': analysis['k9_count'],
            'total_count': analysis['total_count'],
            'tb_avg_rating': analysis['tb_avg_rating'],
            'k9_avg_rating': analysis['k9_avg_rating'],
            'replies_to_low_star': analysis['replies_to_low_star'],
            'unique_languages': analysis['unique_languages'],
        },
        'friction_neg': {t: s['negative'] for t, s in analysis['friction'].items()},
        'zendesk': {
            'overall_csat':  csat_basis(z, 'overall_csat'),
            'donor_csat':    z.get('donor_csat'),
            'tbpro_csat':    csat_basis(z, 'tbpro_csat'),
            'total_tickets': z.get('total_tickets'),
            'donor_tickets': z.get('donor_tickets'),
            'tbpro_tickets': z.get('tbpro_tickets'),
        },
        'sumo': {
            'desktop_solved_rate':  sumo.get('desktop', {}).get('overall_solved_rate'),
            'desktop_ignored_pct':  sumo.get('desktop', {}).get('ignored_pct'),
            'desktop_tc_pct':       sumo.get('desktop', {}).get('trusted_contributor_pct'),
            'desktop_questions':    sumo.get('desktop', {}).get('total_questions'),
            'android_solved_rate':  sumo.get('android', {}).get('overall_solved_rate'),
            'android_ignored_pct':  sumo.get('android', {}).get('ignored_pct'),
            'android_tc_pct':       sumo.get('android', {}).get('trusted_contributor_pct'),
            'android_questions':    sumo.get('android', {}).get('total_questions'),
        },
        'tbpro_ideas': idea_votes_snapshot(config),
        'k9_discourse': None,  # filled in after fetch, patched by main()
    }
    _write_history_json(path, history)
    return history

def _write_history_json(path, history):
    month_keys = _month_keys(history)
    other_keys = sorted(k for k in history if k not in month_keys)
    ordered = {k: history[k] for k in month_keys + other_keys}
    path.write_text(json.dumps(ordered, indent=2) + '\n')

FRICTION_ANCHORS = {
    'Push / Notification Sync':    '#top-3-friction-points',
    'Spam Filter Absent':          '#top-3-friction-points',
    'Crashes & Freezes':           '#top-3-friction-points',
    'Calendar Missing':            '#android-reviews',
    'Stuck Outbox / Send Failure': '#android-reviews',
    'QR / Settings Import':        '#android-reviews',
    'Email Headers / Print':       '#android-reviews',
}


# ── CSV Analysis ──────────────────────────────────────────────────────────────

def load_csv(path, app_label, month_prefix):
    # Play Console monthly exports are scoped by last activity date (update or reply),
    # not by original submit date — use all rows, no date filtering needed.
    rows = []
    with open(path, encoding='utf-16') as f:
        for row in csv.DictReader(f):
            row['_app'] = app_label
            row['_rating'] = int(row.get('Star Rating', 0))
            row['_text'] = (row.get('Review Text', '') or '').lower()
            row['_raw_text'] = (row.get('Review Text', '') or '')
            row['_has_reply'] = bool(row.get('Developer Reply Text', '').strip())
            row['_lang'] = row.get('Reviewer Language', '') or 'unknown'
            row['_device'] = (row.get('Device', '') or '').split(':')[0].strip()
            rows.append(row)
    return rows


def match_themes(rows, themes):
    results = {}
    for theme, pattern in themes.items():
        matches = [r for r in rows if re.search(pattern, r['_text'])]
        neg = [r for r in matches if r['_rating'] <= 3]
        tb  = [r for r in matches if r['_app'] == 'TB']
        k9  = [r for r in matches if r['_app'] == 'K9']
        avg = sum(r['_rating'] for r in matches) / len(matches) if matches else 0
        results[theme] = {
            'total': len(matches), 'negative': len(neg),
            'avg_rating': round(avg, 2), 'tb_count': len(tb), 'k9_count': len(k9),
        }
    return results


def rating_distribution(rows):
    dist = defaultdict(int)
    for r in rows:
        dist[r['_rating']] += 1
    return {str(k): v for k, v in sorted(dist.items())}


def top_languages(rows, n=10):
    langs = Counter(r['_lang'] for r in rows if r['_lang'] and r['_lang'] != 'unknown')
    return langs.most_common(n)


def analyze_replies(rows):
    low = [r for r in rows if r['_rating'] <= 3]
    replied = [r for r in low if r['_has_reply']]
    return len(replied), len(low)


def compare_rating_changes(current_rows, prev_csv_paths):
    """Cross-reference current rows against previous month CSVs by Review Link.
    Only reviews present in both exports are counted — these are reviews with
    activity (reply or edit) in the current month.
    """
    prev_ratings = {}
    for path in prev_csv_paths:
        if path is None:
            continue
        with open(path, encoding='utf-16') as f:
            for row in csv.DictReader(f):
                link = row.get('Review Link', '').strip()
                if link:
                    prev_ratings[link] = int(row.get('Star Rating', 0))
    if not prev_ratings:
        raise RuntimeError("Previous-month Play Store CSVs contained no Review Links")
    improved = unchanged = decreased = 0
    for row in current_rows:
        link = row.get('Review Link', '').strip()
        if link in prev_ratings:
            delta = row['_rating'] - prev_ratings[link]
            if delta > 0:   improved  += 1
            elif delta < 0: decreased += 1
            else:           unchanged += 1
    matched = improved + unchanged + decreased
    return {'improved': improved, 'unchanged': unchanged, 'decreased': decreased, 'matched': matched}


def _review_csv_candidates(base, app, yyyymm):
    """Return canonical and legacy Play export paths for one app/month."""
    patterns = [
        f"reviews_{app}_{yyyymm}*.csv",
        f"reviews_reviews_{app}_{yyyymm}*.csv",
    ]
    matches = []
    for directory in (base / 'data' / 'input', base):
        for pattern in patterns:
            matches.extend(sorted(directory.glob(pattern)))
    return matches


def ensure_play_store_csvs(base, month, year, fetch_missing=True):
    """Ensure required current and previous exports exist before analysis."""
    month_num = MONTH_NUMS[month.lower()]
    current = int(f"{year}{month_num}")
    current_year, current_month = divmod(current, 100)
    if current_month == 1:
        prev_year, prev_month = current_year - 1, 12
    else:
        prev_year, prev_month = current_year, current_month - 1
    periods = (f"{prev_year}{prev_month:02d}", f"{current_year}{current_month:02d}")
    required_apps = ("net.thunderbird.android", "com.fsck.k9")

    missing = [
        (app, yyyymm)
        for yyyymm in periods
        for app in required_apps
        if not _review_csv_candidates(base, app, yyyymm)
    ]
    if missing and not fetch_missing:
        sys.exit(
            "Preview requires existing current and previous Play Store CSVs; "
            "it will not fetch or write them:\n  "
            + "\n  ".join(f"{app} {yyyymm}" for app, yyyymm in missing)
        )
    if missing:
        print("  Required Play Store CSVs missing; fetching report and previous month…")
        result = subprocess.run(
            [sys.executable, str(base / 'scripts' / 'fetch_reviews.py'), month, str(year)]
        )
        if result.returncode:
            sys.exit("Play Store CSV fetch failed; rating changes cannot be computed.")

    still_missing = [
        f"reviews_{app}_{yyyymm}.csv"
        for yyyymm in periods
        for app in required_apps
        if not _review_csv_candidates(base, app, yyyymm)
    ]
    if still_missing:
        sys.exit(
            "Required Play Store CSVs are still missing after fetch:\n  "
            + "\n  ".join(still_missing)
        )


def analyze_csvs(base, config, month_prefix):
    csv_tb  = base / config['csv_tb_stable']
    csv_k9  = base / config['csv_k9']

    if not csv_tb.exists():
        csv_tb = base / 'data' / 'input' / config['csv_tb_stable']
    if not csv_k9.exists():
        csv_k9 = base / 'data' / 'input' / config['csv_k9']

    if not csv_tb.exists():
        sys.exit(f"TB CSV not found: {config['csv_tb_stable']}")
    if not csv_k9.exists():
        sys.exit(f"K-9 CSV not found: {config['csv_k9']}")

    tb  = load_csv(csv_tb,  'TB',  month_prefix)
    k9  = load_csv(csv_k9,  'K9',  month_prefix)

    # Optional Beta CSV — merged into TB counts
    beta_count = 0
    if config.get('csv_tb_beta'):
        csv_beta = base / config['csv_tb_beta']
        if not csv_beta.exists():
            csv_beta = base / 'data' / 'input' / config['csv_tb_beta']
        if csv_beta.exists():
            beta = load_csv(csv_beta, 'TB', month_prefix)
            tb = tb + beta
            beta_count = len(beta)
            print(f"  TB Beta: {beta_count} reviews")
        else:
            print(f"  TB Beta CSV not found: {config['csv_tb_beta']} (skipping)")

    all_rows = tb + k9

    tb_avg  = sum(r['_rating'] for r in tb)  / len(tb)  if tb  else 0
    k9_avg  = sum(r['_rating'] for r in k9)  / len(k9)  if k9  else 0
    all_avg = sum(r['_rating'] for r in all_rows) / len(all_rows) if all_rows else 0

    replied, low_total = analyze_replies(all_rows)
    unique_langs = len(set(r['_lang'] for r in all_rows))

    pos_rows = [r for r in all_rows if r['_rating'] >= 4]
    friction = match_themes(all_rows, THEMES)
    friction_bands = viz.theme_band_counts(all_rows, THEMES)
    friction_detail = deep_analyze_themes(all_rows, THEMES)
    wins     = match_themes(pos_rows, WIN_THEMES)
    top_langs = top_languages(all_rows)

    # Cross-month rating change comparison
    m = int(config['month_num'])
    y = int(config['year'])
    prev_yyyymm = f"{y}{m-1:02d}" if m > 1 else f"{y-1}12"
    prev_tb_path = _review_csv_candidates(base, "net.thunderbird.android", prev_yyyymm)[0]
    prev_k9_path = _review_csv_candidates(base, "com.fsck.k9", prev_yyyymm)[0]
    prev_beta_candidates = _review_csv_candidates(
        base, "net.thunderbird.android.beta", prev_yyyymm
    )
    prev_beta_path = prev_beta_candidates[0] if prev_beta_candidates else None
    rating_changes = compare_rating_changes(
        all_rows, [prev_tb_path, prev_k9_path, prev_beta_path]
    )
    print(f"  Rating changes vs {prev_yyyymm}: +{rating_changes['improved']} ↑  {rating_changes['unchanged']} → {rating_changes['decreased']} ↓  ({rating_changes['matched']} matched)")

    return {
        'tb_count': len(tb), 'k9_count': len(k9), 'total_count': len(all_rows),
        'beta_count': beta_count,
        'tb_avg_rating': round(tb_avg, 2), 'k9_avg_rating': round(k9_avg, 2),
        'overall_avg_rating': round(all_avg, 2),
        'replies_to_low_star': replied, 'total_low_star': low_total,
        'unique_languages': unique_langs,
        'rating_dist_tb': rating_distribution(tb),
        'rating_dist_k9': rating_distribution(k9),
        'top_languages': top_langs,
        'friction': friction, 'friction_detail': friction_detail, 'wins': wins,
        'friction_bands': friction_bands,
        'rating_changes': rating_changes,
    }


# ── Report Markdown ───────────────────────────────────────────────────────────

def mom_arrow(val, prev):
    if val is None or prev is None:
        return ''
    return '↑' if val > prev else ('↓' if val < prev else '→')

def mom_cls(val, prev):
    """CSS class for MoM delta — up/down/flat/muted."""
    if val is None or prev is None:
        return 'muted'
    return 'up' if val > prev else ('down' if val < prev else 'flat')

def mom_pts(val, prev):
    if val is None or prev is None:
        return 'N/A'
    diff = round(val - prev, 1)
    return f'+{diff}' if diff >= 0 else str(diff)

def mom_pct(val, prev):
    if val is None or prev is None:
        return 'N/A'
    diff = round((val - prev) / prev * 100, 1) if prev else 0
    return f'+{diff}%' if diff >= 0 else f'{diff}%'


def _extract_section(text, heading):
    """Extract content between `heading` and the next same-level heading or end."""
    pattern = re.escape(heading)
    m = re.search(pattern + r'\n(.*?)(?=\n#{1,3} |\Z)', text, re.DOTALL)
    return m.group(1).strip() if m else ''

PLACEHOLDER_PATTERNS = [
    r'^\[.*\]$',           # [fill in ...]
    r'^\[Priority \d\]',   # [Priority N]: ...
    r'^-\s*\[Priority \d',  # - [Priority N]: ...
    r'^-\s*$',             # bare dash
]

def _is_placeholder(content):
    for line in content.strip().splitlines():
        line = line.strip()
        if not line:
            continue
        if not any(re.match(p, line) for p in PLACEHOLDER_PATTERNS):
            return False
    return True

PRESERVED_SECTIONS = [
    '### Meeting Our ⭐⭐⭐⭐+ Goal: What We Need to Do',
    "## What's Coming Up",
]

def _preserve_narrative(existing_md, new_md):
    """Splice manually-edited sections from existing_md into new_md."""
    for heading in PRESERVED_SECTIONS:
        existing_content = _extract_section(existing_md, heading)
        if existing_content and not _is_placeholder(existing_content):
            new_content = _extract_section(new_md, heading)
            if new_content is not None:
                new_md = new_md.replace(
                    heading + '\n' + new_content,
                    heading + '\n' + existing_content,
                    1
                )
    return new_md


def _impact_str(rc):
    if not rc:
        return '[X improved ratings, X unchanged, X decreased.]'
    return (f"{rc['improved']} improved · {rc['unchanged']} unchanged · {rc['decreased']} decreased "
            f"*(of {rc['matched']} reviews active in both months — see footnote)*.")


def build_report(config, analysis, month_cap, year, prev_idea_snapshot=None):
    z = config['zendesk']
    p = config['prev']
    tbpro_note_md = f"\n*{z['tbpro_csat_note']}*\n" if z.get('tbpro_csat_note') else ''
    donor_note_md = f"\n*{z['donor_csat_note']}*\n" if z.get('donor_csat_note') else ''
    _rt_title, _rt_basis, _rt_items = donor_appeal_roundup(config.get('narrative') or {})
    if _rt_items:
        donor_note_md += f"\n### {_rt_title}\n" + (f"*{_rt_basis}*\n" if _rt_basis else '')
        donor_note_md += ''.join(
            f"{i}. **{e['theme']}:** {e.get('percent')}%"
            + (f" ({e['count']} tickets)" if e.get('count') is not None else '')
            + (f" — {str(e.get('text')).strip()}" if e.get('text') else '')
            + "\n"
            for i, e in enumerate(_rt_items, 1)
        )
    sumo = config.get('sumo', {})
    ideas = config.get('tbpro_ideas', {})
    narrative = config.get('narrative', {})

    # Friction top 3
    friction_order = [
        'Push / Notification Sync', 'Spam Filter Absent', 'Crashes & Freezes',
        'Calendar Missing', 'Stuck Outbox / Send Failure',
        'QR / Settings Import', 'Email Headers / Print',
    ]
    history = config.get('history_neg', {})
    sorted_friction = sorted(
        [(t, analysis['friction'][t]) for t in friction_order if t in analysis['friction']],
        key=lambda x: -x[1]['negative']
    )
    top3 = sorted_friction[:3]

    def trend_label(hist):
        if len(hist) < 2:
            return ''
        if hist[-1] > hist[-2]:
            return '🔴 Accelerating'
        if hist[-1] == 0 and hist[-2] == 0:
            return '🆕 New signal' if (len(hist) > 2 and hist[-3] == 0) else ''
        return '📉 Improving' if hist[-1] < hist[-2] else '➡️ Stable'

    # Goal section is written only when the YAML has goal_bullets; no placeholder text.
    goal_text = (narrative.get('goal_bullets') or '').strip()
    goal_md = (f"### Meeting Our ⭐⭐⭐⭐+ Goal: What We Need to Do\n{goal_text}\n" if goal_text else '')
    friction_detail = analysis.get('friction_detail', {})
    friction_md = ''
    for i, (theme, s) in enumerate(top3, 1):
        hist = list(history.get(theme, []))
        hist.append(s['negative'])
        trend_str = ' → '.join(str(x) for x in hist)
        label = trend_label(hist)
        detail = friction_detail.get(theme, {})
        quote_line = detail['quote'] if detail.get('quote') else '[No review text available]'
        flags_parts = []
        if detail.get('devices'):
            flags_parts.append(f'Devices: {detail["devices"]}')
        if detail.get('languages'):
            flags_parts.append(f'Languages: {detail["languages"]}')
        flags_line = ' · '.join(flags_parts) if flags_parts else '[No device/language data]'
        friction_md += f"""
**{i}. {theme}**
- {s['total']} mentions · {s['negative']} negative · avg rating {s['avg_rating']:.2f}★ · **TB:** {s['tb_count']} reviews, **K-9:** {s['k9_count']} reviews
- {quote_line}
- {flags_line}
- 3-month trend: {trend_str} negative mentions {label}
"""

    # TB Pro ideas
    new_ideas_md = ''
    for idea in ideas.get('new_this_month', []):
        delta = idea_mom_delta(idea['title'], idea['votes'], prev_idea_snapshot)
        new_ideas_md += f"- [{idea['title']}]({idea['url']}) — {idea['votes']} votes{delta} ({idea['tag']})\n"
    if not new_ideas_md:
        new_ideas_md = '- [Ideas not yet loaded — run FeatureOS pull]\n'

    top_ideas_md = ''
    for idea in ideas.get('top_alltime', []):
        delta = idea_mom_delta(idea['title'], idea['votes'], prev_idea_snapshot)
        status_note = f" · {idea['status']}" if idea.get('status') else ''
        top_ideas_md += f"- [{idea['title']}]({idea['url']}) — {idea['votes']} votes{delta} ({idea.get('tag','')}{status_note})\n"
    if not top_ideas_md:
        top_ideas_md = '- [Top ideas not yet loaded]\n'

    n_new_ideas = len(ideas.get('new_this_month', []))

    # SUMO
    d_sumo = sumo.get('desktop', {})
    a_sumo = sumo.get('android', {})
    d_solved = d_sumo.get('overall_solved_rate')
    a_solved = a_sumo.get('overall_solved_rate')
    d_mom = mom_pts(d_solved, p.get('desktop_solved_rate'))
    a_mom = mom_pts(a_solved, p.get('android_solved_rate'))
    d_total = d_sumo.get('total_questions', 'N/A')
    d_spam  = d_sumo.get('spam', 0)
    d_real  = (d_total - d_spam) if isinstance(d_total, int) else 'N/A'

    # Ratings MoM
    tb_rating_change = round(analysis['tb_avg_rating'] - p['tb_avg_rating'], 2) if p.get('tb_avg_rating') else 0
    k9_rating_change = round(analysis['k9_avg_rating'] - p['k9_avg_rating'], 2) if p.get('k9_avg_rating') else 0
    tb_arrow = mom_arrow(analysis['tb_avg_rating'], p.get('tb_avg_rating'))
    k9_arrow = mom_arrow(analysis['k9_avg_rating'], p.get('k9_avg_rating'))
    tb_change_str = f"+{tb_rating_change}" if tb_rating_change >= 0 else str(tb_rating_change)
    k9_change_str = f"+{k9_rating_change}" if k9_rating_change >= 0 else str(k9_rating_change)

    lede = lede_markdown(narrative.get('lede')) or f"[Draft lede for {month_cap} {year} — fill in after analysis is complete.]"
    experiments = (narrative.get('whats_coming_up') or narrative.get('experiments') or '').strip()
    coming_section = f"\n## What's Coming Up\n\n{experiments}\n" if experiments else ""
    tm_load = config.get('thundermail_load') or {}
    tm_load_md = ""
    if tm_load:
        tm_load_md = (
            f"- **Thundermail contact rate:** {tm_load.get('unique_requesters', '—')} unique "
            f"requesters / {tm_load.get('posthog_visible_users', '—')} PostHog-visible users "
            f"= {tm_load.get('contact_rate_visible_pct', '—')}% · "
            f"{tm_load.get('tickets_per_requester', '—')} requester-eligible tickets per requester. "
            "*Unique people (`uniq(person_id)`), never event totals; not an all-subscriber rate.*\n"
        )
        hub_note = ((tm_load.get("zendesk_services") or {}).get("Account Hub") or {}).get("note")
        if hub_note:
            tm_load_md += f"- **Accounts:** {hub_note}\n"
        repeat = tm_load.get("repeat_contactors") or {}
        if repeat:
            prev_repeat = repeat.get("prev") or {}
            prev_label = _repeat_month_label(prev_repeat.get("month"))
            good, bad = repeat.get("ratings_good") or 0, repeat.get("ratings_bad") or 0
            rated = good + bad
            sentiment = (
                f"Only {rated} of those tickets were rated, {good} good, {bad} bad"
                if rated else "None of those tickets were rated"
            )
            mom = ""
            if prev_repeat.get("count") is not None and repeat.get("count") is not None:
                direction = ("down from" if prev_repeat["count"] > repeat["count"]
                             else "up from" if prev_repeat["count"] < repeat["count"] else "level with")
                mom = f", {direction} {prev_repeat['count']} in {prev_label}"
            tm_load_md += (
                f"- **Repeat contactors:** {repeat.get('count', '—')} people wrote in twice or more — "
                f"{repeat.get('share_of_requesters_pct', '—')}% of requesters, "
                f"{repeat.get('tickets', '—')} of {tm_load.get('requester_eligible_tickets', '—')} eligible "
                f"tickets ({repeat.get('share_of_tickets_pct', '—')}%){mom}. {sentiment}. "
                "Counted by unique Zendesk requester emails, not Thundermail accounts — "
                "one person on two addresses counts as two. We hope to join these in 2027.\n"
            )

    _desktop_notes = narrative.get("roland_desktop") or []
    if not isinstance(_desktop_notes, list):
        _desktop_notes = []

    def _note_md(items, indent=""):
        lines = []
        for item in items:
            if isinstance(item, dict):
                text = str(item.get("text") or "").strip()
                if text:
                    lines.append(f"{indent}- {text}\n")
                lines.append(_note_md(item.get("children") or [], indent + "  "))
            else:
                text = str(item).strip()
                if text and text not in ("—", "-"):
                    lines.append(f"{indent}- {text}\n")
        return "".join(lines)

    desktop_notes_md = _note_md(_desktop_notes[1:])

    report_url = monthly_pages_url(year, f"{month_cap.lower()}.html")
    csv_url    = monthly_blob_url(year, f"{month_cap.lower()}.csv")

    md = f"""# {month_cap} {year} — Monthly Support Report

> **[→ View dashboard]({report_url})**

{lede}

---
## Support Metrics
- **Overall CSAT (adjusted):** {z['overall_csat'] or 'N/A'}%{csat_raw_note(z, 'overall_csat')}, {mom_pts(csat_basis(z, 'overall_csat'), p['overall_csat'])} pts MoM on raw {mom_arrow(csat_basis(z, 'overall_csat'), p['overall_csat'])}
- **CSAT — Donor Support:** {z['donor_csat'] or 'N/A'}% ({mom_pts(z['donor_csat'], p['donor_csat'])} pts MoM) {mom_arrow(z['donor_csat'], p['donor_csat'])}{'*' if z.get('donor_csat_note') else ''}
- **CSAT — Thundermail (adjusted):** {z['tbpro_csat'] or 'N/A'}%{csat_raw_note(z, 'tbpro_csat')}{'*' if z.get('tbpro_csat_note') else ' ✅'}
- **Volume:** {z['total_tickets'] or 'N/A'} tickets ({mom_pct(z['total_tickets'], p['total_tickets'])} MoM) — Donor Support {z['donor_tickets'] or 'N/A'}, Thundermail {z['tbpro_tickets'] or 'N/A'}{(', App Store Reviews ' + str(z['appstore_tickets'])) if z.get('appstore_tickets') else ''}
{tm_load_md.rstrip()}
{donor_note_md}{tbpro_note_md}
---
## Community Support

### Desktop Forum
- **Overall solved rate:** {d_solved or 'N/A'}% ({d_mom} pts MoM) · {d_real if d_sumo.get('spam') else d_total} questions · {(' '.join((narrative.get('sumo_desktop_signal') or narrative.get('roland_desktop'))) if isinstance((narrative.get('sumo_desktop_signal') or narrative.get('roland_desktop')), list) else (narrative.get('sumo_desktop_signal') or narrative.get('roland_desktop'))) or '[Key signal from Roland\'s data]'}
{desktop_notes_md}
### Android Forum
- **Overall solved rate:** {a_solved or 'N/A'}% ({a_mom} pts MoM) · {a_sumo.get('total_questions', '—')} questions · {(' '.join((narrative.get('sumo_android_signal') or narrative.get('roland_android'))) if isinstance((narrative.get('sumo_android_signal') or narrative.get('roland_android')), list) else (narrative.get('sumo_android_signal') or narrative.get('roland_android'))) or '[Key signal]'}

---
## Android Reviews
- **Engagement:** {analysis['replies_to_low_star']} incoming Play Store review tickets ({'up' if analysis['replies_to_low_star'] > (p['replies_to_low_star'] or 0) else 'down'} from {p['replies_to_low_star']} in {config['prev_month']})
- **Impact:** {_impact_str(analysis.get('rating_changes'))} Average monthly rating — TB {analysis['tb_avg_rating']:.2f}★ ({tb_change_str} from {config['prev_month']} {tb_arrow}) · K-9 {analysis['k9_avg_rating']:.2f}★ ({k9_change_str} from {config['prev_month']} {k9_arrow}) · Combined {analysis['overall_avg_rating']:.2f}★ *(simple weighted mean: each review counts once regardless of app)*
- **Volume:** {analysis['total_count']} total reviews — TB {analysis['tb_count']}{ (' (' + str(analysis['tb_count'] - analysis['beta_count']) + ' stable + ' + str(analysis['beta_count']) + ' beta)') if analysis.get('beta_count') else ''}, K-9 {analysis['k9_count']}. {analysis['unique_languages']} languages.

### Top 3 Friction Points
*Sourced from {analysis['total_count']} Play Store reviews (TB{' + Beta' if config.get('csv_tb_beta') else ''} + K-9, same codebase). Analyzed with AI.*
{friction_md}
{goal_md}
---
{coming_section}
---
## Data Access
Dashboard: [{month_cap.lower()}.html]({report_url})
Raw data (CSV): [{month_cap.lower()}.csv]({csv_url})

---
## Definitions
**Improved / unchanged / decreased** — ratings compared against the previous month's export by Review Link. Only reviews present in both exports are counted; these are reviews with activity (a reply or user edit) in the current month. Reviews with no activity in either month are excluded. Not a complete picture of all rating changes.

**Mentions** — count of Play Store reviews whose text matches a topic's keyword pattern, regardless of star rating. One review = one mention even if multiple keywords match.

**Negative** — mentions where the review is 1–3 stars.

**Avg rating** — mean star rating across all reviews matching that topic (1–5 scale).

**Overall solved rate (SUMO)** — percentage of questions that received any answer, including from the question creator, trusted contributors, and general members.

**Trusted contributor %** — share of answered questions where the last (or only) answer came from a trusted contributor.

**CSAT** — share of rated tickets marked Good. Measured on tickets solved in the report month, not tickets created. After a ticket is solved, the customer answers "Did you get the help you needed?" with Good or Bad. A follow-up asks, "Please tell us more about your support experience." Comments are optional. CSAT = Good ÷ (Good + Bad). Full playbook: [What is satisfaction and how do we measure it?](https://app.notion.com/p/mzthunderbird/What-is-satisfaction-and-how-do-we-measure-it-3062df5d45ae805e8ff3ce8d6894d555?source=copy_link)

**Adjusted CSAT** — the Zendesk rating with a manual include or exclude decision based on ticket content. A ticket is excluded when it isn't about the brand it was filed under. The adjusted figure is the headline. The raw figure, before any adjustment, is shown beside it and is the basis for month-over-month change, so the comparison uses the same method each month.

**CSAT response rate** — ratings received ÷ solved tickets surveyed. Low response rates mean a few ratings carry the whole percentage.

**Thundermail contact rate** — unique Zendesk requesters divided by unique people (`uniq(person_id)`, never Total count of events) on PostHog `accounts.activity` in the calendar month. That denominator is PostHog-visible users, not all subscribers, not the mail series, and not Stalwart-only IMAP users who never hit PostHog. Mail people are unique people who fired ham ingest, spam ingest, or outbound sent. Surfaces overlap and are never summed.

**Webmail sign-ins** — unique people with `accounts.login` and clientId `thunderbird-stormbox`. Long-lived sessions may not require a new sign-in, so this is a floor rather than a complete count of webmail users. Webmail tickets are tagged Thundermail what: UI::Webmail (`thundermail_what_ui__webmail`) or intelligent-triage webmail (`thundermail_entity_area_webmail`) — union, counted once. They can also sit on Account Hub / Thundermail service tags.

**Internal users** — PostHog people counts exclude internal and test users: anyone with a @thunderbird.net email, and events from localhost. Zendesk requesters are not filtered the same way.
"""
    return md


# ── Dashboard HTML ────────────────────────────────────────────────────────────

def fetch_android_github_work(month_prefix):
    """Fetch the report-month Android merge report and summarize user-visible work.

    This intentionally runs at generation time. The newsletter must compare support
    feedback with the current upstream merge report, never a copied list of August PRs.
    """
    report_name = f"merged-prs-{month_prefix}.md"
    api_path = (
        "repos/thunderbird/thunderbird-android-reports/contents/"
        f"reports/merged-prs/{report_name}"
    )
    try:
        result = subprocess.run(
            ["gh", "api", api_path, "-H", "Accept: application/vnd.github.raw+json"],
            capture_output=True, text=True, timeout=30,
        )
        if result.returncode:
            raise RuntimeError(result.stderr.strip())
        raw = result.stdout
    except (OSError, subprocess.TimeoutExpired, RuntimeError) as exc:
        print(f"  Android GitHub work fetch failed: {exc}")
        return None

    section = None
    rows = []
    counts = Counter()
    for line in raw.splitlines():
        heading = re.match(r"^### (Highlight|Include|Review)$", line)
        if heading:
            section = heading.group(1)
            continue
        if line.startswith("### ") or line.startswith("## "):
            section = None
        if section and re.match(r"^\| \[#\d+\]", line):
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) < 4:
                continue
            pr_match = re.search(r"#(\d+)", cells[0])
            if not pr_match:
                continue
            counts[section] += 1
            rows.append({
                "number": int(pr_match.group(1)),
                "title": redact(cells[3]),
                "classification": section,
                "beta": cells[5] != "-",
                "release": cells[6] != "-",
            })

    total = len(re.findall(r"^\| \[#\d+\]", raw, flags=re.M))
    return {
        "total": total,
        "reportable": counts["Highlight"] + counts["Include"],
        "highlight": counts["Highlight"],
        "include": counts["Include"],
        "rows": [r for r in rows if r["classification"] in ("Highlight", "Include")],
        "url": (
            "https://github.com/thunderbird/thunderbird-android-reports/blob/main/"
            f"reports/merged-prs/{report_name}"
        ),
    }

def build_dashboard_legacy(config, analysis, month_cap, year, today, prev_idea_snapshot=None, k9_discourse=None, history=None, connect_android_ideas=None, sumo_contributors=None, status_moves_block=None, quarterly_review=None):
    z = config['zendesk']
    p = config['prev']
    history_neg = config.get('history_neg', {})
    sumo = config.get('sumo', {})

    friction_order = [
        'Push / Notification Sync', 'Spam Filter Absent', 'Crashes & Freezes',
        'Calendar Missing', 'Stuck Outbox / Send Failure',
        'QR / Settings Import', 'Email Headers / Print',
    ]

    # Friction rows
    friction_rows_html = ''
    gh_report = monthly_blob_url(year, f"{month_cap.lower()}.md")
    for theme in friction_order:
        if theme not in analysis['friction']:
            continue
        s = analysis['friction'][theme]
        hist = list(history_neg.get(theme, []))
        hist.append(s['negative'])
        trend_str = ' → '.join(str(x) for x in hist)
        arrow = '📈' if (len(hist) > 1 and hist[-1] > hist[-2]) else ('📉' if (len(hist) > 1 and hist[-1] < hist[-2]) else '➡️')
        neg_class = 'high' if s['negative'] >= 10 else ('med' if s['negative'] >= 5 else 'low')
        anchor = FRICTION_ANCHORS.get(theme, '')
        link = f'{gh_report}{anchor}'
        friction_rows_html += f"""
      <tr>
        <td><a href="{link}" target="_blank" style="color:var(--text);text-decoration:none;border-bottom:1px dotted var(--border)"><strong>{theme}</strong></a></td>
        <td class="num">{s['total']}</td>
        <td class="num neg-{neg_class}">{s['negative']}</td>
        <td class="num">{s['avg_rating']:.2f}★</td>
        <td class="num">{s['tb_count']}</td>
        <td class="num">{s['k9_count']}</td>
        <td class="trend">{trend_str} {arrow}</td>
      </tr>"""

    # Language rows
    lang_rows_html = ''
    total_reviews = analysis['total_count']
    for code, count in analysis['top_languages']:
        pct = count / total_reviews * 100
        name = LANG_NAMES.get(code, code)
        lang_rows_html += f'<tr><td>{name}</td><td class="num">{count}</td><td><div class="bar" style="width:{pct*3:.0f}px"></div></td></tr>'

    # Rating charts
    dist_tb  = analysis['rating_dist_tb']
    dist_k9  = analysis['rating_dist_k9']
    tb_labels = [str(k) for k in range(1, 6)]
    tb_vals   = [dist_tb.get(str(k), 0) for k in range(1, 6)]
    k9_vals   = [dist_k9.get(str(k), 0) for k in range(1, 6)]

    # TB Pro ideas
    ideas = config.get('tbpro_ideas', {})
    new_ideas_html = ''
    for idea in ideas.get('new_this_month', []):
        delta = idea_mom_delta(idea['title'], idea['votes'], prev_idea_snapshot or {})
        delta_html = f' <span style="color:var(--green);font-size:.75rem">{delta}</span>' if delta else ''
        new_ideas_html += f'<tr><td><a href="{_esc(idea["url"])}" target="_blank" style="color:var(--text)">{_esc(idea["title"])}</a></td><td class="num">{idea["votes"]}{delta_html}</td><td style="color:var(--muted);font-size:.8rem">{_esc(idea.get("tag",""))}</td></tr>'
    if not new_ideas_html:
        new_ideas_html = '<tr><td colspan="3" style="color:var(--muted)">Not yet loaded</td></tr>'

    top_ideas_html = ''
    for idea in ideas.get('top_alltime', []):
        delta = idea_mom_delta(idea['title'], idea['votes'], prev_idea_snapshot or {})
        delta_html = f' <span style="color:var(--green);font-size:.75rem">{delta}</span>' if delta else ''
        status_html = idea_status_html(idea.get('status'))
        top_ideas_html += f'<tr><td><a href="{_esc(idea["url"])}" target="_blank" style="color:var(--text)">{_esc(idea["title"])}</a></td><td class="num">{idea["votes"]}{delta_html}</td><td>{status_html}</td><td style="color:var(--muted);font-size:.8rem">{_esc(idea.get("tag",""))}</td></tr>'
    if not top_ideas_html:
        top_ideas_html = '<tr><td colspan="4" style="color:var(--muted)">Not yet loaded</td></tr>'

    shipped_ideas_html = build_shipped_ideas_html(ideas)
    status_moves_html = build_status_moves_html(status_moves_block, month_cap)
    quarterly_review_html = build_quarterly_review_html(quarterly_review)

    n_new_ideas = len(ideas.get('new_this_month', []))

    # SUMO
    d_sumo = sumo.get('desktop', {})
    a_sumo = sumo.get('android', {})

    def val(v):
        return v if v is not None else '—'

    d_total = val(d_sumo.get('total_questions'))
    d_spam  = val(d_sumo.get('spam'))
    d_real  = (d_sumo['total_questions'] - d_sumo.get('spam', 0)) if d_sumo.get('total_questions') is not None else '—'
    d_solved = val(d_sumo.get('overall_solved_rate'))
    d_ignored = val(d_sumo.get('ignored_pct'))
    d_tc_pct = val(d_sumo.get('trusted_contributor_pct'))
    d_tc_n   = val(d_sumo.get('trusted_contributors'))

    a_total = val(a_sumo.get('total_questions'))
    a_spam  = val(a_sumo.get('spam'))
    a_real  = (a_sumo['total_questions'] - a_sumo.get('spam', 0)) if a_sumo.get('total_questions') is not None else '—'
    a_solved = val(a_sumo.get('overall_solved_rate'))
    a_ignored = val(a_sumo.get('ignored_pct'))
    a_tc_pct = val(a_sumo.get('trusted_contributor_pct'))
    a_contribs = ', '.join(a_sumo.get('contributors', [])) or '—'

    d_signals_html = ''
    for sig in d_sumo.get('top_signals', []):
        mom_val = sig.get('mom_pct')
        mom = f'+{mom_val}%' if (mom_val is not None and mom_val >= 0) else (f'{mom_val}%' if mom_val is not None else '—')
        d_signals_html += f'<tr><td>{sig["name"]}</td><td class="num">{sig["questions"]}</td><td class="num up">{mom}</td></tr>'

    a_signals_html = ''
    for sig in a_sumo.get('top_signals', []):
        a_signals_html += f'<tr><td>{sig["name"]}</td><td class="num">{sig.get("questions","—")}</td></tr>'

    # Trusted contributor count rows (conditional — only render if a count is set in yaml)
    d_tc_n_raw = d_sumo.get('trusted_contributors')
    a_tc_n_raw = a_sumo.get('trusted_contributors')
    d_tc_row = (
        f'<tr><td>Trusted contributors</td><td class="num">{d_tc_n_raw}</td>'
        f'<td class="num muted">—</td><td class="num muted">—</td></tr>'
    ) if isinstance(d_tc_n_raw, int) else ''
    a_tc_row = (
        f'<tr><td>Trusted contributors</td><td class="num">{a_tc_n_raw}</td>'
        f'<td class="num muted">—</td><td class="num muted">—</td></tr>'
    ) if isinstance(a_tc_n_raw, int) else ''

    # ── Desktop extras: SUMO trending, priorities, Connect ideas ──
    month_lower = month_cap.lower()
    extras_base = Path(__file__).parent.parent

    def _read_csv(name):
        path = _find_extra(extras_base, year, name)
        if path is None:
            return None
        with open(path, encoding='utf-8') as f:
            return list(csv.DictReader(f))

    trending_blob = _extra_blob_url(extras_base, year, f'{month_lower}_sumo_trending.md')
    priorities_blob = _extra_blob_url(extras_base, year, f'{month_lower}_desktop_priorities.md')
    connect_blob = _extra_blob_url(extras_base, year, f'{month_lower}_connect_ideas.md')

    trending_rows = _read_csv(f'{month_lower}_sumo_trending.csv') or []
    priorities_rows = _read_csv(f'{month_lower}_desktop_priorities.csv') or []
    connect_rows = _read_csv(f'{month_lower}_connect_ideas.csv') or []

    # Build 3-month rolling history for trending topics
    NUM_TO_MONTH = {v: k for k, v in MONTH_NUMS.items()}
    def _prior_month_name(mnum, yr):
        m = int(mnum)
        if m == 1:
            return NUM_TO_MONTH['12'], yr - 1
        return NUM_TO_MONTH[f'{m-1:02d}'], yr
    prev1_name, prev1_yr = _prior_month_name(config.get('month_num', '01'), year)
    prev2_name, prev2_yr = _prior_month_name(MONTH_NUMS[prev1_name], prev1_yr)
    trending_prev1 = _read_csv(f'{prev1_name}_sumo_trending.csv') or []
    trending_prev2 = _read_csv(f'{prev2_name}_sumo_trending.csv') or []

    def _trending_pct_map(rows):
        return {r['topic']: float(r['percent_of_total']) for r in rows if r.get('topic')}

    def _trending_count_map(rows):
        return {r['topic']: int(r['count']) for r in rows if r.get('topic')}

    pct_prev2 = _trending_pct_map(trending_prev2)
    pct_prev1 = _trending_pct_map(trending_prev1)
    cnt_prev2 = _trending_count_map(trending_prev2)
    cnt_prev1 = _trending_count_map(trending_prev1)

    if trending_rows:
        top10 = trending_rows[:10]
        has_history = bool(trending_prev1)

        if has_history:
            prev1_cap = prev1_name.capitalize()
            prev2_cap = prev2_name.capitalize() if trending_prev2 else None
            thead = (
                f'<thead><tr>'
                f'<th style="width:36px">#</th><th>Topic</th>'
                + (f'<th class="num muted" style="font-size:.75rem">{prev2_cap}</th>' if prev2_cap else '')
                + f'<th class="num muted" style="font-size:.75rem">{prev1_cap}</th>'
                f'<th class="num">{month_cap}</th>'
                f'<th class="num" style="font-size:.75rem">3-mo avg</th>'
                f'</tr></thead>'
            )
            rows_html = ''
            for r in top10:
                topic = r['topic']
                cur_pct = float(r['percent_of_total'])
                cur_cnt = int(r['count'])
                p1_pct  = pct_prev1.get(topic)
                p2_pct  = pct_prev2.get(topic)
                p1_cnt  = cnt_prev1.get(topic, 0)
                p2_cnt  = cnt_prev2.get(topic, 0)

                # Trend vs prior month
                if p1_pct is not None:
                    delta = cur_pct - p1_pct
                    if delta >= 1.5:   arrow = '<span style="color:var(--critical)">↑</span>'
                    elif delta <= -1.5: arrow = '<span style="color:var(--success)">↓</span>'
                    else:               arrow = '<span style="color:var(--muted)">→</span>'
                else:
                    arrow = ''

                # 3-mo avg
                avail = [x for x in [p2_pct, p1_pct, cur_pct] if x is not None]
                avg = sum(avail) / len(avail)

                p2_cell = (f'<td class="num muted" style="font-size:.8rem">{p2_cnt}<br>'
                           f'<span style="font-size:.7rem">{p2_pct:.1f}%</span></td>'
                           if prev2_cap else '')
                p1_cell = (f'<td class="num muted" style="font-size:.8rem">{p1_cnt}<br>'
                           f'<span style="font-size:.7rem">{p1_pct:.1f}%</span></td>'
                           if p1_pct is not None else
                           f'<td class="num muted" style="font-size:.7rem">—</td>')

                rows_html += (
                    f'<tr>'
                    f'<td class="muted" style="font-size:.8rem">{r["rank"]}</td>'
                    f'<td>{topic} {arrow}</td>'
                    + p2_cell
                    + p1_cell
                    + f'<td class="num"><strong>{cur_cnt}</strong><br>'
                    f'<span style="font-size:.7rem">{cur_pct:.1f}%</span></td>'
                    f'<td class="num muted" style="font-size:.8rem">{avg:.1f}%</td>'
                    f'</tr>'
                )
        else:
            thead = (
                f'<thead><tr><th style="width:50px">#</th><th>Topic</th>'
                f'<th class="num">Count</th><th class="num">% of total</th></tr></thead>'
            )
            rows_html = ''.join(
                f'<tr><td>{r["rank"]}</td><td>{r["topic"]}</td>'
                f'<td class="num">{r["count"]}</td>'
                f'<td class="num muted">{r["percent_of_total"]}%</td></tr>'
                for r in top10
            )

        desktop_trending_html = (
            f'<div class="subsection-header" style="--sc: var(--sky)" id="top-trending-topics">'
            f'<h3><a href="#top-trending-topics">Top Trending Topics<span class="anchor">#</span></a></h3>'
            f'<span class="sh-meta">SUMO tag rollup · top 10 of {len(trending_rows)} · '
            f'<a href="{trending_blob}" style="color:var(--sky)" target="_blank">full report →</a></span>'
            f'</div>'
            f'<div class="box"><table>{thead}<tbody>{rows_html}</tbody></table></div>'
        )
    else:
        desktop_trending_html = ''

    if priorities_rows:
        theme_descriptions = {
            'Authentication / OAuth fragility': (
                'Heavy on Gmail, Outlook, Yahoo, Comcast provider failures. '
                'Recurring patterns: "stopped working after password change," '
                '"broke after Thunderbird update," repeated password prompts, '
                'connection / server reset, and friction with the new Account Setup Hub.'
            ),
            'Update regressions': (
                'Visible across UI, send/receive, drag-and-drop, and folder display. '
                'Updates are breaking established workflows at scale — a release-process '
                'and regression-detection problem more than a feature problem.'
            ),
            'Data loss / folder integrity': (
                'Highest-emotional-charge bucket. Folders/emails disappearing, "wiped out '
                'all my folders," "Local Folders gone," "Recover Emails removed by Expunge." '
                'High urgency, high trust impact — these are the "I lost everything" tickets.'
            ),
        }
        rows_html = ''
        for r in priorities_rows:
            theme = r['theme']
            desc = theme_descriptions.get(theme, '')
            rows_html += (
                f'<tr><td><strong>{r["rank"]}.</strong> {theme}'
                f'<br><span style="font-size:.8rem;color:var(--muted)">{desc}</span></td>'
                f'<td class="num"><strong>{r["count"]}</strong></td>'
                f'<td class="num muted">{r["percent_of_total"]}%</td></tr>'
            )
        desktop_priorities_html = (
            f'<div class="subsection-header" style="--sc: var(--sky)" id="recommended-priorities">'
            f'<h3><a href="#recommended-priorities">Recommended Priorities — Community Signal<span class="anchor">#</span></a></h3>'
            f'<span class="sh-meta">3 themes · '
            f'<a href="{priorities_blob}" style="color:var(--sky)" target="_blank">full drill-down →</a></span>'
            f'</div>'
            f'<div class="box"><table>'
            f'<thead><tr><th>Theme</th><th class="num">Questions</th><th class="num">% of total</th></tr></thead>'
            f'<tbody>{rows_html}</tbody></table></div>'
        )
    else:
        desktop_priorities_html = ''

    if connect_rows:
        top5 = connect_rows[:5]
        rows_html = ''.join(
            f'<tr><td class="num">{r["kudos"]}</td>'
            f'<td class="num muted">{int(r["views"]):,}</td>'
            f'<td>{r["status"]}</td>'
            f'<td><a href="{r["url"]}" target="_blank" style="color:var(--text)">{r["subject"]}</a></td></tr>'
            for r in top5
        )
        total_kudos = sum(int(r['kudos']) for r in connect_rows)
        total_views = sum(int(r['views']) for r in connect_rows)
        desktop_connect_html = (
            f'<div class="subsection-header" style="--sc: var(--sky)" id="mozilla-connect">'
            f'<h3><a href="#mozilla-connect">Mozilla Connect — Community Wishlist<span class="anchor">#</span></a></h3>'
            f'<span class="sh-meta">{len(connect_rows)} ideas · {total_kudos} kudos · '
            f'{total_views:,} views · '
            f'<a href="{connect_blob}" style="color:var(--sky)" target="_blank">full report →</a></span>'
            f'</div>'
            f'<div class="box"><table>'
            f'<thead><tr><th class="num">Kudos</th><th class="num">Views</th>'
            f'<th>Status</th><th>Idea</th></tr></thead>'
            f'<tbody>{rows_html}</tbody></table></div>'
        )
    else:
        desktop_connect_html = ''

    # Android Connect wishlist
    if connect_android_ideas:
        month_prefix_ca = f"{year}-{config['month_num']}"
        prev_ca = {}
        if history:
            prior_keys = sorted(k for k in history if k < month_prefix_ca)
            if prior_keys:
                prev_ca = (history[prior_keys[-1]].get('connect_android') or {})
        ca_rows_html = ''
        for i, idea in enumerate(connect_android_ideas[:10], 1):
            prev_kudos = prev_ca.get(idea['url'])
            if prev_kudos is not None:
                diff = idea['kudos'] - prev_kudos
                delta_html = f'<span style="color:var(--{"green" if diff > 0 else "muted"})">{("+" if diff > 0 else "")}{diff}</span>'
            else:
                delta_html = '<span class="muted">—</span>'
            ca_rows_html += (
                f'<tr><td class="num muted">{i}</td>'
                f'<td><a href="{_esc(idea["url"])}" target="_blank" style="color:var(--text)">{_esc(idea["title"])}</a></td>'
                f'<td class="num">{idea["kudos"]}</td>'
                f'<td class="num">{delta_html}</td></tr>'
            )
        android_connect_html = (
            f'<div class="subsection-header" style="--sc: var(--orange)" id="connect-android">'
            f'<h3><a href="#connect-android">Mozilla Connect — Community Wishlist<span class="anchor">#</span></a></h3>'
            f'<span class="sh-meta">{len(connect_android_ideas)} ideas · '
            f'<a href="https://connect.mozilla.org/t5/ideas/idb-p/ideas/label-name/thunderbird%20android/tab/most-kudoed" '
            f'style="color:var(--orange)" target="_blank">view all on Mozilla Connect →</a></span>'
            f'</div>'
            f'<div class="box"><table>'
            f'<thead><tr><th class="num">#</th><th>Idea</th><th class="num">Kudos</th><th class="num">MoM</th></tr></thead>'
            f'<tbody>{ca_rows_html}</tbody></table></div>'
        )
    else:
        android_connect_html = ''

    # SUMO top contributors HTML builders
    def _sumo_contribs_html(contribs, color):
        if not contribs:
            return ''
        rows = ''.join(
            f'<tr><td><a href="https://support.mozilla.org/en-US/user/{urllib.parse.quote(str(u), safe="")}" '
            f'target="_blank" style="color:var({color})">{_esc(u)}</a></td>'
            f'<td class="num">{c}</td></tr>'
            for u, c in contribs
        )
        return (
            f'<div class="box"><h3>Top Contributors — SUMO</h3>'
            f'<table><thead><tr><th>Username</th><th class="num">Answers</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>'
        )

    desktop_contribs = (sumo_contributors or {}).get('desktop', [])
    android_contribs = (sumo_contributors or {}).get('android', [])
    desktop_contribs_html = _sumo_contribs_html(desktop_contribs, '--sky')
    android_contribs_html = _sumo_contribs_html(android_contribs, '--teal')

    # 3-month SUMO trends from history
    def sumo_trend(metric_key, current_val):
        if not history:
            return ''
        month_prefix = f"{year}-{config['month_num']}"
        keys = sorted(k for k in history if k < month_prefix)[-2:]
        vals = [history[k]['sumo'].get(metric_key) for k in keys] + [current_val]
        vals = [v for v in vals if v is not None]
        if len(vals) < 2:
            return ''
        return ' → '.join(str(v) for v in vals)

    # K-9 Discourse section
    if k9_discourse:
        kd = k9_discourse
        # 3-month trends for K-9 Discourse
        month_prefix_local = f"{year}-{config['month_num']}"
        prior_k9_keys = sorted(k for k in (history or {}) if k < month_prefix_local and (history or {}).get(k, {}).get('k9_discourse'))[-2:]

        def k9d_trend(metric_key, current_val):
            vals = [(history or {})[k]['k9_discourse'].get(metric_key) for k in prior_k9_keys] + [current_val]
            vals = [v for v in vals if v is not None]
            return ' → '.join(str(v) for v in vals) if len(vals) >= 2 else ''

        def k9_theme_trend(theme_name, current_count):
            vals = [(history or {})[k]['k9_discourse'].get('themes', {}).get(theme_name, 0) for k in prior_k9_keys] + [current_count]
            prior_vals = vals[:-1]
            is_new = all(v == 0 for v in prior_vals) and prior_k9_keys
            trend_str = ' → '.join(str(v) for v in vals) if len(vals) >= 2 else ''
            return trend_str, is_new

        k9_themes_rows = []
        for name, count in kd['top_themes']:
            trend_str, is_new = k9_theme_trend(name, count)
            new_badge = ' <span style="font-size:.65rem;color:var(--k9);font-weight:600">NEW ↑</span>' if is_new else ''
            # Red if current count more than doubles vs. the oldest value in the 3-month window
            oldest = [(history or {})[k]['k9_discourse'].get('themes', {}).get(name, 0) for k in prior_k9_keys[:1]]
            is_doubling = oldest and oldest[0] > 0 and count >= oldest[0] * 2
            count_html = f'<span style="color:var(--red);font-weight:600">{count}</span>' if is_doubling else str(count)
            trend_cell = f'<td class="num muted" style="font-size:.75rem">{trend_str}</td>' if trend_str else '<td></td>'
            k9_themes_rows.append(f'<tr><td>{_esc(name)}{new_badge}</td><td class="num">{count_html}</td>{trend_cell}</tr>')
        k9_themes_html = ''.join(k9_themes_rows)
        k9_themes_header = '<tr><th>Theme</th><th class="num">Topics</th><th class="num">3-mo trend</th></tr>'
        k9_contrib_rows = ''.join(
            f'<tr><td><a href="https://forum.k9mail.app/u/{urllib.parse.quote(str(u), safe="")}" style="color:var(--k9)" target="_blank">{_esc(u)}</a></td><td class="num">{c}</td></tr>'
            for u, c in kd.get('top_contributors', [])
        )
        k9_contrib_html = (
            f'<div class="box"><h3>Top Contributors</h3>'
            f'<table><thead><tr><th>Username</th><th class="num">Posts</th></tr></thead>'
            f'<tbody>{k9_contrib_rows}</tbody></table></div>'
        ) if k9_contrib_rows else ''
        topics_trend  = k9d_trend('total_topics',   kd['total_topics'])
        solved_trend  = k9d_trend('solved_pct',     kd['solved_pct'])
        unans_trend   = k9d_trend('unanswered_pct', kd['unanswered_pct'])
        k9_forum_section_html = f'''<div class="subsection-header" style="--sc: var(--k9)" id="k9-mail-forum">
  <h3><a href="#k9-mail-forum">K-9 Mail Forum<span class="anchor">#</span></a></h3>
  <span class="sh-meta">forum.k9mail.app · all categories · {month_cap} {year}</span>
</div>
<div class="grid" style="--sc: var(--k9)">
  <div class="card">
    <div class="label">New Topics</div>
    <div class="value">{kd['total_topics']}</div>
    <div class="change muted">{f'3-mo: {topics_trend}' if topics_trend else 'first month tracked'}</div>
  </div>
  <div class="card">
    <div class="label">Accepted Answer</div>
    <div class="value {'up' if kd['solved_pct'] >= 30 else 'down'}">{kd['solved_pct']}%</div>
    <div class="change muted">{f'3-mo: {solved_trend}%' if solved_trend else 'first month tracked'}</div>
  </div>
  <div class="card">
    <div class="label">Unanswered</div>
    <div class="value {'down' if kd['unanswered_pct'] >= 30 else ''}">{kd['unanswered_pct']}%</div>
    <div class="change muted">{f'3-mo: {unans_trend}%' if unans_trend else 'first month tracked'}</div>
  </div>
</div>
{'<div class="box"><h3>Top Topic Themes</h3><table><thead>' + k9_themes_header + '</thead><tbody>' + k9_themes_html + '</tbody></table></div>' if k9_themes_html else ''}
{k9_contrib_html}
<div class="box" style="font-size:.75rem;color:var(--muted);margin-top:.5rem">
  <strong style="color:var(--text)">Methodology</strong> — Topics sourced from the K-9 Mail Discourse forum
  (<a href="https://forum.k9mail.app" style="color:var(--k9)" target="_blank">forum.k9mail.app</a>)
  via the public Discourse search API, across all forum categories, filtered to the report month.
  <em>Accepted answer %</em> counts topics where a reply was marked as the solution — this undercounts
  actual resolution since many resolved threads are never formally marked.
  <em>Unanswered %</em> counts topics with zero replies.
  Themes are matched by keyword pattern against topic titles only.
  Data is fetched automatically at report generation time.
</div>'''
    else:
        k9_forum_section_html = ''

    # MoM helpers
    def csat_change(cur, prev):
        if cur is None or prev is None: return '—'
        d = round(cur - prev, 1)
        return f'+{d} pts' if d >= 0 else f'{d} pts'

    def ticket_change(cur, prev):
        if cur is None or prev is None: return '—'
        d = round((cur - prev) / prev * 100, 1) if prev else 0
        return f'+{d}%' if d >= 0 else f'{d}%'

    tb_rc = round(analysis['tb_avg_rating'] - p['tb_avg_rating'], 2) if p.get('tb_avg_rating') else 0
    k9_rc = round(analysis['k9_avg_rating'] - p['k9_avg_rating'], 2) if p.get('k9_avg_rating') else 0
    tb_rc_str = f'+{tb_rc}' if tb_rc >= 0 else str(tb_rc)
    k9_rc_str = f'+{k9_rc}' if k9_rc >= 0 else str(k9_rc)
    tb_dir = 'up' if tb_rc > 0 else ('down' if tb_rc < 0 else 'flat')
    k9_dir = 'up' if k9_rc > 0 else ('down' if k9_rc < 0 else 'flat')

    prev_month = config['prev_month']
    report_url = monthly_blob_url(year, f"{month_cap.lower()}.md")

    report_note = (config.get('narrative') or {}).get('report_note') or ''
    report_note_html = f'<div class="report-note"><strong>Note:</strong> {report_note}</div>' if report_note else ''

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{month_cap} {year} — Thunderbird Support Dashboard</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
  :root {{
    --bg: #0f1117; --surface: #1a1d27; --border: #2a2d3a;
    --text: #e2e8f0; --muted: #94a3b8; --accent: #6366f1;
    --green: #22c55e; --red: #ef4444; --yellow: #f59e0b;
    --orange: #f97316; --sky: #38bdf8; --teal: #2dd4bf; --k9: #a78bfa;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{ background: var(--bg); color: var(--text); font-family: -apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif; padding: 2rem; max-width: 1200px; margin: 0 auto; }}
  h1 {{ font-size: 1.6rem; margin-bottom: .25rem; }}
  .subtitle {{ color: var(--muted); font-size: .9rem; margin-bottom: 2rem; }}
  .section-header {{ display: flex; align-items: center; gap: .75rem; margin: 2.5rem 0 1rem; padding-bottom: .6rem; border-bottom: 2px solid var(--sc); }}
  .section-header h2 {{ font-size: 1.1rem; font-weight: 700; text-transform: uppercase; letter-spacing: .1em; color: var(--sc); }}
  .section-header .sh-meta {{ font-size: .8rem; color: var(--muted); font-weight: 400; text-transform: none; letter-spacing: 0; }}
  .subsection-header {{ display: flex; align-items: center; gap: .75rem; margin: 2rem 0 .75rem; padding-bottom: .4rem; border-bottom: 1px dashed var(--sc); scroll-margin-top: 1rem; }}
  .subsection-header h3 {{ font-size: .9rem; font-weight: 600; text-transform: uppercase; letter-spacing: .08em; color: var(--sc); }}
  .subsection-header h3 a {{ color: inherit; text-decoration: none; }}
  .subsection-header h3 a:hover .anchor {{ opacity: 1; }}
  .subsection-header .anchor {{ opacity: 0; margin-left: .35rem; color: var(--muted); font-weight: 400; transition: opacity .15s; }}
  .subsection-header .sh-meta {{ font-size: .75rem; color: var(--muted); font-weight: 400; text-transform: none; letter-spacing: 0; }}
  .subsection-header:target {{ background: rgba(99,102,241,.08); border-radius: 6px; padding: .4rem .75rem; margin-left: -.75rem; margin-right: -.75rem; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit,minmax(160px,1fr)); gap: 1rem; margin-bottom: 1.5rem; }}
  .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 1.25rem; border-top: 3px solid var(--sc, var(--border)); }}
  .card .label {{ font-size: .75rem; color: var(--muted); text-transform: uppercase; letter-spacing: .05em; margin-bottom: .4rem; }}
  .card .value {{ font-size: 2rem; font-weight: 700; }}
  .card .change {{ font-size: .8rem; color: var(--muted); margin-top: .25rem; }}
  .up {{ color: var(--green); }} .down {{ color: var(--red); }} .flat {{ color: var(--yellow); }} .muted {{ color: var(--muted); }}
  .box {{ background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 1.5rem; margin-bottom: 1.5rem; }}
  .box h3 {{ font-size: .8rem; color: var(--muted); text-transform: uppercase; letter-spacing: .08em; margin-bottom: 1rem; }}
  .two-col {{ display: grid; grid-template-columns: 1fr 1fr; gap: 1.5rem; margin-bottom: 1.5rem; }}
  @media(max-width:700px){{ .two-col {{ grid-template-columns: 1fr; }} }}
  table {{ width: 100%; border-collapse: collapse; font-size: .875rem; }}
  th {{ text-align: left; color: var(--muted); font-weight: 500; padding: .5rem .75rem; border-bottom: 1px solid var(--border); font-size: .75rem; text-transform: uppercase; }}
  td {{ padding: .6rem .75rem; border-bottom: 1px solid var(--border); }}
  tr:last-child td {{ border-bottom: none; }}
  .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .trend {{ color: var(--muted); font-size: .8rem; }}
  .neg-high {{ color: var(--red); font-weight: 700; }}
  .neg-med {{ color: var(--yellow); font-weight: 600; }}
  .neg-low {{ color: var(--text); }}
  .bar {{ height: 8px; background: var(--accent); border-radius: 4px; display: inline-block; }}
  canvas {{ max-height: 260px; }}
  .alert {{ background: #2d1a1a; border: 1px solid #7f1d1d; border-radius: 10px; padding: 1rem 1.5rem; margin-bottom: 1.5rem; }}
  .alert-title {{ color: var(--red); font-weight: 700; margin-bottom: .35rem; }}
  .alert p {{ font-size: .9rem; color: #fca5a5; }}
  .filter-bar {{ display: flex; gap: .5rem; flex-wrap: wrap; margin-bottom: 1.5rem; }}
  .filter-btn {{ background: var(--surface); border: 1px solid var(--border); border-radius: 20px; padding: .35rem .9rem; font-size: .8rem; cursor: pointer; color: var(--muted); transition: all .15s; }}
  .filter-btn:hover {{ border-color: var(--text); color: var(--text); }}
  .filter-btn.active {{ color: var(--bg); font-weight: 600; }}
  .filter-section {{ transition: opacity .15s; }}
  .report-note {{ background: #1a2333; border: 1px solid #2d3a5a; border-left: 3px solid var(--sky); border-radius: 8px; padding: .75rem 1rem; margin: 0 0 1.5rem; font-size: .9rem; color: #c8d4ec; }}
  .report-note strong {{ color: var(--sky); }}
  .idea-status {{ display:inline-block; font-size:.7rem; font-weight:600; line-height:1.35; padding:2px 8px; border-radius:99px; border:1px solid var(--border); color:var(--muted); white-space:nowrap; }}
  .idea-status--flight {{ color:var(--accent); border-color:var(--accent); background:#1a1d3a; }}
  .idea-status--roadmap {{ color:var(--yellow); border-color:var(--yellow); background:#2a2010; }}
  .idea-status--landed {{ color:var(--green); border-color:var(--green); background:#0f2a1a; }}
  .idea-status--declined {{ color:var(--muted); border-color:var(--border); }}
  .idea-status--review {{ color:#a78bfa; border-color:#a78bfa; background:#1a1530; }}
  .idea-status--exploring {{ color:var(--yellow); border-color:var(--yellow); background:#2a2010; }}
  .idea-row-list {{ list-style:none;padding:0;margin:0;display:flex;flex-direction:column;gap:.5rem;font-size:.82rem; }}
  .idea-row-list li {{ display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:.25rem .75rem;align-items:baseline;line-height:1.45;color:var(--muted); }}
  .idea-row-list .idea-row__title {{ color:var(--text);min-width:0; }}
  .idea-row-list .idea-row__votes {{ white-space:nowrap;font-variant-numeric:tabular-nums; }}
  .idea-row-list .idea-status {{ justify-self:end; }}
  .idea-row-list__empty {{ display:block;color:var(--muted); }}
  .tbl-muted {{ color:var(--muted); }}
</style>
</head>
<body>
<div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:.5rem;margin-bottom:.25rem">
  <h1>{month_cap} {year} — Thunderbird Support Dashboard</h1>
  <a href="{report_url}" style="font-size:.85rem;color:var(--accent);text-decoration:none;">Full report on GitHub →</a>
</div>
<p class="subtitle">{month_cap} {year} report · generated {today}</p>

<div class="filter-bar">
  <button class="filter-btn active" style="background:var(--accent);border-color:var(--accent)" onclick="filterSection('all', this)">All</button>
  <button class="filter-btn" onclick="filterSection('donor', this)">Donor Care</button>
  <button class="filter-btn" onclick="filterSection('tbpro', this)">Thundermail</button>
  <button class="filter-btn" onclick="filterSection('android', this)">Android</button>
  <button class="filter-btn" onclick="filterSection('desktop', this)">Desktop</button>
</div>

<div class="filter-section" data-section="donor">
<div class="section-header" style="--sc: var(--green)">
  <h2>Donor Care</h2>
  <span class="sh-meta">{z['donor_tickets'] or '—'} tickets · Zendesk</span>
</div>
{report_note_html}
<div class="grid" style="--sc: var(--green)">
  <div class="card">
    <div class="label">Donor CSAT</div>
    <div class="value {'up' if (z['donor_csat'] or 0) > p['donor_csat'] else 'down'}">{z['donor_csat'] or '—'}%</div>
    <div class="change {'up' if (z['donor_csat'] or 0) > p['donor_csat'] else 'down'}">{csat_change(z['donor_csat'], p['donor_csat'])} MoM</div>
    {'<p style="font-size:.75rem;color:var(--muted);margin-top:.25rem;margin-bottom:0">' + z["donor_csat_note"] + '</p>' if z.get("donor_csat_note") else ''}
  </div>
  <div class="card">
    <div class="label">Donor Tickets</div>
    <div class="value">{z['donor_tickets'] or '—'}</div>
    <div class="change down">{ticket_change(z['donor_tickets'], p['donor_tickets'])} MoM</div>
  </div>
</div>
<div class="grid" style="--sc: var(--muted);margin-top:.5rem">
  <div class="card" style="border-color:var(--border)">
    <div class="label" style="color:var(--muted)">Total Tickets (all brands)</div>
    <div class="value">{z['total_tickets'] or '—'}</div>
    <div class="change {'up' if (z['total_tickets'] or 0) > (p.get('total_tickets') or 0) else 'down'}">{ticket_change(z['total_tickets'], p['total_tickets'])} MoM</div>
  </div>
</div>
</div><!-- /donor -->

<div class="filter-section" data-section="tbpro">
<div class="section-header" style="--sc: var(--accent)">
  <h2>Thundermail</h2>
  <span class="sh-meta">{z['tbpro_tickets'] or '—'} tickets · Zendesk · FeatureOS board 17437</span>
</div>
<div class="grid" style="--sc: var(--accent)">
  <div class="card">
    <div class="label">Thundermail CSAT (adjusted)</div>
    <div class="value up">{z['tbpro_csat'] or '—'}%{'*' if z.get('tbpro_csat_note') else ''}</div>
    <div class="change {'up' if csat_basis(z, 'tbpro_csat') == 100 else 'flat'}">{('raw ' + str(z['tbpro_csat_raw']) + '%') if z.get('tbpro_csat_raw') is not None else ('Perfect score ✅' if z['tbpro_csat'] == 100 and not z.get('tbpro_csat_note') else '')}</div>
  </div>
  <div class="card">
    <div class="label">Thundermail Tickets</div>
    <div class="value">{z['tbpro_tickets'] or '—'}</div>
    <div class="change down">{ticket_change(z['tbpro_tickets'], p['tbpro_tickets'])} MoM</div>
  </div>
</div>
{'<p style="font-size:.75rem;color:var(--muted);margin-top:.25rem;margin-bottom:1rem">*' + z["tbpro_csat_note"] + '</p>' if z.get("tbpro_csat_note") else ''}
{shipped_ideas_html}
{status_moves_html}
{quarterly_review_html}
<div class="two-col">
  <div class="box">
    <h3>New Ideas — {month_cap} ({n_new_ideas} total)</h3>
    <table>
      <thead><tr><th>Idea</th><th class="num">Votes</th><th>Tag</th></tr></thead>
      <tbody>{new_ideas_html}</tbody>
    </table>
  </div>
  <div class="box">
    <h3>Top Ideas All-Time</h3>
    <table>
      <thead><tr><th>Idea</th><th class="num">Votes</th><th>Status</th><th>Tag</th></tr></thead>
      <tbody>{top_ideas_html}</tbody>
    </table>
  </div>
</div>
</div><!-- /tbpro -->

<div class="filter-section" data-section="android">
<div class="section-header" style="--sc: var(--orange)">
  <h2>Android</h2>
  <span class="sh-meta">Play Store reviews · SUMO Android forum · K-9 Mail Discourse · {month_cap} {year}</span>
</div>

<div class="subsection-header" style="--sc: var(--orange)" id="play-store-reviews">
  <h3><a href="#play-store-reviews">Play Store Reviews<span class="anchor">#</span></a></h3>
  <span class="sh-meta">{analysis['total_count']} reviews · TB {analysis['tb_count']}{ (' (' + str(analysis['tb_count'] - analysis['beta_count']) + ' stable + ' + str(analysis['beta_count']) + ' beta)') if analysis.get('beta_count') else ''} · K-9 {analysis['k9_count']} · {analysis['unique_languages']} languages</span>
</div>
<div class="alert">
  <div class="alert-title">⚠️ Play Store Rating — Q{(int(config['month_num']) - 1) // 3 + 1} Trend</div>
  <p>TB: {analysis['tb_avg_rating']:.2f}★ this month ({tb_rc_str} from {prev_month}). Track against 4★ annual goal.</p>
</div>
<div class="grid" style="--sc: var(--orange)">
  <div class="card">
    <div class="label">TB Avg Rating</div>
    <div class="value">{analysis['tb_avg_rating']:.2f}★</div>
    <div class="change {tb_dir}">{tb_rc_str} from {prev_month}</div>
  </div>
  <div class="card">
    <div class="label">K-9 Avg Rating</div>
    <div class="value">{analysis['k9_avg_rating']:.2f}★</div>
    <div class="change {k9_dir}">{k9_rc_str} from {prev_month}</div>
  </div>
  <div class="card">
    <div class="label">Play Store Tickets</div>
    <div class="value">{analysis['replies_to_low_star']}</div>
    <div class="change">{'Up' if analysis['replies_to_low_star'] > p['replies_to_low_star'] else 'Down'} from {p['replies_to_low_star']}</div>
  </div>
</div>
<div class="two-col">
  <div class="box">
    <h3>Star Distribution — TB ({analysis['tb_count']} reviews)</h3>
    <canvas id="tbChart"></canvas>
  </div>
  <div class="box">
    <h3>Star Distribution — K-9 ({analysis['k9_count']} reviews)</h3>
    <canvas id="k9Chart"></canvas>
  </div>
</div>
<div class="box">
  <h3>Friction Points <span style="font-weight:400;text-transform:none;font-size:.75rem;color:var(--muted)">&nbsp;— click a theme to see the full story in the report</span></h3>
  <table>
    <thead><tr>
      <th>Theme</th>
      <th class="num">Mentions</th>
      <th class="num">Neg. mentions<br><span style="font-weight:400;font-size:.7rem">1–3★ reviews</span></th>
      <th class="num">Avg ★</th><th class="num">TB</th><th class="num">K-9</th>
      <th>Neg. mentions trend<br><span style="font-weight:400;font-size:.7rem">rolling 3 months</span></th>
    </tr></thead>
    <tbody>{friction_rows_html}</tbody>
  </table>
</div>
<div class="box">
  <h3>Top 10 Languages — Play Store</h3>
  <table>
    <thead><tr><th>Language</th><th class="num">Reviews</th><th></th></tr></thead>
    <tbody>{lang_rows_html}</tbody>
  </table>
</div>
<div class="box">
  <h3>Definitions</h3>
  <table>
    <tbody>
      <tr><td style="width:160px;color:var(--muted);font-weight:600">Mentions</td><td>Count of Play Store reviews whose text matches a topic's keyword pattern, regardless of star rating. One review = one mention even if multiple keywords match.</td></tr>
      <tr><td style="color:var(--muted);font-weight:600">Neg. mentions</td><td>Mentions where the review is 1–3 stars. This is a count of reviews, not a count of star ratings.</td></tr>
      <tr><td style="color:var(--muted);font-weight:600">Avg ★</td><td>Mean star rating (1–5) across all reviews matching that topic — both positive and negative.</td></tr>
      <tr><td style="color:var(--muted);font-weight:600">Neg. mentions trend</td><td>Count of negative mentions (1–3★) for that topic over the rolling 3-month window.</td></tr>
    </tbody>
  </table>
</div>

<div class="subsection-header" style="--sc: var(--teal)" id="android-forum">
  <h3><a href="#android-forum">Android Forum<span class="anchor">#</span></a></h3>
  <span class="sh-meta">SUMO · thunderbird-android · {month_cap} {year}</span>
</div>
<div class="grid" style="--sc: var(--teal)">
  <div class="card">
    <div class="label">Questions</div>
    <div class="value">{a_real}</div>
    <div class="change {mom_cls(a_sumo.get('total_questions'), p.get('android_questions'))}">{mom_pts(a_sumo.get('total_questions'), p.get('android_questions'))} MoM</div>
  </div>
  <div class="card">
    <div class="label">Solved Rate</div>
    <div class="value {mom_cls(a_sumo.get('overall_solved_rate'), p.get('android_solved_rate'))}">{a_solved}{'%' if a_solved != '—' else ''}</div>
    <div class="change {mom_cls(a_sumo.get('overall_solved_rate'), p.get('android_solved_rate'))}">{mom_pts(a_sumo.get('overall_solved_rate'), p.get('android_solved_rate'))} pts MoM</div>
  </div>
  <div class="card">
    <div class="label">Ignored %</div>
    <div class="value {mom_cls(p.get('android_ignored_pct'), a_sumo.get('ignored_pct'))}">{a_ignored}{'%' if a_ignored != '—' else ''}</div>
    <div class="change {mom_cls(p.get('android_ignored_pct'), a_sumo.get('ignored_pct'))}">{mom_pts(a_sumo.get('ignored_pct'), p.get('android_ignored_pct'))} pts MoM</div>
  </div>
</div>
<div class="box">
  <table>
    <thead><tr><th>Metric</th><th class="num">Value</th><th class="num">MoM</th><th class="num">3-mo trend</th></tr></thead>
    <tbody>
      <tr><td>Questions (excl. spam)</td><td class="num">{a_real}</td><td class="num muted">{mom_pts(a_sumo.get('total_questions'), p.get('android_questions'))}</td><td class="num muted" style="font-size:.75rem">{sumo_trend('android_questions', a_sumo.get('total_questions'))}</td></tr>
      <tr><td>Overall Solved Rate</td><td class="num {mom_cls(a_sumo.get('overall_solved_rate'), p.get('android_solved_rate'))}">{a_solved}{'%' if a_solved != '—' else ''}</td><td class="num {mom_cls(a_sumo.get('overall_solved_rate'), p.get('android_solved_rate'))}">{mom_pts(a_sumo.get('overall_solved_rate'), p.get('android_solved_rate'))} pts</td><td class="num muted" style="font-size:.75rem">{sumo_trend('android_solved_rate', a_sumo.get('overall_solved_rate'))}</td></tr>
      <tr><td>Ignored %</td><td class="num">{a_ignored}{'%' if a_ignored != '—' else ''}</td><td class="num {mom_cls(p.get('android_ignored_pct'), a_sumo.get('ignored_pct'))}">{mom_pts(a_sumo.get('ignored_pct'), p.get('android_ignored_pct'))} pts</td><td class="num muted" style="font-size:.75rem">{sumo_trend('android_ignored_pct', a_sumo.get('ignored_pct'))}</td></tr>
      <tr><td>Trusted Contributor %</td><td class="num">{a_tc_pct}{'%' if a_tc_pct != '—' else ''}</td><td class="num {mom_cls(a_sumo.get('trusted_contributor_pct'), p.get('android_tc_pct'))}">{mom_pts(a_sumo.get('trusted_contributor_pct'), p.get('android_tc_pct'))} pts</td><td class="num muted" style="font-size:.75rem">{sumo_trend('android_tc_pct', a_sumo.get('trusted_contributor_pct'))}</td></tr>
      {a_tc_row}
    </tbody>
  </table>
</div>
{f'<div class="box"><h3>Top Signals</h3><table><thead><tr><th>Signal</th><th class="num">Questions</th></tr></thead><tbody>{a_signals_html}</tbody></table></div>' if a_signals_html else ''}
{android_contribs_html}

{android_connect_html}

{k9_forum_section_html}
</div><!-- /android -->

<div class="filter-section" data-section="desktop">
<div class="section-header" style="--sc: var(--sky)">
  <h2>Desktop</h2>
  <span class="sh-meta">SUMO forum · trending topics · engineering priorities · Mozilla Connect · {month_cap} {year}</span>
</div>

<div class="subsection-header" style="--sc: var(--sky)" id="sumo-forum">
  <h3><a href="#sumo-forum">SUMO Forum<span class="anchor">#</span></a></h3>
  <span class="sh-meta">SUMO · thunderbird · {month_cap} {year}</span>
</div>
<div class="grid" style="--sc: var(--sky)">
  <div class="card">
    <div class="label">Questions</div>
    <div class="value">{d_real}</div>
    <div class="change {mom_cls(d_sumo.get('total_questions'), p.get('desktop_questions'))}">{mom_pts(d_sumo.get('total_questions'), p.get('desktop_questions'))} MoM</div>
  </div>
  <div class="card">
    <div class="label">Solved Rate</div>
    <div class="value {mom_cls(d_sumo.get('overall_solved_rate'), p.get('desktop_solved_rate'))}">{d_solved}{'%' if d_solved != '—' else ''}</div>
    <div class="change {mom_cls(d_sumo.get('overall_solved_rate'), p.get('desktop_solved_rate'))}">{mom_pts(d_sumo.get('overall_solved_rate'), p.get('desktop_solved_rate'))} pts MoM</div>
  </div>
  <div class="card">
    <div class="label">Ignored %</div>
    <div class="value {mom_cls(p.get('desktop_ignored_pct'), d_sumo.get('ignored_pct'))}">{d_ignored}{'%' if d_ignored != '—' else ''}</div>
    <div class="change {mom_cls(p.get('desktop_ignored_pct'), d_sumo.get('ignored_pct'))}">{mom_pts(d_sumo.get('ignored_pct'), p.get('desktop_ignored_pct'))} pts MoM</div>
  </div>
</div>
<div class="box">
  <table>
    <thead><tr><th>Metric</th><th class="num">Value</th><th class="num">MoM</th><th class="num">3-mo trend</th></tr></thead>
    <tbody>
      <tr><td>Questions (excl. spam)</td><td class="num">{d_real}</td><td class="num muted">{mom_pts(d_sumo.get('total_questions'), p.get('desktop_questions'))}</td><td class="num muted" style="font-size:.75rem">{sumo_trend('desktop_questions', d_sumo.get('total_questions'))}</td></tr>
      <tr><td>Overall Solved Rate</td><td class="num">{d_solved}{'%' if d_solved != '—' else ''}</td><td class="num {mom_cls(d_sumo.get('overall_solved_rate'), p.get('desktop_solved_rate'))}">{mom_pts(d_sumo.get('overall_solved_rate'), p.get('desktop_solved_rate'))} pts</td><td class="num muted" style="font-size:.75rem">{sumo_trend('desktop_solved_rate', d_sumo.get('overall_solved_rate'))}</td></tr>
      <tr><td>Ignored %</td><td class="num">{d_ignored}{'%' if d_ignored != '—' else ''}</td><td class="num {mom_cls(p.get('desktop_ignored_pct'), d_sumo.get('ignored_pct'))}">{mom_pts(d_sumo.get('ignored_pct'), p.get('desktop_ignored_pct'))} pts</td><td class="num muted" style="font-size:.75rem">{sumo_trend('desktop_ignored_pct', d_sumo.get('ignored_pct'))}</td></tr>
      <tr><td>Trusted Contributor %</td><td class="num">{d_tc_pct}{'%' if d_tc_pct != '—' else ''}</td><td class="num {mom_cls(d_sumo.get('trusted_contributor_pct'), p.get('desktop_tc_pct'))}">{mom_pts(d_sumo.get('trusted_contributor_pct'), p.get('desktop_tc_pct'))} pts</td><td class="num muted" style="font-size:.75rem">{sumo_trend('desktop_tc_pct', d_sumo.get('trusted_contributor_pct'))}</td></tr>
      {d_tc_row}
    </tbody>
  </table>
</div>
{f'<div class="box"><h3>Top Signals</h3><table><thead><tr><th>Signal</th><th class="num">Questions</th><th class="num">MoM</th></tr></thead><tbody>{d_signals_html}</tbody></table></div>' if d_signals_html else ''}

{desktop_trending_html}

{desktop_priorities_html}

{desktop_connect_html}
{desktop_contribs_html}
</div><!-- /desktop -->

<script>
function filterSection(key, btn) {{
  document.querySelectorAll('.filter-btn').forEach(b => {{
    b.classList.remove('active');
    b.style.background = '';
    b.style.borderColor = '';
    b.style.color = '';
  }});
  btn.classList.add('active');
  btn.style.background = 'var(--accent)';
  btn.style.borderColor = 'var(--accent)';
  btn.style.color = 'var(--bg)';
  document.querySelectorAll('.filter-section').forEach(s => {{
    s.style.display = (key === 'all' || s.dataset.section === key) ? '' : 'none';
  }});
  history.replaceState(null, '', key === 'all' ? '#' : '#' + key);
}}
const subsectionToParent = {{
  'play-store-reviews': 'android',
  'android-forum': 'android',
  'connect-android': 'android',
  'k9-mail-forum': 'android',
  'sumo-forum': 'desktop',
  'top-trending-topics': 'desktop',
  'recommended-priorities': 'desktop',
  'mozilla-connect': 'desktop'
}};
function applyHash() {{
  const hash = window.location.hash.replace('#', '');
  if (!hash) return;
  const parent = subsectionToParent[hash];
  const filterKey = parent || hash;
  const btn = document.querySelector(`.filter-btn[onclick*="'${{filterKey}}'"]`);
  if (btn) filterSection(filterKey, btn);
  if (parent) {{
    const el = document.getElementById(hash);
    if (el) el.scrollIntoView({{ behavior: 'smooth', block: 'start' }});
  }}
}}
window.addEventListener('DOMContentLoaded', applyHash);
window.addEventListener('hashchange', applyHash);
</script>
<script>
const tbCtx = document.getElementById('tbChart').getContext('2d');
const k9Ctx = document.getElementById('k9Chart').getContext('2d');
const chartDefaults = {{
  type: 'bar',
  options: {{
    responsive: true,
    plugins: {{ legend: {{ display: false }} }},
    scales: {{
      x: {{ ticks: {{ color: '#94a3b8' }}, grid: {{ color: '#2a2d3a' }} }},
      y: {{ ticks: {{ color: '#94a3b8' }}, grid: {{ color: '#2a2d3a' }} }}
    }}
  }}
}};
new Chart(tbCtx, {{ ...chartDefaults, data: {{
  labels: {json.dumps(tb_labels)},
  datasets: [{{ label: 'Reviews', data: {json.dumps(tb_vals)},
    backgroundColor: ['#ef4444','#f97316','#f59e0b','#22c55e','#6366f1'] }}]
}}}});
new Chart(k9Ctx, {{ ...chartDefaults, data: {{
  labels: {json.dumps(tb_labels)},
  datasets: [{{ label: 'Reviews', data: {json.dumps(k9_vals)},
    backgroundColor: ['#ef4444','#f97316','#f59e0b','#22c55e','#6366f1'] }}]
}}}});
</script>
</body>
</html>"""
    return html


def _emphasize(text):
    """Escape, then allow **bold** from YAML copy."""
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", _esc(text))


def _repeat_month_label(month_key):
    """'2026-07' -> 'July'."""
    if not month_key:
        return ""
    return {v: k.capitalize() for k, v in MONTH_NUMS.items()}.get(str(month_key).split("-")[-1], "")


def repeat_contactor_hint(repeat):
    bits = []
    if repeat.get("count") is not None:
        bits.append(f'{repeat["count"]} people')
    if repeat.get("tickets") is not None:
        bits.append(f'{repeat["tickets"]} tickets')
    if repeat.get("ratings_bad") is not None:
        bits.append(f'{repeat["ratings_bad"]} negative')
    return " · ".join(bits)


def repeat_contactor_body(repeat, load, month_cap, today, cards):
    """Repeat-contactor cards, read, and MoM table.

    Aggregate counts only — requester identities never enter the YAML or the page.
    The sentiment card leads with the negative count because Thundermail tickets are
    rarely rated; a percentage off two ratings would read as a CSAT figure it is not.
    """
    prev = repeat.get("prev") or {}
    prev_label = _repeat_month_label(prev.get("month")) or "prior month"
    notes = repeat.get("notes") or {}
    good, bad = repeat.get("ratings_good") or 0, repeat.get("ratings_bad") or 0
    rated = good + bad
    count, prev_count = repeat.get("count"), prev.get("count")
    share, tickets_share = repeat.get("share_of_requesters_pct"), repeat.get("share_of_tickets_pct")

    if count is not None and prev_count is not None:
        diff = count - prev_count
        sign = "+" if diff > 0 else "−" if diff < 0 else "±"
        count_delta = f"{sign}{abs(diff)} vs {prev_label} ({prev_count})"
        count_cls = "delta-up" if diff < 0 else "delta-down" if diff > 0 else ""
    else:
        count_delta, count_cls = "MoM unavailable", ""

    if rated == 0:
        sentiment_delta = "no ratings returned"
    elif bad == 0:
        sentiment_delta = f"{good} ratings returned, {'both' if good == 2 else 'all'} positive"
    else:
        sentiment_delta = f"{rated} ratings returned · {good} good · {bad} bad"

    count_sub = notes.get("count") or (
        f"Unique Zendesk requester emails with 2+ tickets · {share}% of requesters — not Thundermail accounts; two addresses count as two. We hope to join these in 2027."
        if share is not None else
        "Unique Zendesk requester emails, not Thundermail accounts — one person on two addresses counts as two. We hope to join these in 2027."
    )
    body = cards([
        ("Repeat support contactors", _esc(count if count is not None else "—"),
         _esc(count_delta), count_cls, _emphasize(count_sub)),
        ("Tickets they account for", _esc(repeat.get("tickets") if repeat.get("tickets") is not None else "—"),
         _esc(f"{tickets_share}% of {month_cap} tickets" if tickets_share is not None else "share unavailable"),
         "", _emphasize(notes.get("tickets") or "")),
        ("Sentiment among them", f"{bad} negative", _esc(sentiment_delta), "",
         _emphasize(notes.get("sentiment") or "")),
    ], grid_class="stat-grid--3")

    if repeat.get("multi_issue"):
        body += ('<p class="tbl-sub" style="margin-top:12px;margin-bottom:0">'
                 f'{_emphasize(repeat["multi_issue"])}</p>')

    if repeat.get("read"):
        body += ('<div class="takeaway"><div class="takeaway__label">The read</div>'
                 f'<p>{_esc(repeat["read"])}</p></div>')

    def pct(value):
        return f"{value}%" if value is not None else None

    def people_tickets(block):
        people, tickets = block.get("three_plus_people"), block.get("three_plus_tickets")
        if people is None:
            return None
        return f"{people} people · {tickets} tickets" if tickets is not None else f"{people} people"

    def ratings(block):
        if block.get("ratings_good") is None and block.get("ratings_bad") is None:
            return None
        return f"{block.get('ratings_good') or 0} good · {block.get('ratings_bad') or 0} bad"

    prev_load = load.get("previous") or {}
    measures = [
        ("Unique requesters", load.get("unique_requesters"), prev_load.get("unique_requesters"), False),
        ("Repeat contactors (2+ tickets)", count, prev_count, True),
        ("Share of requesters", pct(share), pct(prev.get("share_of_requesters_pct")), False),
        ("Tickets from repeat contactors", repeat.get("tickets"), prev.get("tickets"), True),
        ("Share of eligible tickets", pct(tickets_share), pct(prev.get("share_of_tickets_pct")), False),
        ("Wrote in 3+ times", people_tickets(repeat), people_tickets(prev), False),
        ("Most tickets from one person", repeat.get("max_tickets_one_person"),
         prev.get("max_tickets_one_person"), False),
        ("Ratings returned on their tickets", ratings(repeat), ratings(prev), False),
    ]
    measure_rows = ""
    for label, current, previous, strong in measures:
        if current is None and previous is None:
            continue
        measure_rows += (
            f'<tr><td>{_esc(label)}</td>'
            f'<td class="num{" tbl-strong" if strong else ""}">{_esc(current if current is not None else "—")}</td>'
            f'<td class="num">{_esc(previous if previous is not None else "—")}</td></tr>'
        )
    body += (
        f'<div class="panel"><div class="panel__title">{_esc(month_cap)} vs {_esc(prev_label)}</div>'
        f'<table><thead><tr><th>Measure</th><th class="num">{_esc(month_cap)}</th>'
        f'<th class="num">{_esc(prev_label)}</th></tr></thead><tbody>{measure_rows}</tbody></table>'
        '<p class="tbl-sub">Ratings are live Zendesk <code>satisfaction_rating.score</code> values on those '
        'tickets, good vs bad. Most Thundermail tickets are never rated, so the rated count is a floor, '
        'not a sample of the group.</p></div>'
    )
    email_caveat = (
        "Repeat contactors are unique Zendesk requester emails, not Thundermail accounts "
        "— one person on two addresses counts as two. We hope to join these in 2027."
    )
    method_items = [item for item in (repeat.get("method_scan") or []) if item]
    if not any("requester email" in item.lower() for item in method_items):
        method_items = method_items[:1] + [email_caveat] + method_items[1:]
    if method_items:
        body += ('<div class="method-panel"><p class="tbl-sub">How this is counted</p><ul class="scan-list">'
                 + "".join(f"<li>{_emphasize(item)}</li>" for item in method_items) + "</ul></div>")
    body += ('<p class="footnote">Aggregate counts only — no requester identities, email addresses, or ticket '
             f'subjects are stored or displayed. Source: Zendesk search API, Thundermail brand, fetched {_esc(today)}.</p>')
    return body


def build_dashboard(config, analysis, month_cap, year, today, prev_idea_snapshot=None,
                    k9_discourse=None, history=None, connect_android_ideas=None,
                    sumo_contributors=None, status_moves_block=None, quarterly_review=None):
    """Build the approved monthly newsletter dashboard (August 2026 layout)."""
    z, p = config["zendesk"], config["prev"]
    narrative = config.get("narrative") or {}
    sumo = config.get("sumo") or {}
    d_sumo, a_sumo = sumo.get("desktop") or {}, sumo.get("android") or {}
    roland = config.get("roland_insights") or {}
    d_roland, a_roland = roland.get("desktop") or {}, roland.get("android") or {}
    ideas = config.get("tbpro_ideas") or {}
    thundermail_load = config.get("thundermail_load") or {}
    methodology_notes = config.get("methodology_notes") or []
    overlap_notes = narrative.get("overlap_notes") or {}
    github_alignment = narrative.get("github_alignment") or {}
    month_lower = month_cap.lower()
    month_prefix = f"{year}-{config['month_num']}"
    report_url = monthly_blob_url(year, f"{month_lower}.md")
    github_work = fetch_android_github_work(month_prefix)

    def pct_delta(cur, old):
        if cur is None or old in (None, 0):
            return "—"
        value = (cur - old) / old * 100
        return f"{value:+.1f}%"

    def pts_delta(cur, old):
        if cur is None or old is None:
            return "—"
        return f"{cur - old:+.1f} pts"

    def safe(value):
        return _esc(value if value not in (None, "") else "—")

    def android_issue_links(value):
        escaped = safe(value)
        return re.sub(
            r"(?<![\w/])#(\d{4,})",
            lambda match: (
                '<a href="https://github.com/thunderbird/thunderbird-android/issues/'
                f'{match.group(1)}" target="_blank">#{match.group(1)}</a>'
            ),
            escaped,
        )

    def scan(items):
        return '<ul class="scan-list">' + "".join(f"<li>{item}</li>" for item in items if item) + "</ul>"

    def with_links(value):
        """Escape text, then turn [label](https://...) into a link. https only."""
        escaped = safe(value)
        return re.sub(
            r"\[([^\]\n]+)\]\((https://[^)\s]+)\)",
            lambda match: (
                f'<a href="{match.group(2)}" target="_blank" rel="noopener">{match.group(1)}</a>'
            ),
            escaped,
        )

    def safe_scan(items):
        return scan([safe(item) for item in (items or [])])

    def drill(key, title, body, hint="", opened=False, element_id=""):
        return (
            f'<details class="drill" data-drill="{_esc(key)}"'
            f'{" id=" + json.dumps(element_id) if element_id else ""}'
            f'{" open" if opened else ""}><summary>{title}'
            f'{f"<span class=\"drill__hint\">{hint}</span>" if hint else ""}'
            f'</summary><div class="drill__body">{body}</div></details>'
        )

    def cards(rows, grid_class=""):
        """Stat cards. Rows are (label, value, delta, cls) with an optional 5th sub line."""
        out = f'<div class="stat-grid{" " + grid_class if grid_class else ""}">'
        for row in rows:
            label, value, delta, cls = row[:4]
            sub = row[4] if len(row) > 4 else ""
            out += (
                f'<div class="stat-card"><div class="stat-card__lbl">{label}</div>'
                f'<div class="stat-card__val">{value}</div>'
                f'<div class="stat-card__delta {cls}">{delta}</div>'
                f'{f"<div class=\"stat-card__sub\">{sub}</div>" if sub else ""}</div>'
            )
        return out + "</div>"

    def chapter(number, key, kicker, title, standfirst, body):
        return f'''<!-- SECTION: {key} -->
<section class="chapter" id="{key}" data-filter-target="{key}" style="--chapter-color:var(--c-{key})">
  <div class="chapter__head"><div class="chapter__num">{number:02d}</div><div>
    <div class="chapter__kicker">{kicker}</div><h2 class="chapter__title">{title}</h2>
    <div class="chapter__standfirst">{standfirst}</div>
  </div></div>{body}
</section>'''

    history_neg = config.get("history_neg") or {}
    friction_ranked = sorted(
        analysis["friction"].items(), key=lambda item: item[1]["negative"], reverse=True
    )
    friction_rows = []
    for rank, (name, values) in enumerate(friction_ranked[:5], 1):
        trend = list(history_neg.get(name, [])) + [values["negative"]]
        friction_rows.append(
            f'<div class="friction-item{" friction-item--lead" if rank == 1 else ""}">'
            f'<div class="friction-item__rank">{rank:02d}</div><div>'
            f'<div class="friction-item__name"><a href="{report_url}#top-3-friction-points" target="_blank">{safe(name)}</a></div>'
            f'<div class="friction-item__meta"><span><b>{values["total"]}</b> mentions</span>'
            f'<span>TB {values["tb_count"]} · K-9 {values["k9_count"]}</span>'
            f'<span>avg {values["avg_rating"]:.2f}★</span>'
            f'<span>{"→".join(map(str, trend))} negative</span></div></div>'
            f'<div><div class="friction-item__neg">{values["negative"]}</div>'
            f'<div class="friction-item__neg-lbl">negative</div></div></div>'
        )

    top_friction = friction_ranked[0] if friction_ranked else ("No measured theme", {"negative": 0})
    second_friction = friction_ranked[1] if len(friction_ranked) > 1 else top_friction
    tb_gap = max(0, round(4 - analysis["tb_avg_rating"], 2))
    at_goal = analysis["tb_avg_rating"] >= 4
    tb_goal_label = "goal 4.00★" if at_goal else f"{tb_gap:.2f}★ to goal"
    tb_delta = analysis["tb_avg_rating"] - (p.get("tb_avg_rating") or analysis["tb_avg_rating"])
    k9_delta = analysis["k9_avg_rating"] - (p.get("k9_avg_rating") or analysis["k9_avg_rating"])

    new_idea_chips = "".join(
        f'<div class="idea-chip"><span class="idea-chip__votes">{idea["votes"]}</span>'
        f'<a href="{safe(idea.get("url"))}" target="_blank">{safe(idea.get("title"))}</a>'
        f'<span class="idea-chip__tag">{safe(idea.get("tag", ""))}</span></div>'
        for idea in ideas.get("new_this_month", [])[:6]
    ) or '<p class="muted">No new ideas loaded.</p>'
    top_idea_rows = "".join(
        f'<tr><td><a href="{safe(idea.get("url"))}" target="_blank">{safe(idea.get("title"))}</a></td>'
        f'<td class="num tbl-strong">{idea.get("votes", 0)}</td><td>{safe(idea.get("status", "Open"))}</td></tr>'
        for idea in ideas.get("top_alltime", [])[:5]
    ) or '<tr><td colspan="3" class="muted">No all-time ideas loaded.</td></tr>'
    shipped = (ideas.get("landed") or [])[:3]
    inflight = (ideas.get("in_flight") or [])[:3]
    # Empty lists are omitted: a panel with no ideas is not rendered, and the drill-down
    # is skipped entirely when both lists are empty.
    shipped_panels = []
    if shipped:
        shipped_panels.append('<div class="panel"><div class="panel__title">Landed</div>' + scan([
            f'<a href="{safe(i.get("url"))}" target="_blank">{safe(_display_idea_title(i))}</a> · {i.get("votes", 0)} votes'
            for i in shipped
        ]) + '</div>')
    if inflight:
        shipped_panels.append('<div class="panel"><div class="panel__title">In flight</div>' + scan([
            f'<a href="{safe(i.get("url"))}" target="_blank">{safe(_display_idea_title(i))}</a> · {i.get("votes", 0)} votes'
            for i in inflight
        ]) + '</div>')
    shipped_body = (f'<div class="two-col">{"".join(shipped_panels)}</div>') if shipped_panels else ""

    # ── Dashboard visuals (scripts/dashboard_visuals.py): inline SVG, aggregate counts only ──
    friction_bands_chart = viz.friction_bands_html(
        analysis.get("friction_bands"), month_cap, analysis["tb_count"], analysis["k9_count"],
    )
    volume_chart = viz.volume_waterfall_html(
        {**z, "appstore_tickets": z.get("appstore_tickets", z.get("replies_to_low_star"))},
        {**p, "appstore_tickets": p.get("appstore_tickets", p.get("replies_to_low_star"))},
        month_cap, str(config.get("prev_month") or "Prior month"),
    )
    trend_series = viz.build_trend_series(history, month_prefix, {
        ("zendesk", "overall_csat"): csat_basis(z, "overall_csat"),
        ("zendesk", "donor_csat"): z.get("donor_csat"),
        ("zendesk", "tbpro_csat"): csat_basis(z, "tbpro_csat"),
        ("zendesk", "total_tickets"): z.get("total_tickets"),
        ("play_store", "tb_avg_rating"): analysis.get("tb_avg_rating"),
        ("play_store", "k9_avg_rating"): analysis.get("k9_avg_rating"),
        ("sumo", "desktop_solved_rate"): d_sumo.get("overall_solved_rate"),
        ("sumo", "android_solved_rate"): a_sumo.get("overall_solved_rate"),
    })
    # Top strip: CSAT x3, Zendesk volume, SUMO x2. Play Store rating trends sit in Android Reviews.
    trend_chart = viz.trend_strip_html(trend_series, month_prefix, group="top")
    rating_trend_chart = viz.trend_strip_html(trend_series, month_prefix, group="android")

    thundermail_body = cards([
        ("Thundermail CSAT (adjusted)", f'{safe(z.get("tbpro_csat"))}%', pts_delta(csat_basis(z, "tbpro_csat"), p.get("tbpro_csat")), ""),
        ("Tickets", safe(z.get("tbpro_tickets")), pct_delta(z.get("tbpro_tickets"), p.get("tbpro_tickets")), ""),
        ("New ideas", len(ideas.get("new_this_month", [])), month_cap, ""),
    ])
    if z.get("tbpro_csat_note"):
        thundermail_body += f'<p class="footnote">*{safe(z["tbpro_csat_note"])}</p>'
    if thundermail_load:
        surfaces = thundermail_load.get("posthog_surfaces") or {}
        services = thundermail_load.get("zendesk_services") or {}
        entity_areas = thundermail_load.get("zendesk_entity_areas") or {}
        webmail_tickets = thundermail_load.get("zendesk_webmail") or entity_areas.get("webmail") or {}
        surface_rates = thundermail_load.get("surface_contact_rate_visible_pct") or {}
        load_mom = thundermail_load.get("mom") or {}
        def load_delta(key, suffix):
            value = load_mom.get(key)
            return f"{value:+g}{suffix} MoM" if value is not None else "MoM unavailable"
        surface_rows = [
            ("Accounts", "accounts", services.get("Account Hub") or {}),
            ("Thundermail", "mail", services.get("Thundermail") or {}),
            ("Appointment", "appointment", services.get("Appointment") or {}),
            ("Send", "send", services.get("Send") or {}),
            ("Webmail", "webmail", webmail_tickets),
        ]
        load_rows = ""
        # Surfaces PostHog is not recording. Show that, never a misleading 0. Set under narrative.untracked_surfaces.
        untracked = narrative.get("untracked_surfaces") or {}
        for service_label, surface_key, service in surface_rows:
            people = surfaces.get(surface_key)
            gap = untracked.get(surface_key) or {}
            note = (gap.get("note") or service.get("note") or "").strip()
            label_html = safe(service_label)
            if note:
                label_html += f'<div class="tbl-sub">{safe(note)}</div>'
            if gap:
                people_cell = safe(gap.get("label") or "Not tracked")
                rate_cell = "—"
            else:
                people_cell = safe(people)
                rate_cell = (
                    f'{safe(surface_rates.get(surface_key))}'
                    f'{"%" if surface_rates.get(surface_key) is not None else ""}'
                )
            load_rows += (
                f"<tr><td>{label_html}</td>"
                f'<td class="num">{people_cell}</td>'
                f'<td class="num">{safe(service.get("tickets"))}</td>'
                f'<td class="num">{safe(service.get("unique_requesters"))}</td>'
                f'<td class="num">{rate_cell}</td></tr>'
            )
        load_body = cards([
            ("PostHog-visible users", safe(thundermail_load.get("posthog_visible_users")), load_delta("posthog_visible_users_pct", "%"), ""),
            ("Unique requesters", safe(thundermail_load.get("unique_requesters")), load_delta("unique_requesters_pct", "%"), ""),
            ("Contact rate", f'{safe(thundermail_load.get("contact_rate_visible_pct"))}%', load_delta("contact_rate_visible_pts", " pts"), ""),
            ("Tickets / requester", safe(thundermail_load.get("tickets_per_requester")), load_delta("tickets_per_requester", ""), ""),
        ])
        method_items = list(thundermail_load.get("methodology_scan") or [])
        if not method_items and thundermail_load.get("methodology"):
            method_items = [thundermail_load["methodology"]]
        # Lisa: the Thundermail section does not show the "Appointment contact rate is directional" sentence.
        method_items = [m for m in (re.sub(r"\s*The Appointment contact rate is directional[^.]*\.", "", str(item)).strip()
                                    for item in method_items) if m]
        load_body += (
            '<div class="panel"><table><thead><tr><th>Surface</th>'
            '<th class="num">PostHog people</th><th class="num">Tickets</th>'
            '<th class="num">Requesters</th><th class="num">Contact rate</th>'
            f'</tr></thead><tbody>{load_rows}</tbody></table></div>'
        )
        if method_items:
            load_body += drill(
                "tm-signals", "Signals to validate",
                f'<div class="method-panel">{safe_scan(method_items)}</div>',
            )
        thundermail_body += drill(
            "tm-contact-rate", "Usage vs support demand", load_body,
            "Zendesk requesters · PostHog-visible users", True,
        )
        repeat = thundermail_load.get("repeat_contactors") or {}
        if repeat:
            thundermail_body += drill(
                "tm-repeat", "Repeat support contactors",
                repeat_contactor_body(repeat, thundermail_load, month_cap, today, cards),
                repeat_contactor_hint(repeat), True,
            )
    thundermail_body += '<h3 class="tm-subhead" id="tm-ideas">Ideas</h3>'
    if shipped_body:
        thundermail_body += drill("tm-shipped", "Shipped &amp; in flight", shipped_body, opened=True)
    quarterly_review_html = build_quarterly_review_html(quarterly_review)
    if quarterly_review_html:
        thundermail_body += drill(
            "tm-quarterly", "Quarterly ideas review", quarterly_review_html,
            "23 Sep · live FeatureOS statuses", True,
        )
    status_moves_html = build_status_moves_html(status_moves_block, month_cap)
    if status_moves_html:
        thundermail_body += drill(
            "tm-status-moves", "Status moves this month", status_moves_html,
        )
    thundermail_body += drill(
        "tm-new", "New ideas this month", f'<div class="ideas">{new_idea_chips}</div>',
        f'{len(ideas.get("new_this_month", []))} total', True,
    )
    thundermail_body += drill(
        "tm-alltime", "Top ideas · all time",
        f'<div class="panel"><table><thead><tr><th>Idea</th><th class="num">Votes</th><th>Status</th></tr></thead><tbody>{top_idea_rows}</tbody></table></div>',
        "5 rows",
    )
    kb_articles = config.get("thundermail_kb_articles") or []
    knowledge_html = build_macros_html(config.get("macros_created"), kb_articles)
    if knowledge_html:
        thundermail_body += knowledge_html

    k9_theme_map = dict((k9_discourse or {}).get("top_themes", []))
    push = analysis["friction"].get("Push / Notification Sync", {})
    qr = analysis["friction"].get("QR / Settings Import", {})
    crashes = analysis["friction"].get("Crashes & Freezes", {})
    outbox = analysis["friction"].get("Stuck Outbox / Send Failure", {})
    a_priorities = ((a_roland.get("llm") or {}).get("top_priorities") or [])
    credential_questions = sum(
        int(row.get("aug", row.get("questions", 0)) or 0)
        for row in a_priorities
        if re.search(r"password|credential|login|import|account", str(row.get("cluster", "")), re.I)
    )
    crash_questions = sum(
        int(row.get("aug", row.get("questions", 0)) or 0)
        for row in a_priorities
        if re.search(r"crash|freeze", str(row.get("cluster", "")), re.I)
    )
    overlap_rows = [
        ("Push / notification sync", push, 0, k9_theme_map.get("Notifications", 0),
         "Strongest when it appears in reviews and the K-9 forum; low SUMO volume can hide the cluster."),
        ("Account credentials & setup import", qr, credential_questions, k9_theme_map.get("Setup / Accounts", 0),
         "Same gap, different entry point across the Thunderbird for Android channels."),
        ("Crashes & freezes", crashes, crash_questions, k9_theme_map.get("Crashes & Freezes", 0),
         "Cross-channel severity signal; small counts should not be presented as a measured trend."),
        ("Stuck outbox / send path", outbox, 0, 0,
         "Review pain can be present without a matching help-seeking cluster."),
    ]
    if overlap_notes.get("rows"):
        overlap_html = "".join(
            f'<tr><td class="tbl-strong">{safe(row.get("signal"))}</td>'
            f'<td class="num overlap-count">{safe(_normalize_mentions_text(row.get("play_store")) if row.get("play_store") not in (None, "") else None)}</td>'
            f'<td class="num">{safe(row.get("sumo_android"))}</td>'
            f'<td class="num">{safe(row.get("k9_forum"))}</td>'
            f'<td>{safe(row.get("read"))}</td></tr>'
            for row in overlap_notes["rows"]
        )
    else:
        overlap_html = "".join(
            f'<tr><td class="tbl-strong">{name}</td><td class="num overlap-count">{_mentions_label(vals.get("negative", 0), vals.get("total", 0))}</td>'
            f'<td class="num">{sumo_count or "—"}</td><td class="num">{k9_count or "—"}</td><td>{read}</td></tr>'
            for name, vals, sumo_count, k9_count, read in overlap_rows
        )

    if github_work:
        work_rows = "".join(
            f'<tr><td><a href="https://github.com/thunderbird/thunderbird-android/pull/{row["number"]}" target="_blank">#{row["number"]}</a></td>'
            f'<td>{android_issue_links(row["title"])}</td><td>{row["classification"]}</td>'
            f'<td>{"stable/release" if row["release"] else ("beta" if row["beta"] else "merged")}</td></tr>'
            for row in github_work["rows"][:12]
        )
        work_summary = f'{github_work["total"]} pull requests merged'
        work_source = f'<a href="{github_work["url"]}" target="_blank">live merged-PR report</a>'
    else:
        work_rows = '<tr><td colspan="4">Live GitHub report unavailable; generation did not substitute stale PRs.</td></tr>'
        work_summary = "Live GitHub fetch unavailable"
        work_source = "upstream report unavailable"
    alignment_note = safe(
        github_alignment.get("assessment")
        or (roland.get("eng_alignment") or {}).get("assessment")
        or "Merged pull requests for the month are listed below."
    )
    alignment_bullets = [
        f"<strong>Work mix:</strong> {work_summary}",
        alignment_note,
    ] + [safe(item) for item in github_alignment.get("bullets", [])]
    github_body = (
        f'<div class="takeaway">{scan(alignment_bullets)}</div>'
        f'<div class="panel"><table><thead><tr><th>PR</th><th>User-visible work</th><th>Class</th><th>Reach</th></tr></thead>'
        f'<tbody>{work_rows}</tbody></table><p class="footnote">Source: {work_source}. Merged work is activity, not proof a fix reached stable users.</p></div>'
    )

    rating_changes = analysis.get("rating_changes") or {}
    rating_change_value = (
        f'{rating_changes.get("improved", 0)}↑ · {rating_changes.get("unchanged", 0)}→ · '
        f'{rating_changes.get("decreased", 0)}↓'
    )
    android_body = cards([
        ("TB Avg Rating", f'{analysis["tb_avg_rating"]:.2f}★',
         (f"{tb_delta:+.2f} · goal 4.00★" if at_goal else f"{tb_delta:+.2f} · {tb_goal_label}"),
         "up" if at_goal else ""),
        ("K-9 Avg Rating", f'{analysis["k9_avg_rating"]:.2f}★', f"{k9_delta:+.2f}", ""),
        ("Combined", f'{analysis["overall_avg_rating"]:.2f}★', f'{analysis["total_count"]} reviews', ""),
        ("Rating changes", rating_change_value, f'{rating_changes.get("matched", 0)} matched Review Links', ""),
        ("Review tickets", analysis["replies_to_low_star"],
         (f'{"up" if analysis["replies_to_low_star"] > (p.get("replies_to_low_star") or 0) else "down" if analysis["replies_to_low_star"] < (p.get("replies_to_low_star") or 0) else "unchanged"} '
          f'from {safe(p.get("replies_to_low_star"))} '
          f'({analysis["replies_to_low_star"] - (p.get("replies_to_low_star") or 0):+d})'), ""),
    ])
    play_shots = []
    for fig in config.get("play_listing_figures") or []:
        src = str((fig or {}).get("src") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]+\.(png|webp|jpe?g)", src):
            continue
        shot_path = monthly_out_dir(Path(__file__).parent.parent, year) / src
        if shot_path.is_file():
            try:
                viz.check_listing_image_type(shot_path)
            except ValueError as err:
                # Abort from November 2026 onward; earlier months (October's JPEG-as-.png files) warn only.
                if (int(year), int(config["month_num"])) >= (2026, 11):
                    sys.exit(f"Play listing screenshot check failed: {err}")
                print(f"  Warning: {err} (warn-only for months before November 2026)")
        caption = safe(fig.get("caption") or "Play Store")
        alt = safe(fig.get("alt") or fig.get("caption") or "Play Store")
        play_shots.append(
            f'<figure class="figure play-shot"><div class="figure__frame">'
            f'<img src="{src}" alt="{alt}"></div>'
            f'<figcaption class="figure__caption">{caption}. Thunderbird for Android only.</figcaption></figure>'
        )
    if play_shots:
        android_body += f'<div class="two-col play-shots">{"".join(play_shots)}</div>'
    android_body += '<div class="two-col"><figure class="figure"><div class="figure__frame"><div class="chart-wrap"><canvas id="tbStarChart"></canvas></div></div><figcaption class="figure__caption">Thunderbird star distribution.</figcaption></figure><figure class="figure"><div class="figure__frame"><div class="chart-wrap"><canvas id="k9StarChart"></canvas></div></div><figcaption class="figure__caption">K-9 star distribution.</figcaption></figure></div>'
    android_body += (
        '<figure><div class="figure__frame"><div class="chart-wrap"><canvas id="ratingTrendChart"></canvas></div></div>'
        '<figcaption class="footnote">Monthly Play Store averages; dashed line = 4★ goal.</figcaption></figure>'
    )
    android_body += rating_trend_chart
    android_body += drill("android-friction", "Top friction points · ranked by negative mentions", '<div class="friction">' + "".join(friction_rows) + "</div>" + friction_bands_chart, "5 themes", True)
    if methodology_notes:
        android_body += drill(
            "android-methodology", "Methodology",
            f'<div class="method-panel">{safe_scan(methodology_notes)}</div>',
            f"{len(methodology_notes)} notes",
        )
    android_body += drill(
        "android-overlap", "Strongest signals · where Android channels overlap",
        f'<div class="panel"><p class="tbl-sub overlap-intro">{safe(overlap_notes.get("intro") or "Play Store, SUMO Android and the K-9 forum are three entry points to the Thunderbird for Android codebase. Counts sit side by side and are never summed.")}</p><table class="overlap-table"><thead><tr><th>Signal</th><th class="num overlap-count">Play Store · TB+K-9</th><th class="num">SUMO Android</th><th class="num">K-9 forum</th><th>Overlap read</th></tr></thead><tbody>{overlap_html}</tbody></table>{f"""<p class="footnote">{safe(overlap_notes.get("footnote"))}</p>""" if overlap_notes.get("footnote") else ""}</div>',
        "three channels", True, "overlap",
    )
    android_body += drill(
        "android-eng",
        safe(github_alignment.get("headline") or f"Engineering priority alignment · feedback vs {month_cap} GitHub work"),
        github_body, work_summary, True, "eng-priority-alignment",
    )
    if at_goal:
        prev_tb = p.get("tb_avg_rating")
        from_goal = f"Previous month: {prev_tb:.2f}★. " if isinstance(prev_tb, (int, float)) else ""
        goal_scan = scan([
            (
                f"<strong>Thunderbird for Android {analysis['tb_avg_rating']:.2f}★:</strong> "
                f"Goal 4.00★. "
                f"{from_goal}{analysis['rating_dist_tb'].get('5', 0)} of {analysis['tb_count']} reviews are 5★."
            ),
            f"<strong>{safe(top_friction[0])}:</strong> {top_friction[1]['negative']} negative mentions. Later lever.",
            f"<strong>{safe(second_friction[0])}:</strong> {second_friction[1]['negative']} negative mentions. Later lever.",
        ])
        goal_hint = "Thunderbird for Android"
    else:
        goal_scan = scan([
            f'<strong>{safe(top_friction[0])}:</strong> {top_friction[1]["negative"]} negative mentions; first product lever.',
            f'<strong>{safe(second_friction[0])}:</strong> {second_friction[1]["negative"]} negative mentions; second product lever.',
            f"<strong>Rating gap:</strong> Thunderbird needs +{tb_gap:.2f}★ to reach 4★.",
        ])
        goal_hint = f"{tb_gap:.2f}★ gap"
    android_body += drill(
        "android-goal", "Meeting the ⭐⭐⭐⭐+ goal",
        goal_scan, goal_hint, True,
    )

    d_questions = d_sumo.get("total_questions")
    donor_appeal = safe(
        narrative.get("donor_context")
        or (narrative.get("esr_framing") or {}).get("donor_context")
        or "Donor-brand tickets and satisfaction for the month."
    )
    _rt_title, _rt_basis, _rt_items = donor_appeal_roundup(narrative)
    donor_roundup_html = ""
    if _rt_items:
        donor_roundup_html = (
            '<div class="takeaway" id="donor-appeal-roundup">'
            f'<div class="takeaway__label">{safe(_rt_title)}</div>'
            + (f'<p>{safe(_rt_basis)}</p>' if _rt_basis else '')
            + scan([
                f'<strong>{safe(e["theme"])}:</strong> {safe(e.get("percent"))}%'
                + (f' ({safe(e["count"])} tickets)' if e.get("count") is not None else '')
                + (f'. {safe(e.get("text"))}' if e.get("text") else '')
                for e in _rt_items
            ])
            + '</div>'
        )

    def roland_table(items, columns):
        rows = ""
        for item in items:
            cells = []
            for key, label, numeric in columns:
                value = item.get(key, "—")
                if key == "cluster":
                    value = redact_sumo_title(value).replace(" (details redacted)", "")
                if key == "resolved_pct" and value not in (None, "", "—"):
                    value = f"{value}%"
                cells.append(f'<td class="{"num" if numeric else "tbl-label"}">{safe(value)}</td>')
            rows += "<tr>" + "".join(cells) + "</tr>"
        heads = "".join(f'<th class="{"num" if numeric else ""}">{label}</th>' for _, label, numeric in columns)
        return f'<div class="panel"><table><thead><tr>{heads}</tr></thead><tbody>{rows}</tbody></table></div>'

    d_priorities = ((d_roland.get("llm") or {}).get("top_priorities") or [])[:6]
    desktop_body = cards([
        ("Questions", safe(d_questions), f'{(d_questions or 0) - (p.get("desktop_questions") or 0):+d} MoM', ""),
        ("Solved Rate", f'{safe(d_sumo.get("overall_solved_rate"))}%', pts_delta(d_sumo.get("overall_solved_rate"), p.get("desktop_solved_rate")), ""),
        ("Ignored", f'{safe(d_sumo.get("ignored_pct"))}%', pts_delta(d_sumo.get("ignored_pct"), p.get("desktop_ignored_pct")), ""),
        ("Trusted contributor", f'{safe(d_sumo.get("trusted_contributor_pct"))}%', pts_delta(d_sumo.get("trusted_contributor_pct"), p.get("desktop_tc_pct")), ""),
    ])
    def narrative_lines(*values):
        lines = []
        for value in values:
            items = value if isinstance(value, list) else [value]
            lines += [str(item).strip() for item in items if str(item).strip() not in ("", "—", "-")]
        return lines

    desktop_source = narrative.get("roland_desktop") or narrative.get("sumo_desktop_signal") or []
    if isinstance(desktop_source, str):
        desktop_source = [desktop_source]
    elif not isinstance(desktop_source, list):
        desktop_source = []

    def scan_rich(items):
        parts = []
        for item in items:
            if isinstance(item, dict):
                text = str(item.get("text") or "").strip()
                nested = scan_rich(item.get("children") or [])
                body = with_links(text) if text else ""
                if body or nested:
                    parts.append(f"<li>{body}{nested}</li>")
            else:
                text = str(item).strip()
                if text and text not in ("—", "-"):
                    parts.append(f"<li>{with_links(text)}</li>")
        return '<ul class="scan-list">' + "".join(parts) + "</ul>" if parts else ""
    android_lines = narrative_lines(narrative.get("sumo_android_signal") or narrative.get("roland_android"))
    android_source = narrative.get("roland_android") or narrative.get("sumo_android_signal") or []
    if isinstance(android_source, str):
        android_source = [android_source]
    elif not isinstance(android_source, list):
        android_source = []
    if d_priorities:
        desktop_body += drill("desktop-signals", f"{month_cap} engineering signals", roland_table(d_priorities, [("cluster", "Signal", False), ("aug", "Questions", True), ("resolved_pct", "Resolved", True), ("known_status", "Read", False)]), f"{len(d_priorities)} clusters", True)

    a_questions = a_sumo.get("total_questions")
    android_forum_body = cards([
        ("Questions", safe(a_questions), f'{(a_questions or 0) - (p.get("android_questions") or 0):+d} MoM', ""),
        ("Solved Rate", f'{safe(a_sumo.get("overall_solved_rate"))}%', pts_delta(a_sumo.get("overall_solved_rate"), p.get("android_solved_rate")), ""),
        ("Ignored", f'{safe(a_sumo.get("ignored_pct"))}%', pts_delta(a_sumo.get("ignored_pct"), p.get("android_ignored_pct")), ""),
        ("Trusted contributor", f'{safe(a_sumo.get("trusted_contributor_pct"))}%', pts_delta(a_sumo.get("trusted_contributor_pct"), p.get("android_tc_pct")), ""),
    ])
    low_volume = (a_roland.get("project1") or {}).get("low_volume_caveat")
    version_caveat = (a_roland.get("project1") or {}).get("version_data_caveat")
    if low_volume or version_caveat:
        android_forum_body += f'<div class="alert-panel">{scan([safe(low_volume), safe(version_caveat)])}</div>'
    if a_priorities:
        android_forum_body += drill("sumo-android-clusters", "Top clusters · Roland AI read", roland_table(a_priorities[:6], [("cluster", "Cluster", False), ("aug", "Questions", True), ("severity", "Severity", True), ("resolved_pct", "Resolved", True)]), f"{len(a_priorities[:6])} clusters", True)
    sumo_kb = config.get("sumo_kb_articles") or {}
    if not isinstance(sumo_kb, dict):
        sumo_kb = {}
    desktop_body += build_sumo_knowledge_html(sumo_kb.get("desktop"), "sumo-desktop-knowledge", "Thunderbird Desktop")
    android_forum_body += build_sumo_knowledge_html(sumo_kb.get("mobile"), "sumo-android-knowledge", "Thunderbird for Android")

    if k9_discourse:
        theme_rows = "".join(
            f'<tr><td>{safe(name)}</td><td class="num">{count}</td></tr>'
            for name, count in k9_discourse.get("top_themes", [])[:8]
        )
        k9_body = cards([
            ("New topics", k9_discourse["total_topics"], month_cap, ""),
            ("Accepted answer", f'{k9_discourse["solved_pct"]}%', "marked solutions", ""),
            ("Unanswered", f'{k9_discourse["unanswered_pct"]}%', f'{k9_discourse.get("unanswered", "—")} topics', ""),
            ("Top theme", safe(next(iter(k9_theme_map), "—")), safe(next(iter(k9_theme_map.values()), "—")), ""),
        ])
        k9_body += drill("k9-themes", "Top topic themes", f'<div class="panel"><table><thead><tr><th>Theme</th><th class="num">Topics</th></tr></thead><tbody>{theme_rows}</tbody></table></div>', f"{len(k9_theme_map)} themes", True)
    else:
        k9_body = '<div class="alert-panel">K-9 forum data unavailable for this run.</div>'

    lede_raw = narrative.get("lede") or f"{month_cap} support demand and product feedback, summarized across channels."
    lede_headline, _lede_lines = lede_parts(lede_raw)
    headline = narrative.get("dashboard_headline") or (lede_headline.split(". ")[0].rstrip(".") if lede_headline else "")
    lede_block = lede_html(lede_raw)
    def milestone_hero():
        """Neutral goal block when this month's Thunderbird CSV average is at the 4★ goal. Facts only."""
        if analysis["tb_avg_rating"] < 4:
            return f'<h1 class="masthead__headline">{safe(headline)}</h1>'
        prev_tb = p.get("tb_avg_rating")
        from_bit = f"Previous month: {prev_tb:.2f}★. " if isinstance(prev_tb, (int, float)) else ""
        fives = analysis["rating_dist_tb"].get("5", 0)
        return (
            f'<div class="milestone">'
            f'<p class="milestone__kicker">Annual goal · Thunderbird for Android · 4.0★</p>'
            f'<h1 class="milestone__score">{analysis["tb_avg_rating"]:.2f}★</h1>'
            f'<p class="milestone__line">Thunderbird average: {analysis["tb_avg_rating"]:.2f}★ (goal 4.00★)</p>'
            f'<p class="milestone__sub">{from_bit}{fives} of {analysis["tb_count"]} reviews are 5★.</p>'
            f'</div>'
        )
    hero_html = milestone_hero()
    masthead_highlights = safe_scan(narrative.get("masthead_highlights")) if narrative.get("masthead_highlights") else scan([
        f'<strong>Overall CSAT (adjusted):</strong> {safe(p.get("overall_csat"))}% → {safe(csat_basis(z, "overall_csat"))}% raw, {safe(z.get("overall_csat"))}% adjusted',
        f'<strong>Donor:</strong> {safe(p.get("donor_tickets"))} → {safe(z.get("donor_tickets"))} tickets',
        f'<strong>Thundermail:</strong> {safe(p.get("tbpro_tickets"))} → {safe(z.get("tbpro_tickets"))} tickets',
        f'<strong>Play Store:</strong> TB {analysis["tb_avg_rating"]:.2f}★ · K-9 {analysis["k9_avg_rating"]:.2f}★ · {safe(top_friction[0])} leads friction',
        f'<strong>Desktop forum:</strong> {safe(d_questions)} questions · {safe(d_sumo.get("overall_solved_rate"))}% solved',
    ])

    dist_tb = [analysis["rating_dist_tb"].get(str(i), 0) for i in range(1, 6)]
    dist_k9 = [analysis["rating_dist_k9"].get(str(i), 0) for i in range(1, 6)]
    sections = [
        chapter(1, "donor", "Donor Support", "Donor support and satisfaction", scan([
            f'{safe(z.get("donor_tickets"))} tickets ({pct_delta(z.get("donor_tickets"), p.get("donor_tickets"))} MoM)',
            f'{safe(z.get("donor_csat"))}% CSAT ({pts_delta(z.get("donor_csat"), p.get("donor_csat"))})',
        ]), cards([
            ("Donor CSAT", f'{safe(z.get("donor_csat"))}%', pts_delta(z.get("donor_csat"), p.get("donor_csat")), ""),
            ("Donor tickets", safe(z.get("donor_tickets")), pct_delta(z.get("donor_tickets"), p.get("donor_tickets")), ""),
            ("Share of volume", f'{round((z.get("donor_tickets") or 0)/(z.get("total_tickets") or 1)*100)}%', "all brands", ""),
            ("All-brand volume", safe(z.get("total_tickets")), pct_delta(z.get("total_tickets"), p.get("total_tickets")), ""),
        ]) + f'<div class="takeaway"><div class="takeaway__label">The read</div><p>{donor_appeal}</p></div>' + donor_roundup_html),
        chapter(2, "thundermail", "Thundermail", "Support and product ideas", scan([
            f'{safe(z.get("tbpro_tickets"))} tickets ({pct_delta(z.get("tbpro_tickets"), p.get("tbpro_tickets"))} MoM)',
            f'{safe(z.get("tbpro_csat"))}% CSAT',
            f'{len(ideas.get("new_this_month", []))} new FeatureOS ideas',
        ]), thundermail_body),
        chapter(3, "android", "Android Reviews", "The rating", scan([
            (f'Thunderbird average: {analysis["tb_avg_rating"]:.2f}★ ({tb_delta:+.2f}; goal 4.00★).'
             if at_goal else f'Thunderbird {analysis["tb_avg_rating"]:.2f}★ ({tb_delta:+.2f}).'),
            *[safe(line) for line in (narrative.get("android_context") or []) if str(line).strip()],
            f'K-9 {analysis["k9_avg_rating"]:.2f}★ ({k9_delta:+.2f}).',
            f'{safe(top_friction[0])} leads with {top_friction[1]["negative"]} negative mentions',
            f'<a href="#overlap">Cross-channel overlap →</a>',
        ]), android_body),
        chapter(4, "sumo-desktop", "Desktop Forum · SUMO", "Desktop engineering signals", scan_rich(desktop_source), desktop_body),
        chapter(5, "sumo-android", "Android Forum · SUMO", "Small samples", scan_rich(android_source) or safe_scan(["None"]), android_forum_body),
        chapter(6, "k9-forum", "K-9 Forum · Discourse · TfA codebase", "A third entry point to Android support demand", scan([
            f'{(k9_discourse or {}).get("total_topics", "—")} new topics',
            "Read alongside Play Store and SUMO Android, not as a separate product.",
        ]), k9_body),
    ]

    asks = [str(item).strip() for item in (narrative.get("asks") or []) if str(item).strip()]
    # The Play Store averages chart now renders only inside the Android · TfA chapter (android_body).
    if asks:
        lead_inner = (
            f'<div class="takeaway"><div class="takeaway__label">What we are asking for</div>{safe_scan(asks)}</div>'
        )
    else:
        lead_inner = ""
    lead_section = f'<!-- SECTION: lead --><section class="lead"><div class="wrap">{lead_inner}</div></section>' if lead_inner else ""

    def rrr_html(raw):
        blocks, title, bullets, sub = [], None, [], None
        def flush():
            nonlocal title, bullets, sub
            if title or bullets:
                heading = re.sub(r"[*_#]+", "", title or "").strip()
                heading = re.sub(r"^[^\w]+|[^\w]+$", "", heading).strip()
                icons = {"Receive": "🕊", "Resolve": "🪽", "Resound": "✨"}
                if heading in icons:
                    heading = f"{icons[heading]} {heading}"
                heading = heading or "Section"
                items = "".join(f"<li>{android_issue_links(item)}</li>" for item in bullets)
                slug = re.sub(r"[^a-z]", "", heading.lower())
                sub_html = f'<p class="muted">{safe(sub)}</p>' if sub else ""
                blocks.append(f'<h3 id="{slug}">{safe(heading)}</h3>{sub_html}<ul class="scan-list">{items}</ul>')
            title, bullets, sub = None, [], None
        for line in str(raw or "").splitlines():
            text = line.strip()
            if not text:
                continue
            if text.startswith("**") or text.startswith("#"):
                flush()
                title = text
            elif text.startswith("- "):
                bullets.append(text[2:].strip())
            elif title and not bullets and sub is None:
                sub = text
        flush()
        return "".join(blocks) or f'<p>{safe(raw)}</p>'

    rrr_raw = narrative.get("receive_resolve_resound") or ""
    rrr_body = rrr_html(rrr_raw)
    whats_new = [str(item).strip() for item in (narrative.get("whats_new") or []) if str(item).strip()]
    if whats_new:
        sections.append(build_recap_section("whats-new", "What's new in this report", whats_new))
    whats_next = [str(item).strip() for item in (narrative.get("whats_next") or []) if str(item).strip()]
    if whats_next:
        sections.append(build_recap_section("whats-next", "What's coming next to support", whats_next))
    sections.append(chapter(7, "rrr", "CX Framework", "Receive · Resolve · Resound", "How this month maps to Thunderbird Support’s action framework.", rrr_body))

    return f'''<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Monthly Support Report · Thunderbird · {month_cap} {year}</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
/* CSS REGION: tokens — Bolt-aligned dark palette */
:root,[data-theme="dark"]{{--color-surface-base:#0d0c14;--color-surface-lower:#08070f;--color-surface-raised:#15131e;--color-surface-border:#2b2845;--color-text-base:#e8e6f2;--color-text-secondary:#b8b5ca;--color-text-muted:#8a87a6;--color-primary:#6d8bff;--color-success:#34d27b;--color-critical:#ff5a5a;--c-donor:#55c98a;--c-thundermail:#8f7cff;--c-android:#ff8a3d;--c-sumo-desktop:#4fc3f7;--c-sumo-android:#31d2b3;--c-k9-forum:#b794ff;--c-rrr:#f3c969;--space-8:8px;--space-12:12px;--space-16:16px;--space-24:24px;--space-32:32px;--space-48:48px;--radius-sm:6px;--radius-md:10px;--font-sans:'Inter',sans-serif;--font-mono:'SFMono-Regular',Consolas,monospace}}
[data-theme="light"]{{--color-surface-base:#f6f5fb;--color-surface-lower:#ffffff;--color-surface-raised:#ffffff;--color-surface-border:#dcd9ea;--color-text-base:#1c1a27;--color-text-secondary:#4a4760;--color-text-muted:#6b6880;--color-primary:#3358d4;--color-success:#157a3e;--color-critical:#c81e1e;--c-donor:#2f9e66;--c-thundermail:#6a55d9;--c-android:#d9641b;--c-sumo-desktop:#1f83b8;--c-sumo-android:#1c9c86;--c-k9-forum:#8a5cd6;--c-rrr:#b07d1a}}
.theme-toggle{{display:flex;align-items:center;justify-content:center;margin:0 0 16px;width:36px;height:36px;padding:0;border:1px solid var(--color-surface-border);background:var(--color-surface-raised);color:var(--color-text-secondary);border-radius:8px;cursor:pointer}}.theme-toggle svg{{display:block}}.topbar .theme-toggle{{margin:0 0 0 8px}}.sidebar__foot{{margin-top:auto;padding:16px 10px 0}}.sidebar .theme-toggle{{margin:0}}
*{{box-sizing:border-box}}html{{scroll-behavior:smooth}}body{{margin:0;background:var(--color-surface-base);color:var(--color-text-base);font:14px/1.55 var(--font-sans)}}a{{color:var(--color-primary);text-decoration:none}}a:hover{{text-decoration:underline}}button{{font:inherit}}.wrap{{width:min(1180px,calc(100% - 32px));margin:auto}}.muted,.tbl-muted,.footnote,.tbl-sub{{color:var(--color-text-muted)}}.num{{text-align:right;font-variant-numeric:tabular-nums}}.tbl-strong{{font-weight:700}}
/* CSS REGION: layout */
.topbar{{position:sticky;top:0;z-index:20;background:var(--color-surface-lower);border-bottom:1px solid var(--color-surface-border)}}.topbar__inner{{width:min(1180px,calc(100% - 32px));margin:auto;min-height:52px;display:flex;align-items:center;justify-content:space-between;gap:16px}}.topbar__brand{{font-weight:700;color:var(--color-text-base)}}.topbar__nav,.nav-group{{display:flex;align-items:center;gap:5px;overflow:auto}}.topbar__nav a{{color:var(--color-text-muted);font-size:.75rem;padding:7px;white-space:nowrap}}.topbar__nav a.is-active{{color:var(--color-text-base);background:var(--color-surface-raised)}}.nav-group{{border:1px solid var(--c-android);border-radius:99px;padding:2px 5px}}.nav-group__lbl,.filter-group__lbl{{font-size:.62rem;font-weight:700;text-transform:uppercase;color:var(--c-android);white-space:nowrap}}.dot{{width:7px;height:7px;display:inline-block;border-radius:50%;margin-right:5px}}
.masthead{{padding:var(--space-48) 0 var(--space-32);border-bottom:1px solid var(--color-surface-border)}}.nameplate{{display:flex;justify-content:space-between;border-bottom:1px solid var(--color-surface-border);padding-bottom:24px}}.nameplate__title,.eyebrow,.chapter__kicker,.takeaway__label,.panel__title{{font-size:.7rem;font-weight:700;text-transform:uppercase;letter-spacing:.1em}}.nameplate__issue{{font: .72rem var(--font-mono);color:var(--color-text-muted);text-align:right}}.masthead__quarter,.panel,.takeaway,.alert-panel,.method-panel,.figure__frame{{background:var(--color-surface-raised);border:1px solid var(--color-surface-border);border-radius:var(--radius-md);padding:var(--space-16)}}.masthead__quarter{{margin:24px 0}}.eyebrow{{color:var(--color-primary)}}.masthead__headline{{font-size:clamp(2rem,5vw,4.15rem);line-height:1.02;letter-spacing:-.045em;max-width:980px}}.scan-list{{margin:0;padding-left:1.15rem;display:grid;gap:8px}}.scan-list .scan-list{{margin-top:8px}}.ribbon{{background:var(--color-surface-lower);padding:24px 0}}.ribbon__grid,.stat-grid{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}}.figure-stat,.stat-card{{background:var(--color-surface-raised);border:1px solid var(--color-surface-border);border-top:3px solid var(--chapter-color,var(--color-primary));border-radius:var(--radius-md);padding:16px}}.figure-stat__val,.stat-card__val{{font-size:1.7rem;font-weight:700}}.figure-stat__lbl,.stat-card__lbl,.figure-stat__delta,.stat-card__delta{{font-size:.7rem;color:var(--color-text-muted)}}.stat-card__sub{{font-size:.72rem;color:var(--color-text-muted);margin-top:var(--space-8)}}.stat-grid--3{{grid-template-columns:repeat(3,minmax(0,1fr))}}.lead{{padding:32px 0}}.lead__grid,.two-col{{display:grid;grid-template-columns:1fr 1fr;gap:16px}}.chart-wrap{{height:260px}}
.filterbar{{position:sticky;top:52px;z-index:15;display:flex;align-items:center;gap:8px;overflow:auto;padding:12px 0;background:var(--color-surface-base);border-bottom:1px solid var(--color-surface-border)}}.filter-btn{{border:1px solid var(--color-surface-border);background:var(--color-surface-raised);color:var(--color-text-secondary);border-radius:99px;padding:6px 10px;white-space:nowrap;cursor:pointer}}.filter-btn.is-active{{border-color:var(--color-primary);color:var(--color-text-base)}}.filter-group{{display:flex;align-items:center;gap:8px;border:1px dashed var(--c-android);border-radius:99px;padding:4px 8px}}.drill-toggle{{margin-left:auto}}.chapter{{padding:48px 0;border-bottom:1px solid var(--color-surface-border);scroll-margin-top:112px}}.chapter__head{{display:grid;grid-template-columns:56px 1fr;gap:16px;margin-bottom:24px}}.chapter__num{{font-family:var(--font-mono);color:var(--chapter-color)}}.chapter__kicker{{color:var(--chapter-color)}}.chapter__title{{font-size:clamp(1.55rem,3vw,2.5rem);line-height:1.1;margin:8px 0}}.chapter__standfirst{{color:var(--color-text-secondary);max-width:900px}}.panel{{overflow:auto}}table{{width:100%;border-collapse:collapse;font-size:.82rem}}th{{text-align:left;color:var(--color-text-muted);font-size:.67rem;text-transform:uppercase;padding:9px 10px;border-bottom:1px solid var(--color-surface-border);white-space:nowrap}}td{{padding:10px;border-bottom:1px solid var(--color-surface-border);vertical-align:top}}th.num,td.num{{width:1%;white-space:nowrap}}td.tbl-label,.overlap-table td,.overlap-table th{{white-space:normal;overflow:visible;height:auto;vertical-align:top}}.overlap-table{{table-layout:auto;height:auto;width:100%}}.overlap-table tr{{height:auto}}.overlap-table td:first-child{{min-width:12rem}}.overlap-table th{{white-space:nowrap}}.overlap-table td.num,.overlap-table th.num{{white-space:nowrap;text-align:right}}.overlap-table .overlap-count{{min-width:14rem}}.overlap-intro{{padding:0 10px}}.ideas{{display:grid;grid-template-columns:repeat(3,1fr);gap:8px}}.idea-chip{{display:grid;grid-template-columns:auto 1fr;gap:2px 9px;padding:12px;border:1px solid var(--color-surface-border);border-radius:6px}}.idea-chip__votes{{grid-row:1/3;color:var(--c-thundermail);font-family:var(--font-mono);font-weight:700}}.idea-chip__tag{{font-size:.67rem;color:var(--color-text-muted)}}
.friction{{display:grid;gap:8px}}.friction-item{{display:grid;grid-template-columns:38px 1fr 72px;gap:12px;align-items:center;padding:16px;border:1px solid var(--color-surface-border);border-radius:10px;background:var(--color-surface-raised)}}.friction-item--lead{{border-color:var(--color-critical)}}.friction-item__meta{{display:flex;flex-wrap:wrap;gap:4px 15px;font-size:.75rem;color:var(--color-text-secondary)}}.friction-item__neg{{font-size:1.65rem;font-weight:700;text-align:right}}.friction-item__neg-lbl{{text-align:right;font-size:.65rem;color:var(--color-text-muted)}}.takeaway,.alert-panel,.method-panel{{border-left:3px solid var(--chapter-color,var(--color-primary));margin-top:16px}}.narrative-pre{{white-space:pre-wrap;font:inherit;color:var(--color-text-secondary)}}
/* CSS REGION: accordions */
.drill{{margin:32px 0 12px;border:1px solid var(--color-surface-border);border-radius:10px;background:var(--color-surface-lower);scroll-margin-top:112px}}.drill>summary{{cursor:pointer;padding:12px 16px;color:var(--chapter-color,var(--color-primary));font-size:.7rem;font-weight:700;text-transform:uppercase;letter-spacing:.1em;list-style:none}}.drill>summary::before{{content:"▸";display:inline-block;width:1.1em}}.drill[open]>summary::before{{content:"▾"}}.drill__hint{{margin-left:8px;font-weight:500;text-transform:none;letter-spacing:0;color:var(--color-text-muted)}}.drill__body{{padding:0 16px 16px}}.colophon{{padding:32px 0 64px}}
/* CSS REGION: sidebar nav */
.sidebar{{display:flex;flex-direction:column;position:fixed;top:0;left:0;bottom:0;width:220px;padding:20px 16px;background:var(--color-surface-lower);border-right:1px solid var(--color-surface-border);overflow:auto;scrollbar-width:none;z-index:30}}.sidebar::-webkit-scrollbar{{display:none}}
.sidebar__brand{{display:block;font-weight:700;color:var(--color-text-base);margin-bottom:4px}}
.sidebar__meta{{font:.72rem var(--font-mono);color:var(--color-text-muted);margin-bottom:12px;padding:0 10px}}.sidebar__foot{{margin-top:auto;padding:16px 10px 0}}.sidebar .theme-toggle{{margin:0}}
.sidebar a{{display:flex;align-items:center;gap:8px;padding:5px 10px;border-radius:8px;color:var(--color-text-secondary);font-size:.82rem}}
.sidebar a.is-active{{background:var(--color-surface-raised);color:var(--color-text-base)}}
h3[id]{{scroll-margin-top:120px}}.sidebar__group--top{{border-top:1px solid var(--color-surface-border);margin-top:8px;padding-top:10px}}.sidebar__list{{list-style:none;margin:0;padding:0}}.sidebar__icon{{width:1.1em;text-align:center}}.sidebar__group{{margin:10px 10px 4px;font-size:.62rem;font-weight:700;text-transform:uppercase;letter-spacing:.08em;color:var(--color-text-muted)}}
body{{padding-left:220px}}
.topbar{{display:none}}.topbar__menu{{display:none;align-items:center;justify-content:center;width:36px;height:36px;padding:0;margin-right:8px;border:1px solid var(--color-surface-border);background:var(--color-surface-raised);color:var(--color-text-secondary);border-radius:8px;cursor:pointer}}.tm-subhead{{margin:40px 0 12px;padding-bottom:8px;border-bottom:1px dashed var(--color-surface-border);font-size:.7rem;font-weight:700;text-transform:uppercase;letter-spacing:.1em;color:var(--chapter-color,var(--color-primary))}}.filter-group--desktop{{border-color:var(--c-sumo-desktop)}}.filter-group--desktop .filter-group__lbl{{color:var(--c-sumo-desktop)}}
.sidebar__tools{{display:flex;justify-content:space-between}}
.nav-toggle{{position:fixed;top:12px;left:12px;z-index:40;display:none;align-items:center;justify-content:center;width:36px;height:36px;padding:0;border:1px solid var(--color-surface-border);background:var(--color-surface-raised);color:var(--color-text-secondary);border-radius:8px;cursor:pointer}}
body.nav-collapsed{{padding-left:0}}
body.nav-collapsed .sidebar{{display:none}}
body.nav-collapsed .nav-toggle{{display:flex}}
@media(max-width:800px){{body{{padding-left:0}}.sidebar{{display:none}}body.nav-open .sidebar{{display:flex}}.nav-toggle{{display:none!important}}.topbar{{display:block}}.topbar__menu{{display:flex}}}}
@media(max-width:800px){{.topbar__nav .lbl,.nav-group__lbl{{display:none}}.ribbon__grid,.stat-grid{{grid-template-columns:repeat(2,1fr)}}.lead__grid,.two-col{{grid-template-columns:1fr}}.ideas{{grid-template-columns:1fr 1fr}}}}@media(max-width:480px){{.ribbon__grid,.stat-grid,.ideas{{grid-template-columns:1fr}}}}
/* CSS REGION: 4★ goal callout (only used when the month's average is at goal) */
.milestone{{position:relative;margin:8px 0 20px;padding:42px 0 0;max-width:760px}}
.milestone__sky{{position:absolute;left:0;right:0;top:0;height:78px;pointer-events:none}}
.milestone__bit{{position:absolute;transform-origin:center;animation:milestone-burst .7s ease both, milestone-drift 3s ease-in-out .7s infinite}}
.milestone__bit--star{{color:var(--color-success);animation:milestone-burst .7s ease both, milestone-twinkle 1.5s ease-in-out .7s infinite}}
.milestone__kicker{{position:relative;z-index:1;margin:0 0 4px;font-size:.7rem;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--color-success)}}
.milestone__score{{position:relative;z-index:1;margin:0;font-size:clamp(4.2rem,11vw,7.2rem);line-height:.88;letter-spacing:-.055em;font-weight:700;color:var(--color-success)}}
.milestone__line,.milestone__sub{{position:relative;z-index:1;max-width:38rem}}
.milestone__line{{margin:.35rem 0 0;font-size:1.2rem}}
.milestone__sub{{margin:.25rem 0 0;color:var(--color-text-secondary)}}
@keyframes milestone-burst{{0%{{opacity:0;transform:translateY(12px) scale(.45)}}100%{{opacity:1;transform:none}}}}
@keyframes milestone-twinkle{{0%,100%{{opacity:1;transform:scale(1)}}50%{{opacity:.35;transform:scale(.82)}}}}
@keyframes milestone-drift{{0%,100%{{transform:translateY(0)}}50%{{transform:translateY(-8px)}}}}
@media (prefers-reduced-motion: reduce){{.milestone__bit{{animation:none;opacity:1;transform:none}}}}
.play-shots{{margin-top:16px}}.play-shot img{{display:block;width:100%;height:auto;background:#fff;border-radius:6px}}.figure__caption{{display:block;margin-top:8px;font-size:.75rem;color:var(--color-text-muted)}}
{viz.VIZ_CSS}
</style></head><body>
<!-- SECTION: sidebar --><nav class="sidebar" aria-label="Sections">
<a class="sidebar__brand" href="#top">{month_cap} {year}</a>
<div class="sidebar__meta">Monthly Support Report</div>
<a href="#top" data-nav="top">Support Ops</a>
<a href="#donor" data-nav="donor"><span class="dot" style="background:var(--c-donor)"></span>Donor Support</a>
<a href="#thundermail" data-nav="thundermail"><span class="dot" style="background:var(--c-thundermail)"></span>Thundermail</a>
<div class="sidebar__group">Android · TfA</div>
<a href="#android" data-nav="android"><span class="dot" style="background:var(--c-android)"></span>Reviews</a>
<a href="#sumo-android" data-nav="sumo-android"><span class="dot" style="background:var(--c-sumo-android)"></span>SUMO</a>
<a href="#k9-forum" data-nav="k9-forum"><span class="dot" style="background:var(--c-k9-forum)"></span>K-9 Forum</a>
<div class="sidebar__group">Desktop</div>
<a href="#sumo-desktop" data-nav="sumo-desktop"><span class="dot" style="background:var(--c-sumo-desktop)"></span>SUMO</a>
<div class="sidebar__group sidebar__group--top">Support Vision</div>
<ul class="sidebar__list">
<li><a href="#receive" data-nav="receive"><span class="sidebar__icon" aria-hidden="true">🕊</span>Receive</a></li>
<li><a href="#resolve" data-nav="resolve"><span class="sidebar__icon" aria-hidden="true">🪽</span>Resolve</a></li>
<li><a href="#resound" data-nav="resound"><span class="sidebar__icon" aria-hidden="true">✨</span>Resound</a></li>
</ul>
<a href="{report_url}#definitions" target="_blank">Definitions</a>
<a href="{report_url}">Full report</a>
<div class="sidebar__foot"><div class="sidebar__tools"><button class="theme-toggle" type="button" aria-label="Toggle light and dark mode"></button><button class="theme-toggle nav-collapse" type="button" aria-label="Hide sidebar"><svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" d="M15 6l-6 6 6 6"/></svg></button></div></div>
</nav>
<button class="nav-toggle" type="button" aria-label="Show sidebar"><svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" d="M4 7h16M4 12h16M4 17h16"/></svg></button>
<!-- SECTION: topbar --><div class="topbar"><div class="topbar__inner"><button class="topbar__menu" type="button" aria-label="Open sections"><svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" d="M4 7h16M4 12h16M4 17h16"/></svg></button><a class="topbar__brand" href="#top">Briefing · {month_cap} {year}</a><nav class="topbar__nav" aria-label="Sections">
<a href="#donor" data-nav="donor"><span class="dot" style="background:var(--c-donor)"></span><span class="lbl">Donor</span></a><a href="#thundermail" data-nav="thundermail"><span class="dot" style="background:var(--c-thundermail)"></span><span class="lbl">Thundermail</span></a>
<span class="nav-group"><span class="nav-group__lbl">Android · TfA</span><a href="#android" data-nav="android">Reviews</a><a href="#sumo-android" data-nav="sumo-android">SUMO</a><a href="#k9-forum" data-nav="k9-forum">K-9</a></span>
<a href="#sumo-desktop" data-nav="sumo-desktop">Desktop</a><a href="#rrr" data-nav="rrr">RRR</a></nav><button class="theme-toggle" type="button" aria-label="Toggle light and dark mode"></button></div></div><a id="top"></a>
<main><!-- SECTION: masthead --><header class="masthead"><div class="wrap"><div class="nameplate"><div class="nameplate__title">Monthly Support Report</div><div class="nameplate__issue">Thunderbird Support<br>{month_cap} {year}<br><a href="{report_url}">Full report →</a></div></div>
<div class="masthead__quarter">{'<div class="eyebrow">Quarterly snapshot</div>' if quarterly_review else ''}{masthead_highlights}</div>
<p class="eyebrow">Support Operations · Month in Review</p>{hero_html}{lede_block}<p class="footnote">Generated {today} · customer content redacted or paraphrased before write</p></div></header>
<!-- SECTION: ribbon --><section class="ribbon"><div class="wrap"><div class="ribbon__grid">
<div class="figure-stat"><div class="figure-stat__val">{safe(z.get("total_tickets"))}</div><div class="figure-stat__lbl">Total tickets</div><div class="figure-stat__delta">{pct_delta(z.get("total_tickets"),p.get("total_tickets"))} MoM</div></div>
<div class="figure-stat"><div class="figure-stat__val">{safe(z.get("overall_csat"))}%</div><div class="figure-stat__lbl">Overall CSAT (adjusted)</div><div class="figure-stat__delta">{pts_delta(csat_basis(z, "overall_csat"),p.get("overall_csat"))}</div></div>
<div class="figure-stat"><div class="figure-stat__val">{safe(z.get("donor_tickets"))}</div><div class="figure-stat__lbl">Donor tickets</div><div class="figure-stat__delta">{pct_delta(z.get("donor_tickets"),p.get("donor_tickets"))} MoM</div></div>
<div class="figure-stat"><div class="figure-stat__val">{analysis["total_count"]}</div><div class="figure-stat__lbl">Play Store reviews</div><div class="figure-stat__delta">{analysis["unique_languages"]} languages</div></div>
</div>{volume_chart}{trend_chart}</div></section>
{lead_section}
<!-- SECTION: filterbar --><div class="wrap"><div class="filterbar"><button class="filter-btn is-active" data-filter="all">All sections</button><button class="filter-btn" data-filter="donor">Donor Support</button><button class="filter-btn" data-filter="thundermail">Thundermail</button><span class="filter-group"><span class="filter-group__lbl">Android · TfA</span><button class="filter-btn" data-filter="android-all">All Android</button><button class="filter-btn" data-filter="android">Reviews</button><button class="filter-btn" data-filter="sumo-android">SUMO</button><button class="filter-btn" data-filter="k9-forum">K-9</button></span><span class="filter-group filter-group--desktop"><span class="filter-group__lbl">Desktop</span><button class="filter-btn" data-filter="sumo-desktop">SUMO</button></span><button class="filter-btn drill-toggle" id="drillToggleAll">Expand all</button></div></div>
<div class="wrap">{"".join(sections)}<!-- SECTION: colophon --><footer class="colophon" data-filter-target="all-only"><p class="footnote">Sources: Zendesk KPI inputs · Play Console GCS export · FeatureOS · SUMO reports · K-9 Discourse · live thunderbird-android GitHub merge report. User-facing product name: Thundermail. <a href="{report_url}#definitions" target="_blank">Definitions →</a></p></footer></div></main>
<script>
/* SECTION SCRIPT: light and dark theme */
(function(){{const KEY='tb-report-theme';const root=document.documentElement;const btns=[...document.querySelectorAll('.theme-toggle:not(.nav-collapse)')];const SUN='<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><circle cx="12" cy="12" r="4" fill="none" stroke="currentColor" stroke-width="2"/><g stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 2v2.5M12 19.5V22M2 12h2.5M19.5 12H22M4.9 4.9l1.8 1.8M17.3 17.3l1.8 1.8M19.1 4.9l-1.8 1.8M6.7 17.3l-1.8 1.8"/></g></svg>';const MOON='<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true"><path fill="currentColor" d="M20.5 14.4A8 8 0 1 1 9.6 3.5a7 7 0 0 0 10.9 10.9z"/></svg>';function label(t){{btns.forEach(b=>{{b.innerHTML=t==='light'?MOON:SUN;b.setAttribute('aria-label',t==='light'?'Switch to dark mode':'Switch to light mode')}})}}function apply(t){{root.setAttribute('data-theme',t);label(t)}}let saved=null;try{{saved=localStorage.getItem(KEY)}}catch(e){{}}apply(saved||(matchMedia('(prefers-color-scheme: light)').matches?'light':'dark'));btns.forEach(b=>b.addEventListener('click',()=>{{const next=root.getAttribute('data-theme')==='light'?'dark':'light';try{{localStorage.setItem(KEY,next)}}catch(e){{}}apply(next)}}))}})();
/* SECTION SCRIPT: collapsible sidebar */
(function(){{const KEY='tb-report-nav';const body=document.body;function set(collapsed){{body.classList.toggle('nav-collapsed',collapsed);try{{localStorage.setItem(KEY,collapsed?'0':'1')}}catch(e){{}}}}let saved=null;try{{saved=localStorage.getItem(KEY)}}catch(e){{}}if(saved==='0')set(true);const hide=document.querySelector('.nav-collapse');if(hide)hide.addEventListener('click',()=>{{set(true);body.classList.remove('nav-open')}});const menu=document.querySelector('.topbar__menu');if(menu)menu.addEventListener('click',()=>body.classList.toggle('nav-open'));document.querySelectorAll('.sidebar a').forEach(a=>a.addEventListener('click',()=>body.classList.remove('nav-open')));const show=document.querySelector('.nav-toggle');if(show)show.addEventListener('click',()=>set(false))}})();
/* SECTION SCRIPT: persistent accordions */
(function(){{const KEY='tb-report-accordion:{month_prefix}';const drills=[...document.querySelectorAll('details.drill[data-drill]')];function read(){{try{{return JSON.parse(localStorage.getItem(KEY))||{{}}}}catch(e){{return {{}}}}}}const state=read();function persist(){{drills.forEach(d=>state[d.dataset.drill]=d.open?1:0);try{{localStorage.setItem(KEY,JSON.stringify(state))}}catch(e){{}}const b=document.getElementById('drillToggleAll');if(b)b.textContent=drills.some(d=>!d.open)?'Expand all':'Collapse all'}}drills.forEach(d=>{{if(state[d.dataset.drill]===0||state[d.dataset.drill]===1)d.open=state[d.dataset.drill]===1;d.addEventListener('toggle',persist)}});document.getElementById('drillToggleAll').addEventListener('click',()=>{{const open=drills.some(d=>!d.open);drills.forEach(d=>d.open=open);persist()}});window.openDrillAncestors=function(el){{for(let n=el;n&&n!==document.body;n=n.parentElement)if(n.tagName==='DETAILS')n.open=true;persist()}};persist()}})();
/* SECTION SCRIPT: filter and hash navigation */
(function(){{const links=[...document.querySelectorAll('.sidebar a[data-nav]')];const ids=['top','donor','thundermail','android','sumo-android','k9-forum','sumo-desktop','receive','resolve','resound'];const obs=new IntersectionObserver(entries=>{{entries.forEach(en=>{{if(!en.isIntersecting)return;links.forEach(a=>a.classList.toggle('is-active',a.dataset.nav===en.target.id))}})}},{{rootMargin:'-20% 0px -70% 0px'}});ids.forEach(id=>{{const el=document.getElementById(id);if(el)obs.observe(el)}})}})();
(function(){{const buttons=[...document.querySelectorAll('.filter-btn[data-filter]')];const GROUPS={{'android-all':['android','sumo-android','k9-forum']}},GROUP_ANCHOR={{'android-all':'android'}};function apply(key){{buttons.forEach(b=>b.classList.toggle('is-active',b.dataset.filter===key));document.querySelectorAll('[data-filter-target]').forEach(s=>{{const t=s.dataset.filterTarget;s.style.display=key==='all'||t===key||(GROUPS[key]||[]).includes(t)?'':'none'}})}}function setHash(h){{try{{history.replaceState(null,'',h)}}catch(e){{}}}}buttons.forEach(b=>b.addEventListener('click',()=>{{apply(b.dataset.filter);setHash('#'+(b.dataset.filter==='all'?'':b.dataset.filter))}}));document.addEventListener('click',e=>{{const a=e.target.closest&&e.target.closest('a[href^="#"]');if(!a)return;const el=document.getElementById(a.hash.slice(1));if(!el)return;e.preventDefault();apply('all');window.openDrillAncestors(el);el.scrollIntoView();setHash(a.hash)}});function openHash(){{const h=location.hash.slice(1);if(!h)return;const el=document.getElementById(h);if(el){{apply('all');window.openDrillAncestors(el);el.scrollIntoView()}}else if(GROUPS[h]){{apply(h);const first=document.getElementById(GROUP_ANCHOR[h]);if(first)first.scrollIntoView()}}}}openHash();addEventListener('hashchange',openHash)}})();
/* Charts */
const GRID='#2b2845',TICK='#8a87a6';new Chart(document.getElementById('ratingTrendChart'),{{type:'line',data:{{labels:['{safe(config.get("prev_month"))}','{month_cap}'],datasets:[{{label:'Thunderbird',data:[{p.get("tb_avg_rating") or "null"},{analysis["tb_avg_rating"]}],borderColor:'#ff8a3d'}},{{label:'K-9',data:[{p.get("k9_avg_rating") or "null"},{analysis["k9_avg_rating"]}],borderColor:'#b794ff'}},{{label:'4★ goal',data:[4,4],borderColor:'#34d27b',borderDash:[6,5]}}]}},options:{{responsive:true,maintainAspectRatio:false,scales:{{x:{{ticks:{{color:TICK}},grid:{{color:GRID}}}},y:{{min:2.8,max:4.1,ticks:{{color:TICK}},grid:{{color:GRID}}}}}}}}}});function star(id,data,color){{new Chart(document.getElementById(id),{{type:'bar',data:{{labels:['1★','2★','3★','4★','5★'],datasets:[{{data,backgroundColor:['#ff5a5a','#ff8a3d','#f5a623','#34d27b',color]}}]}},options:{{responsive:true,maintainAspectRatio:false,plugins:{{legend:{{display:false}}}}}}}})}}star('tbStarChart',{json.dumps(dist_tb)},'#6d8bff');star('k9StarChart',{json.dumps(dist_k9)},'#b794ff');
</script></body></html>'''


# ── CSV Export ────────────────────────────────────────────────────────────────

def build_csv(config, analysis, month_cap, year):
    z = config['zendesk']
    p = config['prev']

    def pct_change(cur, prev):
        if cur is None or prev is None or prev == 0: return None
        return round((cur - prev) / prev * 100, 1)

    rows = [
        (month_cap, year, 'Support Metrics', 'Private Support', 'Overall CSAT',
         None, z['overall_csat'], None, round(csat_basis(z, 'overall_csat') - p['overall_csat'], 1) if z['overall_csat'] else None,
         'up' if (csat_basis(z, 'overall_csat') or 0) > p['overall_csat'] else 'down', None, None, None, 'Zendesk', ''),
        (month_cap, year, 'Support Metrics', 'Private Support', 'CSAT Donor Support',
         None, z['donor_csat'], None, round(z['donor_csat'] - p['donor_csat'], 1) if z['donor_csat'] else None,
         'up' if (z['donor_csat'] or 0) > p['donor_csat'] else 'down', None, None, None, 'Zendesk', ''),
        (month_cap, year, 'Support Metrics', 'Private Support', 'CSAT Thundermail',
         None, z['tbpro_csat'], None, None, 'flat', None, None, None, 'Zendesk', ''),
        (month_cap, year, 'Support Metrics', 'Private Support', 'Total Tickets',
         z['total_tickets'], None,
         (z['total_tickets'] - p['total_tickets']) if z['total_tickets'] else None,
         pct_change(z['total_tickets'], p['total_tickets']),
         'down' if (z['total_tickets'] or 0) < p['total_tickets'] else 'up',
         None, None, None, 'Zendesk', ''),
        (month_cap, year, 'Android Reviews', 'Overview', 'Total Reviews',
         analysis['total_count'], None, None, None, None,
         analysis['overall_avg_rating'], analysis['tb_count'], analysis['k9_count'], 'Play Store', ''),
        (month_cap, year, 'Android Reviews', 'Overview', 'TB Reviews',
         analysis['tb_count'], None, None, None, None,
         analysis['tb_avg_rating'], analysis['tb_count'], None, 'Play Store', ''),
        (month_cap, year, 'Android Reviews', 'Overview', 'K-9 Reviews',
         analysis['k9_count'], None, None, None, None,
         analysis['k9_avg_rating'], None, analysis['k9_count'], 'Play Store', ''),
        (month_cap, year, 'Android Reviews', 'Overview', 'Play Store Tickets (incoming)',
         analysis['replies_to_low_star'], None, None, None, None, None, None, None, 'Play Store', ''),
    ]

    friction_order = [
        'Push / Notification Sync', 'Spam Filter Absent', 'Crashes & Freezes',
        'Calendar Missing', 'Stuck Outbox / Send Failure',
        'QR / Settings Import', 'Email Headers / Print',
    ]
    for theme in friction_order:
        if theme not in analysis['friction']:
            continue
        s = analysis['friction'][theme]
        rows.append((month_cap, year, 'Android Reviews', 'Friction', theme,
                     s['total'], None, None, None, None,
                     s['avg_rating'], s['tb_count'], s['k9_count'],
                     'Play Store', f"neg:{s['negative']}"))

    return rows


# ── Notion ────────────────────────────────────────────────────────────────────

NOTION_DATABASE_ID = '3412df5d-45ae-80f7-b05c-f1924937f82d'

def push_to_notion(config, analysis, month_cap, year):
    token = os.environ.get('NOTION_TOKEN')
    if not token:
        print("  NOTION_TOKEN not set — skipping Notion update")
        return

    z = config['zendesk']
    report_url = monthly_pages_url(year, f"{month_cap.lower()}.html")
    row_title  = f"{month_cap} in Support ({year})"

    def to_pct(v):
        return round(v / 100, 4) if v is not None else None

    properties = {
        "Name": {"title": [{"type": "text", "text": {
            "content": row_title,
            "link": {"url": report_url},
        }}]},
        "Posted Date": {"date": {"start": date.today().isoformat()}},
        "Overall CSAT": {"number": to_pct(z.get('overall_csat'))},
        "Thundermail CSAT":  {"number": to_pct(z.get('tbpro_csat'))},
        "TfA Rating":   {"number": analysis['tb_avg_rating'] or None},
        "K-9 Rating":   {"number": analysis['k9_avg_rating'] or None},
    }

    # Strip None-valued number properties — Notion API rejects {"number": null}
    properties = {
        k: v for k, v in properties.items()
        if not (v.get("number") is None and "number" in v)
    }

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Notion-Version": "2022-06-28",
    }

    def _notion_request(url, body, method):
        req = urllib.request.Request(
            url, data=json.dumps(body).encode(), headers=headers, method=method,
        )
        try:
            with urllib.request.urlopen(req) as resp:
                return json.loads(resp.read()), None
        except urllib.error.HTTPError as e:
            return None, (e.code, e.read().decode())

    # Look up existing row with this title
    existing_id = None
    query_body = {
        "filter": {"property": "Name", "title": {"equals": row_title}},
        "page_size": 1,
    }
    result, err = _notion_request(
        f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query",
        query_body, "POST",
    )
    if err:
        print(f"  Notion query failed ({err[0]}): {err[1]}")
        return
    if result.get('results'):
        existing_id = result['results'][0]['id']

    if existing_id:
        result, err = _notion_request(
            f"https://api.notion.com/v1/pages/{existing_id}",
            {"properties": properties}, "PATCH",
        )
        if err:
            print(f"  Notion update failed ({err[0]}): {err[1]}")
        else:
            print(f"✓ Notion row updated: {result['url']}")
    else:
        result, err = _notion_request(
            "https://api.notion.com/v1/pages",
            {"parent": {"database_id": NOTION_DATABASE_ID}, "properties": properties},
            "POST",
        )
        if err:
            print(f"  Notion create failed ({err[0]}): {err[1]}")
        else:
            print(f"✓ Notion row created: {result['url']}")


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    if len(sys.argv) < 3:
        sys.exit("Usage: uv run scripts/generate.py <month> <year> [--preview-html /tmp/report.html]\nExample: uv run scripts/generate.py april 2026")

    month = sys.argv[1].lower()
    year  = sys.argv[2]
    preview_html = None
    if "--preview-html" in sys.argv[3:]:
        try:
            preview_html = Path(sys.argv[sys.argv.index("--preview-html") + 1]).expanduser()
        except (ValueError, IndexError):
            sys.exit("--preview-html requires an output path")
    month_cap = month.capitalize()

    if month not in MONTH_NUMS:
        sys.exit(f"Unknown month: {month}")

    month_num    = MONTH_NUMS[month]
    month_prefix = f"{year}-{month_num}"

    BASE        = Path(__file__).parent.parent
    config_path = BASE / 'data' / f'{month}_{year}.yaml'
    out_dir     = monthly_out_dir(BASE, year)
    out_dir.mkdir(parents=True, exist_ok=True)

    if not config_path.exists():
        sys.exit(f"Config not found: {config_path}\nCreate it from the template first.")

    config = yaml.safe_load(config_path.read_text())
    print(f"✓ Config loaded: {config_path}")
    if (str(year), month) in FROZEN_REPORTS and not preview_html:
        sys.exit(
            f"{month_cap} {year} is frozen and cannot be regenerated. "
            "Use --preview-html /tmp/report.html to test the template without touching it."
        )
    validate_newsletter_config(config, strict=not preview_html)

    # Load history and derive prev + history_neg automatically
    history = load_history(BASE)
    prev_entry = prev_from_history(history, month_prefix)
    if prev_entry:
        # History takes precedence; YAML prev is a fallback only
        config['prev'] = {
            'overall_csat':        prev_entry['zendesk'].get('overall_csat'),
            'donor_csat':          prev_entry['zendesk'].get('donor_csat'),
            'tbpro_csat':          prev_entry['zendesk'].get('tbpro_csat'),
            'total_tickets':       prev_entry['zendesk'].get('total_tickets'),
            'donor_tickets':       prev_entry['zendesk'].get('donor_tickets'),
            'tbpro_tickets':       prev_entry['zendesk'].get('tbpro_tickets'),
            'tb_avg_rating':       prev_entry['play_store'].get('tb_avg_rating'),
            'k9_avg_rating':       prev_entry['play_store'].get('k9_avg_rating'),
            'replies_to_low_star': prev_entry['play_store'].get('replies_to_low_star'),
            'desktop_solved_rate': prev_entry['sumo'].get('desktop_solved_rate'),
            'desktop_ignored_pct': prev_entry['sumo'].get('desktop_ignored_pct'),
            'desktop_tc_pct':      prev_entry['sumo'].get('desktop_tc_pct'),
            'desktop_questions':   prev_entry['sumo'].get('desktop_questions'),
            'android_solved_rate': prev_entry['sumo'].get('android_solved_rate'),
            'android_ignored_pct': prev_entry['sumo'].get('android_ignored_pct'),
            'android_tc_pct':      prev_entry['sumo'].get('android_tc_pct'),
            'android_questions':   prev_entry['sumo'].get('android_questions'),
        }
        config['history_neg'] = history_neg_from_history(history, month_prefix, list(THEMES.keys()))
        print(f"✓ History loaded: prev month = {prev_entry['month']} {prev_entry['year']}")
    else:
        print("  No history found — using YAML prev values")

    # A skipped report must not leave the next month without a pairing baseline.
    # Ensure both the report month and its previous month are present before analysis.
    ensure_play_store_csvs(BASE, month, year, fetch_missing=not preview_html)

    # Analyze CSVs
    print(f"  Analyzing Play Store CSVs ({month_prefix})…")
    analysis = analyze_csvs(BASE, config, month_prefix)
    # Allow YAML override for metrics that Zendesk tracks more accurately (e.g. includes Beta)
    if config.get('zendesk', {}).get('replies_to_low_star'):
        analysis['replies_to_low_star'] = config['zendesk']['replies_to_low_star']
    print(f"  TB: {analysis['tb_count']} reviews  K-9: {analysis['k9_count']} reviews")

    # Preview mode is intentionally side-effect free inside the repository: it does not
    # write monthly outputs, redirects, history, index.md, or Notion. It is the safe way
    # to test a frozen month's YAML against a new layout.
    if preview_html:
        from datetime import date
        print("  Fetching K-9 Discourse forum data…")
        cached_k9 = resolve_k9_discourse(history, month_prefix, month_cap, year)
        preview_html.parent.mkdir(parents=True, exist_ok=True)
        preview_html.write_text(
            build_dashboard(
                config, analysis, month_cap, year, date.today().isoformat(),
                prev_entry.get("tbpro_ideas", {}) if prev_entry else {},
                cached_k9, history,
            )
        )
        print(f"✓ Safe HTML preview: {preview_html}")
        return

    # Save analysis JSON
    json_path = out_dir / f'{month}_analysis.json'
    json_path.write_text(json.dumps(analysis, indent=2))
    print(f"✓ Analysis JSON: {json_path}")

    from datetime import date
    today = date.today().isoformat()

    # Generate outputs
    md_path   = out_dir / f'{month}.md'
    html_path = out_dir / f'{month}.html'
    csv_path  = out_dir / f'{month}.csv'

    prev_idea_snapshot = prev_entry.get('tbpro_ideas', {}) if prev_entry else {}

    from featureos_snapshot import (
        capture_featureos_snapshot,
        diff_status_moves,
        prior_featureos_snapshot,
        resolve_status_moves,
    )
    print('  Fetching FeatureOS Thundermail idea statuses…')
    history, fos_ideas, fos_captured = capture_featureos_snapshot(BASE, month_prefix)
    prior_fos = prior_featureos_snapshot(history, month_prefix)
    has_prior_fos = bool(prior_fos)
    auto_status_moves = diff_status_moves(fos_ideas, prior_fos) if has_prior_fos and fos_ideas else []
    if fos_ideas:
        print(f'  FeatureOS: {len(fos_ideas)} ideas snapshotted ({fos_captured})')
        if has_prior_fos:
            print(f'  FeatureOS status diff vs prior month: {len(auto_status_moves)} move(s)')
        else:
            print('  FeatureOS: no prior snapshot — using YAML status_moves if present')
    else:
        print('  FeatureOS: snapshot skipped (fetch failed)')
    status_moves_block = resolve_status_moves(
        config.get('tbpro_ideas', {}), auto_status_moves, has_prior_fos
    )

    print("  Fetching Mozilla Connect Android ideas…")
    connect_android_ideas = fetch_connect_android_ideas()
    if connect_android_ideas:
        print(f"  Mozilla Connect Android: {len(connect_android_ideas)} ideas · top kudos: {connect_android_ideas[0]['kudos']} ({connect_android_ideas[0]['title'][:50]})")
    else:
        print("  Mozilla Connect Android: fetch failed (skipping)")

    month_num_str = config.get('month_num', MONTH_NUMS.get(month.lower(), '01'))
    print("  Fetching SUMO top contributors (desktop + android)…")
    sumo_contributors = {
        'desktop': fetch_sumo_contributors(year, month_num_str, 'desktop'),
        'android': fetch_sumo_contributors(year, month_num_str, 'android'),
    }
    if sumo_contributors['desktop']:
        print(f"  Desktop SUMO top contributor: {sumo_contributors['desktop'][0][0]} ({sumo_contributors['desktop'][0][1]} answers)")

    print("  Fetching K-9 Discourse forum data…")
    k9_discourse = resolve_k9_discourse(history, month_prefix, month_cap, year)

    new_md = build_report(config, analysis, month_cap, year, prev_idea_snapshot)
    # Preserve manually-edited narrative sections from an existing report
    if md_path.exists():
        new_md = _preserve_narrative(md_path.read_text(), new_md)
    md_path.write_text(new_md)
    print(f"✓ Report: {md_path}")

    html_path.write_text(build_dashboard(config, analysis, month_cap, year, today, prev_idea_snapshot, k9_discourse, history, connect_android_ideas, sumo_contributors, status_moves_block, config.get('tbpro_ideas', {}).get('quarterly_review')))
    print(f"✓ Dashboard: {html_path}")

    csv_rows = build_csv(config, analysis, month_cap, year)
    with open(csv_path, 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['month','year','section','category','metric','value_number','value_percent',
                    'mom_change_number','mom_change_percent','mom_direction','avg_rating',
                    'tb_count','k9_count','source','notes'])
        w.writerows(csv_rows)
    print(f"✓ CSV: {csv_path}")

    write_lisa_redirects(BASE, year, month, month_cap)

    # Append to history, then patch in k9_discourse data
    updated_history = append_to_history(BASE, month_prefix, month_cap, year, analysis, config)
    needs_history_write = False
    if k9_discourse:
        updated_history[month_prefix]['k9_discourse'] = {
            'total_topics':    k9_discourse['total_topics'],
            'solved_pct':      k9_discourse['solved_pct'],
            'unanswered_pct':  k9_discourse['unanswered_pct'],
            'themes':          {name: count for name, count in k9_discourse['top_themes']},
        }
        needs_history_write = True
    if connect_android_ideas:
        updated_history[month_prefix]['connect_android'] = {
            idea['url']: idea['kudos'] for idea in connect_android_ideas
        }
        needs_history_write = True
    if needs_history_write:
        path = BASE / 'data' / 'history.json'
        _write_history_json(path, updated_history)
    print(f"✓ History updated: data/history.json")

    # Push to Notion
    push_to_notion(config, analysis, month_cap, year)

    # Update index.md
    index_path = BASE / 'index.md'
    index = index_path.read_text()
    new_row = f"| {month_cap} | [{month_cap} {year}]({MONTHLY_REL}/{year}/{month}.md) | [Dashboard]({monthly_pages_url(year, f'{month}.html')}) | [CSV]({MONTHLY_REL}/{year}/{month}.csv) |"
    if month.lower() not in index:
        index = index.rstrip() + f"\n{new_row}\n"
        index_path.write_text(index)
        print(f"✓ index.md updated")
    else:
        print(f"  index.md already has {month_cap} entry — skipped")

    print(f"\nDone. Next steps:")
    print(f"  1. Fill in narrative sections in {md_path.name}")
    print(f"  2. Review dashboard: open {html_path}")
    print(f"  3. Commit and push")


if __name__ == '__main__':
    main()
