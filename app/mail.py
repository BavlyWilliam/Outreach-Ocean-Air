"""Email transport: one interface, two implementations.

  * GmailProvider: the Gmail API, with the least-privilege scopes the app
    needs (send, and read-only to record replies). Each user connects their
    own mailbox once (`python -m app.cli gmail-connect`); the OAuth token is
    stored under data/secrets/ (ignored by Git), never in the database.
  * FakeMailProvider: an in-memory mailbox for tests and demos.

Nothing here decides WHETHER to send: app/messages.py checks approval,
suppression, rate limits and test mode before calling send().
"""
from __future__ import annotations

import base64
import html
import mimetypes
from dataclasses import dataclass, field
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from pathlib import Path
from typing import Protocol

from .config import PROJECT_ROOT, SECRETS_DIR, Settings

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.send",
                "https://www.googleapis.com/auth/gmail.readonly"]


class MailError(RuntimeError):
    pass


@dataclass
class MailItem:
    external_id: str
    thread_id: str
    from_address: str
    to_address: str
    subject: str
    body: str
    sent_at: str
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class OutgoingEmail:
    to: str
    subject: str
    text: str
    html: str
    from_name: str
    inline_images: list[tuple[str, Path]] = field(default_factory=list)  # (cid, path)
    thread_id: str | None = None
    in_reply_to: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


class MailProvider(Protocol):
    address: str

    def send(self, email: OutgoingEmail) -> tuple[str, str]: ...      # (message id, thread id)
    def thread_messages(self, thread_id: str) -> list[MailItem]: ...


# --------------------------------------------------------------------------- building the email

def render_email(*, body: str, signature_lines: list[str], opt_out: str,
                 asset_cids: list[tuple[str, str]], website: str) -> tuple[str, str]:
    """Plain text and HTML versions. Assets appear first, 600 px wide, with alt text."""
    paras = [p.strip() for p in body.strip().split("\n\n") if p.strip()]
    text = "\n\n".join(paras + ["\n".join(signature_lines), opt_out])
    imgs = "".join(
        f'<tr><td style="padding:0 0 16px 0"><img src="cid:{cid}" width="600" alt="{html.escape(alt)}"'
        f' style="display:block;width:100%;max-width:600px;height:auto;border:0;border-radius:4px"></td></tr>'
        for cid, alt in asset_cids)
    body_html = "".join(f'<p style="margin:0 0 14px 0">{html.escape(p).replace(chr(10), "<br>")}</p>'
                        for p in paras)
    sig = "<br>".join(html.escape(s) for s in signature_lines)
    doc = (
        '<!doctype html><html><body style="margin:0;padding:0;background:#f4f6f8">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center"'
        ' style="padding:24px 12px"><table role="presentation" width="600" cellpadding="0" cellspacing="0"'
        ' style="max-width:600px;background:#ffffff;border-radius:6px;padding:24px;font-family:Arial,'
        'Helvetica,sans-serif;font-size:15px;line-height:1.55;color:#1f2a33">'
        f'{imgs}<tr><td>{body_html}<p style="margin:18px 0 0 0;color:#3A3D3F">{sig}<br>'
        f'<a href="{html.escape(website)}" style="color:#0097CA">{html.escape(website.split("//")[-1])}</a>'
        f'</p><p style="margin:22px 0 0 0;font-size:12px;color:#808283">{html.escape(opt_out)}</p>'
        '</td></tr></table></td></tr></table></body></html>')
    return text, doc


def to_mime(email: OutgoingEmail, from_address: str) -> EmailMessage:
    msg = EmailMessage()
    msg["To"] = email.to
    msg["From"] = formataddr((email.from_name, from_address))
    msg["Subject"] = email.subject
    msg["Message-ID"] = make_msgid(domain=from_address.split("@")[-1])
    if email.in_reply_to:
        msg["In-Reply-To"] = email.in_reply_to
        msg["References"] = email.in_reply_to
    for k, v in email.headers.items():
        msg[k] = v
    msg.set_content(email.text)
    msg.add_alternative(email.html, subtype="html")
    html_part = msg.get_payload()[-1]
    for cid, path in email.inline_images:
        ctype = mimetypes.guess_type(path.name)[0] or "image/jpeg"
        maintype, subtype = ctype.split("/")
        html_part.add_related(path.read_bytes(), maintype=maintype, subtype=subtype,
                              cid=f"<{cid}>", filename=path.name)
    return msg


# --------------------------------------------------------------------------- Gmail

def gmail_token_path(user_id: int) -> Path:
    return SECRETS_DIR / f"gmail_token_user{user_id}.json"


def gmail_connect(settings: Settings, user_id: int) -> str:
    """One-time OAuth consent in the browser for the user's own mailbox.
    Returns the connected address. Requires the OAuth client file from
    Google Cloud (Desktop app) at GMAIL_CLIENT_SECRETS."""
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as e:  # pragma: no cover
        raise MailError("Install the Gmail libraries: pip install -r requirements.txt") from e
    if not settings.gmail_client_secrets.exists():
        raise MailError(f"OAuth client file not found: {settings.gmail_client_secrets}. "
                        "See docs/SETUP-GOOGLE.md.")
    flow = InstalledAppFlow.from_client_secrets_file(str(settings.gmail_client_secrets), GMAIL_SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent")
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    gmail_token_path(user_id).write_text(creds.to_json(), encoding="utf-8")
    return GmailProvider(settings, user_id).address


class GmailProvider:
    def __init__(self, settings: Settings, user_id: int) -> None:
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
        except ImportError as e:  # pragma: no cover
            raise MailError("Install the Gmail libraries: pip install -r requirements.txt") from e
        path = gmail_token_path(user_id)
        if not path.exists():
            raise MailError("This user has not connected Gmail yet: python -m app.cli gmail-connect")
        creds = Credentials.from_authorized_user_file(str(path), GMAIL_SCOPES)
        if not creds.valid:
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                path.write_text(creds.to_json(), encoding="utf-8")
            else:
                raise MailError("The Gmail connection expired. Run gmail-connect again.")
        self._svc = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self.address = self._svc.users().getProfile(userId="me").execute()["emailAddress"]

    def send(self, email: OutgoingEmail) -> tuple[str, str]:
        raw = base64.urlsafe_b64encode(to_mime(email, self.address).as_bytes()).decode()
        body: dict = {"raw": raw}
        if email.thread_id:
            body["threadId"] = email.thread_id
        try:
            res = self._svc.users().messages().send(userId="me", body=body).execute()
        except Exception as e:  # googleapiclient.errors.HttpError and network errors
            raise MailError(f"Gmail refused the message: {e}") from None
        return res["id"], res["threadId"]

    def thread_messages(self, thread_id: str) -> list[MailItem]:
        t = self._svc.users().threads().get(userId="me", id=thread_id, format="full").execute()
        out = []
        for m in t.get("messages", []):
            hdrs = {h["name"]: h["value"] for h in m["payload"].get("headers", [])}
            out.append(MailItem(
                external_id=m["id"], thread_id=m["threadId"],
                from_address=parseaddr(hdrs.get("From", ""))[1].lower(),
                to_address=parseaddr(hdrs.get("To", ""))[1].lower(),
                subject=hdrs.get("Subject", ""), body=_plain_text(m["payload"]),
                sent_at=_iso_from_ms(m.get("internalDate")), headers=hdrs))
        return out


def _iso_from_ms(ms: str | None) -> str:
    from datetime import datetime, timezone
    if not ms:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return datetime.fromtimestamp(int(ms) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _plain_text(payload: dict) -> str:
    if payload.get("mimeType") == "text/plain" and payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode(errors="replace")
    for part in payload.get("parts", []) or []:
        t = _plain_text(part)
        if t:
            return t
    return ""


# --------------------------------------------------------------------------- fake

class FakeMailProvider:
    """In-memory mailbox for tests: records what would be sent, lets tests add replies."""

    def __init__(self, address: str = "owner@example.com") -> None:
        self.address = address
        self.sent: list[OutgoingEmail] = []
        self.threads: dict[str, list[MailItem]] = {}
        self.fail_next = False

    def send(self, email: OutgoingEmail) -> tuple[str, str]:
        if self.fail_next:
            self.fail_next = False
            raise MailError("simulated failure")
        self.sent.append(email)
        mid = f"m{len(self.sent)}"
        tid = email.thread_id or f"t{len(self.sent)}"
        self.threads.setdefault(tid, []).append(MailItem(mid, tid, self.address, email.to,
                                                         email.subject, email.text, "2026-12-01T10:00:00Z"))
        return mid, tid

    def add_reply(self, thread_id: str, *, from_address: str, body: str, subject: str = "Re:",
                  headers: dict[str, str] | None = None, sent_at: str = "2026-12-02T09:00:00Z") -> str:
        items = self.threads.setdefault(thread_id, [])
        mid = f"r{thread_id}-{len(items)}"
        items.append(MailItem(mid, thread_id, from_address, self.address, subject, body, sent_at,
                              headers or {}))
        return mid

    def thread_messages(self, thread_id: str) -> list[MailItem]:
        return list(self.threads.get(thread_id, []))


def asset_path(file_path: str) -> Path:
    p = (PROJECT_ROOT / file_path).resolve()
    if PROJECT_ROOT.resolve() not in p.parents:
        raise MailError("Asset path is outside the project folder.")
    return p
