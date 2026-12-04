---
name: report
description: Build the monthly Thunderbird support report. Usage: /report <month> <year> (e.g. /report may 2026)
arguments: [month, year]
---

# Monthly Support Report — $month $year

Run the full report cycle for **$month $year**. Follow every step in order.

---

## Step 1 — Re-fetch all live data sources

Do NOT use YAML values from a prior session. Always fetch fresh.

**FeatureOS ideas** (board 17437):
```
featureos-cli posts list --query "sort=votes_count&order=desc&per_page=25&status=all" --json
```
Update both `new_this_month` and `top_alltime` in `data/$month_$year.yaml`.
- `new_this_month`: cross-reference with Lisa's FeatureOS board filtered by creation date for this month
- `top_alltime`: top 5 by votes_count from CLI output
- JSON key is `feature_requests`, not `posts`
- Ideas can be removed from the board between sessions — verify all entries still exist

**Quarterly ideas review** (when that month’s meeting has already happened — e.g. 23 Sep 2026
for September): write outcomes into `tbpro_ideas.quarterly_review` in `data/$month_$year.yaml`
**before** `generate.py`, using the same shape as `data/june_2026.yaml`. Do this in the same
cycle as numbers (do not wait for Lisa to publish). `generate.py` renders the block in the
Thundermail dashboard section. Also append the same moves under `status_moves_manual` so the
snapshot diff picks them up (June did both).

Shape (copy from June; every **discussed** idea, not only status changes — FeatureOS has no
attendance log, so next quarter’s exclusion list is this YAML):

```yaml
tbpro_ideas:
  quarterly_review:
    date: "2026-09-23"          # meeting date
    facilitator: "Lisa (LJ)"
    footnote: "Public quarterly review; needs discussed and statuses updated per How We Handle Ideas."
    moves:
      - date: "2026-09-23"
        status: "Exploring the Idea"   # FeatureOS status after the meeting
        title: "Idea title"
        votes: 121
        url: "https://ideas.tb.pro/p/slug"
        note: "quarterly review · from Open for discussion"  # public-facing; no internal Doc text
```

Include ideas that stayed *Open for discussion* if they were in the hour (status field = current
status; `note` should say they were discussed). Public status notes belong on FeatureOS and in
this short `note` — **not** a dump of Google Doc comments.

**Do not mix:** the Commenter-only Google Doc (async employee comments on **needs**) stays
internal, off GitHub, and is **not** copied into 📊 Support Monthly Reporting / the monthly
Notion row. That Notion DB still gets the usual monthly report paste; quarterly outcomes reach
it only as part of the generated September (or later quarter-month) report, not as a separate
Doc import.

**SUMO data** (Roland's reports):
- Desktop: `https://thunderbird.github.io/thunderbird-metrics-and-reports/html_reports/desktop/$year-$month_num-sumo-desktop-report.html`
- Android: `https://thunderbird.github.io/thunderbird-metrics-and-reports/html_reports/android/$year-$month_num-sumo-android-report.html`
- Fetch both pages and update `sumo:` section in the YAML

---

## Step 2 — Ensure current and previous Play Store CSVs are in place

Run `uv run scripts/fetch_reviews.py $month $year`. It fetches both the report month and
the preceding calendar month into `data/input/`; required stable and K-9 failures are fatal.
This must run even when the preceding month's report was skipped, because improved /
unchanged / decreased ratings are paired by Review Link against that preceding export.

Required files for **both months**:
- `reviews_net.thunderbird.android_YYYYMM.csv`
- `reviews_com.fsck.k9_YYYYMM.csv`
- Optional beta: `reviews_net.thunderbird.android.beta_YYYYMM.csv`

CSVs are UTF-16 encoded. Use all rows — no date filtering. The export is scoped by last activity date, not submit date.
`generate.py` performs the same check and automatically runs the fetcher if a required file
is missing. A fetch failure must stop generation; do not publish rating changes as unavailable.

---

## Step 3 — Confirm Zendesk metrics are in the YAML

These come from Lisa's MoM spreadsheet. If `overall_csat` is `null`, ask Lisa before proceeding.

Check for:
- `zendesk.overall_csat`, `donor_csat`, `tbpro_csat`
- `zendesk.total_tickets`, `donor_tickets`, `tbpro_tickets`
- `zendesk.replies_to_low_star` (Zendesk is authoritative — covers all 3 apps)
- `zendesk.tbpro_csat_note` if TB Pro sample is low
- CSAT basis is tickets **solved** in the month, per brand (see CLAUDE.md → *Zendesk CSAT*). Drop misdirected or off-brand tickets from every figure and label the result "corrected".

---

## Step 4 — Add Thundermail usage vs. support demand

Run:

```
uv run scripts/usage_support_load.py --month $month $year \
  --write-yaml data/$month_$year.yaml
```

This writes aggregate-only `thundermail_load` metrics: Zendesk unique
requesters and requester-eligible tickets, tickets per requester, unique
PostHog people by product surface, and contact rate.

Always label it **contact rate among PostHog-visible users**, never all
subscribers. `accounts.activity` is the broadest stable denominator; surface
populations overlap and are never summed; requester identities are never
joined across systems. Server-side Stalwart events make some mail-only use
visible. Webmail stays unavailable until stormbox has distinct telemetry.

If PostHog is unavailable, keep Zendesk KPIs and omit the contact-rate panel
rather than treating missing usage as zero.

---

## Step 5 — Run the generator

Before generation, put qualitative copy in `data/$month_$year.yaml`. The newsletter
generator refuses to publish a future month when required narrative fields are absent:

```yaml
methodology_notes:
  - "Source or comparison caveat."
zendesk:
  tbpro_csat_note: null  # or a short low-sample / product-policy note
narrative:
  dashboard_headline: "Short, specific newsletter headline."
  lede: |
    One headline sentence.
    - One scannable line with the numbers.
    - Another scannable line.
  masthead_highlights:
    - "One scannable monthly signal."
  donor_context: "Donor CSAT on N ratings (Good/Bad) plus a factual read. Ticket volume is never the CSAT denominator."
  asks: []  # optional; empty omits "What we are asking for"
  overlap_notes:
    intro: "How to compare the three Thunderbird for Android channels."
    rows:
      - signal: "Signal name"
        play_store: "review count/read"
        sumo_android: "question count/read"
        k9_forum: "topic count/read"
        read: "Interpretation; never sum channel counts."
    footnote: "Sample-size or source caveat."
  github_alignment:
    headline: "Feedback vs this month's GitHub work"
    assessment: "Overall alignment read."
    bullets: ["Specific gap or aligned work."]
  roland_desktop: "Desktop SUMO narrative from Roland's current reports."
  roland_android: "Android SUMO narrative, including low-volume caveats."
  receive_resolve_resound: |
    Monthly RRR copy.
```

```
uv run scripts/generate.py $month $year
```

This emits the approved August-style newsletter and auto-populates:
- Friction point quotes, devices, languages (from CSVs)
- K-9 Discourse forum data (fetched live)
- 3-month trends for friction points and SUMO metrics
- Android · TfA grouping, ESR, overlap, and GitHub work-vs-feedback sections
- Persistent month-scoped accordions and hash-aware filters
- History updated in `data/history.json`

For a side-effect-free HTML template test, including against frozen August:
```
uv run scripts/generate.py $month $year --preview-html /tmp/$month.html
```
Preview mode writes only the named path; it does not write reports, redirects, history,
`index.md`, or Notion. Normal August generation is blocked because its send copy is frozen.

---

## Step 5b — Post the month to Notion (do not wait for git push)

As soon as `generate.py` has written this month's markdown and numbers, update
**📊 Support Monthly Reporting** — do **not** wait for Lisa to publish, review, or
`git push`. GitHub Pages can lag; Notion is the working copy.

- Database: https://app.notion.com/p/mzthunderbird/3412df5d45ae80f7b05cf1924937f82d
- Page / database id: `3412df5d-45ae-80f7-b05c-f1924937f82d`
- Data source: `collection://3412df5d-45ae-80fd-a3f5-000b0bc3a2ba`
- Path: Notion MCP (`plugin-notion-workspace-notion`) only. **Never** put Notion
  tokens in this public repo. **Never** call Notion from `generate.py` or GitHub
  Actions unless credentials already exist there (they do not today).
- Never search/read/edit the Vault, Support Tasks, Support Milestones, or Support
  Epics. Work only on this named database.

**How:** fetch the database first. If a row titled `{Month} in Support ({year})`
already exists, update that row only. Otherwise create **one** row. Match prior
rows on this data source only.

Properties (CSAT as 0–1 decimals, same as Overall CSAT percent columns):
- `Name` — `{Month} in Support ({year})` (e.g. `August in Support (2026)`)
- `Posted Date` — today (date, not datetime)
- `Overall CSAT` — `zendesk.overall_csat` / 100
- `Donor CSAT` — `zendesk.donor_csat` / 100
- `Thundermail CSAT` — `zendesk.tbpro_csat` / 100
- `TfA Rating` / `K-9 Rating` — monthly Play Store averages from generate

Body: dashboard URL + GitHub `august.md`-style paste-ready markdown from
`reports/monthly/$year/$month.md`. Do not dump the HTML dashboard. No PII.

Preview mode (`--preview-html`) must **not** write Notion.

---

## Step 6 — Review qualitative output

Review the generated HTML and Markdown against the YAML. Fix qualitative copy in YAML and
regenerate; do not hand-tune generated HTML. Check the K-9 Discourse and Play Store analysis
for signals worth calling out in the lede, overlap notes, or K-9 churn watch.

Voice and structure (details in CLAUDE.md → *Report voice and the CX action statement*):
- Plain and human, the way Lisa talks. "Up 0.29", not "+0.29".
- Receive / Resolve / Resound each get the Support Vision line underneath. Play Store ratings go under Resolve.
- "What's new in this report" describes report features, not signals or a changelog.
- Say "satisfaction comments". Pull goodwill tickets from the "Good will gesture?" checkbox for Resound.
- Check for leftover placeholders ("[Key signal…]", "[Priority 1]…") in the generated Markdown before pasting anywhere.

---

## Step 7 — Verify dashboard

Open `reports/monthly/$year/$month.html` and check:
- All stat cards show values (no `—` where data should be)
- Thundermail note renders as small italic, not a heading
- Quarter label on rating trend is correct (Q1=Jan-Mar, Q2=Apr-Jun, etc.)
- K-9 Forum tab shows topics, resolved %, unanswered %, top themes with 3-month trends and NEW ↑ badges, top contributors
- Theme count that more than doubles vs. the start of the 3-month window renders in red
- SUMO tables show MoM deltas and 3-month trends
- Thundermail shows requesters, tickets/requester, and contact rate explicitly
  labeled “among PostHog-visible users”
- Product-surface counts are not summed; unavailable Webmail telemetry renders
  as unavailable, not zero
- If this month has `tbpro_ideas.quarterly_review`, Thundermail shows that block
  (discussed needs / status groups / public footnote) — never Google Doc comments

---

## Step 8 — Commit and push

Stage only report files — never the raw CSV exports:
```
GIT_COMMITTER_EMAIL="lisajill@users.noreply.github.com" GIT_COMMITTER_NAME="Moment" \
  git commit --author="Moment <lisajill@users.noreply.github.com>" \
  -m "Add $month $year support report" \
  data/$month_$year.yaml reports/monthly/$year/$month.md reports/monthly/$year/$month.html \
  reports/monthly/$year/$month.csv data/history.json index.md
git push
```

Verify live at: `https://thunderbird.github.io/thunderbird-support-reports/reports/monthly/$year/$month.html`

---

## Key links
- MoM spreadsheet: internal "Support Metrics MoM" Google Sheet (access-controlled; link kept out of this public repo)
- FeatureOS board: https://ideas.tb.pro
- Roland's reports: https://thunderbird.github.io/thunderbird-metrics-and-reports/
- K-9 Forum: https://forum.k9mail.app/c/support/5
- Published reports: https://thunderbird.github.io/thunderbird-support-reports/
