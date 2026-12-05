#!/usr/bin/env python3
"""Daily gym slot booker for a Google Calendar appointment page.

Usage:
  python booker.py [run] [--dry-run] [--prewarm]     book today+2 (default command)
  python booker.py check                             show computed dates/timestamps
  python booker.py history [--limit N]               bookings and recent runs
  python booker.py resolve --date YYYY-MM-DD --status CONFIRMED|REJECTED [--time HH:MM]
                                                     settle a VERIFY_REQUIRED date, or
                                                     register a manual booking

Exit codes: 0 SUCCESS/ALREADY_BOOKED/NO_AVAILABILITY, 1 FAILED,
            2 VERIFY_REQUIRED, 75 another instance running.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).resolve().parent / "config.toml"


def _print(obj) -> None:
    if sys.stdout is None:  # pythonw.exe (Windows, no console): results.jsonl has it
        return
    sys.stdout.write(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")
    sys.stdout.flush()


def _config_error_result(message: str) -> dict:
    from zoneinfo import ZoneInfo

    tz = "Europe/Berlin"
    now = datetime.now(ZoneInfo(tz))
    return {
        "execution_time": now.strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": tz,
        "target_appointment_date": None,
        "booking_status": "FAILED",
        "preferred_time": None,
        "booked_time": None,
        "fallback_used": False,
        "customer": None,
        "confirmation_reference": None,
        "error_message": f"CONFIG_ERROR: {message}",
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Automated daily gym appointment booking")
    parser.add_argument("--config", default=os.environ.get("GYM_BOOKER_CONFIG", str(DEFAULT_CONFIG)),
                        help="path to config.toml (env: GYM_BOOKER_CONFIG)")
    parser.add_argument("--quiet", action="store_true", help="no log lines on stderr")
    sub = parser.add_subparsers(dest="cmd")

    run = sub.add_parser("run", help="book the slot for today + days_ahead (default)")
    run.add_argument("--dry-run", action="store_true",
                     help="do everything except clicking Book")
    run.add_argument("--prewarm", action="store_true",
                     help="start early, load the page, then wait for release_time")
    run.add_argument("--target-date", help="YYYY-MM-DD; only allowed with --dry-run")

    sub.add_parser("check", help="print computed target date, slot timestamps and paths")

    hist = sub.add_parser("history", help="show stored bookings and recent runs")
    hist.add_argument("--limit", type=int, default=15)

    res = sub.add_parser("resolve", help="manually settle a date (after checking the e-mail)")
    res.add_argument("--date", required=True, help="target date YYYY-MM-DD")
    res.add_argument("--status", required=True, choices=["CONFIRMED", "REJECTED"])
    res.add_argument("--time", help="HH:MM (required if the date has no row yet)")
    res.add_argument("--reference", help="confirmation reference, if known")
    res.add_argument("--note", help="free-text note")

    parser.set_defaults(cmd="run", dry_run=False, prewarm=False, target_date=None)
    args = parser.parse_args(argv)

    from gymbooker.config import ConfigError, load_config

    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        if args.cmd == "run":
            _print(_config_error_result(str(exc)))
        else:
            print(f"config error: {exc}", file=sys.stderr)
        return 1

    if args.cmd == "run":
        import signal

        from gymbooker.runner import RunOptions, execute

        # systemd/Task Scheduler stop -> clean shutdown (browser closed, result written).
        # A claimed-but-unconfirmed booking stays SUBMITTING and blocks re-booking.
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))

        target = None
        if args.target_date:
            if not args.dry_run:
                parser.error("--target-date is only allowed together with --dry-run")
            target = date.fromisoformat(args.target_date)
        result = execute(cfg, RunOptions(dry_run=args.dry_run, prewarm=args.prewarm,
                                         target_override=target, log_to_stderr=not args.quiet))
        code = result.pop("_exit_code", 1)
        _print(result)
        return code

    if args.cmd == "check":
        from gymbooker.timeutil import (epoch_ms, local_dt, next_occurrence, parse_hhmm,
                                        target_date_for)

        tz = cfg.booking.tz
        now = datetime.now(tz)
        tgt = target_date_for(now, cfg.booking.days_ahead)
        nxt = next_occurrence(now, parse_hhmm(cfg.booking.release_time), tz)
        info = {
            "config": str(cfg.source),
            "now": now.isoformat(timespec="seconds"),
            "target_date_if_run_now": tgt.isoformat(),
            "next_release": nxt.isoformat(),
            "target_date_at_next_release": target_date_for(nxt, cfg.booking.days_ahead).isoformat(),
            "slots": {
                t: {"local": local_dt(tgt, parse_hhmm(t), tz).isoformat(),
                    "data_date_time": epoch_ms(local_dt(tgt, parse_hhmm(t), tz))}
                for t in (cfg.booking.preferred_time, cfg.booking.fallback_time)
            },
            "database": str(cfg.storage.database),
            "results_file": str(cfg.storage.results_file),
            "log_file": str(cfg.storage.log_file),
            "email_verification": cfg.email.enabled,
        }
        _print(info)
        return 0

    from gymbooker.db import BookingDB

    tz = cfg.booking.tz
    db = BookingDB(cfg.storage.database, lambda: datetime.now(tz).isoformat(timespec="seconds"))
    try:
        if args.cmd == "history":
            _print({"bookings": db.list_bookings(args.limit), "runs": db.list_runs(args.limit)})
            return 0
        if args.cmd == "resolve":
            from gymbooker.timeutil import fmt_hhmm, parse_hhmm

            t = fmt_hhmm(parse_hhmm(args.time)) if args.time else None
            db.resolve(date.fromisoformat(args.date), args.status, t, args.reference, args.note)
            _print({"resolved": db.get_booking(date.fromisoformat(args.date)).__dict__})
            return 0
    finally:
        db.close()
    return 1


if __name__ == "__main__":
    sys.exit(main())
