from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from outreach_agent.automation import send_queued
from outreach_agent.db import Store


class FakeGmail:
    def __init__(self):
        self.recipients: dict[str, list[str]] = {}
        self.sent: list[str] = []
        self.replies: set[tuple[str, str]] = set()
        self.raise_on_send: Exception | None = None

    def draft_recipients(self, draft_id: str) -> list[str]:
        return self.recipients[draft_id]

    def send_draft(self, draft_id: str) -> dict[str, str]:
        if self.raise_on_send:
            raise self.raise_on_send
        self.sent.append(draft_id)
        return {"message_id": f"message-{draft_id}", "thread_id": f"thread-{draft_id}"}

    def reply_received_after(self, thread_id: str, message_id: str) -> bool:
        return (thread_id, message_id) in self.replies


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "outreach.sqlite3"
        self.config = {
            "database": str(self.db_path),
            "automation": {
                "daily_limit": 3,
                "send_window_start": "09:00",
                "send_window_end": "17:00",
                "timezone": "Asia/Kolkata",
                "weekdays_only": True,
            },
        }
        self.client = FakeGmail()

    def tearDown(self):
        self.tmp.cleanup()

    def add_job(self, source_id: str = "remotive:1", recipient: str = "hr@example.test",
                state: str = "queued", title: str = "Python Engineer",
                url: str = "https://example.test/role") -> int:
        store = Store(self.db_path)
        job = {
            "source_id": source_id,
            "source": "Remotive",
            "title": title,
            "company": "Example",
            "location": "Remote",
            "url": url,
            "description": "Python",
            "published_at": "2026-12-29",
            "contact_email": recipient,
            "score": 50,
            "matched_terms": ["Python"],
            "subject": "Application",
            "body": "Reviewed body",
        }
        job_id, _ = store.add_job(job)
        store.save_draft(job_id, recipient, job["subject"], job["body"])
        store.set_gmail_draft_id(job_id, f"draft-{job_id}")
        self.client.recipients[f"draft-{job_id}"] = [recipient.lower()]
        if state == "queued":
            store.queue_job(job_id)
        store.close()
        return job_id

    @staticmethod
    def weekday_morning() -> datetime:
        return datetime(2026, 12, 29, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))

    def get_job(self, job_id: int):
        store = Store(self.db_path)
        try:
            return store.job(job_id)
        finally:
            store.close()

    def test_sends_only_queued_draft_and_records_provider_ids(self):
        job_id = self.add_job()
        result = send_queued(self.config, self.client, self.weekday_morning())
        job = self.get_job(job_id)
        self.assertEqual(result["sent"], 1)
        self.assertEqual(self.client.sent, [f"draft-{job_id}"])
        self.assertEqual(job["send_state"], "sent")
        self.assertEqual(job["gmail_message_id"], f"message-draft-{job_id}")

    def test_sends_outside_previous_window(self):
        job_id = self.add_job()
        now = datetime(2026, 12, 29, 20, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        result = send_queued(self.config, self.client, now)
        self.assertEqual(result["sent"], 1)
        self.assertEqual(self.get_job(job_id)["send_state"], "sent")

    def test_sends_on_weekend(self):
        job_id = self.add_job()
        now = datetime(2027, 1, 2, 10, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
        result = send_queued(self.config, self.client, now)
        self.assertEqual(result["sent"], 1)
        self.assertEqual(self.get_job(job_id)["send_state"], "sent")

    def test_daily_cap_blocks_further_send(self):
        first_id = self.add_job("remotive:1", "one@example.test", state="sent",
                                title="Python Engineer", url="https://example.test/first")
        second_id = self.add_job("remotive:2", "two@example.test", title="Backend Engineer",
                                 url="https://example.test/second")
        store = Store(self.db_path)
        store.db.execute("UPDATE jobs SET send_state='sent', sent_at=? WHERE id=?",
                         (self.weekday_morning().astimezone(ZoneInfo("UTC")).isoformat(), first_id))
        store.db.execute("UPDATE jobs SET send_state='sent', sent_at=? WHERE id=?",
                         (self.weekday_morning().astimezone(ZoneInfo("UTC")).isoformat(), second_id))
        store.db.execute("UPDATE jobs SET send_state='queued' WHERE id=?", (second_id,))
        store.db.commit()
        store.close()
        self.config["automation"]["daily_limit"] = 1
        result = send_queued(self.config, self.client, self.weekday_morning())
        self.assertEqual(result["sent"], 0)
        self.assertEqual(result["reason"], "daily limit reached")
        self.assertEqual(self.client.sent, [])

    def test_changed_draft_recipient_is_blocked(self):
        job_id = self.add_job()
        self.client.recipients[f"draft-{job_id}"] = ["different@example.test"]
        result = send_queued(self.config, self.client, self.weekday_morning())
        self.assertEqual(result["blocked"], 1)
        self.assertEqual(self.get_job(job_id)["send_state"], "blocked")
        self.assertEqual(self.client.sent, [])

    def test_suppressed_recipient_is_blocked(self):
        job_id = self.add_job()
        store = Store(self.db_path)
        store.add_suppression("hr@example.test", "manual opt-out")
        store.close()
        result = send_queued(self.config, self.client, self.weekday_morning())
        self.assertEqual(result["sent"], 0)
        self.assertEqual(self.get_job(job_id)["send_state"], "blocked")
        self.assertEqual(self.client.sent, [])

    def test_ambiguous_provider_failure_is_not_retried(self):
        job_id = self.add_job()
        self.client.raise_on_send = TimeoutError("connection timed out")
        result = send_queued(self.config, self.client, self.weekday_morning())
        self.assertEqual(result["uncertain"], 1)
        self.assertEqual(self.get_job(job_id)["send_state"], "uncertain")
        self.client.raise_on_send = None
        second = send_queued(self.config, self.client, self.weekday_morning())
        self.assertEqual(second["sent"], 0)
        self.assertEqual(self.client.sent, [])

    def test_reply_marks_job_and_suppresses_recipient(self):
        job_id = self.add_job()
        store = Store(self.db_path)
        store.db.execute(
            "UPDATE jobs SET send_state='sent', gmail_message_id='message-draft-1', gmail_thread_id='thread-draft-1' WHERE id=?",
            (job_id,),
        )
        store.db.commit()
        store.close()
        self.client.replies.add(("thread-draft-1", "message-draft-1"))
        result = send_queued(self.config, self.client, self.weekday_morning())
        self.assertEqual(result["replies"], 1)
        self.assertEqual(self.get_job(job_id)["send_state"], "replied")
        store = Store(self.db_path)
        try:
            self.assertTrue(store.recipient_is_suppressed("hr@example.test"))
        finally:
            store.close()

    def test_queue_rejects_duplicate_active_recipient(self):
        self.add_job("remotive:1", "hr@example.test", url="https://example.test/first")
        second_id = self.add_job("remotive:2", "hr@example.test", state="draft",
                                 title="Backend Engineer", url="https://example.test/second")
        store = Store(self.db_path)
        with self.assertRaisesRegex(ValueError, "another queued, sent, or unresolved"):
            store.queue_job(second_id)
        store.close()

    def test_queue_rejects_invalid_recipient(self):
        job_id = self.add_job("remotive:1", "not-an-email", state="draft")
        store = Store(self.db_path)
        with self.assertRaisesRegex(ValueError, "valid recipient"):
            store.queue_job(job_id)
        store.close()

    def test_removed_reply_suppression_allows_explicit_new_queue(self):
        replied_id = self.add_job("remotive:1", "hr@example.test", state="draft")
        store = Store(self.db_path)
        store.db.execute("UPDATE jobs SET send_state='replied' WHERE id=?", (replied_id,))
        store.add_suppression("hr@example.test", "reply received")
        new_id, _ = store.add_job({
            "source_id": "remotive:2", "source": "Remotive", "title": "Another role",
            "company": "Example", "location": "Remote", "url": "https://example.test/2",
            "description": "Python", "published_at": "2026-12-29", "contact_email": "hr@example.test",
            "score": 40, "matched_terms": ["Python"], "subject": "Application", "body": "Reviewed body",
        })
        store.save_draft(new_id, "hr@example.test", "Application", "Reviewed body")
        store.set_gmail_draft_id(new_id, "draft-new")
        with self.assertRaisesRegex(ValueError, "suppression list"):
            store.queue_job(new_id)
        store.remove_suppression("hr@example.test")
        store.queue_job(new_id)
        self.assertEqual(store.job(new_id)["send_state"], "queued")
        store.close()

    def test_old_database_migrates_send_columns(self):
        legacy_path = Path(self.tmp.name) / "legacy.sqlite3"
        import sqlite3
        legacy = sqlite3.connect(legacy_path)
        legacy.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, source_id TEXT)")
        legacy.commit()
        legacy.close()
        store = Store(legacy_path)
        columns = {row["name"] for row in store.db.execute("PRAGMA table_info(jobs)")}
        self.assertIn("send_state", columns)
        self.assertIn("reply_received_at", columns)
        store.close()


if __name__ == "__main__":
    unittest.main()
