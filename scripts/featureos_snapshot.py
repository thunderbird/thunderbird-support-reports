"""
FeatureOS Thundermail idea status snapshots for month-over-month diffing.

Used by generate.py on each run. Can also backfill a month standalone:

  uv run scripts/featureos_snapshot.py 2026-06

Daily vote snapshot (history.json -> featureos_votes), no scheduler wired up:

  uv run scripts/featureos_snapshot.py --votes
"""
# /// script
# requires-python = ">=3.11"
# dependencies = []
# ///

import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

FEATUREOS_PAGE_QUERY = 'per_page=100&page={page}&status=all'
MAX_PAGES = 50  # safety cap; board 17437 is ~3 pages
PAGE_SLEEP_SECONDS = 0.7  # API limit: 100 requests/minute
IDEA_URL = 'https://ideas.tb.pro/p/{slug}'

DEFAULT_STATUS_CAVEAT = (
    'FeatureOS exposes created_at and updated_at only — no status-change audit log. '
    'Dates reflect last board activity or submission; vote/comment edits also bump updated_at. '
    'Automated moves compare monthly snapshots; append quarterly review entries via '
    'status_moves_manual in YAML.'
)


def prior_month_prefix(month_prefix):
    """Return YYYY-MM for the calendar month before month_prefix."""
    year, month = month_prefix.split('-')
    year, month = int(year), int(month)
    month -= 1
    if month == 0:
        month = 12
        year -= 1
    return f'{year}-{month:02d}'


def _fetch_page(page):
    """Fetch one page (100 posts) via featureos-cli; return the feature_requests list."""
    query = FEATUREOS_PAGE_QUERY.format(page=page)
    proc = subprocess.run(
        ['featureos-cli', 'posts', 'list', '--query', query, '--json'],
        capture_output=True,
        text=True,
        check=True,
    )
    raw = proc.stdout.strip()
    if raw.startswith('\r'):
        raw = raw.lstrip('\r\n')
    return json.loads(raw).get('feature_requests') or []


def fetch_featureos_ideas(fetch_page=None, sleep=time.sleep):
    """
    Fetch the full board 17437 via featureos-cli, paging until an empty page.

    Returns normalized idea dicts sorted by votes descending (client-side; the API
    ignores sort=votes_count), or None if the CLI is missing or any page fails —
    a partial board is never returned. fetch_page/sleep are injectable for tests.
    """
    fetch_page = fetch_page or _fetch_page
    posts = []
    seen = set()
    try:
        for page in range(1, MAX_PAGES + 1):
            batch = fetch_page(page)
            if not batch:
                break
            for post in batch:
                key = post.get('id') or post.get('slug')
                if key in seen:
                    continue
                seen.add(key)
                posts.append(post)
            sleep(PAGE_SLEEP_SECONDS)  # stay well under 100 requests/minute
        else:
            print(f'  FeatureOS: stopped at {MAX_PAGES} pages (safety cap)', file=sys.stderr)
            return None
    except FileNotFoundError:
        print('  FeatureOS: featureos-cli not found (skipping snapshot)', file=sys.stderr)
        return None
    except subprocess.CalledProcessError as exc:
        print(f'  FeatureOS: CLI failed — {exc.stderr or exc}', file=sys.stderr)
        return None
    except (json.JSONDecodeError, ValueError) as exc:
        print(f'  FeatureOS: bad CLI response — {exc}', file=sys.stderr)
        return None

    posts.sort(key=lambda p: p.get('votes_count') or 0, reverse=True)

    ideas = []
    for post in posts:
        slug = post.get('slug') or ''
        if not slug:
            continue
        custom = post.get('custom_status') or {}
        status = custom.get('title') if isinstance(custom, dict) else None
        ideas.append({
            'slug': slug,
            'title': post.get('title') or slug,
            'votes': int(post.get('votes_count') or 0),
            'status': status,
            'updated_at': post.get('updated_at') or '',
        })
    return ideas


def diff_status_moves(current, prior):
    """Compare two idea lists by slug; return move dicts for status changes."""
    prior_by_slug = {i['slug']: i for i in (prior or [])}
    moves = []
    for idea in current or []:
        slug = idea['slug']
        old = prior_by_slug.get(slug)
        if not old or old.get('status') == idea.get('status'):
            continue
        date = (idea.get('updated_at') or '')[:10]
        moves.append({
            'date': date,
            'status': idea.get('status') or '',
            'title': idea.get('title') or slug,
            'votes': idea.get('votes', 0),
            'url': IDEA_URL.format(slug=slug),
            'note': f'was {old.get("status") or "—"}',
        })
    moves.sort(key=lambda m: m.get('date', ''), reverse=True)
    return moves


def _move_key(move):
    return (move.get('url') or move.get('title'), move.get('status'), move.get('date'))


def _move_duplicate(candidate, existing):
    key = _move_key(candidate)
    return any(_move_key(m) == key for m in existing)


def resolve_status_moves(ideas_config, auto_moves, has_prior_snapshot):
    """
    Build the status_moves block for the dashboard.

    No prior snapshot (e.g. June baseline): keep YAML status_moves unchanged.
    With prior snapshot: auto diff + optional status_moves_manual from YAML.
    """
    yaml_block = ideas_config.get('status_moves') or {}
    manual_block = ideas_config.get('status_moves_manual') or {}

    if not has_prior_snapshot:
        if yaml_block.get('moves'):
            return yaml_block
        return None

    moves = list(auto_moves or [])
    for m in manual_block.get('moves', []):
        if not _move_duplicate(m, moves):
            moves.append(m)

    # Monthly status moves list only ideas that shipped or entered flight this month.
    moves = [m for m in moves if m.get('status') in ('Landed!', 'In flight')]

    if not moves:
        return None

    caveat = manual_block.get('caveat') or yaml_block.get('caveat') or DEFAULT_STATUS_CAVEAT
    moves.sort(key=lambda m: m.get('date', ''), reverse=True)
    return {'caveat': caveat, 'moves': moves}


def capture_featureos_snapshot(base, month_prefix, ideas=None, captured_at=None):
    """
    Fetch (if needed) and store ideas under history['featureos_status'][month_prefix].
    Returns (history, ideas, captured_at) or (history, None, None) on fetch failure.
    """
    path = Path(base) / 'data' / 'history.json'
    history = json.loads(path.read_text()) if path.exists() else {}

    if ideas is None:
        ideas = fetch_featureos_ideas()
    if ideas is None:
        return history, None, None

    ts = captured_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')
    block = history.setdefault('featureos_status', {})
    block[month_prefix] = {
        'captured_at': ts,
        'ideas': ideas,
    }
    _write_history(path, history)
    return history, ideas, ts


def build_vote_snapshot(ideas, captured_at):
    """One capture entry: every idea's {slug, votes, status, captured_at}, keyed by date."""
    return {
        'date': captured_at[:10],
        'captured_at': captured_at,
        'ideas': [
            {
                'slug': i['slug'],
                'votes': i['votes'],
                'status': i.get('status'),
                'captured_at': captured_at,
            }
            for i in ideas
        ],
    }


def capture_vote_snapshot(base, ideas=None, captured_at=None):
    """
    Record a dated vote snapshot under history['featureos_votes'] (list, one entry per
    capture date). A second capture on the same UTC date replaces the first.
    Reuses the full paged fetch. Returns (history, entry) or (history, None) on failure.
    """
    path = Path(base) / 'data' / 'history.json'
    history = json.loads(path.read_text()) if path.exists() else {}

    if ideas is None:
        ideas = fetch_featureos_ideas()
    if ideas is None:
        return history, None

    ts = captured_at or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')
    entry = build_vote_snapshot(ideas, ts)
    captures = [c for c in history.get('featureos_votes') or [] if c.get('date') != entry['date']]
    captures.append(entry)
    captures.sort(key=lambda c: c['date'])
    history['featureos_votes'] = captures
    _write_history(path, history)
    return history, entry


def prior_featureos_snapshot(history, month_prefix):
    """Return prior month's idea list from featureos_status, or None."""
    prior_key = prior_month_prefix(month_prefix)
    return (history.get('featureos_status') or {}).get(prior_key, {}).get('ideas')


def _write_history(path, history):
    month_keys = sorted(k for k in history if re.match(r'^\d{4}-\d{2}$', k))
    other_keys = sorted(k for k in history if k not in month_keys)
    ordered = {k: history[k] for k in month_keys + other_keys}
    path.write_text(json.dumps(ordered, indent=2) + '\n')


def main():
    base = Path(__file__).resolve().parent.parent
    if len(sys.argv) == 2 and sys.argv[1] == '--votes':
        _, entry = capture_vote_snapshot(base)
        if entry is None:
            sys.exit(1)
        print(f'✓ FeatureOS vote snapshot: {entry["date"]} — {len(entry["ideas"])} ideas at {entry["captured_at"]}')
        return

    if len(sys.argv) != 2 or not re.match(r'^\d{4}-\d{2}$', sys.argv[1]):
        sys.exit('Usage: uv run scripts/featureos_snapshot.py YYYY-MM | --votes')

    month_prefix = sys.argv[1]
    history, ideas, ts = capture_featureos_snapshot(base, month_prefix)
    if ideas is None:
        sys.exit(1)
    print(f'✓ FeatureOS snapshot: {month_prefix} — {len(ideas)} ideas at {ts}')


if __name__ == '__main__':
    main()
