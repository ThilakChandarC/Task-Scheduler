# Gym Booker: automated daily appointment booking

Books the **Allmandring 1 Gym** slot on the Google Calendar booking page every day at
**00:00:01 Europe/Berlin**, for **today + 2 calendar days**. It tries **19:00** first and
falls back to **20:30** only when 19:00 is not bookable. It never books any other time or
date, and it never books twice for the same day.

> ⚠️ **House rule on the booking page:** *"If multiple slots are booked on the same day,
> all the slots booked by the user will be deleted without prior notice."*
> Everything about duplicate prevention below exists because of this rule.

---

## 1. How it works

```
timer 00:00:01 ─► lock ─► SQLite: date already booked/unverified? ──yes──► ALREADY_BOOKED / VERIFY_REQUIRED
                                   │ no
                                   ▼
          open page (Europe/Berlin, en-US) ─► target day has slots? ──no──► reload every 1.5 s (≤ 90 s)
                                   │ yes                                     └─► NO_AVAILABILITY
                                   ▼
             19:00 offered? ──no──► 20:30 offered? ──no──► NO_AVAILABILITY
                  │ yes                  │ yes
                  ▼                      ▼
     open slot ─► validate dialog date+time ─► fill 4 fields ─► verify values
                  ─► SQLite claim (SUBMITTING) ─► click Book once ─► classify result
```

| What the page does after **Book** | Outcome | Next step |
|---|---|---|
| Confirmation text appears | `SUCCESS` | stores the reference and stops |
| "No longer available" | slot rejected, nothing was booked | tries 20:30 if the rejected slot was 19:00 |
| CAPTCHA challenge / e-mail verification / invalid field | `FAILED`, not submitted | stops (it never solves a CAPTCHA) |
| Error message, timeout, browser crash | `VERIFY_REQUIRED` | **stops and does NOT try 20:30**. Blocks the date until you resolve it |

**Slot selection is exact.** Every slot button on the live page has a
`data-date-time` attribute with its epoch timestamp, for example `1795888800000` for
Sat 28 Nov 2026 19:00 CET. The script computes that number with `zoneinfo` and clicks
that exact button, so the language, 12h/24h display and DST can't confuse it. If
the attribute ever disappears, a fallback selector uses the day list
(`aria-label="Saturday, November 28, 2026"`) and the button label (`7:00pm`).
Before submitting, the dialog's "Saturday, November 28 · 7:00 – 8:30pm" line is
parsed and compared with the target. On any mismatch it refuses to book.

**Duplicate prevention has three layers:**
1. An OS-level single-instance lock (`data/booker.lock`), plus systemd never starts the
   same oneshot unit twice.
2. An SQLite `bookings` table with one row per date. The row is claimed atomically as
   `SUBMITTING` *before* the click. If the process dies mid-booking, the next run sees
   `SUBMITTING` and will not book that date again.
3. Retries only happen *before* the click. A submission is never repeated
   automatically.

**DST:** the timer fires at 00:00:01 Berlin wall-clock time all year. Dates are
calendar-day arithmetic in Europe/Berlin (`today + 2`, not `now + 48h`), and slot
timestamps use the correct offset for the target date (CET +01:00 / CEST +02:00).

---

## 2. Files

```
booker.py                     CLI entry point (run / check / history / resolve)
config.toml                   all settings incl. customer details
gymbooker/
  runner.py                   orchestration, priority logic, retries, JSON result
  page.py                     Playwright page automation + outcome detection
  db.py                       SQLite schema, claim/duplicate logic, run history
  timeutil.py                 Europe/Berlin date maths, label parsing
  locking.py                  cross-platform single-instance lock
  logutil.py                  JSON-lines logging with personal-data redaction
  email_check.py              optional IMAP confirmation-mail check (read-only)
deploy/systemd/               gym-booker.service, gym-booker.timer, install.sh, prewarm/
deploy/windows/               setup.ps1, install_task.ps1, uninstall_task.ps1
examples/                     example logs + JSON results for each outcome
tests/                        unit tests + end-to-end tests against a local mock page
requirements.txt              playwright, tzdata, tomli (Python < 3.11)
```

Runtime data goes under `data/`: `bookings.sqlite3`, `results.jsonl` (one JSON result
per execution), `logs/booker.log`, `artifacts/` (screenshots), `browser-profile/`.

---

## 3. Installation

Requirements: Python 3.9 or newer, and a machine that is on at midnight with its clock
synced via NTP.

### Option A: Linux server with systemd (recommended for 24/7)

```bash
# copy this folder to the server, then:
sudo bash deploy/systemd/install.sh
```

The installer creates the `gymbooker` system user and `/opt/gym-booker` with a venv,
installs Playwright Chromium plus its system libraries, enables NTP, and installs and
starts `gym-booker.timer`. Check it with:

```bash
systemctl list-timers gym-booker.timer          # next run: ... 00:00:01 CET
systemd-analyze calendar "*-*-* 00:00:01 Europe/Berlin"
```

Manual steps, if you prefer:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m playwright install --with-deps chromium
sudo cp deploy/systemd/gym-booker.{service,timer} /etc/systemd/system/   # adjust paths/user
sudo systemctl daemon-reload && sudo systemctl enable --now gym-booker.timer
```

### Option B: Windows (Task Scheduler, this PC)

In PowerShell, from `D:\script`:

```powershell
powershell -ExecutionPolicy Bypass -File deploy\windows\setup.ps1          # venv + Chromium
.venv\Scripts\python.exe booker.py run --dry-run                           # test, no booking
powershell -ExecutionPolicy Bypass -File deploy\windows\install_task.ps1   # daily 00:00:01
```

* The task trigger uses local wall-clock time with no UTC offset, so it follows CET/CEST.
  Windows' time zone must be *W. Europe Standard Time*.
* Add `-RunWhenLoggedOff` (from an administrator PowerShell) so the task runs without a
  logged-in user.
* The PC must be on at midnight, or asleep with *wake timers* enabled in Power Options.
* Remove the task with `deploy\windows\uninstall_task.ps1`.

### First test (no booking)

```bash
python booker.py check            # target date, the exact data-date-time values, paths
python booker.py run --dry-run    # opens the page, picks 19:00/20:30, fills the form, stops before Book
```

`--dry-run` prints `"booking_status": "DRY_RUN"` and saves a screenshot to
`data/artifacts/`.

---

## 4. Usage

```bash
python booker.py run                 # what the timer runs (default command)
python booker.py run --prewarm       # start early, wait for 00:00:01, then book
python booker.py history             # stored bookings + recent runs
python booker.py resolve --date 2026-11-29 --status CONFIRMED          # after checking the e-mail
python booker.py resolve --date 2026-11-29 --status REJECTED           # nothing was booked
python booker.py resolve --date 2026-11-30 --status CONFIRMED --time 19:00 --note "booked by hand"
```

**Booked by hand?** Register it with `resolve ... --status CONFIRMED --time HH:MM` so the
script won't add a second booking for that day.

**Exit codes:** `0` SUCCESS / ALREADY_BOOKED / NO_AVAILABILITY, `1` FAILED,
`2` VERIFY_REQUIRED, `75` another instance is running.

### Output: one JSON object per execution (stdout and `data/results.jsonl`)

```json
{
  "execution_time": "2026-11-27 00:00:01",
  "timezone": "Europe/Berlin",
  "target_appointment_date": "2026-11-29",
  "booking_status": "SUCCESS",
  "preferred_time": "19:00",
  "booked_time": "19:00",
  "fallback_used": false,
  "customer": {"first_name": "Thilak Chandar", "last_name": "Chandrasekar",
               "email": "thilakchandar.tc@gmail.com", "membership_id": "THCHA000143"},
  "confirmation_reference": "LOCAL-20261129-1900-1FAF4F",
  "error_message": null
}
```

`confirmation_reference` is chosen in this order:
1. the Google event id, if the confirmation contains a calendar link (`eid=`)
2. the confirmation e-mail's Message-ID, if e-mail verification is enabled
3. a local reference `LOCAL-<date>-<time>-<run>`

Under systemd the result is kept out of the journal (`StandardOutput=null`) because it
contains personal data. Read it from `data/results.jsonl`.

### Logs

JSON lines with a Berlin timestamp, written to `data/logs/booker.log` (rotated, 10 × 5 MB)
and to stderr (the journal under systemd):

```bash
journalctl -u gym-booker.service --since today
```

Names, e-mail and membership ID are redacted automatically, even inside exception
text. The e-mail appears only masked, as `t***@gmail.com`. See `examples/` for complete
logs of every outcome. Those examples were captured from runs against the local test
page, which is why their timestamps aren't 00:00:01.

---

## 5. Configuration (`config.toml`)

| Setting | Default | Meaning |
|---|---|---|
| `booking.days_ahead` | 2 | target = today + N calendar days |
| `booking.preferred_time` / `fallback_time` | 19:00 / 20:30 | strict priority |
| `booking.release_poll_seconds` | 90 | keep reloading this long if the target day is still empty |
| `browser.headless` | true | set to false to watch it work |
| `browser.channel` | "" | `"chrome"` or `"msedge"` to use an installed browser instead of Playwright's Chromium |
| `browser.confirm_timeout_seconds` | 30 | wait for confirmation; after this the outcome is VERIFY_REQUIRED |
| `retry.*` | 4 attempts, 1 s × 2ⁿ | backoff with jitter, only before the click |
| `email_verification.enabled` | false | see below |

### Optional: confirmation e-mail check

The gym asks you to check the confirmation e-mail. When this is enabled, the script
checks the inbox read-only over IMAP. It uses this to settle an uncertain submission
automatically, and to use the mail's Message-ID as the reference. For Gmail:

1. Turn on 2-Step Verification, then create an **App Password**.
2. Put it in an environment variable, never in `config.toml`. On Linux, add
   `GYM_BOOKER_IMAP_PASSWORD=xxxx` to `/etc/gym-booker/secrets.env` (mode 600). On
   Windows, run `setx GYM_BOOKER_IMAP_PASSWORD xxxx`.
3. Set `enabled = true` in `[email_verification]`.

### Optional: prewarm (a few seconds faster)

By default the timer starts the script at 00:00:01. Browser start-up plus the first
page load then add about 2–4 s before the click. With prewarm, the script starts at
23:59:30, loads the page, waits until exactly 00:00:01, reloads and books:

```bash
sudo mkdir -p /etc/systemd/system/gym-booker.{timer,service}.d
sudo cp deploy/systemd/prewarm/timer-override.conf   /etc/systemd/system/gym-booker.timer.d/override.conf
sudo cp deploy/systemd/prewarm/service-override.conf /etc/systemd/system/gym-booker.service.d/override.conf
sudo systemctl daemon-reload && sudo systemctl restart gym-booker.timer
```

On Windows, run `install_task.ps1 -Prewarm`. Either way, keep the clock NTP-synced.

---

## 6. Troubleshooting

| Status / error | Meaning | Action |
|---|---|---|
| `VERIFY_REQUIRED` | Book was clicked but no clear confirmation appeared | Check the e-mail and Google Calendar, then `resolve --status CONFIRMED` or `REJECTED`. The date stays blocked until you do |
| `FAILED` `CAPTCHA challenge shown` | Google asked for a CAPTCHA | Book manually. The script never solves CAPTCHAs |
| `FAILED` `AUTH_REQUIRED` | The page redirected to Google sign-in | Open the URL in a browser. The script never logs in |
| `FAILED` `PAGE_CHANGED` | Expected elements weren't found | The page HTML is saved in `data/artifacts/`. Update the selectors in `page.py` |
| `FAILED` `VALIDATION_FAILED` | The dialog showed a different date or time, or a new required field appeared | Nothing was booked. Check the screenshot |
| `FAILED` `TRANSIENT ... after 4 attempt(s)` | Network down or browser failing | Check connectivity |
| `FAILED` `CONCURRENT_RUN` | Another run was still active | Usually harmless |
| `NO_AVAILABILITY` | Neither 19:00 nor 20:30 was offered | The error message lists the times that were offered |

If a booking succeeds but is reported as `VERIFY_REQUIRED`, the confirmation wording
probably differs from the patterns in `page.py` (`SUCCESS_RE`). Check the screenshot
in `data/artifacts/*-uncertain.png` and add the wording to `SUCCESS_RE`.

---

## 7. Tests

```bash
pip install -r requirements-dev.txt
python -m playwright install chromium
python -m pytest -q
```

There are 58 tests. Unit tests cover DST, month, year and leap-day boundaries, label and
dialog parsing, the SQLite claim races, the lock, log redaction and e-mail matching.
End-to-end tests run the real Playwright flow against `tests/mock_site.py`, a local page
with the same DOM structure as the live booking page. They cover: 19:00 booked,
already booked, fallback when 19:00 isn't offered, fallback when 19:00 is taken at
submit, no availability, an uncertain submit (no fallback, blocks re-runs until
resolved), an error after submit, the CAPTCHA stop, a dialog mismatch, delayed
release, release that never comes, the concurrent-run lock, dry-run, crash recovery,
a page structure change, network retries, the month boundary, and no personal data
in logs.

## 8. Limitations

* **Confirmation wording** comes from known Google patterns plus a structural check.
  It hasn't been confirmed against a real booking on this page yet. Any real
  confirmation the patterns miss ends up as `VERIFY_REQUIRED`, never as a double
  booking.
* **reCAPTCHA:** the page uses invisible reCAPTCHA. If Google decides to challenge an
  automated browser, the run stops with `FAILED` and you book by hand. The script
  doesn't use stealth plugins, fingerprint spoofing or CAPTCHA solvers.
* **Competition:** others book at midnight too. The script is as fast as a normal browser
  allows; prewarm removes start-up time. Nothing guarantees a slot.
