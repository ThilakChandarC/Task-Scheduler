"""Orchestration of one execution. Produces exactly one result dict."""

from __future__ import annotations

import json
import os
import random
import time as _time
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time
from typing import Callable, Dict, Optional, Union

from playwright.sync_api import Error as PlaywrightError

from . import __version__
from .config import Config
from .db import BookingDB, BookingRow
from .email_check import find_confirmation
from .locking import SingleInstanceLock
from .logutil import EventLog, Redactor, setup_logging
from .page import (
    BookingError,
    BookingSession,
    Outcome,
    ScanResult,
    SlotUnavailableError,
    SubmitResult,
    TransientError,
    _short,
)
from .timeutil import fmt_hhmm, local_dt, next_occurrence, parse_hhmm, target_date_for

SUCCESS = "SUCCESS"
NO_AVAILABILITY = "NO_AVAILABILITY"
FAILED = "FAILED"
ALREADY_BOOKED = "ALREADY_BOOKED"
VERIFY_REQUIRED = "VERIFY_REQUIRED"
DRY_RUN = "DRY_RUN"  # only produced with --dry-run

EXIT_CODES = {SUCCESS: 0, ALREADY_BOOKED: 0, NO_AVAILABILITY: 0, DRY_RUN: 0,
              FAILED: 1, VERIFY_REQUIRED: 2}
EXIT_LOCKED = 75


@dataclass
class RunOptions:
    dry_run: bool = False
    prewarm: bool = False
    target_override: Optional[date] = None
    now: Optional[datetime] = None          # for tests
    log_to_stderr: bool = True
    session_factory: Callable[..., BookingSession] = BookingSession


class _ResultBuilder:
    def __init__(self, cfg: Config, started: datetime, target: date, preferred: time,
                 redactor: Redactor):
        self.cfg, self.started, self.target, self.preferred = cfg, started, target, preferred
        self.redactor = redactor

    def make(self, status: str, booked_time: Union[time, str, None] = None,
             fallback_used: bool = False, reference: Optional[str] = None,
             error: Optional[str] = None, dry_run: bool = False) -> Dict:
        if isinstance(booked_time, time):
            booked_time = fmt_hhmm(booked_time)
        result = {
            "execution_time": self.started.strftime("%Y-%m-%d %H:%M:%S"),
            "timezone": self.cfg.booking.timezone,
            "target_appointment_date": self.target.isoformat(),
            "booking_status": status,
            "preferred_time": fmt_hhmm(self.preferred),
            "booked_time": booked_time,
            "fallback_used": bool(fallback_used),
            "customer": self.cfg.customer.as_output(),
            "confirmation_reference": reference,
            "error_message": self.redactor.text(error) if error else None,
        }
        if dry_run:
            result["dry_run"] = True
        return result


def execute(cfg: Config, opts: Optional[RunOptions] = None) -> Dict:
    opts = opts or RunOptions()
    tz = cfg.booking.tz
    run_id = uuid.uuid4().hex[:12]
    t_start = _time.monotonic()
    started = (opts.now or datetime.now(tz)).astimezone(tz)
    cu = cfg.customer
    log = setup_logging(cfg.storage.log_file, tz, run_id,
                        [cu.first_name, cu.last_name, cu.email, cu.membership_id],
                        cfg.storage.log_max_bytes, cfg.storage.log_backups,
                        to_stderr=opts.log_to_stderr)
    preferred = parse_hhmm(cfg.booking.preferred_time)
    fallback = parse_hhmm(cfg.booking.fallback_time)
    release_t = parse_hhmm(cfg.booking.release_time)

    release_at: Optional[datetime] = None
    if opts.prewarm:
        nxt = next_occurrence(started, release_t, tz)
        wait = (nxt - started).total_seconds()
        if wait <= cfg.booking.prewarm_max_wait_seconds:
            release_at = nxt
        else:
            log.warning("prewarm.ignored", reason="release time too far away",
                        seconds_until_release=round(wait))
    target = opts.target_override or target_date_for(release_at or started, cfg.booking.days_ahead)
    rb = _ResultBuilder(cfg, started, target, preferred, log.redactor)

    log.info("run.start", version=__version__, pid=os.getpid(), target_date=target.isoformat(),
             preferred=fmt_hhmm(preferred), fallback=fmt_hhmm(fallback),
             dry_run=opts.dry_run, prewarm=release_at is not None,
             execution_time=started.isoformat(timespec="milliseconds"))
    if release_at is None:
        delay = (started - local_dt(started.date(), release_t, tz)).total_seconds()
        if delay > cfg.booking.late_start_warning_seconds:
            log.warning("run.late_start", seconds_after_release=round(delay, 1))

    lock = SingleInstanceLock(cfg.storage.lock_file)
    if not lock.acquire():
        result = rb.make(FAILED, error="CONCURRENT_RUN: another booking run is already in progress")
        log.warning("run.locked")
        _append_result(cfg, result, log)
        log.info("run.finish", status=FAILED, ms=int((_time.monotonic() - t_start) * 1000))
        log.close()
        result["_exit_code"] = EXIT_LOCKED
        return result

    db: Optional[BookingDB] = None
    result = rb.make(FAILED, error="INTERRUPTED: run was stopped before completing")
    try:
        db = BookingDB(cfg.storage.database,
                       lambda: datetime.now(tz).isoformat(timespec="seconds"))
        db.start_run(run_id, started, target)
        result = _Execution(cfg, opts, log, db, run_id, target, preferred, fallback,
                            release_at, rb).run()
    except Exception as exc:  # noqa: BLE001 - last line of defence
        log.exception("run.unexpected_error")
        result = rb.make(FAILED, error=f"UNEXPECTED: {type(exc).__name__}: {_short(exc)}")
    finally:
        if db is not None:
            try:
                db.finish_run(run_id, result)
            except Exception:  # noqa: BLE001
                log.exception("db.finish_run_failed")
            db.close()
        lock.release()
    _append_result(cfg, result, log)
    log.info("run.finish", status=result["booking_status"], booked_time=result["booked_time"],
             fallback_used=result["fallback_used"],
             reference=result["confirmation_reference"],
             error=result["error_message"], ms=int((_time.monotonic() - t_start) * 1000))
    log.close()
    result["_exit_code"] = EXIT_CODES.get(result["booking_status"], 1)
    return result


def _append_result(cfg: Config, result: Dict, log: EventLog) -> None:
    try:
        cfg.storage.results_file.parent.mkdir(parents=True, exist_ok=True)
        with open(cfg.storage.results_file, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({k: v for k, v in result.items() if not k.startswith("_")},
                                ensure_ascii=False) + "\n")
    except OSError as exc:
        log.warning("results_file.write_failed", error=str(exc))


class _Execution:
    def __init__(self, cfg: Config, opts: RunOptions, log: EventLog, db: BookingDB, run_id: str,
                 target: date, preferred: time, fallback: time,
                 release_at: Optional[datetime], rb: _ResultBuilder):
        self.cfg, self.opts, self.log, self.db = cfg, opts, log, db
        self.run_id, self.target = run_id, target
        self.preferred, self.fallback = preferred, fallback
        self.release_at = release_at
        self.rb = rb
        self.rejected: Dict[time, str] = {}

    # ------------------------------------------------------------------
    def run(self) -> Dict:
        existing = self.db.get_booking(self.target)
        if existing and existing.blocks_booking:
            return self._blocked(existing)
        if existing:
            self.log.info("db.previous_attempt", state=existing.state, slot=existing.slot_time)

        r = self.cfg.retry
        deadline = _time.monotonic() + r.run_deadline_seconds
        last: Optional[BaseException] = None
        attempt = 0
        for attempt in range(1, r.max_attempts + 1):
            if attempt > 1:
                delay = min(r.max_delay_seconds,
                            r.base_delay_seconds * r.backoff_factor ** (attempt - 2))
                delay *= random.uniform(0.85, 1.15)
                if _time.monotonic() + delay >= deadline:
                    self.log.warning("retry.deadline_reached", attempt=attempt)
                    break
                self.log.info("retry.backoff", attempt=attempt, delay_s=round(delay, 2))
                _time.sleep(delay)
            try:
                return self._attempt(attempt, deadline)
            except BookingError as exc:
                last = exc
                self.log.warning("attempt.failed", attempt=attempt, code=exc.code,
                                 error=str(exc), retryable=exc.retryable)
                if not exc.retryable:
                    return self.rb.make(FAILED, error=f"{exc.code}: {exc}")
            except PlaywrightError as exc:  # browser crash, launch failure, timeouts
                last = exc
                self.log.warning("attempt.failed", attempt=attempt, code="BROWSER",
                                 error=_short(exc), retryable=True)
        code = getattr(last, "code", "BROWSER")
        return self.rb.make(FAILED, error=f"{code}: {_short(last) if last else 'run deadline reached'}"
                                          f" (after {attempt} attempt(s))")

    # ------------------------------------------------------------------
    def _attempt(self, attempt: int, deadline: float) -> Dict:
        b = self.cfg.booking
        self.log.info("attempt.start", attempt=attempt)
        with self.opts.session_factory(self.cfg, self.log, self.run_id) as s:
            s.load()
            if self.release_at is not None:
                s.sleep_until(self.release_at)
                self.release_at = None
                s.load(reload=True)
            scan = s.wait_for_release(self.target, b.release_poll_seconds,
                                      b.release_poll_interval_seconds, deadline)
            while True:
                choice = self._choose(scan)
                if choice is None:
                    return self._no_availability(scan)
                is_fallback = choice == self.fallback
                slot = scan.slots[choice]
                self.log.info("slot.selected", time=fmt_hhmm(choice), fallback=is_fallback,
                              data_date_time=slot.ms)
                try:
                    dialog = s.open_slot(slot, self.target)
                except SlotUnavailableError as exc:
                    self._reject(choice, str(exc))
                    s.dismiss_dialog()
                    s.load(reload=True)
                    scan = s.scan(self.target)
                    continue
                s.fill_form(dialog, self.cfg.customer)

                if self.opts.dry_run:
                    s.screenshot("dry-run")
                    s.dismiss_dialog()
                    self.log.info("dry_run.stop_before_submit", time=fmt_hhmm(choice))
                    return self.rb.make(DRY_RUN, booked_time=choice, fallback_used=is_fallback,
                                        dry_run=True)

                if not self.db.claim(self.target, fmt_hhmm(choice), self.run_id):
                    existing = self.db.get_booking(self.target)
                    self.log.warning("booking.claim_refused",
                                     state=existing.state if existing else None)
                    if existing:
                        return self._blocked(existing)
                    raise TransientError("could not claim booking row")
                self.log.info("booking.claimed", time=fmt_hhmm(choice))

                res = s.submit(dialog)
                self.log.info("booking.outcome", outcome=res.outcome.value, reason=res.reason,
                              elapsed_ms=res.elapsed_ms)

                if res.outcome is Outcome.CONFIRMED:
                    return self._confirmed(s, choice, is_fallback, res)
                if res.outcome is Outcome.UNAVAILABLE:
                    self.db.set_state(self.target, self.run_id, "REJECTED", details=res.reason)
                    self._reject(choice, res.reason)
                    s.dismiss_dialog()
                    s.load(reload=True)
                    scan = s.scan(self.target)
                    continue
                if res.outcome is Outcome.NOT_SUBMITTED:
                    self.db.set_state(self.target, self.run_id, "REJECTED", details=res.reason)
                    if res.retryable:
                        raise TransientError(res.reason)
                    return self.rb.make(FAILED, error=res.reason)
                return self._uncertain(s, choice, is_fallback, res)

    def _choose(self, scan: ScanResult) -> Optional[time]:
        # Strict priority: 19:00, then 20:30 only if 19:00 is not bookable.
        if self.preferred not in self.rejected and self.preferred in scan.slots:
            return self.preferred
        if self.fallback not in self.rejected and self.fallback in scan.slots:
            return self.fallback
        return None

    def _reject(self, t: time, reason: str) -> None:
        self.rejected[t] = reason
        self.log.warning("slot.unavailable", time=fmt_hhmm(t), reason=reason)

    # ------------------------------------------------------------------
    def _no_availability(self, scan: ScanResult) -> Dict:
        p, f = fmt_hhmm(self.preferred), fmt_hhmm(self.fallback)
        if not scan.released:
            msg = (f"No slots were published for {self.target} within "
                   f"{self.cfg.booking.release_poll_seconds:.0f}s")
        else:
            offered = ", ".join(scan.times()) or "none"
            msg = f"Neither {p} nor {f} is available on {self.target} (offered: {offered})"
        if self.rejected:
            msg += "; " + "; ".join(f"{fmt_hhmm(t)}: {r}" for t, r in self.rejected.items())
        self.log.info("availability.none", detail=msg)
        return self.rb.make(NO_AVAILABILITY, error=msg)

    def _confirmed(self, s: BookingSession, choice: time, is_fallback: bool,
                   res: SubmitResult) -> Dict:
        shot = s.screenshot("confirmation")
        ref = res.reference
        if self.cfg.email.enabled:
            email_ref = find_confirmation(self.cfg.email, self.target, datetime.now(self.cfg.booking.tz),
                                          self.log)
            ref = ref or email_ref
        ref = ref or f"LOCAL-{self.target:%Y%m%d}-{choice:%H%M}-{self.run_id[:6].upper()}"
        self.db.set_state(self.target, self.run_id, "CONFIRMED", reference=ref,
                          details=json.dumps({"reason": res.reason, "screenshot": shot}))
        self.log.info("booking.confirmed", time=fmt_hhmm(choice), fallback=is_fallback,
                      reference=ref)
        return self.rb.make(SUCCESS, booked_time=choice, fallback_used=is_fallback, reference=ref)

    def _uncertain(self, s: BookingSession, choice: time, is_fallback: bool,
                   res: SubmitResult) -> Dict:
        self.db.set_state(self.target, self.run_id, "VERIFY_REQUIRED", details=res.reason)
        s.screenshot("uncertain")
        self.log.warning("booking.uncertain", time=fmt_hhmm(choice), reason=res.reason)
        if self.cfg.email.enabled:
            ref = find_confirmation(self.cfg.email, self.target, datetime.now(self.cfg.booking.tz),
                                    self.log)
            if ref:
                self.db.set_state(self.target, self.run_id, "CONFIRMED", reference=ref,
                                  details="verified via confirmation e-mail")
                self.log.info("booking.confirmed", time=fmt_hhmm(choice), via="email",
                              reference=ref)
                return self.rb.make(SUCCESS, booked_time=choice, fallback_used=is_fallback,
                                    reference=ref)
        msg = (f"Submitted {fmt_hhmm(choice)} but the outcome could not be verified "
               f"({res.reason}). Fallback NOT attempted to avoid a same-day double booking. "
               f"Check the confirmation e-mail, then run: python booker.py resolve "
               f"--date {self.target} --status CONFIRMED (or REJECTED)")
        return self.rb.make(VERIFY_REQUIRED, booked_time=choice, fallback_used=is_fallback,
                            error=msg)

    def _blocked(self, row: BookingRow) -> Dict:
        fb = row.slot_time == fmt_hhmm(self.fallback)
        if row.state == "CONFIRMED":
            self.log.info("booking.already_booked", slot=row.slot_time,
                          reference=row.confirmation_reference)
            return self.rb.make(ALREADY_BOOKED, booked_time=row.slot_time, fallback_used=fb,
                                reference=row.confirmation_reference)
        msg = (f"A previous attempt (run {row.run_id}) for {row.target_date} {row.slot_time} is in "
               f"state {row.state}; not booking again to avoid a double booking. Verify, then run: "
               f"python booker.py resolve --date {row.target_date} --status CONFIRMED (or REJECTED)")
        self.log.warning("booking.blocked_unverified", state=row.state, slot=row.slot_time)
        return self.rb.make(VERIFY_REQUIRED, booked_time=row.slot_time, fallback_used=fb,
                            reference=row.confirmation_reference, error=msg)
