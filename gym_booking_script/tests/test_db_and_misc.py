import email
import json
import logging
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from gymbooker.config import EmailSettings
from gymbooker.db import BookingDB
from gymbooker.email_check import message_matches
from gymbooker.locking import SingleInstanceLock
from gymbooker.logutil import mask_email, setup_logging

TZ = ZoneInfo("Europe/Berlin")
D = date(2026, 11, 29)


def _db(tmp_path):
    return BookingDB(tmp_path / "b.sqlite3", lambda: datetime.now(TZ).isoformat())


def test_claim_is_exclusive(tmp_path):
    db = _db(tmp_path)
    assert db.claim(D, "19:00", "run1") is True
    assert db.claim(D, "20:30", "run2") is False          # SUBMITTING blocks
    db.set_state(D, "run1", "CONFIRMED", reference="R1")
    assert db.claim(D, "20:30", "run3") is False          # CONFIRMED blocks
    row = db.get_booking(D)
    assert (row.state, row.slot_time, row.confirmation_reference) == ("CONFIRMED", "19:00", "R1")


def test_rejected_can_be_reclaimed_and_verify_blocks(tmp_path):
    db = _db(tmp_path)
    assert db.claim(D, "19:00", "run1")
    db.set_state(D, "run1", "REJECTED", details="taken")
    assert db.claim(D, "20:30", "run1")                   # fallback in the same run
    db.set_state(D, "run1", "VERIFY_REQUIRED")
    assert not db.claim(D, "20:30", "run2")


def test_two_connections_cannot_both_claim(tmp_path):
    a, b = _db(tmp_path), _db(tmp_path)
    results = [a.claim(D, "19:00", "A"), b.claim(D, "19:00", "B")]
    assert results.count(True) == 1


def test_resolve_manual_booking_blocks_script(tmp_path):
    db = _db(tmp_path)
    db.resolve(D, "CONFIRMED", "19:00", "manual-ref", "booked by hand")
    assert db.get_booking(D).blocks_booking
    db.resolve(D, "REJECTED", None, None, "cancelled")
    assert not db.get_booking(D).blocks_booking
    assert db.claim(D, "19:00", "run9")


def test_lock_is_exclusive(tmp_path):
    l1, l2 = SingleInstanceLock(tmp_path / "x.lock"), SingleInstanceLock(tmp_path / "x.lock")
    assert l1.acquire()
    assert not l2.acquire()
    l1.release()
    assert l2.acquire()
    l2.release()


def test_log_redaction(tmp_path):
    log_file = tmp_path / "l.log"
    log = setup_logging(log_file, TZ, "r1",
                        ["Thilak Chandar", "Chandrasekar", "thilakchandar.tc@gmail.com", "THCHA000143"],
                        to_stderr=False)
    log.info("test", note="user Thilak Chandar thilakchandar.tc@gmail.com THCHA000143 chandrasekar",
             host="imap.gmail.com")
    try:
        raise ValueError("bad value THCHA000143")
    except ValueError:
        log.exception("boom")
    log.close()
    text = log_file.read_text()
    for secret in ("Thilak", "Chandar", "Chandrasekar", "thilakchandar", "THCHA000143"):
        assert secret.lower() not in text.lower()
    assert "imap.gmail.com" in text
    rec = json.loads(text.splitlines()[0])
    assert rec["event"] == "test" and rec["run_id"] == "r1" and rec["ts"].endswith("+01:00")
    assert mask_email("thilakchandar.tc@gmail.com") == "t***@gmail.com"


def _settings():
    return EmailSettings(True, "h", 993, "u", "E", "INBOX", "calendar", "Allmandring", 1, 1)


def _mail(subject, body, sent):
    m = email.message.EmailMessage()
    m["From"] = "Google Calendar <calendar-notification@google.com>"
    m["Subject"] = subject
    m["Date"] = email.utils.format_datetime(sent)
    m["Message-ID"] = "<abc@google.com>"
    m.set_content(body)
    return m


def test_email_matching():
    now = datetime(2026, 11, 27, 0, 0, 5, tzinfo=timezone.utc)
    ok = _mail("Booked: Allmandring 1 Gym Booking", "Sunday, Nov 29, 2026 7pm – 8:30pm", now)
    assert message_matches(ok, _settings(), D, now - timedelta(minutes=2))
    wrong_day = _mail("Booked: Allmandring 1 Gym Booking", "Sunday, Nov 30, 2026 7pm", now)
    assert not message_matches(wrong_day, _settings(), D, now - timedelta(minutes=2))
    old = _mail("Booked: Allmandring 1 Gym Booking", "Nov 29", now - timedelta(days=1))
    assert not message_matches(old, _settings(), D, now - timedelta(minutes=2))
    other = _mail("Newsletter", "Nov 29", now)
    assert not message_matches(other, _settings(), D, now - timedelta(minutes=2))
