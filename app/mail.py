"""Email transport: one interface, two implementations.

  * GmailProvider: the Gmail API, with the least-privilege scopes the app
    needs (compose: drafts and, only while the owner's live-sending switch is on,
    sending; and read-only to record replies). Each user connects their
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
from email.utils import formataddr, getaddresses, make_msgid, parseaddr
from datetime import datetime, timezone
from pathlib import Path
from typing import Protocol

from .config import PROJECT_ROOT, SECRETS_DIR, Settings

GMAIL_SCOPES = ["https://www.googleapis.com/auth/gmail.compose",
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
    is_draft: bool = False      # still being written in Gmail: not sent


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
    rfc822_message_id: str | None = None


class MailProvider(Protocol):
    address: str

    def send(self, email: OutgoingEmail) -> tuple[str, str]: ...      # (message id, thread id)
    def create_draft(self, email: OutgoingEmail) -> tuple[str, str]: ...  # (draft id, thread id)
    def delete_draft(self, draft_id: str) -> bool: ...  # True: deleted; False: no such draft (gone already)
    def draft_exists(self, draft_id: str) -> bool: ...
    def find_sent_by_message_id(self, message_id: str) -> MailItem | None: ...
    def find_sent_to(self, recipient: str) -> MailItem | None: ...  # newest email sent to an address or a domain
    def find_received_from(self, sender: str, since: str) -> list[MailItem]: ...  # from an address or a domain
    def thread_messages(self, thread_id: str) -> list[MailItem]: ...


def addressed_to(recipient: str, *headers: str | None) -> bool:
    """Is `recipient` (an address, or a domain with its subdomains) among these To/Cc/Bcc headers?"""
    wanted = recipient.strip().lower()
    for _, address in getaddresses([h for h in headers if h]):
        address = address.lower()
        host = address.rsplit("@", 1)[-1]
        if address == wanted or ("@" not in wanted and (host == wanted or host.endswith("." + wanted))):
            return True
    return False


# --------------------------------------------------------------------------- building the email

def render_email(*, body: str, signature_lines: list[str], opt_out: str,
                 asset_cids: list[tuple[str, str]], website: str = "") -> tuple[str, str]:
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
    link = (f'<br><a href="{html.escape(website)}" style="color:#0097CA">'
            f'{html.escape(website.split("//")[-1])}</a>') if website else ""
    doc = (
        '<!doctype html><html><body style="margin:0;padding:0;background:#f4f6f8">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center"'
        ' style="padding:24px 12px"><table role="presentation" width="600" cellpadding="0" cellspacing="0"'
        ' style="max-width:600px;background:#ffffff;border-radius:6px;padding:24px;font-family:Arial,'
        'Helvetica,sans-serif;font-size:15px;line-height:1.55;color:#1f2a33">'
        f'{imgs}<tr><td>{body_html}<p style="margin:18px 0 0 0;color:#3A3D3F">{sig}{link}'
        f'</p><p style="margin:22px 0 0 0;font-size:12px;color:#808283">{html.escape(opt_out).replace(chr(10), "<br>")}</p>'
        '</td></tr></table></td></tr></table></body></html>')
    return text, doc


def to_mime(email: OutgoingEmail, from_address: str) -> EmailMessage:
    msg = EmailMessage()
    msg["To"] = email.to
    msg["From"] = formataddr((email.from_name, from_address))
    msg["Subject"] = email.subject
    msg["Message-ID"] = email.rfc822_message_id or make_msgid(domain=from_address.split("@")[-1])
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


def mailbox_mismatch(expected_email: str | None, connected: str) -> str | None:
    """Each app user connects their own mailbox only: the Italian seller's emails
    must come from the Italian seller's address, Amira's from hers."""
    if expected_email and connected.strip().lower() != expected_email.strip().lower():
        return (f"You signed in to Google as {connected}, but this app user is {expected_email}. "
                f"Nothing was connected. Run gmail-connect again and choose {expected_email} "
                "in the Google window (use 'Use another account' if needed).")
    return None


def gmail_connect(settings: Settings, user_id: int, expected_email: str | None = None) -> str:
    """One-time OAuth consent in the browser for the user's own mailbox.
    Returns the connected address. Requires the OAuth client file from
    Google Cloud (Desktop app) at GMAIL_CLIENT_SECRETS. With expected_email,
    a different Google account is refused and its token deleted."""
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as e:  # pragma: no cover
        raise MailError("Install the Gmail libraries: pip install -r requirements.txt") from e
    if not settings.gmail_client_secrets.exists():
        raise MailError(f"OAuth client file not found: {settings.gmail_client_secrets}. "
                        "See docs/SETUP-GOOGLE.md.")
    flow = InstalledAppFlow.from_client_secrets_file(str(settings.gmail_client_secrets), GMAIL_SCOPES)
    kwargs = {"login_hint": expected_email} if expected_email else {}
    creds = flow.run_local_server(port=0, prompt="consent", **kwargs)
    SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    path = gmail_token_path(user_id)
    path.write_text(creds.to_json(), encoding="utf-8")
    address = GmailProvider(settings, user_id).address
    problem = mailbox_mismatch(expected_email, address)
    if problem:
        path.unlink(missing_ok=True)
        raise MailError(problem)
    return address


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
                from google.auth.exceptions import RefreshError
                try:
                    creds.refresh(Request())
                except RefreshError as e:
                    # External apps in "Testing" get Gmail connections that end after 7 days.
                    raise MailError("Your Gmail connection has expired or was revoked (Google ends connections "
                                    "of apps in 'Testing' after 7 days). Reconnect: python -m app.cli "
                                    "gmail-connect") from e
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

    def create_draft(self, email: OutgoingEmail) -> tuple[str, str]:
        """Create an unsent Gmail draft. The user sends it from Gmail after review."""
        raw = base64.urlsafe_b64encode(to_mime(email, self.address).as_bytes()).decode()
        message: dict = {"raw": raw}
        if email.thread_id:
            message["threadId"] = email.thread_id
        try:
            draft = self._svc.users().drafts().create(
                userId="me", body={"message": message}).execute()
        except Exception as e:
            raise MailError(f"Gmail refused to create the draft: {e}") from None
        return draft["id"], draft.get("message", {}).get("threadId", email.thread_id or "")

    def delete_draft(self, draft_id: str) -> bool:
        """Delete an unsent draft (gmail.compose allows it). False when it no longer exists:
        someone deleted or sent it in Gmail."""
        try:
            self._svc.users().drafts().delete(userId="me", id=draft_id).execute()
        except Exception as e:  # googleapiclient.errors.HttpError and network errors
            if getattr(getattr(e, "resp", None), "status", None) == 404:
                return False
            raise MailError(f"Gmail refused to delete the draft: {e}") from None
        return True

    def find_sent_by_message_id(self, message_id: str) -> MailItem | None:
        """Find the manually sent copy by its stable RFC Message-ID header."""
        bare_id = message_id.strip().strip("<>")
        try:
            found = self._svc.users().messages().list(
                userId="me", q=f"in:sent rfc822msgid:{bare_id}", maxResults=1).execute()
            items = found.get("messages", [])
            return self._item(items[0]["id"]) if items else None
        except Exception as e:
            raise MailError(f"Could not check Gmail sent mail: {e}") from None

    def find_sent_to(self, recipient: str) -> MailItem | None:
        """The newest email this mailbox sent to an address ('info@agency.com') or to anyone at a
        domain ('agency.com'): by the app, from a draft or by hand, even if it is in the bin now."""
        try:
            found = self._svc.users().messages().list(
                userId="me", labelIds=["SENT"], q=f"to:{recipient}", includeSpamTrash=True, maxResults=10).execute()
            for i in found.get("messages", []):          # newest first; Gmail's search is loose, so check
                item = self._item(i["id"])
                hdrs = {k.lower(): v for k, v in item.headers.items()}
                if addressed_to(recipient, hdrs.get("to"), hdrs.get("cc"), hdrs.get("bcc")):
                    return item
        except Exception as e:
            raise MailError(f"Could not check Gmail sent mail: {e}") from None
        return None

    def find_received_from(self, sender: str, since: str) -> list[MailItem]:
        """Emails this mailbox got from an address or from anyone at a domain since a moment, in any
        conversation: a partner may answer with a new email instead of a reply."""
        after = int(datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
        try:
            found = self._svc.users().messages().list(
                userId="me", q=f"from:{sender} after:{after}", includeSpamTrash=True, maxResults=10).execute()
            items = [self._item(i["id"]) for i in found.get("messages", [])]
        except Exception as e:
            raise MailError(f"Could not check Gmail for their answers: {e}") from None
        return [i for i in items if addressed_to(sender, i.from_address) and i.sent_at >= since]

    def draft_exists(self, draft_id: str) -> bool:
        """False when the draft is gone: someone sent it or deleted it in Gmail."""
        try:
            self._svc.users().drafts().get(userId="me", id=draft_id, format="minimal").execute()
        except Exception as e:  # googleapiclient.errors.HttpError and network errors
            if getattr(getattr(e, "resp", None), "status", None) == 404:
                return False
            raise MailError(f"Could not check Gmail Drafts: {e}") from None
        return True

    def _item(self, gmail_id: str) -> MailItem:
        m = self._svc.users().messages().get(userId="me", id=gmail_id, format="full").execute()
        payload = m.get("payload", {})
        hdrs = {h["name"]: h["value"] for h in payload.get("headers", [])}
        return MailItem(
            external_id=m["id"], thread_id=m.get("threadId", ""),
            from_address=parseaddr(hdrs.get("From", ""))[1].lower(),
            to_address=parseaddr(hdrs.get("To", ""))[1].lower(),
            subject=hdrs.get("Subject", ""), body=_plain_text(payload),
            sent_at=_iso_from_ms(m.get("internalDate")), headers=hdrs,
            is_draft="DRAFT" in (m.get("labelIds") or []))

    def thread_messages(self, thread_id: str) -> list[MailItem]:
        try:
            t = self._svc.users().threads().get(userId="me", id=thread_id, format="full").execute()
        except Exception as e:  # googleapiclient.errors.HttpError and network errors
            raise MailError(f"Could not read the Gmail conversation: {e}") from None
        out = []
        for m in t.get("messages", []):
            hdrs = {h["name"]: h["value"] for h in m["payload"].get("headers", [])}
            out.append(MailItem(
                external_id=m["id"], thread_id=m["threadId"],
                from_address=parseaddr(hdrs.get("From", ""))[1].lower(),
                to_address=parseaddr(hdrs.get("To", ""))[1].lower(),
                subject=hdrs.get("Subject", ""), body=_plain_text(m["payload"]),
                sent_at=_iso_from_ms(m.get("internalDate")), headers=hdrs,
                is_draft="DRAFT" in (m.get("labelIds") or [])))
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
        self.drafts: dict[str, OutgoingEmail] = {}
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

    def create_draft(self, email: OutgoingEmail) -> tuple[str, str]:
        self._draft_seq = getattr(self, "_draft_seq", 0) + 1      # never reused, like Gmail's ids
        did = f"d{self._draft_seq}"
        tid = email.thread_id or f"t{self._draft_seq}"
        self.drafts[did] = email
        return did, tid

    def find_sent_by_message_id(self, message_id: str) -> MailItem | None:
        for i, email in enumerate(self.sent, start=1):
            if email.rfc822_message_id == message_id:
                tid = email.thread_id or f"t{i}"
                return next((item for item in self.threads.get(tid, [])
                             if item.from_address.lower() == self.address.lower()), None)
        return None

    def find_sent_to(self, recipient: str) -> MailItem | None:
        for i in range(len(self.sent) - 1, -1, -1):
            email = self.sent[i]
            if addressed_to(recipient, email.to):
                return next((item for item in self.threads.get(email.thread_id or f"t{i + 1}", [])
                             if item.external_id == f"m{i + 1}"), None)
        return None

    def find_received_from(self, sender: str, since: str) -> list[MailItem]:
        return [i for items in self.threads.values() for i in items
                if addressed_to(sender, i.from_address) and i.sent_at >= since]

    def draft_exists(self, draft_id: str) -> bool:
        return draft_id in self.drafts

    def send_draft(self, draft_id: str) -> tuple[str, str]:
        email = self.drafts.pop(draft_id)
        return self.send(email)

    def delete_draft(self, draft_id: str) -> bool:
        return self.drafts.pop(draft_id, None) is not None

    def add_reply(self, thread_id: str, *, from_address: str, body: str, subject: str = "Re:",
                  headers: dict[str, str] | None = None, sent_at: str | None = None) -> str:
        # A reply arrives after the email it answers: default to now, not a fixed date.
        sent_at = sent_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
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
