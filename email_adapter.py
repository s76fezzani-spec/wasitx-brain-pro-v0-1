"""Configurable local IMAP/SMTP adapter. Credentials are read only from env."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email import message_from_bytes
from email.message import EmailMessage as MimeMessage
from email.utils import parsedate_to_datetime
import imaplib
import os
import smtplib
from typing import Any, Callable


@dataclass(frozen=True, slots=True)
class EmailSettings:
    imap_host: str | None = None
    imap_port: int = 993
    smtp_host: str | None = None
    smtp_port: int = 587
    username: str | None = None
    password: str | None = None
    mailbox: str = "INBOX"
    sender: str | None = None
    smtp_username: str | None = None
    smtp_password: str | None = None

    @classmethod
    def from_environment(cls, environ: dict[str, str] | None = None) -> "EmailSettings":
        env = os.environ if environ is None else environ
        def port(name: str, default: int) -> int:
            value = env.get(name)
            if not value:
                return default
            try:
                result = int(value)
            except ValueError as exc:
                raise ValueError(f"{name} must be an integer.") from exc
            if not 1 <= result <= 65535:
                raise ValueError(f"{name} must be between 1 and 65535.")
            return result
        imap_username = env.get("WASITX_IMAP_USERNAME") or env.get("WASITX_EMAIL_USERNAME")
        imap_password = env.get("WASITX_IMAP_PASSWORD") or env.get("WASITX_EMAIL_PASSWORD")
        return cls(env.get("WASITX_IMAP_HOST", "imap.gmail.com"), port("WASITX_IMAP_PORT", 993),
                   env.get("WASITX_SMTP_HOST", "smtp.gmail.com"), port("WASITX_SMTP_PORT", 587),
                   imap_username, imap_password,
                   env.get("WASITX_IMAP_MAILBOX", "INBOX"), env.get("WASITX_EMAIL_SENDER") or imap_username,
                   env.get("WASITX_SMTP_USERNAME") or imap_username,
                   env.get("WASITX_SMTP_PASSWORD") or imap_password)

    def missing_for_read(self) -> list[str]:
        return [key for key, value in (("WASITX_IMAP_HOST", self.imap_host),
                                       ("WASITX_IMAP_USERNAME", self.username),
                                       ("WASITX_IMAP_PASSWORD", self.password)) if not value]

    def missing_for_send(self) -> list[str]:
        return [key for key, value in (("WASITX_SMTP_HOST", self.smtp_host),
                                       ("WASITX_SMTP_USERNAME", self.smtp_username),
                                       ("WASITX_SMTP_PASSWORD", self.smtp_password),
                                       ("WASITX_EMAIL_SENDER", self.sender)) if not value]


class EmailAdapter:
    """IMAP reader and explicit SMTP sender; all network clients can be mocked."""
    def __init__(self, settings: EmailSettings | None = None, *, imap_factory: Callable[..., Any] | None = None,
                 smtp_factory: Callable[..., Any] | None = None) -> None:
        self.settings = settings or EmailSettings.from_environment()
        self._imap_factory = imap_factory or imaplib.IMAP4_SSL
        self._smtp_factory = smtp_factory

    def connection_status(self) -> dict[str, Any]:
        return {"provider": "Gmail IMAP / SMTP", "configured": not self.settings.missing_for_read(),
                "missing": self.settings.missing_for_read(), "send_missing": self.settings.missing_for_send(),
                "password_persisted": False, "imap_tls": "SSL", "smtp_tls": "STARTTLS" if self.settings.smtp_port == 587 else "SSL",
                "routing_verified": False}

    def fetch_messages(self, limit: int = 50) -> list[dict[str, str]]:
        missing = self.settings.missing_for_read()
        if missing:
            raise RuntimeError("Email read is not configured; set: " + ", ".join(missing))
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit must be between 1 and 500.")
        host = self.settings.imap_host
        username = self.settings.username
        password = self.settings.password
        if host is None or username is None or password is None:
            raise RuntimeError("Email read configuration is incomplete.")
        client = self._imap_factory(host, self.settings.imap_port)
        try:
            client.login(username, password)
            client.select(self.settings.mailbox, readonly=True)
            _status, data = client.search(None, "ALL")
            ids = data[0].split()[-limit:]
            messages = []
            for uid in ids:
                _status, parts = client.fetch(uid, "(RFC822)")
                raw = next((part[1] for part in parts if isinstance(part, tuple) and isinstance(part[1], bytes)), None)
                if raw is not None:
                    messages.append(_parse_message(uid.decode("ascii", "replace"), raw))
            return sorted(messages, key=_message_date_key, reverse=True)
        finally:
            try: client.logout()
            except Exception: pass

    def send(self, *, to: str, subject: str, body: str) -> None:
        missing = self.settings.missing_for_send()
        if missing:
            raise RuntimeError("Email send is not configured; set: " + ", ".join(missing))
        smtp_host = self.settings.smtp_host
        smtp_username = self.settings.smtp_username
        smtp_password = self.settings.smtp_password
        sender = self.settings.sender
        if smtp_host is None or smtp_username is None or smtp_password is None or sender is None:
            raise RuntimeError("Email send configuration is incomplete.")
        message = MimeMessage()
        message["From"], message["To"], message["Subject"] = sender, to, subject
        message.set_content(body)
        # Port 587 is submission with STARTTLS; 465 uses implicit TLS.
        if self.settings.smtp_port == 587:
            factory = self._smtp_factory or smtplib.SMTP
            with factory(smtp_host, self.settings.smtp_port) as client:
                client.ehlo()
                client.starttls()
                client.ehlo()
                client.login(smtp_username, smtp_password)
                client.send_message(message)
        else:
            factory = self._smtp_factory or smtplib.SMTP_SSL
            with factory(smtp_host, self.settings.smtp_port) as client:
                client.login(smtp_username, smtp_password)
                client.send_message(message)


def _parse_message(uid: str, raw: bytes) -> dict[str, str]:
    message = message_from_bytes(raw)
    body = ""
    parts = message.walk() if message.is_multipart() else (message,)
    for part in parts:
        if part.get_content_type() == "text/plain" and part.get_content_disposition() != "attachment":
            payload = part.get_payload(decode=True)
            if isinstance(payload, bytes):
                body = payload.decode(part.get_content_charset() or "utf-8", "replace")
                break
            if isinstance(payload, str) and payload:
                body = payload
                break
    date = message.get("Date", "")
    try: date = parsedate_to_datetime(date).isoformat()
    except (TypeError, ValueError, OverflowError): pass
    return {"message_id": uid, "from": str(message.get("From", "")), "to": str(message.get("To", "")),
            "subject": str(message.get("Subject", "")), "date": date, "body": body}


def _message_date_key(message: dict[str, str]) -> datetime:
    try:
        date = datetime.fromisoformat(message.get("date", ""))
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    if date.tzinfo is None:
        date = date.replace(tzinfo=timezone.utc)
    return date.astimezone(timezone.utc)
