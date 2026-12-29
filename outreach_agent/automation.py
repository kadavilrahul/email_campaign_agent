from __future__ import annotations

from datetime import datetime, timedelta, timezone
import re
from typing import Any
from zoneinfo import ZoneInfo

from outreach_agent.config import resolve_path
from outreach_agent.db import Store
from outreach_agent.gmail import build_gmail_client


def _local_day_bounds(config: dict[str, Any], now: datetime) -> tuple[datetime, datetime]:
    settings = config.get("automation", {})
    zone = ZoneInfo(settings.get("timezone", "Asia/Kolkata"))
    local_now = now.astimezone(zone)
    local_start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    local_end = local_start + timedelta(days=1)
    return local_start.astimezone(timezone.utc), local_end.astimezone(timezone.utc)


def _email_config(config: dict[str, Any]) -> dict[str, str]:
    gmail = config.get("gmail", {})
    return {
        "credentials_path": str(resolve_path(gmail.get("credentials_path", "credentials.json"))),
        "token_path": str(resolve_path(gmail.get("token_path", "token.json"))),
        "expected_address": str(gmail.get("expected_address", "")).strip(),
    }


def send_queued(config: dict[str, Any], client: Any | None = None,
                now: datetime | None = None) -> dict[str, int | str]:
    """Send at most one queued Gmail draft and check prior sends for replies.

    A send error is marked uncertain instead of retried: the provider may have accepted the
    request before the connection failed, and automatic retry could send a duplicate.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone aware")
    db_path = resolve_path(config.get("database", "outreach-agent.sqlite3"))
    store = Store(db_path)
    result: dict[str, int | str] = {"sent": 0, "replies": 0, "blocked": 0, "uncertain": 0, "reason": ""}
    try:
        queued = store.queued_jobs(limit=1)
        awaiting = store.sent_jobs_waiting_for_reply_check()
        if not queued and not awaiting:
            result["reason"] = "nothing queued"
            return result
        if client is None:
            client = build_gmail_client(**_email_config(config))

        for job in awaiting:
            try:
                if client.reply_received_after(job["gmail_thread_id"], job["gmail_message_id"]):
                    store.mark_replied(job["id"], job["recipient"], now.isoformat(timespec="seconds"))
                    result["replies"] = int(result["replies"]) + 1
            except Exception:
                # Reply checks are best effort; a transient read failure must never send a follow-up.
                continue

        if not queued:
            return result
        local_day_start, local_day_end = _local_day_bounds(config, now)

        automation = config.get("automation", {})
        hard_limit = 5
        daily_limit = max(0, min(hard_limit, int(automation.get("daily_limit", 3))))
        if daily_limit == 0:
            result["reason"] = "automatic sending disabled by daily_limit=0"
            return result
        sent_today = store.sent_today_count(local_day_start.isoformat(), local_day_end.isoformat())
        if sent_today >= daily_limit:
            result["reason"] = "daily limit reached"
            return result

        job = queued[0]
        recipient = job["recipient"].strip().lower()
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", recipient):
            store.mark_blocked(job["id"], "Recipient address is invalid")
            result["blocked"] = 1
            result["reason"] = "recipient address is invalid"
            return result
        if store.recipient_is_suppressed(recipient):
            store.mark_blocked(job["id"], "Recipient is suppressed")
            result["blocked"] = 1
            result["reason"] = "recipient is suppressed"
            return result
        if store.recipient_has_other_active_outreach(recipient, job["id"]):
            store.mark_blocked(job["id"], "Another outreach to this recipient is active")
            result["blocked"] = 1
            result["reason"] = "duplicate recipient"
            return result
        try:
            recipients = client.draft_recipients(job["gmail_draft_id"])
        except Exception as exc:
            store.mark_blocked(job["id"], f"Could not verify Gmail draft recipients: {exc}")
            result["blocked"] = 1
            result["reason"] = "draft recipient check failed"
            return result
        if recipients != [recipient]:
            store.mark_blocked(job["id"], "Gmail draft To/Cc/Bcc must contain only the stored recipient")
            result["blocked"] = 1
            result["reason"] = "Gmail draft recipients changed after approval"
            return result
        if not store.begin_send(job["id"]):
            result["reason"] = "queue item changed before send"
            return result
        try:
            sent = client.send_draft(job["gmail_draft_id"])
        except Exception as exc:
            store.mark_uncertain(job["id"], str(exc))
            result["uncertain"] = 1
            result["reason"] = "Gmail send result is uncertain; check Gmail before any retry"
            return result
        store.mark_sent(job["id"], now.astimezone(timezone.utc).isoformat(timespec="seconds"),
                        sent.get("message_id", ""), sent.get("thread_id", ""))
        result["sent"] = 1
        return result
    finally:
        store.close()


def run_collection_and_send_tick(config: dict[str, Any], client: Any | None = None) -> dict[str, Any]:
    from outreach_agent.service import collect

    collection: dict[str, Any] = {}
    try:
        collection = collect(config)
    except Exception as exc:
        collection = {"error": str(exc)}
    sending = send_queued(config, client=client)
    return {"collection": collection, "sending": sending}


def send_all_contactable_jobs(config: dict[str, Any]) -> dict[str, int | str]:
    """Create and queue generated emails for every unsent job with a posting email,
    then send without a time-of-day restriction, within the configured daily cap.
    No review page is used.
    """
    from outreach_agent.gmail import save_gmail_draft

    db_path = resolve_path(config.get("database", "outreach-agent.sqlite3"))
    gmail_cfg = config.get("gmail", {})
    creds_path = resolve_path(gmail_cfg.get("credentials_path", "credentials.json"))
    token_path = resolve_path(gmail_cfg.get("token_path", "token.json"))
    resume_value = config.get("profile", {}).get("resume_path", "")
    resume_path = resolve_path(resume_value) if resume_value and gmail_cfg.get("attach_resume", True) else None
    result: dict[str, int | str] = {
        "prepared": 0, "sent": 0, "blocked": 0, "uncertain": 0,
        "remaining_queued": 0, "reason": "",
    }
    store = Store(db_path)
    seen: set[str] = set()
    try:
        candidates = [job for job in store.jobs(limit=1000) if job["send_state"] == "draft"]
        for job in candidates:
            recipient = job["recipient"].strip().lower()
            if not recipient or recipient in seen:
                continue
            seen.add(recipient)
            if store.recipient_is_suppressed(recipient):
                result["blocked"] = int(result["blocked"]) + 1
                continue
            if store.recipient_has_other_active_outreach(recipient, job["id"]):
                result["blocked"] = int(result["blocked"]) + 1
                continue
            try:
                draft_id = save_gmail_draft(
                    creds_path, token_path, recipient, job["subject"], job["body"],
                    job["gmail_draft_id"], resume_path, gmail_cfg.get("expected_address", ""),
                )
                store.set_gmail_draft_id(job["id"], draft_id)
                store.queue_job(job["id"])
                result["prepared"] = int(result["prepared"]) + 1
            except Exception as exc:
                result["blocked"] = int(result["blocked"]) + 1
                logging.exception("Could not prepare bulk outreach for job %s: %s", job["id"], exc)
    finally:
        store.close()

    store = Store(db_path)
    try:
        has_queued = bool(store.queued_jobs(limit=1))
    finally:
        store.close()
    if not result["prepared"] and not has_queued:
        result["reason"] = "no eligible unsent postings with email addresses"
        return result

    # Each call sends at most one email and enforces the configured daily cap.
    while True:
        tick = send_queued(config)
        result["sent"] = int(result["sent"]) + int(tick.get("sent", 0))
        result["blocked"] = int(result["blocked"]) + int(tick.get("blocked", 0))
        result["uncertain"] = int(result["uncertain"]) + int(tick.get("uncertain", 0))
        if int(tick.get("sent", 0)) != 1:
            result["reason"] = str(tick.get("reason", ""))
            break

    store = Store(db_path)
    try:
        result["remaining_queued"] = len(store.queued_jobs(limit=1000))
    finally:
        store.close()
    return result
