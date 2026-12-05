"""Structured JSON-lines logging with automatic redaction of personal data."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, tzinfo
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterable, List

LOGGER_NAME = "gymbooker"
REDACTED = "[REDACTED]"


def mask_email(email: str) -> str:
    local, _, domain = (email or "").partition("@")
    return f"{local[:1]}***@{domain}" if domain else "***"


class Redactor:
    """Replaces any configured secret (names, e-mail, membership ID) with
    [REDACTED], case-insensitively, inside strings and nested structures."""

    def __init__(self, secrets: Iterable[str]):
        tokens = set()
        for s in secrets:
            s = (s or "").strip()
            if len(s) >= 3:
                tokens.add(s)
                if "@" in s:  # e-mail: also hide the local part on its own
                    local = s.split("@", 1)[0]
                    if len(local) >= 3:
                        tokens.add(local)
                    continue
                for part in s.split():  # multi-word names: hide each word
                    if len(part) >= 4:
                        tokens.add(part)
        ordered = sorted(tokens, key=len, reverse=True)
        self._re = re.compile("|".join(re.escape(t) for t in ordered), re.I) if ordered else None

    def text(self, value: str) -> str:
        if not self._re or not isinstance(value, str):
            return value
        return self._re.sub(REDACTED, value)

    def obj(self, value: Any) -> Any:
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {k: self.obj(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.obj(v) for v in value]
        return value


class _RedactFilter(logging.Filter):
    def __init__(self, redactor: Redactor):
        super().__init__()
        self.r = redactor

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self.r.text(record.getMessage())
        record.args = None
        fields = getattr(record, "fields", None)
        if fields:
            record.fields = self.r.obj(fields)
        if record.exc_info:
            text = logging.Formatter().formatException(record.exc_info)
            record.exc_text = self.r.text(text)
            record.exc_info = None
        return True


class _JsonFormatter(logging.Formatter):
    def __init__(self, tz: tzinfo, run_id: str):
        super().__init__()
        self.tz = tz
        self.run_id = run_id

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.fromtimestamp(record.created, self.tz).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "run_id": self.run_id,
            "event": record.getMessage(),
        }
        payload.update(getattr(record, "fields", None) or {})
        if record.exc_text:
            payload["exception"] = record.exc_text
        return json.dumps(payload, ensure_ascii=False, default=str)


class EventLog:
    """Thin wrapper: log.info("event.name", key=value, ...)."""

    def __init__(self, logger: logging.Logger, redactor: Redactor):
        self._logger = logger
        self.redactor = redactor

    def _emit(self, level: int, event: str, exc_info: bool = False, **fields: Any) -> None:
        self._logger.log(level, event, extra={"fields": fields}, exc_info=exc_info)

    def debug(self, event: str, **f: Any) -> None:
        self._emit(logging.DEBUG, event, **f)

    def info(self, event: str, **f: Any) -> None:
        self._emit(logging.INFO, event, **f)

    def warning(self, event: str, **f: Any) -> None:
        self._emit(logging.WARNING, event, **f)

    def error(self, event: str, **f: Any) -> None:
        self._emit(logging.ERROR, event, **f)

    def exception(self, event: str, **f: Any) -> None:
        self._emit(logging.ERROR, event, exc_info=True, **f)

    def close(self) -> None:
        for h in list(self._logger.handlers):
            try:
                h.flush()
                h.close()
            finally:
                self._logger.removeHandler(h)


def setup_logging(log_file: Path, tz: tzinfo, run_id: str, secrets: List[str],
                  max_bytes: int = 5_000_000, backups: int = 10,
                  level: int = logging.INFO, to_stderr: bool = True) -> EventLog:
    logger = logging.getLogger(LOGGER_NAME)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    logger.setLevel(level)
    logger.propagate = False
    redactor = Redactor(secrets)
    fmt = _JsonFormatter(tz, run_id)
    flt = _RedactFilter(redactor)

    log_file.parent.mkdir(parents=True, exist_ok=True)
    fh = RotatingFileHandler(log_file, maxBytes=max_bytes, backupCount=backups, encoding="utf-8")
    fh.setFormatter(fmt)
    fh.addFilter(flt)
    logger.addHandler(fh)
    if to_stderr and sys.stderr is not None:  # None under pythonw.exe
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        sh.addFilter(flt)
        logger.addHandler(sh)
    return EventLog(logger, redactor)
