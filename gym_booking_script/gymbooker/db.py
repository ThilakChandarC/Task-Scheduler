"""SQLite persistence: booking state per target date (duplicate prevention)
plus an audit row for every execution.

Duplicate-prevention model
--------------------------
`bookings` has exactly one row per target date. Before the Book button is
clicked the row is atomically claimed with state SUBMITTING (write-ahead
intent). If the process dies after clicking, the next run finds SUBMITTING
and refuses to book again for that date. Only REJECTED (definitively *not*
booked) can be re-claimed.

    SUBMITTING       -> click is about to happen / outcome not yet known
    CONFIRMED        -> booking confirmed                    (blocks re-booking)
    VERIFY_REQUIRED  -> outcome uncertain, human must verify (blocks re-booking)
    REJECTED         -> definitively not booked              (may be retried)
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

BLOCKING_STATES = ("SUBMITTING", "CONFIRMED", "VERIFY_REQUIRED")
ALL_STATES = BLOCKING_STATES + ("REJECTED",)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS bookings (
    target_date            TEXT PRIMARY KEY,           -- YYYY-MM-DD (Europe/Berlin)
    slot_time              TEXT NOT NULL,              -- HH:MM
    state                  TEXT NOT NULL
        CHECK (state IN ('SUBMITTING','CONFIRMED','VERIFY_REQUIRED','REJECTED')),
    confirmation_reference TEXT,
    run_id                 TEXT,
    details                TEXT,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    run_id                 TEXT PRIMARY KEY,
    started_at             TEXT NOT NULL,
    finished_at            TEXT,
    target_date            TEXT,
    booking_status         TEXT,
    booked_time            TEXT,
    fallback_used          INTEGER,
    confirmation_reference TEXT,
    error_message          TEXT,
    result_json            TEXT
);
CREATE INDEX IF NOT EXISTS idx_runs_target ON runs(target_date);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', '1');
"""


@dataclass(frozen=True)
class BookingRow:
    target_date: str
    slot_time: str
    state: str
    confirmation_reference: Optional[str]
    run_id: Optional[str]
    details: Optional[str]
    created_at: str
    updated_at: str

    @property
    def blocks_booking(self) -> bool:
        return self.state in BLOCKING_STATES


class BookingDB:
    def __init__(self, path: Path, now_iso):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._now_iso = now_iso  # callable -> ISO timestamp string
        # isolation_level=None: we manage transactions explicitly.
        self.conn = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=FULL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.executescript(_SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # ---- bookings ------------------------------------------------------
    def get_booking(self, target: date) -> Optional[BookingRow]:
        row = self.conn.execute(
            "SELECT * FROM bookings WHERE target_date = ?", (target.isoformat(),)
        ).fetchone()
        return BookingRow(**dict(row)) if row else None

    def claim(self, target: date, slot_time: str, run_id: str) -> bool:
        """Atomically reserve the date for this run. Returns False if another
        booking (or an unverified attempt) already exists for the date."""
        now = self._now_iso()
        with closing(self.conn.cursor()) as cur:
            cur.execute("BEGIN IMMEDIATE")
            try:
                cur.execute(
                    """
                    INSERT INTO bookings(target_date, slot_time, state, run_id,
                                         created_at, updated_at)
                    VALUES (?, ?, 'SUBMITTING', ?, ?, ?)
                    ON CONFLICT(target_date) DO UPDATE SET
                        slot_time = excluded.slot_time,
                        state = 'SUBMITTING',
                        run_id = excluded.run_id,
                        confirmation_reference = NULL,
                        details = NULL,
                        updated_at = excluded.updated_at
                    WHERE bookings.state = 'REJECTED'
                    """,
                    (target.isoformat(), slot_time, run_id, now, now),
                )
                claimed = cur.rowcount == 1
                cur.execute("COMMIT")
            except Exception:
                cur.execute("ROLLBACK")
                raise
        return claimed

    def set_state(self, target: date, run_id: str, state: str,
                  reference: Optional[str] = None, details: Optional[str] = None) -> None:
        if state not in ALL_STATES:
            raise ValueError(state)
        self.conn.execute(
            """UPDATE bookings
                  SET state = ?, confirmation_reference = COALESCE(?, confirmation_reference),
                      details = ?, updated_at = ?
                WHERE target_date = ? AND run_id = ?""",
            (state, reference, details, self._now_iso(), target.isoformat(), run_id),
        )

    def resolve(self, target: date, state: str, slot_time: Optional[str],
                reference: Optional[str], note: Optional[str]) -> None:
        """Manual override (e.g. after checking the confirmation e-mail, or to
        register a booking made by hand so the script won't book that date)."""
        if state not in ("CONFIRMED", "REJECTED"):
            raise ValueError("state must be CONFIRMED or REJECTED")
        existing = self.get_booking(target)
        slot = slot_time or (existing.slot_time if existing else None)
        if slot is None:
            raise ValueError("--time is required when no booking row exists for that date")
        now = self._now_iso()
        self.conn.execute(
            """INSERT INTO bookings(target_date, slot_time, state, confirmation_reference,
                                    run_id, details, created_at, updated_at)
               VALUES (?, ?, ?, ?, 'manual', ?, ?, ?)
               ON CONFLICT(target_date) DO UPDATE SET
                   slot_time = excluded.slot_time, state = excluded.state,
                   confirmation_reference = COALESCE(excluded.confirmation_reference,
                                                     bookings.confirmation_reference),
                   run_id = 'manual', details = excluded.details,
                   updated_at = excluded.updated_at""",
            (target.isoformat(), slot, state, reference, note or "manual resolution", now, now),
        )

    def list_bookings(self, limit: int = 30) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM bookings ORDER BY target_date DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ---- runs ----------------------------------------------------------
    def start_run(self, run_id: str, started_at: datetime, target: date) -> None:
        self.conn.execute(
            "INSERT INTO runs(run_id, started_at, target_date) VALUES (?, ?, ?)",
            (run_id, started_at.isoformat(timespec="seconds"), target.isoformat()),
        )

    def finish_run(self, run_id: str, result: Dict[str, Any]) -> None:
        self.conn.execute(
            """UPDATE runs SET finished_at = ?, booking_status = ?, booked_time = ?,
                      fallback_used = ?, confirmation_reference = ?, error_message = ?,
                      result_json = ?
                WHERE run_id = ?""",
            (
                self._now_iso(),
                result.get("booking_status"),
                result.get("booked_time"),
                int(bool(result.get("fallback_used"))),
                result.get("confirmation_reference"),
                result.get("error_message"),
                json.dumps(result, ensure_ascii=False),
                run_id,
            ),
        )

    def list_runs(self, limit: int = 30) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT run_id, started_at, target_date, booking_status, booked_time,
                      fallback_used, confirmation_reference, error_message
                 FROM runs ORDER BY started_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]
