from __future__ import annotations

import sqlite3
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse, urlunparse


def _norm_text(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (value or "").lower()))


def _norm_company(value: str) -> str:
    suffixes = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "company", "co", "pvt"}
    parts = _norm_text(value).split()
    while parts and parts[-1] in suffixes:
        parts.pop()
    return " ".join(parts)


def _canonical_url(value: str) -> str:
    parsed = urlparse((value or "").strip())
    if not parsed.scheme or not parsed.netloc:
        return (value or "").strip().lower().rstrip("/")
    netloc = parsed.netloc.lower().removeprefix("www.")
    return urlunparse((parsed.scheme.lower(), netloc, parsed.path.rstrip("/").lower(), "", "", ""))


def _locations_compatible(left: str, right: str) -> bool:
    a, b = _norm_text(left), _norm_text(right)
    if a == b or not a or not b:
        return True
    if a in b or b in a:
        return True
    flexible = ("remote", "worldwide", "anywhere", "apac", "india remote eligibility to verify")
    return any(term in a or term in b for term in flexible)


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    published_at TEXT NOT NULL DEFAULT '',
    contact_email TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL DEFAULT 0,
    matched_terms TEXT NOT NULL DEFAULT '',
    collected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    gmail_draft_id TEXT NOT NULL DEFAULT '',
    send_state TEXT NOT NULL DEFAULT 'draft',
    queued_at TEXT NOT NULL DEFAULT '',
    sent_at TEXT NOT NULL DEFAULT '',
    gmail_message_id TEXT NOT NULL DEFAULT '',
    gmail_thread_id TEXT NOT NULL DEFAULT '',
    reply_received_at TEXT NOT NULL DEFAULT '',
    send_error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS drafts (
    job_id INTEGER PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    recipient TEXT NOT NULL DEFAULT '',
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    fetched INTEGER NOT NULL DEFAULT 0,
    inserted INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS suppressions (
    email TEXT PRIMARY KEY COLLATE NOCASE,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""

JOB_MIGRATIONS = {
    "send_state": "TEXT NOT NULL DEFAULT 'draft'",
    "queued_at": "TEXT NOT NULL DEFAULT ''",
    "sent_at": "TEXT NOT NULL DEFAULT ''",
    "gmail_message_id": "TEXT NOT NULL DEFAULT ''",
    "gmail_thread_id": "TEXT NOT NULL DEFAULT ''",
    "reply_received_at": "TEXT NOT NULL DEFAULT ''",
    "send_error": "TEXT NOT NULL DEFAULT ''",
}


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        present = {row["name"] for row in self.db.execute("PRAGMA table_info(jobs)")}
        for column, declaration in JOB_MIGRATIONS.items():
            if column not in present:
                self.db.execute(f"ALTER TABLE jobs ADD COLUMN {column} {declaration}")
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def add_job(self, job: dict[str, Any]) -> tuple[int, bool]:
        # Collapse cross-source copies by canonical link or matching employer/role/location.
        incoming_url = _canonical_url(job.get("url", ""))
        incoming_company = _norm_company(job.get("company", ""))
        incoming_title = _norm_text(job.get("title", ""))
        duplicate = None
        for existing in self.db.execute("SELECT id, source_id, url, title, company, location FROM jobs"):
            same_url = incoming_url and incoming_url == _canonical_url(existing["url"])
            same_role = (
                incoming_company and incoming_title
                and incoming_company == _norm_company(existing["company"])
                and incoming_title == _norm_text(existing["title"])
                and _locations_compatible(job.get("location", ""), existing["location"])
            )
            if same_url or same_role:
                duplicate = existing
                break
        if duplicate and duplicate["source_id"] != job["source_id"]:
            existing_job = self.job(int(duplicate["id"]))
            contact_email = (job.get("contact_email", "") or "").strip()
            if existing_job and not existing_job["recipient"] and contact_email:
                self.db.execute("UPDATE jobs SET contact_email=? WHERE id=?", (contact_email, duplicate["id"]))
                self.db.execute("UPDATE drafts SET recipient=? WHERE job_id=?", (contact_email, duplicate["id"]))
                self.db.commit()
            return int(duplicate["id"]), False

        cur = self.db.execute(
            """INSERT OR IGNORE INTO jobs
               (source_id, source, title, company, location, url, description,
                published_at, contact_email, score, matched_terms)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (job["source_id"], job["source"], job["title"], job["company"],
             job["location"], job["url"], job["description"], job["published_at"],
             job["contact_email"], job["score"], ", ".join(job["matched_terms"])),
        )
        if cur.rowcount:
            job_id = int(cur.lastrowid)
            self.db.execute(
                "INSERT INTO drafts(job_id, recipient, subject, body) VALUES (?, ?, ?, ?)",
                (job_id, job["contact_email"], job["subject"], job["body"]),
            )
            self.db.commit()
            return job_id, True
        self.db.execute(
            """UPDATE jobs SET source=?, title=?, company=?, location=?, url=?, description=?,
               published_at=?, contact_email=CASE WHEN contact_email='' THEN ? ELSE contact_email END,
               score=?, matched_terms=? WHERE source_id=?""",
            (job["source"], job["title"], job["company"], job["location"], job["url"],
             job["description"], job["published_at"], job["contact_email"], job["score"],
             ", ".join(job["matched_terms"]), job["source_id"]),
        )
        self.db.commit()
        row = self.db.execute("SELECT id FROM jobs WHERE source_id=?", (job["source_id"],)).fetchone()
        return int(row["id"]), False

    def jobs(self, limit: int = 100) -> list[sqlite3.Row]:
        return list(self.db.execute(
            "SELECT j.*, d.recipient, d.subject, d.body, d.updated_at AS draft_updated_at "
            "FROM jobs j JOIN drafts d ON d.job_id=j.id "
            "WHERE trim(d.recipient)<>'' ORDER BY j.score DESC, j.collected_at DESC LIMIT ?",
            (limit,),
        ))

    def job(self, job_id: int) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT j.*, d.recipient, d.subject, d.body FROM jobs j "
            "JOIN drafts d ON d.job_id=j.id WHERE j.id=?", (job_id,),
        ).fetchone()

    def save_draft(self, job_id: int, recipient: str, subject: str, body: str) -> None:
        row = self.db.execute("SELECT send_state FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not row:
            raise ValueError("Lead not found")
        if row["send_state"] in ("sending", "sent", "replied", "uncertain"):
            raise ValueError("This lead is already sending, sent, replied to, or needs manual send-status review")
        self.db.execute("UPDATE jobs SET contact_email=?, send_state='draft', queued_at='' WHERE id=?",
                        (recipient.strip(), job_id))
        self.db.execute(
            "UPDATE drafts SET recipient=?, subject=?, body=?, updated_at=CURRENT_TIMESTAMP WHERE job_id=?",
            (recipient.strip(), subject.strip(), body.strip(), job_id),
        )
        self.db.commit()

    def set_gmail_draft_id(self, job_id: int, draft_id: str) -> None:
        self.db.execute("UPDATE jobs SET gmail_draft_id=? WHERE id=?", (draft_id, job_id))
        self.db.commit()

    def recipient_has_other_gmail_draft(self, recipient: str, job_id: int) -> bool:
        row = self.db.execute(
            """SELECT 1 FROM jobs WHERE lower(contact_email)=lower(?) AND gmail_draft_id<>'' AND id<>?
               AND send_state IN ('draft','blocked','queued','sending','uncertain') LIMIT 1""",
            (recipient.strip(), job_id),
        ).fetchone()
        return row is not None

    def recipient_is_suppressed(self, recipient: str) -> bool:
        return self.db.execute("SELECT 1 FROM suppressions WHERE email=?", (recipient.strip(),)).fetchone() is not None

    def queue_job(self, job_id: int) -> None:
        job = self.job(job_id)
        if not job:
            raise ValueError("Lead not found")
        if not job["gmail_draft_id"]:
            raise ValueError("Create a Gmail draft before queueing this email")
        recipient = job["recipient"].strip().lower()
        if not recipient:
            raise ValueError("Add a recipient address before queueing this email")
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", recipient):
            raise ValueError("Enter a valid recipient email address before queueing this email")
        if self.recipient_is_suppressed(recipient):
            raise ValueError("This recipient is on the suppression list")
        if self.recipient_has_other_active_outreach(recipient, job_id):
            raise ValueError("This recipient already has another queued, sent, or unresolved outreach")
        if job["send_state"] not in ("draft", "blocked"):
            raise ValueError(f"This lead cannot be queued from state: {job['send_state']}")
        self.db.execute(
            "UPDATE jobs SET send_state='queued', queued_at=CURRENT_TIMESTAMP, send_error='' WHERE id=?",
            (job_id,),
        )
        self.db.commit()

    def recipient_has_other_active_outreach(self, recipient: str, job_id: int) -> bool:
        return self.db.execute(
            """SELECT 1 FROM jobs WHERE lower(contact_email)=lower(?) AND id<>?
               AND send_state IN ('queued','sending','sent','uncertain') LIMIT 1""",
            (recipient.strip(), job_id),
        ).fetchone() is not None

    def queued_jobs(self, limit: int = 1) -> list[sqlite3.Row]:
        return list(self.db.execute(
            "SELECT j.*, d.recipient, d.subject, d.body FROM jobs j "
            "JOIN drafts d ON d.job_id=j.id WHERE j.send_state='queued' "
            "ORDER BY j.score DESC, j.queued_at, j.id LIMIT ?", (limit,),
        ))

    def sent_jobs_waiting_for_reply_check(self) -> list[sqlite3.Row]:
        return list(self.db.execute(
            "SELECT j.*, d.recipient FROM jobs j JOIN drafts d ON d.job_id=j.id "
            "WHERE j.send_state='sent' AND j.gmail_thread_id<>'' AND j.gmail_message_id<>''"
        ))

    def sent_today_count(self, start_utc: str, end_utc: str) -> int:
        row = self.db.execute(
            "SELECT COUNT(*) AS n FROM jobs WHERE send_state IN ('sent','replied') AND sent_at>=? AND sent_at<?",
            (start_utc, end_utc),
        ).fetchone()
        return int(row["n"])

    def begin_send(self, job_id: int) -> bool:
        cur = self.db.execute(
            "UPDATE jobs SET send_state='sending', send_error='' WHERE id=? AND send_state='queued'", (job_id,)
        )
        self.db.commit()
        return cur.rowcount == 1

    def mark_sent(self, job_id: int, sent_at: str, message_id: str, thread_id: str) -> None:
        self.db.execute(
            """UPDATE jobs SET send_state='sent', sent_at=?, gmail_message_id=?, gmail_thread_id=?, send_error=''
               WHERE id=? AND send_state='sending'""",
            (sent_at, message_id, thread_id, job_id),
        )
        self.db.commit()

    def mark_blocked(self, job_id: int, reason: str) -> None:
        self.db.execute("UPDATE jobs SET send_state='blocked', send_error=? WHERE id=? AND send_state='queued'",
                        (reason[:1000], job_id))
        self.db.commit()

    def mark_uncertain(self, job_id: int, reason: str) -> None:
        self.db.execute("UPDATE jobs SET send_state='uncertain', send_error=? WHERE id=? AND send_state='sending'",
                        (reason[:1000], job_id))
        self.db.commit()

    def mark_stuck_sends_uncertain(self) -> int:
        cur = self.db.execute(
            "UPDATE jobs SET send_state='uncertain', send_error='Worker stopped during send; verify Gmail before retrying' "
            "WHERE send_state='sending'"
        )
        self.db.commit()
        return cur.rowcount

    def add_suppression(self, email: str, reason: str = "manual") -> None:
        normalized = email.strip().lower()
        if normalized:
            self.db.execute("INSERT OR IGNORE INTO suppressions(email, reason) VALUES (?, ?)",
                            (normalized, reason.strip()[:500] or "manual"))
            self.db.execute(
                "UPDATE jobs SET send_state='blocked', send_error='Recipient is suppressed' "
                "WHERE lower(contact_email)=? AND send_state='queued'", (normalized,),
            )
            self.db.commit()

    def remove_suppression(self, email: str) -> None:
        self.db.execute("DELETE FROM suppressions WHERE email=?", (email.strip().lower(),))
        self.db.commit()

    def suppressions(self) -> list[sqlite3.Row]:
        return list(self.db.execute("SELECT email, reason, created_at FROM suppressions ORDER BY created_at DESC"))

    def mark_replied(self, job_id: int, email: str, replied_at: str) -> None:
        self.db.execute(
            "UPDATE jobs SET send_state='replied', reply_received_at=? WHERE id=? AND send_state='sent'",
            (replied_at, job_id),
        )
        self.db.execute("INSERT OR IGNORE INTO suppressions(email, reason) VALUES (?, 'reply received')",
                        (email.strip().lower(),))
        self.db.commit()

    def log_run(self, fetched: int, inserted: int, error: str = "") -> None:
        self.db.execute("INSERT INTO runs(fetched, inserted, error) VALUES (?, ?, ?)", (fetched, inserted, error))
        self.db.commit()

    def latest_run(self) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
