"""Playwright automation of the Google Calendar appointment booking page.

Selector strategy (verified against the live page on 2026-11-26):
  * Every bookable slot is a <button data-date-time="<epoch ms>">. We compute
    the exact epoch for "target date 19:00 Europe/Berlin" and select that
    button directly - independent of language, 12h/24h display and DST.
  * Fallback: the per-day list  [role=list][aria-label="Saturday, November 28, 2026"]
    whose buttons are labelled "7:00pm".
  * Booking dialog: [role=dialog] containing the form; fields are found by
    their accessible label (First name / Last name / Email address /
    Membership ID) with positional fallbacks.
  * Outcome detection only looks at text that *appeared after* clicking Book,
    so the page description ("...confirmation mail for the booked time
    slot") can never be mistaken for a confirmation.
"""

from __future__ import annotations

import re
import time as _time
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from enum import Enum
from pathlib import Path
from typing import Dict, List, Optional, Set
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import Locator, Page
from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

from .config import Config, Customer
from .logutil import EventLog, mask_email
from .timeutil import (
    day_bounds_ms,
    dialog_date_label,
    epoch_ms,
    fmt_hhmm,
    grid_label_regex,
    list_label,
    local_dt,
    parse_dialog_slot,
    parse_time_label,
)


# ---------------------------------------------------------------- errors
class BookingError(Exception):
    code = "ERROR"
    retryable = False


class TransientError(BookingError):
    code = "TRANSIENT"
    retryable = True


class PageStructureError(BookingError):
    """Expected elements not found - the page layout may have changed."""
    code = "PAGE_CHANGED"
    retryable = True


class PageNotFoundError(BookingError):
    code = "PAGE_NOT_FOUND"


class AuthRequiredError(BookingError):
    """Redirected to a Google sign-in page. We never log in automatically."""
    code = "AUTH_REQUIRED"


class SlotUnavailableError(BookingError):
    code = "SLOT_UNAVAILABLE"


class ValidationError(BookingError):
    """Dialog shows a different date/time, or the form did not accept data."""
    code = "VALIDATION_FAILED"


# ---------------------------------------------------------------- results
class Outcome(str, Enum):
    CONFIRMED = "CONFIRMED"          # confirmation shown
    UNAVAILABLE = "UNAVAILABLE"      # page said the slot is gone -> not booked
    NOT_SUBMITTED = "NOT_SUBMITTED"  # request never sent (captcha, invalid form...)
    UNCERTAIN = "UNCERTAIN"          # may or may not be booked


@dataclass
class SubmitResult:
    outcome: Outcome
    reason: str
    reference: Optional[str] = None
    retryable: bool = False
    elapsed_ms: int = 0


@dataclass
class SlotInfo:
    start: time
    ms: Optional[int]
    label: str
    selector: str


@dataclass
class ScanResult:
    released: bool
    day_visible: bool
    slots: Dict[time, SlotInfo]
    structure_ok: bool

    def times(self) -> List[str]:
        return [fmt_hhmm(t) for t in sorted(self.slots)]


# Patterns are matched (case-insensitively) only against NEW page text.
SUCCESS_RE = re.compile(
    r"booking confirmed|you(?:'|’)?re (?:all )?(?:booked|set)\b|"
    r"\bappointment (?:is |has been )?(?:confirmed|booked|scheduled)\b|"
    r"\b(?:invitation|confirmation) (?:e-?mail )?(?:has been |was )?sent\b|"
    r"buchung bestätigt|termin (?:wurde )?(?:gebucht|bestätigt)",
    re.I,
)
UNAVAILABLE_RE = re.compile(
    r"no longer available|not available any ?more|"
    r"\b(?:time|slot)\b[^.\n]{0,40}\b(?:is |was )?(?:unavailable|not available|taken)\b|"
    r"already (?:been )?(?:booked|taken)|"
    r"(?:select|choose|pick) (?:a |an )?(?:different|another|new) time|"
    r"nicht mehr verfügbar",
    re.I,
)
EMAIL_VERIFY_RE = re.compile(r"verify your e-?mail|verification code", re.I)
ERROR_RE = re.compile(
    r"something went wrong|try again|\berror\b|couldn.?t (?:book|complete|process)|"
    r"unable to (?:book|complete|process)|fehler",
    re.I,
)

_JS_READY = """() => !!document.querySelector('button[data-date-time]') ||
  [...document.querySelectorAll('[role="list"][aria-label]')]
     .some(l => /\\b\\d{4}\\b/.test(l.getAttribute('aria-label')))"""

_JS_SCAN = """([startMs, endMs, dayLabel]) => {
  const slots = [];
  const all = document.querySelectorAll('button[data-date-time]');
  for (const b of all) {
    const ms = Number(b.getAttribute('data-date-time'));
    if (!(ms >= startMs && ms < endMs)) continue;
    slots.push({ms, label: b.getAttribute('aria-label') || b.innerText.trim(),
                disabled: b.disabled || b.getAttribute('aria-disabled') === 'true'});
  }
  const lists = [...document.querySelectorAll('[role="list"][aria-label]')];
  const day = lists.find(l => l.getAttribute('aria-label') === dayLabel);
  const textSlots = [];
  if (day && slots.length === 0) {
    for (const b of day.querySelectorAll('button')) {
      textSlots.push({label: b.getAttribute('aria-label') || b.innerText.trim(),
                      disabled: b.disabled || b.getAttribute('aria-disabled') === 'true'});
    }
  }
  return {slots, textSlots, totalTimed: all.length, dayVisible: !!day,
          listCount: lists.length, grid: !!document.querySelector('[role="grid"]')};
}"""

_JS_BODY_LINES = """() => (document.body ? document.body.innerText : '')
   .split('\\n').map(s => s.trim()).filter(Boolean)"""

_JS_CAPTCHA = """() => [...document.querySelectorAll('iframe')].some(f => {
  const s = (f.src || '') + ' ' + (f.title || '');
  if (!/recaptcha\\/(?:api2|enterprise)\\/bframe|challenge/i.test(s)) return false;
  const r = f.getBoundingClientRect();
  const vis = typeof f.checkVisibility === 'function'
      ? f.checkVisibility({checkOpacity: true, checkVisibilityCSS: true}) : true;
  return vis && r.width > 50 && r.height > 50 && r.bottom > 0 && r.top < window.innerHeight * 2;
})"""

_JS_EVENT_ID = """() => {
  for (const a of document.querySelectorAll('a[href]')) {
    try { const u = new URL(a.href); const e = u.searchParams.get('eid');
          if (e) return e; } catch (e) {}
  }
  return null;
}"""


def _with_hl_en(url: str) -> str:
    parts = urlparse(url)
    q = dict(parse_qsl(parts.query))
    q.setdefault("hl", "en")
    return urlunparse(parts._replace(query=urlencode(q)))


class BookingSession:
    """One browser instance. Use as a context manager."""

    def __init__(self, cfg: Config, log: EventLog, run_id: str):
        self.cfg = cfg
        self.log = log
        self.run_id = run_id
        self.tz = cfg.booking.tz
        self.url = _with_hl_en(cfg.booking.url) if cfg.booking.force_english_ui else cfg.booking.url
        self._pw = None
        self._browser = None
        self.context = None
        self.page: Optional[Page] = None
        self.crashed = False

    # ------------------------------------------------------------ lifecycle
    def __enter__(self) -> "BookingSession":
        try:
            self._launch()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _launch(self) -> None:
        b = self.cfg.browser
        t0 = _time.monotonic()
        self._pw = sync_playwright().start()
        launch = {"headless": b.headless}
        if b.channel:
            launch["channel"] = b.channel
        if b.executable_path:
            launch["executable_path"] = str(b.executable_path)
        ctx = {
            "locale": b.locale,
            "timezone_id": self.cfg.booking.timezone,
            "viewport": {"width": 1280, "height": 900},
        }
        if b.use_persistent_profile:
            try:
                b.profile_dir.mkdir(parents=True, exist_ok=True)
                self.context = self._pw.chromium.launch_persistent_context(
                    str(b.profile_dir), **launch, **ctx)
            except PlaywrightError as exc:
                self.log.warning("browser.profile_unusable", error=_short(exc))
                self.context = None
        if self.context is None:
            self._browser = self._pw.chromium.launch(**launch)
            self.context = self._browser.new_context(**ctx)
        self.context.set_default_timeout(b.action_timeout_ms)
        self.context.set_default_navigation_timeout(b.navigation_timeout_ms)
        if b.block_heavy_resources:
            self.context.route("**/*", self._route)
        self.page = self.context.pages[0] if self.context.pages else self.context.new_page()
        self.page.on("crash", self._on_crash)
        self.log.info("browser.launched", ms=_ms_since(t0), headless=b.headless,
                      channel=b.channel or "chromium", persistent=self._browser is None)

    def _on_crash(self, _page) -> None:
        self.crashed = True
        self.log.error("browser.page_crashed")

    @staticmethod
    def _route(route) -> None:
        req = route.request
        if req.resource_type in ("image", "media", "font") and "recaptcha" not in req.url:
            route.abort()
        else:
            route.continue_()

    def close(self) -> None:
        for closer in (lambda: self.context and self.context.close(),
                       lambda: self._browser and self._browser.close(),
                       lambda: self._pw and self._pw.stop()):
            try:
                closer()
            except Exception:  # noqa: BLE001 - best effort cleanup
                pass
        self.context = self._browser = self._pw = self.page = None

    # ------------------------------------------------------------ loading
    def load(self, reload: bool = False) -> None:
        page = self._require_page()
        t0 = _time.monotonic()
        try:
            if reload:
                resp = page.reload(wait_until="domcontentloaded")
            else:
                resp = page.goto(self.url, wait_until="domcontentloaded")
        except PlaywrightTimeout as exc:
            raise TransientError(f"page load timed out: {_short(exc)}") from exc
        except PlaywrightError as exc:
            raise TransientError(f"network/browser error while loading: {_short(exc)}") from exc
        self._check_auth()
        if resp is not None and resp.status >= 400:
            if resp.status in (404, 410):
                raise PageNotFoundError(f"booking page returned HTTP {resp.status}")
            raise TransientError(f"booking page returned HTTP {resp.status}")
        try:
            page.wait_for_function(_JS_READY, timeout=self.cfg.browser.navigation_timeout_ms)
        except PlaywrightTimeout as exc:
            self._check_auth()
            self.save_html("page-structure")
            raise PageStructureError("booking calendar did not render (no slot lists found)") from exc
        except PlaywrightError as exc:
            raise TransientError(f"browser error while rendering: {_short(exc)}") from exc
        self.log.info("page.loaded", ms=_ms_since(t0), reload=reload,
                      status=resp.status if resp else None)

    def _check_auth(self) -> None:
        url = self.page.url if self.page else ""
        host = (urlparse(url).hostname or "").lower()
        if host.startswith("accounts.google.") or "/servicelogin" in url.lower():
            raise AuthRequiredError(
                "booking page redirected to a Google sign-in page; automatic login is not "
                "performed - open the page manually")

    def sleep_until(self, when: datetime) -> None:
        remaining = (when - datetime.now(timezone.utc)).total_seconds()
        self.log.info("prewarm.waiting", until=when.isoformat(), seconds=round(remaining, 3))
        while True:
            remaining = (when - datetime.now(timezone.utc)).total_seconds()
            if remaining <= 0:
                break
            if remaining > 0.5:
                # Coarse wait through Playwright keeps the browser connection serviced.
                self._require_page().wait_for_timeout(min(remaining - 0.3, 5.0) * 1000)
            else:
                _time.sleep(remaining)  # fine-grained final approach

    # ------------------------------------------------------------ slots
    def scan(self, target: date) -> ScanResult:
        start_ms, end_ms = day_bounds_ms(target, self.tz)
        try:
            data = self._require_page().evaluate(_JS_SCAN, [start_ms, end_ms, list_label(target)])
        except PlaywrightError as exc:
            raise TransientError(f"could not read slots: {_short(exc)}") from exc

        slots: Dict[time, SlotInfo] = {}
        for s in data["slots"]:
            if s["disabled"]:
                continue
            start = datetime.fromtimestamp(s["ms"] / 1000, self.tz)
            if start.date() != target:
                continue
            t = start.time().replace(second=0, microsecond=0)
            slots[t] = SlotInfo(t, s["ms"], s["label"], f'button[data-date-time="{s["ms"]}"]')
        for s in data["textSlots"]:  # fallback when data-date-time is missing
            t = parse_time_label(s["label"])
            if t is None or s["disabled"] or t in slots:
                continue
            sel = (f'[role="list"][aria-label="{list_label(target)}"] '
                   f'button[aria-label="{s["label"]}"]')
            slots[t] = SlotInfo(t, None, s["label"], sel)

        structure_ok = bool(data["totalTimed"] or data["listCount"] or data["grid"])
        return ScanResult(released=bool(slots), day_visible=bool(data["dayVisible"]),
                          slots=slots, structure_ok=structure_ok)

    def show_day(self, target: date) -> bool:
        """Bring the target date into the 5-day view via the month grid."""
        page = self._require_page()
        rx = re.compile(grid_label_regex(target))
        try:
            for attempt in range(2):
                day_btn = page.locator('[role="grid"]').get_by_role("button", name=rx)
                if day_btn.count():
                    label = (day_btn.first.get_attribute("aria-label") or "").lower()
                    if "no available times" in label:
                        return False
                    day_btn.first.click()
                    page.wait_for_timeout(300)
                    self.log.info("calendar.day_selected", date=target.isoformat())
                    return True
                nxt = page.get_by_role("button", name="Next month")
                if attempt == 0 and nxt.count():
                    nxt.first.click()
                    page.wait_for_timeout(300)
        except PlaywrightError as exc:
            self.log.warning("calendar.day_select_failed", error=_short(exc))
        return False

    def wait_for_release(self, target: date, poll_seconds: float, interval: float,
                         hard_deadline: float) -> ScanResult:
        """Return as soon as the target day has bookable slots; otherwise keep
        reloading until poll_seconds elapse (slots may be published a moment
        after midnight)."""
        end = min(_time.monotonic() + poll_seconds, hard_deadline)
        polls = 0
        while True:
            result = self.scan(target)
            if not result.released and not result.day_visible and result.structure_ok:
                if self.show_day(target):
                    result = self.scan(target)
            if not result.released:
                # cheap second look before an expensive reload (late render)
                self.page.wait_for_timeout(400)
                result = self.scan(target)
            if not result.structure_ok:
                self.save_html("page-structure")
                raise PageStructureError("no slot buttons, day lists or month grid on the page")
            if result.released:
                self.log.info("release.detected", polls=polls, slots=result.times())
                return result
            if _time.monotonic() >= end:
                self.log.info("release.not_detected", polls=polls,
                              waited_s=round(poll_seconds, 1))
                return result
            polls += 1
            self.log.info("release.waiting", poll=polls)
            _time.sleep(interval)
            self.load(reload=True)

    # ------------------------------------------------------------ booking
    def open_slot(self, slot: SlotInfo, target: date) -> Locator:
        page = self._require_page()
        baseline = set(self._body_lines())
        btn = page.locator(slot.selector).first
        try:
            btn.click()
        except PlaywrightTimeout as exc:
            if slot.start not in self.scan(target).slots:
                raise SlotUnavailableError(f"{fmt_hhmm(slot.start)} disappeared before it could be opened") from exc
            raise TransientError(f"could not click slot: {_short(exc)}") from exc
        dialog = page.locator('[role="dialog"]').filter(has=page.locator("input, textarea")).first
        try:
            dialog.wait_for(state="visible", timeout=self.cfg.browser.action_timeout_ms)
        except PlaywrightTimeout as exc:
            new_text = "\n".join(l for l in self._body_lines() if l not in baseline)
            if UNAVAILABLE_RE.search(new_text):
                raise SlotUnavailableError(f"{fmt_hhmm(slot.start)} no longer available") from exc
            raise TransientError("booking dialog did not open") from exc

        text = dialog.inner_text()
        parsed = parse_dialog_slot(text)
        if not parsed:
            self.screenshot("dialog-unparsed")
            raise ValidationError("could not read the appointment date/time from the booking dialog")
        date_text, start = parsed
        expected = dialog_date_label(target)
        if expected.lower() not in date_text.lower() or start != slot.start:
            self.screenshot("dialog-mismatch")
            raise ValidationError(
                f"dialog shows '{date_text}' {fmt_hhmm(start)}, expected '{expected}' "
                f"{fmt_hhmm(slot.start)} - refusing to book")
        self.log.info("dialog.validated", date=target.isoformat(), time=fmt_hhmm(start))
        return dialog

    def fill_form(self, dialog: Locator, customer: Customer) -> None:
        fields = [
            ("First name", customer.first_name, 'input[type="text"] >> nth=0'),
            ("Last name", customer.last_name, 'input[type="text"] >> nth=1'),
            ("Email address", customer.email, 'input[type="email"]'),
            ("Membership ID", customer.membership_id, "textarea"),
        ]
        for label, value, fallback in fields:
            el = dialog.get_by_label(label, exact=True)
            if el.count() != 1:
                el = dialog.get_by_label(re.compile(re.escape(label), re.I))
            if el.count() != 1:
                self.log.warning("form.field_fallback", field=label)
                el = dialog.locator(fallback)
            if el.count() < 1:
                raise PageStructureError(f"form field '{label}' not found")
            el = el.first
            el.fill(value)
            if el.input_value() != value:
                raise ValidationError(f"form field '{label}' did not accept the value")

        # Any other required field we don't know about -> stop, never guess.
        empty_required = dialog.evaluate(
            """d => [...d.querySelectorAll('input[required], textarea[required], select[required]')]
                    .filter(e => !e.value).length""")
        if empty_required:
            raise ValidationError(f"form has {empty_required} unexpected required field(s)")
        self.log.info("form.filled", email=mask_email(customer.email), fields=len(fields))

    def _book_button(self, dialog: Locator) -> Locator:
        btn = dialog.locator("button").filter(has_text=re.compile(r"^\s*Book\s*$", re.I))
        if btn.count() == 1:
            return btn
        btn = dialog.get_by_role("button", name=re.compile(r"^\s*book\s*$", re.I))
        if btn.count() == 1:
            return btn
        btn = dialog.locator("button[data-progress-announcement]")
        if btn.count() == 1:
            return btn
        raise PageStructureError("Book button not found in booking dialog")

    def submit(self, dialog: Locator) -> SubmitResult:
        """Click Book exactly once and classify what happens. Never raises:
        anything unexpected after the click is reported as UNCERTAIN."""
        page = self._require_page()
        t0 = _time.monotonic()
        try:
            baseline = set(self._body_lines())
            book = self._book_button(dialog)
            book.click(trial=True)  # actionability check only, no click
        except (PlaywrightError, BookingError) as exc:
            return SubmitResult(Outcome.NOT_SUBMITTED,
                                f"Book button not clickable: {_short(exc)}", retryable=True)

        self.log.info("booking.click")
        click_error = None
        try:
            book.click(timeout=5000, no_wait_after=True)
        except PlaywrightError as exc:  # may or may not have been delivered
            click_error = _short(exc)
            self.log.warning("booking.click_error", error=click_error)

        deadline = t0 + self.cfg.browser.confirm_timeout_seconds
        while _time.monotonic() < deadline:
            if self.crashed:
                return SubmitResult(Outcome.UNCERTAIN, "browser page crashed after clicking Book",
                                    elapsed_ms=_ms_since(t0))
            try:
                res = self._classify(baseline, dialog)
            except PlaywrightError as exc:
                return SubmitResult(Outcome.UNCERTAIN,
                                    f"browser error after clicking Book: {_short(exc)}",
                                    elapsed_ms=_ms_since(t0))
            if res is not None:
                res.elapsed_ms = _ms_since(t0)
                return res
            page.wait_for_timeout(250)
        reason = (f"no confirmation or error within {self.cfg.browser.confirm_timeout_seconds:.0f}s"
                  + (f" (click raised: {click_error})" if click_error else ""))
        return SubmitResult(Outcome.UNCERTAIN, reason, elapsed_ms=_ms_since(t0))

    def _classify(self, baseline: Set[str], dialog: Locator) -> Optional[SubmitResult]:
        page = self._require_page()
        if page.evaluate(_JS_CAPTCHA):
            self.screenshot("captcha")
            return SubmitResult(Outcome.NOT_SUBMITTED,
                                "CAPTCHA challenge shown - not solved automatically; book manually")
        new_text = "\n".join(l for l in self._body_lines() if l not in baseline)
        if SUCCESS_RE.search(new_text):
            return SubmitResult(Outcome.CONFIRMED, "confirmation shown",
                                reference=page.evaluate(_JS_EVENT_ID))
        if UNAVAILABLE_RE.search(new_text):
            return SubmitResult(Outcome.UNAVAILABLE, "page reported the slot is no longer available")
        if EMAIL_VERIFY_RE.search(new_text):
            return SubmitResult(Outcome.NOT_SUBMITTED,
                                "booking page requires e-mail verification - complete it manually")
        try:
            invalid = dialog.locator('[aria-invalid="true"]').count() if dialog.count() else 0
        except PlaywrightError:
            invalid = 0
        if invalid:
            return SubmitResult(Outcome.NOT_SUBMITTED,
                                f"form rejected {invalid} field(s) as invalid")
        if ERROR_RE.search(new_text):
            snippet = self.log.redactor.text(new_text[:160].replace("\n", " | "))
            return SubmitResult(Outcome.UNCERTAIN, f"page reported an error: {snippet}")
        return None

    def dismiss_dialog(self) -> None:
        page = self.page
        if not page:
            return
        try:
            cancel = page.locator('[role="dialog"]').get_by_role("button", name="Cancel")
            if cancel.count():
                cancel.first.click(timeout=2000)
            else:
                page.keyboard.press("Escape")
        except PlaywrightError:
            pass

    # ------------------------------------------------------------ helpers
    def target_slot_ms(self, target: date, t: time) -> int:
        return epoch_ms(local_dt(target, t, self.tz))

    def _body_lines(self) -> List[str]:
        return self._require_page().evaluate(_JS_BODY_LINES)

    def _require_page(self) -> Page:
        if self.page is None or self.crashed:
            raise TransientError("browser page is not available (crashed or closed)")
        return self.page

    def screenshot(self, name: str) -> Optional[str]:
        if not self.cfg.browser.save_screenshots or not self.page:
            return None
        d = self.cfg.storage.artifacts_dir
        try:
            d.mkdir(parents=True, exist_ok=True)
            path = d / f"{datetime.now(self.tz):%Y%m%d-%H%M%S}-{self.run_id}-{name}.png"
            self.page.screenshot(path=str(path), full_page=True, timeout=5000)
            self.log.info("artifact.screenshot", file=path.name)
            return str(path)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("artifact.screenshot_failed", error=_short(exc))
            return None

    def save_html(self, name: str) -> None:
        if not self.page:
            return
        try:
            d = self.cfg.storage.artifacts_dir
            d.mkdir(parents=True, exist_ok=True)
            path = d / f"{datetime.now(self.tz):%Y%m%d-%H%M%S}-{self.run_id}-{name}.html"
            path.write_text(self.page.content(), encoding="utf-8")
            self.log.info("artifact.html", file=path.name)
        except Exception:  # noqa: BLE001
            pass


def _short(exc: BaseException, limit: int = 200) -> str:
    msg = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return msg[:limit]


def _ms_since(t0: float) -> int:
    return int((_time.monotonic() - t0) * 1000)
