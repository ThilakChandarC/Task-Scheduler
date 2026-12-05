"""End-to-end runs of the real Playwright flow against the local mock page."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from gymbooker.db import BookingDB
from gymbooker.locking import SingleInstanceLock
from gymbooker.runner import RunOptions, execute
from mock_site import DEFAULT_TIMES, MockServer, MockState

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 11, 27, 0, 0, 1, tzinfo=TZ)
TARGET = date(2026, 11, 29)

SPEC_KEYS = ["execution_time", "timezone", "target_appointment_date", "booking_status",
             "preferred_time", "booked_time", "fallback_used", "customer",
             "confirmation_reference", "error_message"]


def run(cfg, **kw):
    kw.setdefault("now", NOW)
    kw.setdefault("log_to_stderr", False)
    result = execute(cfg, RunOptions(**kw))
    code = result.pop("_exit_code")
    return result, code


def state(**kw):
    return MockState(today=NOW.date(), target=TARGET, **kw)


def db_row(cfg):
    db = BookingDB(cfg.storage.database, lambda: "")
    try:
        return db.get_booking(TARGET)
    finally:
        db.close()


def test_books_preferred_slot_and_output_shape(make_cfg):
    st = state(event_link=True)
    with MockServer(st) as srv:
        cfg = make_cfg(srv.url)
        r, code = run(cfg)
    assert list(r.keys()) == SPEC_KEYS
    assert r["booking_status"] == "SUCCESS" and code == 0
    assert r["execution_time"] == "2026-11-27 00:00:01"
    assert r["target_appointment_date"] == "2026-11-29"
    assert (r["booked_time"], r["fallback_used"]) == ("19:00", False)
    assert r["confirmation_reference"] == "EVT1795975200000"  # 1795888800000 + 1 day
    assert r["customer"]["membership_id"] == "THCHA000143"
    assert len(st.bookings) == 1
    b = st.bookings[0]
    assert (b["hhmm"], b["first"], b["last"], b["email"], b["member"]) == (
        "19:00", "Thilak Chandar", "Chandrasekar", "thilakchandar.tc@gmail.com", "THCHA000143")
    assert db_row(cfg).state == "CONFIRMED"


def test_second_run_same_date_is_already_booked(make_cfg):
    st = state()
    with MockServer(st) as srv:
        cfg = make_cfg(srv.url)
        run(cfg)
        r, code = run(cfg)
    assert r["booking_status"] == "ALREADY_BOOKED" and code == 0
    assert r["booked_time"] == "19:00"
    assert len(st.bookings) == 1


def test_fallback_when_1900_not_offered(make_cfg):
    st = state(target_times=[t for t in DEFAULT_TIMES if t != "19:00"])
    with MockServer(st) as srv:
        r, _ = run(make_cfg(srv.url))
    assert (r["booking_status"], r["booked_time"], r["fallback_used"]) == ("SUCCESS", "20:30", True)
    assert [b["hhmm"] for b in st.bookings] == ["20:30"]
    assert r["confirmation_reference"].startswith("LOCAL-20261129-2030-")  # no event link shown


def test_no_availability_books_nothing(make_cfg):
    st = state(target_times=["08:30", "10:00", "17:30"])
    with MockServer(st) as srv:
        r, code = run(make_cfg(srv.url))
    assert r["booking_status"] == "NO_AVAILABILITY" and code == 0
    assert r["booked_time"] is None and st.bookings == []
    assert "offered: 08:30, 10:00, 17:30" in r["error_message"]


def test_1900_taken_at_submit_then_fallback(make_cfg):
    st = state(book_behaviour={"19:00": "taken"})
    with MockServer(st) as srv:
        cfg = make_cfg(srv.url)
        r, _ = run(cfg)
    assert (r["booking_status"], r["booked_time"], r["fallback_used"]) == ("SUCCESS", "20:30", True)
    assert [b["hhmm"] for b in st.bookings] == ["19:00", "20:30"]
    assert db_row(cfg).slot_time == "20:30"


def test_uncertain_submit_never_tries_fallback(make_cfg):
    st = state(book_behaviour={"19:00": "hang"})
    with MockServer(st) as srv:
        cfg = make_cfg(srv.url)
        r, code = run(cfg)
        assert r["booking_status"] == "VERIFY_REQUIRED" and code == 2
        assert r["booked_time"] == "19:00"
        assert "Fallback NOT attempted" in r["error_message"]
        assert [b["hhmm"] for b in st.bookings] == ["19:00"]
        # a re-run for the same date must not submit again
        r2, code2 = run(cfg)
        assert r2["booking_status"] == "VERIFY_REQUIRED" and code2 == 2
        assert len(st.bookings) == 1
        # after a human marks it REJECTED, booking is allowed again
        db = BookingDB(cfg.storage.database, lambda: "x")
        db.resolve(TARGET, "REJECTED", None, None, "checked inbox, nothing")
        db.close()
        st.book_behaviour = {}
        r3, _ = run(cfg)
    assert r3["booking_status"] == "SUCCESS" and r3["booked_time"] == "19:00"


def test_error_after_submit_is_treated_as_uncertain(make_cfg):
    st = state(book_behaviour={"19:00": "error"})
    with MockServer(st) as srv:
        r, _ = run(make_cfg(srv.url))
    assert r["booking_status"] == "VERIFY_REQUIRED"
    assert len(st.bookings) == 1


def test_captcha_is_not_bypassed(make_cfg):
    st = state(captcha=True)
    with MockServer(st) as srv:
        cfg = make_cfg(srv.url)
        r, code = run(cfg)
    assert r["booking_status"] == "FAILED" and code == 1
    assert "CAPTCHA" in r["error_message"]
    assert st.bookings == []
    assert db_row(cfg).state == "REJECTED"


def test_dialog_mismatch_refuses_to_book(make_cfg):
    st = state(dialog_time_shift_minutes=60)
    with MockServer(st) as srv:
        r, _ = run(make_cfg(srv.url))
    assert r["booking_status"] == "FAILED"
    assert r["error_message"].startswith("VALIDATION_FAILED")
    assert st.bookings == []


def test_waits_for_slot_release(make_cfg):
    st = state(hide_target_until_load=2)
    with MockServer(st) as srv:
        r, _ = run(make_cfg(srv.url))
    assert r["booking_status"] == "SUCCESS" and st.loads >= 3


def test_release_never_happens(make_cfg):
    st = state(hide_target_until_load=10_000)
    with MockServer(st) as srv:
        r, _ = run(make_cfg(srv.url, release_poll_seconds=1.5))
    assert r["booking_status"] == "NO_AVAILABILITY"
    assert "No slots were published" in r["error_message"]


def test_concurrent_run_is_rejected(make_cfg):
    st = state()
    with MockServer(st) as srv:
        cfg = make_cfg(srv.url)
        lock = SingleInstanceLock(cfg.storage.lock_file)
        assert lock.acquire()
        try:
            r, code = run(cfg)
        finally:
            lock.release()
    assert r["booking_status"] == "FAILED" and code == 75
    assert r["error_message"].startswith("CONCURRENT_RUN")
    assert st.bookings == []


def test_dry_run_never_submits(make_cfg):
    st = state()
    with MockServer(st) as srv:
        cfg = make_cfg(srv.url)
        r, code = run(cfg, dry_run=True)
    assert r["booking_status"] == "DRY_RUN" and r["dry_run"] is True and code == 0
    assert r["booked_time"] == "19:00"
    assert st.bookings == [] and db_row(cfg) is None


def test_crash_after_claim_blocks_rebooking(make_cfg):
    st = state()
    with MockServer(st) as srv:
        cfg = make_cfg(srv.url)
        db = BookingDB(cfg.storage.database, lambda: "t")
        assert db.claim(TARGET, "19:00", "crashed-run")   # left in SUBMITTING
        db.close()
        r, _ = run(cfg)
    assert r["booking_status"] == "VERIFY_REQUIRED"
    assert st.bookings == []


def test_page_structure_change_fails_cleanly(make_cfg):
    st = state(broken=True)
    with MockServer(st) as srv:
        r, _ = run(make_cfg(srv.url, navigation_timeout_ms=1500))
    assert r["booking_status"] == "FAILED"
    assert r["error_message"].startswith("PAGE_CHANGED")
    assert st.bookings == []


def test_network_failure_retries_then_fails(make_cfg):
    cfg = make_cfg("http://127.0.0.1:9/schedule")  # nothing listens on port 9
    r, code = run(cfg)
    assert r["booking_status"] == "FAILED" and code == 1
    assert r["error_message"].startswith("TRANSIENT") and "after 2 attempt(s)" in r["error_message"]
    log = cfg.storage.log_file.read_text()
    assert log.count('"event": "attempt.failed"') == 2 and '"event": "retry.backoff"' in log


def test_month_boundary_target(make_cfg):
    now = datetime(2026, 11, 29, 0, 0, 1, tzinfo=TZ)
    st = MockState(today=now.date(), target=date(2026, 12, 1))
    with MockServer(st) as srv:
        r, _ = run(make_cfg(srv.url), now=now)
    assert (r["booking_status"], r["target_appointment_date"]) == ("SUCCESS", "2026-12-01")


def test_logs_contain_no_personal_data(make_cfg):
    st = state(book_behaviour={"19:00": "error"})
    with MockServer(st) as srv:
        cfg = make_cfg(srv.url)
        run(cfg)
    text = cfg.storage.log_file.read_text().lower()
    for secret in ("thilak", "chandrasekar", "thilakchandar.tc", "thcha000143"):
        assert secret not in text
    assert "t***@gmail.com" in text
