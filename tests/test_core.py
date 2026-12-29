from __future__ import annotations

import base64
import json
import tempfile
import unittest
import zipfile
from email import policy
from email.parser import BytesParser
from pathlib import Path
from unittest.mock import patch

from outreach_agent.drafts import initial_draft
from outreach_agent.jobs import fetch_remotive, plain_text
from outreach_agent.matching import score_job
from outreach_agent.profile import guess_name, read_resume
from outreach_agent.search import recruiter_search_url
from outreach_agent.service import collect
import outreach_agent.jobs as jobs_module


class Response:
    def __init__(self, value: bytes):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self):
        return self.value


class CoreTests(unittest.TestCase):
    def test_remotive_payload_maps_job_and_contact(self):
        payload = {"jobs": [{
            "id": 12,
            "title": "Python AI Engineer",
            "company_name": "Example Co",
            "candidate_required_location": "Worldwide",
            "url": "https://example.test/role",
            "description": "<p>Build Python systems.</p><p>Contact jobs@example.test</p>",
            "publication_date": "2026-12-29",
            "tags": ["Python"],
        }]}
        def fake_open(request, timeout):
            self.assertIn("category=software-dev", request.full_url)
            self.assertEqual(timeout, 30)
            return Response(json.dumps(payload).encode())
        with patch.object(jobs_module, "urlopen", fake_open):
            found = fetch_remotive("https://remotive.test/api", 10)
        self.assertEqual(found[0]["source_id"], "remotive:12")
        self.assertEqual(found[0]["contact_email"], "jobs@example.test")
        self.assertIn("Build Python systems", found[0]["description"])

    def test_plain_text_removes_markup_and_decodes_entities(self):
        self.assertEqual(plain_text("<p>A &amp; B</p><p>C</p>"), "A & B\nC")

    def test_match_and_draft_use_configured_profile(self):
        profile = {"name": "Test User", "roles": ["AI Engineer"],
                   "skills": ["Python", "AI agents"], "locations": ["Remote"]}
        job = {"title": "AI Engineer", "description": "Python and AI agents", "tags": [],
               "location": "Remote worldwide", "company": "Example", "url": "https://example.test/role"}
        score, terms = score_job(job, profile)
        subject, body = initial_draft({**job, "matched_terms": terms}, profile)
        self.assertGreater(score, 0)
        self.assertIn("Python", terms)
        self.assertIn("Test User", body)
        self.assertIn("AI Engineer", subject)

    def test_duckduckgo_link_encodes_company_and_role(self):
        url = recruiter_search_url("Example Co", "AI Engineer")
        self.assertIn("duckduckgo.com/?q=", url)
        self.assertIn("Example+Co", url)
        self.assertIn("AI+Engineer", url)

    def test_collect_pipeline_stores_mock_feed_and_run(self):
        job = {"source_id": "remotive:99", "source": "Remotive", "title": "Python Engineer",
               "company": "Example", "location": "Remote", "url": "https://example.test/role",
               "description": "Python backend", "published_at": "2026-12-29", "contact_email": "careers@example.test",
               "tags": ["Python"]}
        with tempfile.TemporaryDirectory() as td:
            config = {"database": str(Path(td) / "outreach.sqlite3"),
                      "profile": {"name": "Test User", "roles": ["Python Engineer"],
                                  "skills": ["Python"], "locations": ["Remote"]},
                      "source": {"remotive_url": "https://example.test", "max_results": 1}}
            with patch("outreach_agent.service.fetch_remotive", return_value=[job]):
                result = collect(config)
            from outreach_agent.db import Store
            store = Store(config["database"])
            try:
                self.assertEqual(result, {"fetched": 1, "inserted": 1})
                self.assertEqual(len(store.jobs()), 1)
                self.assertEqual(store.latest_run()["inserted"], 1)
            finally:
                store.close()

    def test_resume_name_is_read_locally(self):
        with tempfile.TemporaryDirectory() as td:
            resume = Path(td) / "resume.docx"
            document = (
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Test User</w:t>'
                '</w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>'
            )
            with zipfile.ZipFile(resume, "w") as archive:
                archive.writestr("word/document.xml", document)
            self.assertEqual(guess_name(read_resume(resume)), "Test User")


class FakeDrafts:
    def __init__(self):
        self.body = None

    def create(self, userId, body):
        self.body = body
        return type("Call", (), {"execute": lambda self: {"id": "draft-test"}})()


class FakeUsers:
    def __init__(self):
        self.drafts_api = FakeDrafts()

    def drafts(self):
        return self.drafts_api


class FakeService:
    def __init__(self):
        self.users_api = FakeUsers()

    def users(self):
        return self.users_api


class DraftEncodingTests(unittest.TestCase):
    def test_creates_encoded_mime_draft_with_optional_resume(self):
        from outreach_agent.gmail import save_gmail_draft
        service = FakeService()
        client = type("Client", (), {"service": service})()
        with tempfile.TemporaryDirectory() as td:
            resume = Path(td) / "resume.docx"
            resume.write_bytes(b"mock-resume")
            with patch("outreach_agent.gmail.build_gmail_client", return_value=client):
                draft_id = save_gmail_draft("unused.json", "unused-token.json", "hr@example.test",
                                            "Application", "Hello", attachment_path=resume,
                                            expected_address="candidate@example.test")
        raw = base64.urlsafe_b64decode(service.users_api.drafts_api.body["message"]["raw"])
        message = BytesParser(policy=policy.default).parsebytes(raw)
        attachments = list(message.iter_attachments())
        self.assertEqual(draft_id, "draft-test")
        self.assertEqual(message["To"], "hr@example.test")
        self.assertEqual(message["Subject"], "Application")
        self.assertEqual(attachments[0].get_filename(), "resume.docx")
        self.assertEqual(attachments[0].get_payload(decode=True), b"mock-resume")


if __name__ == "__main__":
    unittest.main()
