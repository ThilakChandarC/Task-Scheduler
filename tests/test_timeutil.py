from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

import pytest

from gymbooker.timeutil import (
    day_bounds_ms, dialog_date_label, epoch_ms, list_label, local_dt, next_occurrence,
    parse_dialog_slot, parse_time_label, target_date_for,
)

TZ = ZoneInfo("Europe/Berlin")


def test_epoch_matches_live_page_attributes():
    # values read from button[data-date-time] on the live page (2026-11-26)
    assert epoch_ms(local_dt(date(2026, 11, 28), time(19, 0), TZ)) == 1795888800000
    assert epoch_ms(local_dt(date(2026, 11, 28), time(20, 30), TZ)) == 1795894200000
    assert epoch_ms(local_dt(date(2026, 11, 26), time(8, 30), TZ)) == 1795678200000


@pytest.mark.parametrize("d, t, utc", [
    (date(2027, 1, 15), time(19, 0), datetime(2027, 1, 15, 18, 0, tzinfo=timezone.utc)),   # CET
    (date(2027, 7, 15), time(19, 0), datetime(2027, 7, 15, 17, 0, tzinfo=timezone.utc)),   # CEST
    (date(2027, 3, 28), time(19, 0), datetime(2027, 3, 28, 17, 0, tzinfo=timezone.utc)),   # DST starts that night
    (date(2027, 10, 31), time(20, 30), datetime(2027, 10, 31, 19, 30, tzinfo=timezone.utc)),  # DST ends
])
def test_slot_epoch_across_dst(d, t, utc):
    assert epoch_ms(local_dt(d, t, TZ)) == int(utc.timestamp() * 1000)


@pytest.mark.parametrize("now, expected", [
    (datetime(2026, 11, 27, 0, 0, 1, tzinfo=TZ), date(2026, 11, 29)),
    (datetime(2026, 11, 29, 0, 0, 1, tzinfo=TZ), date(2026, 12, 1)),     # month boundary
    (datetime(2026, 12, 30, 0, 0, 1, tzinfo=TZ), date(2027, 1, 1)),      # year boundary
    (datetime(2028, 2, 27, 0, 0, 1, tzinfo=TZ), date(2028, 2, 29)),      # leap day
    (datetime(2027, 3, 28, 0, 0, 1, tzinfo=TZ), date(2027, 3, 30)),      # run on DST-start day
    (datetime(2027, 3, 26, 0, 0, 1, tzinfo=TZ), date(2027, 3, 28)),      # target is DST-start day
    (datetime(2027, 10, 31, 0, 0, 1, tzinfo=TZ), date(2027, 11, 2)),     # run on DST-end day
])
def test_target_date_calendar_days(now, expected):
    assert target_date_for(now, 2) == expected


def test_target_uses_berlin_date_not_utc():
    # 00:00:01 Berlin is still the previous day in UTC
    now_utc = datetime(2026, 11, 26, 23, 0, 1, tzinfo=timezone.utc)
    assert target_date_for(now_utc.astimezone(TZ), 2) == date(2026, 11, 29)


def test_day_bounds_on_dst_days_are_23_and_25_hours():
    s, e = day_bounds_ms(date(2027, 3, 28), TZ)
    assert (e - s) == 23 * 3600 * 1000
    s, e = day_bounds_ms(date(2027, 10, 31), TZ)
    assert (e - s) == 25 * 3600 * 1000


def test_next_occurrence():
    before = datetime(2026, 11, 26, 23, 59, 30, tzinfo=TZ)
    assert next_occurrence(before, time(0, 0, 1), TZ) == datetime(2026, 11, 27, 0, 0, 1, tzinfo=TZ)
    after = datetime(2026, 11, 27, 0, 0, 2, tzinfo=TZ)
    assert next_occurrence(after, time(0, 0, 1), TZ) == datetime(2026, 11, 28, 0, 0, 1, tzinfo=TZ)
    # across DST change: still 00:00:01 local wall clock
    assert next_occurrence(datetime(2027, 3, 27, 23, 59, tzinfo=TZ), time(0, 0, 1), TZ).utcoffset().total_seconds() == 3600
    assert next_occurrence(datetime(2027, 3, 28, 23, 59, tzinfo=TZ), time(0, 0, 1), TZ).utcoffset().total_seconds() == 7200


def test_labels_match_live_page():
    assert list_label(date(2026, 11, 28)) == "Saturday, November 28, 2026"
    assert dialog_date_label(date(2026, 11, 28)) == "Saturday, November 28"


@pytest.mark.parametrize("label, expected", [
    ("7:00pm", time(19, 0)), ("8:30pm", time(20, 30)), ("8:30am", time(8, 30)),
    ("12:00pm", time(12, 0)), ("12:30am", time(0, 30)), ("7 PM", time(19, 0)),
    ("19:00", time(19, 0)), ("20.30", time(20, 30)), ("nonsense", None), ("25:00", None),
])
def test_parse_time_label(label, expected):
    assert parse_time_label(label) == expected


@pytest.mark.parametrize("text, expected_date, expected_time", [
    ("Saturday, November 28 · 10:00 – 11:30am", "Saturday, November 28", time(10, 0)),  # live page
    ("Saturday, November 28 · 7:00 – 8:30pm", "Saturday, November 28", time(19, 0)),
    ("Saturday, November 28 · 8:30 – 10:00pm", "Saturday, November 28", time(20, 30)),
    ("Friday, November 27 · 11:30am – 1:00pm", "Friday, November 27", time(11, 30)),
    ("Friday, November 27 · 11:30 – 1:00pm", "Friday, November 27", time(11, 30)),
    ("Friday, November 27 · 12:00 – 1:30pm", "Friday, November 27", time(12, 0)),
    ("Samstag, 28. November · 19:00 – 20:30", "Samstag, 28. November", time(19, 0)),
])
def test_parse_dialog_slot(text, expected_date, expected_time):
    full = "Allmandring 1 Gym Booking\n" + text + "\n(GMT+01:00) Central European Time - Berlin"
    assert parse_dialog_slot(full) == (expected_date, expected_time)
