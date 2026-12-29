from __future__ import annotations

import base64
from email.message import EmailMessage
from email.utils import getaddresses
import mimetypes
from pathlib import Path
from typing import Any

SCOPES = [
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/gmail.readonly",
]


class GmailClient:
    def __init__(self, service: Any):
        self.service = service

    def send_draft(self, draft_id: str) -> dict[str, str]:
        result = self.service.users().drafts().send(
            userId="me", body={"id": draft_id}
        ).execute()
        return {"message_id": result.get("id", ""), "thread_id": result.get("threadId", "")}

    def draft_recipients(self, draft_id: str) -> list[str]:
        result = self.service.users().drafts().get(userId="me", id=draft_id, format="full").execute()
        headers = result.get("message", {}).get("payload", {}).get("headers", [])
        values = []
        for header in headers:
            if header.get("name", "").lower() in ("to", "cc", "bcc"):
                values.append(header.get("value", ""))
        return [address.lower() for _, address in getaddresses(values) if address]

    def reply_received_after(self, thread_id: str, message_id: str) -> bool:
        thread = self.service.users().threads().get(
            userId="me", id=thread_id, format="metadata", metadataHeaders=["From"]
        ).execute()
        messages = thread.get("messages", [])
        sent_index = next((i for i, message in enumerate(messages) if message.get("id") == message_id), None)
        if sent_index is None:
            return False
        # Gmail returns thread messages in order. Anything after our sent message without SENT is inbound.
        return any("SENT" not in message.get("labelIds", []) for message in messages[sent_index + 1:])


def build_gmail_client(credentials_path: str | Path, token_path: str | Path,
                       expected_address: str = "") -> GmailClient:
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise RuntimeError("Gmail libraries are not installed. Install the project dependencies first.") from exc

    credentials_path, token_path = Path(credentials_path), Path(token_path)
    if not expected_address.strip():
        raise RuntimeError("Set gmail.expected_address in settings.json to the Gmail account this app may use")
    if not credentials_path.exists():
        raise FileNotFoundError(
            f"Add your Google OAuth desktop client JSON at {credentials_path}. "
            "The app needs access to create/send drafts and check replies."
        )
    credentials = Credentials.from_authorized_user_file(str(token_path), SCOPES) if token_path.exists() else None
    if credentials and not credentials.has_scopes(SCOPES):
        credentials = None
    if credentials and credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
    if not credentials or not credentials.valid:
        flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), SCOPES)
        credentials = flow.run_local_server(port=0)
        token_path.parent.mkdir(parents=True, exist_ok=True)
        token_path.write_text(credentials.to_json(), encoding="utf-8")

    service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
    if expected_address:
        authenticated = service.users().getProfile(userId="me").execute().get("emailAddress", "").lower()
        if authenticated != expected_address.strip().lower():
            raise RuntimeError(f"Authenticated Gmail account is {authenticated or 'unknown'}, expected {expected_address}")
    return GmailClient(service)


def save_gmail_draft(credentials_path: str | Path, token_path: str | Path,
                     recipient: str, subject: str, body: str,
                     existing_draft_id: str = "", attachment_path: str | Path | None = None,
                     expected_address: str = "") -> str:
    client = build_gmail_client(credentials_path, token_path, expected_address)

    message = EmailMessage()
    if recipient.strip():
        message["To"] = recipient.strip()
    message["Subject"] = subject.strip()
    message.set_content(body)
    if attachment_path:
        attachment = Path(attachment_path)
        if not attachment.is_file():
            raise FileNotFoundError(f"Resume attachment not found: {attachment}")
        mime_type, _ = mimetypes.guess_type(attachment.name)
        mime_type = mime_type or "application/octet-stream"
        maintype, subtype = mime_type.split("/", 1)
        message.add_attachment(attachment.read_bytes(), maintype=maintype, subtype=subtype,
                               filename=attachment.name)
    raw = base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")
    payload = {"message": {"raw": raw}}
    if existing_draft_id:
        result = client.service.users().drafts().update(userId="me", id=existing_draft_id, body=payload).execute()
    else:
        result = client.service.users().drafts().create(userId="me", body=payload).execute()
    return result["id"]
