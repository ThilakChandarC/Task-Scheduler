"""Configuration loading and validation (TOML)."""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

from .timeutil import parse_hhmm


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Customer:
    first_name: str
    last_name: str
    email: str
    membership_id: str

    def as_output(self) -> Dict[str, str]:
        return {
            "first_name": self.first_name,
            "last_name": self.last_name,
            "email": self.email,
            "membership_id": self.membership_id,
        }


@dataclass(frozen=True)
class BookingSettings:
    url: str
    timezone: str
    days_ahead: int
    preferred_time: str
    fallback_time: str
    release_time: str
    release_poll_seconds: float
    release_poll_interval_seconds: float
    prewarm_max_wait_seconds: float
    late_start_warning_seconds: float
    force_english_ui: bool

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


@dataclass(frozen=True)
class BrowserSettings:
    headless: bool
    channel: str
    executable_path: Optional[Path]
    use_persistent_profile: bool
    profile_dir: Path
    locale: str
    navigation_timeout_ms: int
    action_timeout_ms: int
    confirm_timeout_seconds: float
    block_heavy_resources: bool
    save_screenshots: bool


@dataclass(frozen=True)
class RetrySettings:
    max_attempts: int
    base_delay_seconds: float
    backoff_factor: float
    max_delay_seconds: float
    run_deadline_seconds: float


@dataclass(frozen=True)
class StorageSettings:
    data_dir: Path
    database: Path
    results_file: Path
    log_file: Path
    lock_file: Path
    artifacts_dir: Path
    log_max_bytes: int
    log_backups: int


@dataclass(frozen=True)
class EmailSettings:
    enabled: bool
    imap_host: str
    imap_port: int
    username: str
    password_env: str
    mailbox: str
    sender_contains: str
    subject_contains: str
    wait_seconds: float
    poll_interval_seconds: float


@dataclass(frozen=True)
class Config:
    booking: BookingSettings
    customer: Customer
    browser: BrowserSettings
    retry: RetrySettings
    storage: StorageSettings
    email: EmailSettings
    source: Path


def _get(section: Dict[str, Any], key: str, default: Any = None, required: bool = False) -> Any:
    if key in section:
        return section[key]
    if required:
        raise ConfigError(f"missing required setting '{key}'")
    return default


def _resolve(base: Path, value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


def load_config(path: str | Path) -> Config:
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ConfigError(f"cannot parse {path}: {exc}") from exc
    base = path.parent

    b = raw.get("booking", {})
    booking = BookingSettings(
        url=str(_get(b, "url", required=True)).strip(),
        timezone=str(_get(b, "timezone", "Europe/Berlin")),
        days_ahead=int(_get(b, "days_ahead", 2)),
        preferred_time=str(_get(b, "preferred_time", "19:00")),
        fallback_time=str(_get(b, "fallback_time", "20:30")),
        release_time=str(_get(b, "release_time", "00:00:01")),
        release_poll_seconds=float(_get(b, "release_poll_seconds", 90)),
        release_poll_interval_seconds=float(_get(b, "release_poll_interval_seconds", 1.5)),
        prewarm_max_wait_seconds=float(_get(b, "prewarm_max_wait_seconds", 600)),
        late_start_warning_seconds=float(_get(b, "late_start_warning_seconds", 120)),
        force_english_ui=bool(_get(b, "force_english_ui", True)),
    )

    c = raw.get("customer", {})
    customer = Customer(
        first_name=str(_get(c, "first_name", required=True)).strip(),
        last_name=str(_get(c, "last_name", required=True)).strip(),
        email=str(_get(c, "email", required=True)).strip(),
        membership_id=str(_get(c, "membership_id", required=True)).strip(),
    )

    s = raw.get("storage", {})
    data_dir = _resolve(base, str(_get(s, "data_dir", "data")))
    storage = StorageSettings(
        data_dir=data_dir,
        database=_resolve(data_dir, str(_get(s, "database", "bookings.sqlite3"))),
        results_file=_resolve(data_dir, str(_get(s, "results_file", "results.jsonl"))),
        log_file=_resolve(data_dir, str(_get(s, "log_file", "logs/booker.log"))),
        lock_file=_resolve(data_dir, str(_get(s, "lock_file", "booker.lock"))),
        artifacts_dir=_resolve(data_dir, str(_get(s, "artifacts_dir", "artifacts"))),
        log_max_bytes=int(_get(s, "log_max_bytes", 5_000_000)),
        log_backups=int(_get(s, "log_backups", 10)),
    )

    br = raw.get("browser", {})
    exe = str(_get(br, "executable_path", "") or "").strip()
    browser = BrowserSettings(
        headless=bool(_get(br, "headless", True)),
        channel=str(_get(br, "channel", "") or "").strip(),
        executable_path=_resolve(base, exe) if exe else None,
        use_persistent_profile=bool(_get(br, "use_persistent_profile", True)),
        profile_dir=_resolve(data_dir, str(_get(br, "profile_dir", "browser-profile"))),
        locale=str(_get(br, "locale", "en-US")),
        navigation_timeout_ms=int(_get(br, "navigation_timeout_ms", 30_000)),
        action_timeout_ms=int(_get(br, "action_timeout_ms", 10_000)),
        confirm_timeout_seconds=float(_get(br, "confirm_timeout_seconds", 30)),
        block_heavy_resources=bool(_get(br, "block_heavy_resources", True)),
        save_screenshots=bool(_get(br, "save_screenshots", True)),
    )

    r = raw.get("retry", {})
    retry = RetrySettings(
        max_attempts=int(_get(r, "max_attempts", 4)),
        base_delay_seconds=float(_get(r, "base_delay_seconds", 1.0)),
        backoff_factor=float(_get(r, "backoff_factor", 2.0)),
        max_delay_seconds=float(_get(r, "max_delay_seconds", 15.0)),
        run_deadline_seconds=float(_get(r, "run_deadline_seconds", 300)),
    )

    e = raw.get("email_verification", {})
    email = EmailSettings(
        enabled=bool(_get(e, "enabled", False)),
        imap_host=str(_get(e, "imap_host", "imap.gmail.com")),
        imap_port=int(_get(e, "imap_port", 993)),
        username=str(_get(e, "username", customer.email)),
        password_env=str(_get(e, "password_env", "GYM_BOOKER_IMAP_PASSWORD")),
        mailbox=str(_get(e, "mailbox", "INBOX")),
        sender_contains=str(_get(e, "sender_contains", "calendar")),
        subject_contains=str(_get(e, "subject_contains", "Allmandring")),
        wait_seconds=float(_get(e, "wait_seconds", 180)),
        poll_interval_seconds=float(_get(e, "poll_interval_seconds", 15)),
    )

    cfg = Config(booking, customer, browser, retry, storage, email, path)
    _validate(cfg)
    return cfg


def _validate(cfg: Config) -> None:
    bk = cfg.booking
    local_test = re.match(r"http://(127\.0\.0\.1|localhost)(:\d+)?/", bk.url)
    if not (bk.url.startswith("https://") or local_test):
        raise ConfigError("booking.url must be an https:// URL")
    try:
        ZoneInfo(bk.timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ConfigError(
            f"unknown time zone {bk.timezone!r} (on Windows run: pip install tzdata)"
        ) from exc
    for name in ("preferred_time", "fallback_time", "release_time"):
        try:
            parse_hhmm(getattr(bk, name))
        except ValueError as exc:
            raise ConfigError(f"booking.{name}: {exc}") from exc
    if parse_hhmm(bk.preferred_time) == parse_hhmm(bk.fallback_time):
        raise ConfigError("preferred_time and fallback_time must differ")
    if bk.days_ahead < 0:
        raise ConfigError("booking.days_ahead must be >= 0")
    cu = cfg.customer
    if not all([cu.first_name, cu.last_name, cu.email, cu.membership_id]):
        raise ConfigError("all customer fields are required")
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", cu.email):
        raise ConfigError("customer.email is not a valid e-mail address")
    if cfg.retry.max_attempts < 1:
        raise ConfigError("retry.max_attempts must be >= 1")
