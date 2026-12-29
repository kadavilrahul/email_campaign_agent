from __future__ import annotations

from html import escape
import re
from urllib.parse import urlparse

from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from outreach_agent.config import load_config, resolve_path
from outreach_agent.db import Store
from outreach_agent.gmail import save_gmail_draft
from outreach_agent.search import company_careers_search_url, recruiter_search_url
from outreach_agent.service import collect


def create_app() -> FastAPI:
    config = load_config()
    app = FastAPI(title="Simple Outreach Agent", docs_url=None, redoc_url=None)
    db_path = resolve_path(config.get("database", "outreach-agent.sqlite3"))
    style = """
    body{font:16px system-ui,sans-serif;max-width:980px;margin:36px auto;padding:0 18px;color:#18212b;background:#f6f7f8}
    h1,h2{line-height:1.2}.top,.card{background:white;border:1px solid #dfe3e8;border-radius:12px;padding:18px;margin:14px 0}
    .top{display:flex;justify-content:space-between;align-items:center;gap:12px}.card h2{margin:0 0 8px}
    .muted{color:#596579;font-size:.92em}.score{font-weight:700;color:#126447}.pill{display:inline-block;background:#edf2f7;border-radius:20px;padding:3px 9px;margin:2px}
    input,textarea{width:100%;box-sizing:border-box;padding:10px;border:1px solid #aeb8c5;border-radius:7px;margin:5px 0 12px;font:inherit}
    textarea{min-height:220px}button,.button{background:#152b45;color:white;padding:10px 15px;border:0;border-radius:7px;font:inherit;text-decoration:none;cursor:pointer}
    a{color:#195a91}label{font-weight:600}.error{color:#9e2727}.success{color:#126447}
    """

    @app.middleware("http")
    async def protect_local_actions(request, call_next):
        if request.method == "POST":
            origin = request.headers.get("origin")
            if origin:
                parsed = urlparse(origin)
                same_origin = (parsed.hostname == request.url.hostname and
                               parsed.port == request.url.port and
                               parsed.scheme == request.url.scheme)
                if not same_origin:
                    return Response("Cross-origin form submission rejected", status_code=403)
        return await call_next(request)

    def page(content: str) -> HTMLResponse:
        return HTMLResponse(f"<!doctype html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'><title>Simple Outreach Agent</title><style>{style}</style></head><body>{content}</body></html>")

    @app.get("/", response_class=HTMLResponse)
    def index():
        store = Store(db_path)
        try:
            jobs = store.jobs()
            run = store.latest_run()
        finally:
            store.close()
        latest = "No collection run yet. Use Collect jobs to fetch current listings."
        if run:
            latest = f"Last run: {escape(run['finished_at'])} · {run['fetched']} fetched · {run['inserted']} new"
            if run["error"]:
                latest += f" · <span class='error'>{escape(run['error'])}</span>"
        cards = []
        for job in jobs:
            terms = " ".join(f"<span class='pill'>{escape(t.strip())}</span>" for t in (job["matched_terms"] or "").split(",") if t.strip())
            recipient = (f"Contact email: {job['recipient']}" if job["recipient"]
                         else "No email in post · add a researched contact before creating a Gmail draft")
            state = job["send_state"].replace("_", " ").title()
            cards.append(
                f"<section class='card'><h2><a href='/jobs/{job['id']}'>{escape(job['title'])}</a></h2>"
                f"<div><b>{escape(job['company'])}</b> · {escape(job['location'] or 'Remote')} · "
                f"<span class='score'>Fit {job['score']}/100</span></div><p>{terms or '<span class=muted>No configured terms matched</span>'}</p>"
                f"<p class='muted'>{escape(recipient)} · {escape(job['source'])} · Email state: {escape(state)}</p>"
                f"<p><a href='{escape(job['url'], quote=True)}' target='_blank' rel='noopener'>Open job post</a> · "
                f"<a href='/jobs/{job['id']}'>Review draft</a></p></section>"
            )
        automation = config.get("automation", {})
        daily_cap = max(0, min(5, int(automation.get("daily_limit", 3))))
        body = ("<header class='top'><div><h1>Job leads</h1><div class='muted'>Collected from job feeds and DuckDuckGo career search · menu option 2 sends without per-message review.</div></div>"
                "<form method='post' action='/collect'><button>Collect jobs</button></form></header>"
                f"<p class='muted'>Auto-send cap: {daily_cap} per local day · no time-of-day restriction · "
                f"<a href='/suppressions'>Suppression list</a></p>"
                f"<p class='muted'>{latest}</p>" + ("".join(cards) if cards else "<section class='card'>No leads yet. Collect jobs to begin.</section>"))
        return page(body)

    @app.post("/collect")
    def collect_now():
        try:
            collect(config)
        except Exception:
            # The collection result and error are recorded in the local run log.
            pass
        return RedirectResponse("/", status_code=303)

    @app.get("/jobs/{job_id}", response_class=HTMLResponse)
    def edit_job(job_id: int):
        store = Store(db_path)
        try:
            job = store.job(job_id)
        finally:
            store.close()
        if not job:
            return page("<p>Lead not found. <a href='/'>Back to leads</a></p>")
        contact_search_url = escape(recruiter_search_url(job["company"], job["title"]), quote=True)
        careers_search_url = escape(company_careers_search_url(job["company"], job["title"]), quote=True)
        saved = f"<p class='muted'>Gmail draft ID: {escape(job['gmail_draft_id'])}</p>" if job["gmail_draft_id"] else ""
        state = job["send_state"]
        if state == "queued":
            queue_status = "<p class='success'>Approved and queued. The sender will send this draft within the daily cap. Do not send it manually.</p>"
        elif state == "sent":
            queue_status = f"<p class='success'>Sent automatically at {escape(job['sent_at'])}.</p>"
        elif state == "replied":
            queue_status = f"<p class='success'>Reply detected at {escape(job['reply_received_at'])}; this address was suppressed from further automation.</p>"
        elif state == "uncertain":
            queue_status = f"<p class='error'>Send status needs manual review. Check Gmail before taking action. {escape(job['send_error'])}</p>"
        elif job["send_error"]:
            queue_status = f"<p class='error'>{escape(job['send_error'])}</p>"
        else:
            queue_status = ""
        queue_button = ""
        if job["gmail_draft_id"] and state in ("draft", "blocked"):
            queue_button = (
                f"<form method='post' action='/jobs/{job_id}/queue'><button>Approve and queue for automatic send</button></form>"
                "<p class='muted'>Queue only after reviewing the recipient, subject, body, and attachment in your Gmail draft.</p>"
            )
        gmail_cfg = config.get("gmail", {})
        attach_checked = " checked" if gmail_cfg.get("attach_resume", True) else ""
        body = (
            f"<p><a href='/'>← Back to leads</a></p><section class='card'><h1>{escape(job['title'])}</h1>"
            f"<p><b>{escape(job['company'])}</b> · {escape(job['location'])} · Fit {job['score']}/100 · State: {escape(state.title())}</p>"
            f"<p><a href='{escape(job['url'], quote=True)}' target='_blank' rel='noopener'>Open job posting</a> · "
            f"<a href='{careers_search_url}' target='_blank' rel='noopener'>Search DuckDuckGo for company careers</a> · "
            f"<a href='{contact_search_url}' target='_blank' rel='noopener'>Search for recruiter contact</a></p>{saved}"
            f"{queue_status}"
            f"<form method='post' action='/jobs/{job_id}/draft'>"
            f"<label>Recipient email (from the post or your own research)</label><input type='email' name='recipient' value='{escape(job['recipient'], quote=True)}'>"
            f"<label>Subject</label><input name='subject' value='{escape(job['subject'], quote=True)}' required>"
            f"<label>Message</label><textarea name='body' required>{escape(job['body'])}</textarea>"
            f"<label><input style='width:auto' type='checkbox' name='attach_resume' value='true'{attach_checked}> Attach configured resume</label><br><br>"
            "<button>Create or update Gmail draft</button></form>"
            "<p class='muted'>Saving or updating a draft does not send it.</p></section>" + queue_button
        )
        return page(body)

    @app.post("/jobs/{job_id}/queue", response_class=HTMLResponse)
    def queue_job(job_id: int):
        store = Store(db_path)
        try:
            store.queue_job(job_id)
        except ValueError as exc:
            return page(f"<section class='card'><p class='error'>{escape(str(exc))}</p><p><a href='/jobs/{job_id}'>Return to lead</a></p></section>")
        finally:
            store.close()
        return RedirectResponse(f"/jobs/{job_id}", status_code=303)

    @app.get("/suppressions", response_class=HTMLResponse)
    def suppression_page():
        store = Store(db_path)
        try:
            rows = store.suppressions()
        finally:
            store.close()
        items = []
        for row in rows:
            items.append(
                f"<li>{escape(row['email'])} · {escape(row['reason'])} "
                f"<form style='display:inline' method='post' action='/suppressions/remove'>"
                f"<input type='hidden' name='email' value='{escape(row['email'], quote=True)}'>"
                "<button class='quiet'>Remove</button></form></li>"
            )
        return page(
            "<p><a href='/'>← Back to leads</a></p><section class='card'><h1>Suppression list</h1>"
            "<p class='muted'>Addresses here cannot be queued or auto-sent. Replies are added automatically.</p>"
            "<form method='post' action='/suppressions/add'><label>Email address</label><input type='email' name='email' required>"
            "<label>Reason</label><input name='reason' value='manual opt-out'><button>Add suppression</button></form>"
            f"<ul>{''.join(items) or '<li>No suppressed addresses.</li>'}</ul></section>"
        )

    @app.post("/suppressions/add", response_class=HTMLResponse)
    def add_suppression(email: str = Form(...), reason: str = Form("manual opt-out")):
        normalized = email.strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", normalized):
            return page("<p class='error'>Enter a valid email address.</p><p><a href='/suppressions'>Back</a></p>")
        store = Store(db_path)
        try:
            store.add_suppression(normalized, reason)
        finally:
            store.close()
        return RedirectResponse("/suppressions", status_code=303)

    @app.post("/suppressions/remove")
    def remove_suppression(email: str = Form(...)):
        store = Store(db_path)
        try:
            store.remove_suppression(email)
        finally:
            store.close()
        return RedirectResponse("/suppressions", status_code=303)

    @app.post("/jobs/{job_id}/draft", response_class=HTMLResponse)
    def create_draft(job_id: int, recipient: str = Form(""), subject: str = Form(...),
                     body: str = Form(...), attach_resume: bool = Form(False)):
        store = Store(db_path)
        try:
            job = store.job(job_id)
            if not job:
                return page("<p>Lead not found. <a href='/'>Back to leads</a></p>")
            if recipient.strip() and store.recipient_has_other_gmail_draft(recipient, job_id):
                return page(
                    "<section class='card'><p class='error'>Outreach Agent previously created a Gmail draft for this email address on another lead. "
                    "Draft status is not synced, so review that lead before creating another. "
                    f"<a href='/jobs/{job_id}'>Return to this lead</a></p></section>"
                )
            store.save_draft(job_id, recipient, subject, body)
            gmail_cfg = config.get("gmail", {})
            credentials_path = resolve_path(gmail_cfg.get("credentials_path", "credentials.json"))
            token_path = resolve_path(gmail_cfg.get("token_path", "token.json"))
            resume_path = config.get("profile", {}).get("resume_path", "")
            attachment_path = resolve_path(resume_path) if attach_resume and resume_path else None
            try:
                draft_id = save_gmail_draft(credentials_path, token_path, recipient, subject, body,
                                            job["gmail_draft_id"], attachment_path,
                                            gmail_cfg.get("expected_address", ""))
                store.set_gmail_draft_id(job_id, draft_id)
            except Exception as exc:
                return page(f"<p class='error'>Could not create Gmail draft: {escape(str(exc))}</p><p><a href='/jobs/{job_id}'>Return to draft</a></p>")
        finally:
            store.close()
        return page(f"<section class='card'><p class='success'>Gmail draft created or updated. Nothing was sent.</p><p><a href='/'>Back to leads</a></p></section>")

    return app
