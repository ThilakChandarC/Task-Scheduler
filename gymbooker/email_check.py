"""Optional, read-only IMAP check for the booking confirmation e-mail.

The gym's own instructions say to verify the confirmation mail. When enabled,
this is used (a) to settle an UNCERTAIN submission automatically and (b) to
obtain a confirmation reference (the e-mail's Message-ID) when the page does
not expose one. Mailbox access is read-only (EXAMINE); nothing is modified.
"""

from __future__ import annotations

import email
import imaplib
import os
import re
import time as _time
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import Message
from email.utils import parsedate_to_datetime
from html import unescape
from typing import List, Optional, Tuple

from .config import EmailSettings
from .logutil import EventLog
from .timeutil import MONTHS

_DE_MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli",
              "August", "September", "Oktober", "November", "Dezember"]


def date_patterns(d: date) -> List[re.Pattern]:
    """Common renderings of a date in English/German confirmation e-mails."""
    mon, mon3, de = MONTHS[d.month - 1], MONTHS[d.month - 1][:3], _DE_MONTHS[d.month - 1]
    raw = [
        rf"\b{mon} {d.day}\b", rf"\b{mon3}\.? {d.day}\b",
        rf"\b{d.day} {mon}\b", rf"\b{d.day} {mon3}\b",
        rf"\b{d.day}\. ?{de}\b", rf"\b{d.day}\. ?{de[:3]}\b",
        rf"\b{d.isoformat()}\b",
        rf"\b0?{d.day}\.0?{d.month}\.{d.year}\b",
        rf"\b0?{d.month}/0?{d.day}/{d.year}\b",
        rf"\b0?{d.day}/0?{d.month}/{d.year}\b",
    ]
    return [re.compile(p, re.I) for p in raw]


def _decode(value: Optional[str]) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:  # noqa: BLE001
        return value


def _text_of(msg: Message) -> str:
    chunks = []
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype not in ("text/plain", "text/html", "text/calendar"):
            continue
        try:
            payload = part.get_payload(decode=True) or b""
            text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            continue
        if ctype == "text/html":
            text = unescape(re.sub(r"<[^>]+>", " ", text))
        chunks.append(text)
    return re.sub(r"\s+", " ", " ".join(chunks))


def message_matches(msg: Message, settings: EmailSettings, target: date,
                    not_before: datetime) -> bool:
    sender = _decode(msg.get("From")).lower()
    if settings.sender_contains and settings.sender_contains.lower() not in sender:
        return False
    try:
        sent = parsedate_to_datetime(msg.get("Date"))
        if sent.tzinfo is None:
            sent = sent.replace(tzinfo=timezone.utc)
        if sent < not_before:
            return False
    except (TypeError, ValueError):
        pass
    haystack = _decode(msg.get("Subject")) + " " + _text_of(msg)
    if settings.subject_contains and settings.subject_contains.lower() not in haystack.lower():
        return False
    return any(p.search(haystack) for p in date_patterns(target))


def _imap_since(d: datetime) -> str:
    return f"{d.day:02d}-{MONTHS[d.month - 1][:3]}-{d.year}"  # locale-independent


def _check_once(settings: EmailSettings, password: str, target: date,
                not_before: datetime) -> Optional[str]:
    with imaplib.IMAP4_SSL(settings.imap_host, settings.imap_port, timeout=30) as imap:
        imap.login(settings.username, password)
        imap.select(settings.mailbox, readonly=True)
        criteria: Tuple[str, ...] = ("SINCE", _imap_since(not_before - timedelta(days=1)))
        if settings.sender_contains:
            criteria += ("FROM", f'"{settings.sender_contains}"')
        typ, data = imap.search(None, *criteria)
        if typ != "OK" or not data or not data[0]:
            return None
        for num in reversed(data[0].split()[-25:]):
            typ, parts = imap.fetch(num, "(BODY.PEEK[])")
            if typ != "OK" or not parts or not isinstance(parts[0], tuple):
                continue
            msg = email.message_from_bytes(parts[0][1])
            if message_matches(msg, settings, target, not_before):
                return (msg.get("Message-ID") or "").strip() or f"EMAIL-{num.decode()}"
    return None


def find_confirmation(settings: EmailSettings, target: date, submitted_at: datetime,
                      log: EventLog, wait_seconds: Optional[float] = None) -> Optional[str]:
    password = os.environ.get(settings.password_env, "")
    if not password:
        log.warning("email.no_password", env_var=settings.password_env)
        return None
    not_before = submitted_at.astimezone(timezone.utc) - timedelta(minutes=2)
    end = _time.monotonic() + (settings.wait_seconds if wait_seconds is None else wait_seconds)
    checks = 0
    while True:
        checks += 1
        try:
            ref = _check_once(settings, password, target, not_before)
            if ref:
                log.info("email.confirmation_found", checks=checks)
                return ref
        except (imaplib.IMAP4.error, OSError) as exc:
            log.warning("email.check_failed", error=str(exc)[:200])
        if _time.monotonic() >= end:
            log.warning("email.confirmation_not_found", checks=checks)
            return None
        _time.sleep(settings.poll_interval_seconds)
