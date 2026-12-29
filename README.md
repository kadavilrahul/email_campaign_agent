# Simple Outreach Agent

A local job outreach assistant: collect email-bearing job listings from remote feeds and company career pages, rank them against a profile, and send generated outreach through Gmail.

## Setup

Requires Python 3.11+.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

The first command creates `settings.json` from `settings.example.json`. If the configured DOCX resume has a recognizable name in its first table cell, that name is prefilled locally. Edit your role targets, skills, locations, Gmail account, and resume path before collecting. Personal settings and Gmail credentials are ignored by Git.

## Collect and review

```bash
outreach-agent collect
outreach-agent web
```

The web page is an optional path for editing an individual message and approving a Gmail draft. Menu option 2 sends generated messages to all eligible, unsent postings without per-message review.

The interactive menu also has **View data stored in SQLite** and **Delete all local listings and search result TXT files**. Viewing prints table counts, saved listings and draft contents, recent collection runs, and suppressed addresses. Deletion requires typing `DELETE`; it removes job records and attached local drafts from SQLite and generated `search-results-*.txt` snapshots. It keeps run history and suppression records and does not delete anything from Gmail.

Collection combines Remotive, Jobicy, and a broad DuckDuckGo query for company career and applicant-tracking pages. Jobicy is queried for APAC and worldwide-eligible engineering jobs; its current location taxonomy exposes APAC, not a separate India slug. DuckDuckGo searches broadly from profile roles/skills rather than a preselected employer list. For up to 10 search results per run, the collector also checks the public career page for a listed email address. The timestamped report includes every listing returned in that run, with its source and whether an email was found. Only email-bearing listings are saved as outreach leads; duplicate URLs and matching employer/title/location records collapse to one lead.

DuckDuckGo is queried through its HTML search page using separate role/location queries because its Instant Answer API does not provide general ranked web results. The HTML page is a browser interface rather than a stable search API, so markup or access changes can cause that source to return no listings; the report records those source errors and the other sources continue. [DuckDuckGo non-JavaScript search](https://duckduckgo.com/duckduckgo-help-pages/features/non-javascript) · [DuckDuckGo Instant Answers](https://duckduckgo.com/duckduckgo-help-pages/features/instant-answers-and-other-features)

The Jobicy public feed returns recent listings and supports geography, industry, and keyword filtering without a key. Jobicy listings are credited by source in the app. [Jobicy API documentation](https://jobicy.com/jobs-rss-feed)

## Daily collection

Keep this process running on a machine that stays online. It collects immediately and every 24 hours, checks the queue every 15 minutes, and sends at most one queued email per check, within the daily cap:

```bash
outreach-agent daily
```

Sending has no hour-of-day or weekday restriction. The default cap is 3 emails per local day (hard cap 5), based on the configured timezone in `settings.json`.

## Run from the terminal or cron

`run.sh` runs one command from this project directory, including when cron starts elsewhere. It uses `.venv/bin/python` when present, otherwise `python3`. Each collection writes a timestamped `.txt` report of the listings fetched during that run under `search-results/`:

```bash
./run.sh collect   # fetch and rank jobs once
./run.sh list      # show collected listings in the terminal
./run.sh send      # send all eligible unsent posting emails without per-email review
./run.sh send-all  # send generated messages to all unique, unsent posting email addresses
./run.sh daily     # continuous scheduler; use this for a service, not cron
./run.sh web       # start the local review page
```

For cron, schedule collection once a day and check unsent posting emails every 15 minutes. The daily cap is enforced regardless of when cron invokes it. Example (edit the paths for your checkout; cron logs go to `run.log`):

```cron
45 8 * * * /path/to/email_campaign_agent/run.sh collect >> /path/to/email_campaign_agent/run.log 2>&1
*/15 * * * * /path/to/email_campaign_agent/run.sh send >> /path/to/email_campaign_agent/run.log 2>&1
```

Install the project dependencies before scheduling (`python3 -m venv .venv && .venv/bin/pip install -e .`). The first `run.sh` command creates `settings.json` if needed; review that file before using `send`. The first Gmail OAuth authorization needs an interactive session. It can happen when creating a web draft or running menu option 2; after authorization, the app uses the saved `token.json`.

## Gmail setup

1. Create a Google Cloud OAuth client of type **Desktop app** and enable the Gmail API.
2. Save its client JSON as `credentials.json` in this directory (or change `gmail.credentials_path` in `settings.json`).
3. Set `gmail.expected_address` in `settings.json` to the Gmail account the app should use. This prevents the app from using a different signed-in Google account.
4. Create a draft from the review page. The first run opens Google authorization and saves a local `token.json`.

The app requests `gmail.compose` to create, update, and send drafts, plus `gmail.readonly` to check for replies. It checks the authenticated account against `gmail.expected_address`. Replies stop further outreach to that address and add it to the suppression list. You can also add opt-outs manually in the local UI. Before a queued draft is sent, the app checks that Gmail's To/Cc/Bcc recipients still match the approved address.

The lead detail page also provides a DuckDuckGo link for searching a specific employer's career site or recruiter contact. Automated DuckDuckGo discovery is a separate broad query over career/ATS pages and is intentionally low-volume.

Menu option 2 and `send`/`send-all` generate and send messages to all eligible, unsent posting email addresses without per-message review. They use the generated job-specific text and attach the configured resume when `gmail.attach_resume` is true. The daily cap, duplicate checks, suppression checks, reply checks, and ambiguous-send handling still apply. The web page remains available for individually editing and approving a draft. If Gmail returns an ambiguous send error, the message becomes **uncertain** and is not retried automatically; check Gmail before taking action. Do not manually send a draft after it has been queued.

## Data

Jobs, local drafts, send state, suppressions, and run logs are stored in `outreach-agent.sqlite3`. Delete that file to remove the local database. Resume data stays local unless you leave **Attach configured resume** checked when creating a Gmail draft; then the resume file is attached to that draft in your Gmail account.
