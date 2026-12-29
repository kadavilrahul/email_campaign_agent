from __future__ import annotations

import unittest

from outreach_agent.gmail import GmailClient


class Call:
    def __init__(self, value):
        self.value = value

    def execute(self):
        return self.value


class DraftsApi:
    def __init__(self):
        self.sent_id = "draft-id"
        self.draft = {
            "message": {
                "payload": {
                    "headers": [
                        {"name": "To", "value": "Hiring Team <HR@Example.test>"},
                        {"name": "Cc", "value": "copy@example.test"},
                    ]
                }
            }
        }

    def send(self, userId, body):
        return Call({"id": "message-id", "threadId": "thread-id"})

    def get(self, userId, id, format):
        return Call(self.draft)


class ThreadsApi:
    def __init__(self):
        self.thread = {"messages": [
            {"id": "older-message", "labelIds": ["INBOX"]},
            {"id": "sent-message", "labelIds": ["SENT"]},
            {"id": "new-reply", "labelIds": ["INBOX"]},
        ]}

    def get(self, userId, id, format, metadataHeaders):
        return Call(self.thread)


class UsersApi:
    def __init__(self):
        self.draft_api = DraftsApi()
        self.thread_api = ThreadsApi()

    def drafts(self):
        return self.draft_api

    def threads(self):
        return self.thread_api


class Service:
    def __init__(self):
        self.users_api = UsersApi()

    def users(self):
        return self.users_api


class GmailClientTests(unittest.TestCase):
    def setUp(self):
        self.service = Service()
        self.gmail = GmailClient(self.service)

    def test_send_draft_uses_gmail_draft_endpoint(self):
        self.assertEqual(self.gmail.send_draft("draft-id"),
                         {"message_id": "message-id", "thread_id": "thread-id"})

    def test_reads_to_cc_and_bcc_for_final_recipient_guard(self):
        self.assertEqual(self.gmail.draft_recipients("draft-id"),
                         ["hr@example.test", "copy@example.test"])

    def test_detects_inbound_message_after_sent_message(self):
        self.assertTrue(self.gmail.reply_received_after("thread-id", "sent-message"))

    def test_ignores_inbound_message_before_sent_message(self):
        self.assertFalse(self.gmail.reply_received_after("thread-id", "new-reply"))


if __name__ == "__main__":
    unittest.main()
