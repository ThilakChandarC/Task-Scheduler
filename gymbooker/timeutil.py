"""Date/time helpers. Everything is computed in an explicit IANA time zone
(Europe/Berlin by default) via zoneinfo, so CET/CEST changes are handled
without relying on the operating system's local time zone."""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, tzinfo
from typing import Optional, Tuple

# English names are hard-coded on purpose: strftime("%A") follows the OS
# locale (e.g. German on a German Windows install) while the booking page is
# forced to English.
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
]


def parse_hhmm(value: str) -> time:
    """Parse 'HH:MM' or 'HH:MM:SS' (24h)."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*", value or "")
    if not m:
        raise ValueError(f"invalid time {value!r}, expected HH:MM")
    h, mi, s = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
    return time(h, mi, s)


def fmt_hhmm(t: Optional[time]) -> Optional[str]:
    return None if t is None else f"{t.hour:02d}:{t.minute:02d}"


def local_dt(d: date, t: time, tz: tzinfo) -> datetime:
    """Wall-clock date+time in tz. zoneinfo picks the correct UTC offset
    (CET +01:00 / CEST +02:00) for that specific date."""
    return datetime(d.year, d.month, d.day, t.hour, t.minute, t.second, tzinfo=tz)


def epoch_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        raise ValueError("naive datetime")
    return int(round(dt.timestamp() * 1000))


def target_date_for(now_local: datetime, days_ahead: int) -> date:
    """Calendar-day arithmetic: today's local date + N days (not now + N*24h)."""
    if now_local.tzinfo is None:
        raise ValueError("naive datetime")
    return now_local.date() + timedelta(days=days_ahead)


def day_bounds_ms(d: date, tz: tzinfo) -> Tuple[int, int]:
    """[start, end) epoch-ms of a local calendar day (23h/25h on DST days)."""
    start = local_dt(d, time(0, 0), tz)
    end = local_dt(d + timedelta(days=1), time(0, 0), tz)
    return epoch_ms(start), epoch_ms(end)


def next_occurrence(now_local: datetime, t: time, tz: tzinfo) -> datetime:
    """Next wall-clock occurrence of t (strictly after now)."""
    now_local = now_local.astimezone(tz)
    candidate = local_dt(now_local.date(), t, tz)
    if candidate <= now_local:
        candidate = local_dt(now_local.date() + timedelta(days=1), t, tz)
    return candidate


def list_label(d: date) -> str:
    """aria-label of the per-day slot list, e.g. 'Saturday, November 28, 2026'."""
    return f"{WEEKDAYS[d.weekday()]}, {MONTHS[d.month - 1]} {d.day}, {d.year}"


def dialog_date_label(d: date) -> str:
    """Date as shown in the booking dialog, e.g. 'Saturday, November 28'."""
    return f"{WEEKDAYS[d.weekday()]}, {MONTHS[d.month - 1]} {d.day}"


def grid_label_regex(d: date) -> str:
    """Month-grid day button label: '28, Saturday' or 'December 1, Tuesday'."""
    return rf"^(?:{MONTHS[d.month - 1]} )?{d.day}, {WEEKDAYS[d.weekday()]}\b"


_LABEL_12H = re.compile(r"^\s*(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s*m?\.?\s*$", re.I)
_LABEL_24H = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*(?:uhr)?\s*$", re.I)


def _to_24h(h: int, m: int, meridiem: Optional[str]) -> Optional[time]:
    if meridiem:
        if not 1 <= h <= 12:
            return None
        h = (h % 12) + (12 if meridiem.lower().startswith("p") else 0)
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return time(h, m)


def parse_time_label(label: str) -> Optional[time]:
    """'7:00pm' -> 19:00, '8:30 PM' -> 20:30, '19:00' -> 19:00."""
    label = (label or "").strip()
    m = _LABEL_12H.match(label)
    if m:
        return _to_24h(int(m.group(1)), int(m.group(2) or 0), m.group(3))
    m = _LABEL_24H.match(label)
    if m:
        return _to_24h(int(m.group(1)), int(m.group(2)), None)
    return None


# "Saturday, November 28 · 7:00 – 8:30pm"  /  "Saturday, November 28 · 19:00 – 20:30"
_DIALOG_SLOT = re.compile(
    r"(?P<date>[^\n·]+?)\s*·\s*"
    r"(?P<sh>\d{1,2})(?:[:.](?P<sm>\d{2}))?\s*(?P<sap>[ap]\.?\s*m\.?)?\s*"
    r"[–—-]\s*"
    r"(?P<eh>\d{1,2})(?:[:.](?P<em>\d{2}))?\s*(?P<eap>[ap]\.?\s*m\.?)?",
    re.I,
)


def parse_dialog_slot(text: str) -> Optional[Tuple[str, time]]:
    """Extract (date text, start time) from the booking dialog's summary line."""
    m = _DIALOG_SLOT.search(text or "")
    if not m:
        return None
    sh, sm = int(m.group("sh")), int(m.group("sm") or 0)
    eh = int(m.group("eh"))
    sap, eap = m.group("sap"), m.group("eap")
    if sap is None and eap is not None:
        # "7:00 – 8:30pm": start shares the end's meridiem unless it wraps
        # ("11:30 – 1:00pm" means 11:30am).
        s12, e12 = sh % 12, eh % 12
        if s12 <= e12:
            sap = eap
        else:
            sap = "am" if eap.lower().startswith("p") else "pm"
    start = _to_24h(sh, sm, sap)
    if start is None:
        return None
    return m.group("date").strip(), start
