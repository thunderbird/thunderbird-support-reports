# November 2026 — Monthly Support Report

> **[→ View dashboard](https://thunderbird.github.io/thunderbird-support-reports/reports/monthly/2026/november.html)**

Overall CSAT 94.9% adjusted (raw 93.4%, down 0.7 pts).

- Donor CSAT 76.9% on 13 ratings. That's a small sample. Donor tickets rose to 650 (+55.9%) during appeals season.
- Thundermail CSAT 100% adjusted (raw 97.9%, down 2.1 pts) on 46 ratings. Thundermail tickets rose to 508 (+20.7%), and the contact rate held at 6.2%.
- Push and notification sync is still the top Play Store complaint (25 negative mentions). Thunderbird for Android averaged 3.90★, down from 4.07★.

---
## Support Metrics
- **Overall CSAT (adjusted):** 94.9% (raw 93.4%), -0.7 pts MoM on raw ↓
- **CSAT — Donor Support:** 76.9% (+0.4 pts MoM) ↑*
- **CSAT — Thundermail (adjusted):** 100% (raw 97.9%)*
- **Volume:** 1315 tickets (+32.7% MoM) — Donor Support 650, Thundermail 508, App Store Reviews 157
- **Thundermail contact rate:** 426 unique requesters / 6891 PostHog-visible users = 6.2% · 1.13 requester-eligible tickets per requester. *Unique people (`uniq(person_id)`), never event totals; not an all-subscriber rate.*

*Donor CSAT based on 13 ratings (10 Good, 3 Bad; 9.8% response rate); low sample.*

### Donor appeal roundup
*Top 3 reasons by share of the 650 donor-brand tickets that came in during November. Reasons come from the donor reason tags agents set in Zendesk. 589 tickets (90.6%) carry a reason tag, 61 (9.4%) have none, and no ticket has more than one.*
1. **Help with the Thunderbird app:** 20.9% (136 tickets) — One in five donor tickets is a tech support question about the app, not about giving.
2. **How to give:** 9.8% (64 tickets) — General questions about ways to donate. A clear info gap during appeals season.
3. **Giving by bank transfer:** 8.8% (57 tickets) — People who want to pay by bank transfer. Close behind ways to give.

*Adjusted: two tickets not about Thundermail are excluded (one Good, one Bad). Raw: 97.9% (47 Good, 1 Bad). Adjusted: 100% (46 Good, 0 Bad). Month-over-month change uses the raw figure. 32.9% response rate.*

---
## Community Support

### Desktop Forum
- **Overall solved rate:** 61% (+4 pts MoM) · 825 questions · Highlight: since November 3, Quad9 DNS returns SERVFAIL for mail.twc.com. Thunderbird Desktop users on Quad9 can't reach their Spectrum email. Cloudflare and Google resolve it fine. Quad9 has about 100 million users, so this one is big. Roland has opened [issue 102](https://github.com/thunderbird/thunderbird-metrics-and-reports/issues/102) on whether to send Quad9 support a note. 825 questions, down 229 from October. Solved rate 61% (up 4.0 pts). Ignored 20% (flat). Trusted contributors 42% (up 7.0 pts).
- 825 questions, down 229 from October. Solved rate 61% (up 4.0 pts). Ignored 20% (flat). Trusted contributors 42% (up 7.0 pts).

### Android Forum
- **Overall solved rate:** 65% (+0 pts MoM) · 49 questions · Highlight: Thunderbird for Android should consider supporting Microsoft Graph soon, as Desktop does. That would mean fewer Microsoft email questions. Outlook.com sending is the most severe cluster. Microsoft is turning off basic password sign-in, so affected accounts can't send (2 questions, severity 5 of 5). Low volume: 49 questions, down 13. Solved rate 65% (flat). Ignored 22% (up 4.0 pts). At this size, one thread moves the rate by about 2 points, so treat the trend as a rough signal.

---
## Android Reviews
- **Engagement:** 157 incoming Play Store review tickets (up from 153 in October)
- **Impact:** 1 improved · 6 unchanged · 3 decreased *(of 10 reviews active in both months — see footnote)*. Average monthly rating — TB 3.90★ (-0.17 from October ↓) · K-9 3.87★ (+0.29 from October ↑) · Combined 3.89★ *(simple weighted mean: each review counts once regardless of app)*
- **Volume:** 494 total reviews — TB 442 (402 stable + 40 beta), K-9 52. 31 languages.

### Top 3 Friction Points
*Sourced from 494 Play Store reviews (TB + Beta + K-9, same codebase). Analyzed with AI.*

**1. Push / Notification Sync**
- 40 mentions · 25 negative · avg rating 2.95★ · **TB:** 36 reviews, **K-9:** 4 reviews
- Reports delayed or missing notifications; sync often requires manual refresh.
- Devices: m3q (2), OnePlus 11 (2), garnet (2) · Languages: English, German, Dutch
- 3-month trend: 25 → 17 → 25 negative mentions 🔴 Accelerating

**2. Calendar Missing**
- 10 mentions · 8 negative · avg rating 2.60★ · **TB:** 10 reviews, **K-9:** 0 reviews
- Reports delayed or missing notifications; sync often requires manual refresh.
- Devices: miami (1), gta4xlswifi (1), dm3q (1) · Languages: German, English, Portuguese
- 3-month trend: 3 → 2 → 8 negative mentions 🔴 Accelerating

**3. Spam Filter Absent**
- 8 mentions · 5 negative · avg rating 3.00★ · **TB:** 8 reviews, **K-9:** 0 reviews
- Reports no way to mark mail as spam or junk.
- Devices: bangkk (1), emerald (1), LGR (1) · Languages: Polish, Spanish, German
- 3-month trend: 7 → 5 → 5 negative mentions ➡️ Stable

### Meeting Our ⭐⭐⭐⭐+ Goal: What We Need to Do
- [Priority 1]: [stat] · [trend] · [why it matters]
- [Priority 2]: [stat] · [trend] · [why it matters]
- [Priority 3]: [stat] · [trend] · [why it matters]

---

---
## Data Access
Dashboard: [november.html](https://thunderbird.github.io/thunderbird-support-reports/reports/monthly/2026/november.html)
Raw data (CSV): [november.csv](https://github.com/thunderbird/thunderbird-support-reports/blob/main/reports/monthly/2026/november.csv)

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

**Internal users** — we cannot omit staff the way the PostHog UI does. This project has 0 people with an email property and those events have no usable `$host`, so unique-people counts include staff.
