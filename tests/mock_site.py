"""Local stand-in for the Google Calendar booking page.

The DOM mirrors what was captured from the live page on 2026-11-26:
  [role=grid] month buttons "28, Saturday" / "29, Sunday, no available times"
  [role=list][aria-label="Saturday, November 28, 2026"] > [role=listitem] >
      button[aria-label="7:00pm"][data-date-time="<epoch ms>"]
  [role=dialog] with "Saturday, November 28 · 7:00 – 8:30pm", labelled inputs
      (aria-labelledby), a textarea for Membership ID, a Book button containing
      a progressbar + "Book" text, and a Cancel button.
Scenario behaviour after clicking Book is controlled per test.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, List, Optional
from zoneinfo import ZoneInfo

from gymbooker.timeutil import MONTHS, WEEKDAYS, epoch_ms, list_label, local_dt

TZ = ZoneInfo("Europe/Berlin")
DEFAULT_TIMES = ["08:30", "10:00", "11:30", "13:00", "14:30", "16:00", "17:30", "19:00", "20:30"]


def _label12(t: time) -> str:
    h = t.hour % 12 or 12
    return f"{h}:{t.minute:02d}{'am' if t.hour < 12 else 'pm'}"


def _range12(start: time, end: time) -> str:
    s_ap, e_ap = ("am" if start.hour < 12 else "pm"), ("am" if end.hour < 12 else "pm")
    s = f"{start.hour % 12 or 12}:{start.minute:02d}"
    e = f"{end.hour % 12 or 12}:{end.minute:02d}{e_ap}"
    return f"{s} – {e}" if s_ap == e_ap else f"{s}{s_ap} – {e}"


@dataclass
class MockState:
    today: date
    target: date
    target_times: List[str] = field(default_factory=lambda: list(DEFAULT_TIMES))
    # per-slot behaviour on POST /book: "success" | "taken" | "error" | "hang"
    book_behaviour: Dict[str, str] = field(default_factory=dict)
    default_behaviour: str = "success"
    captcha: bool = False
    dialog_time_shift_minutes: int = 0       # >0 makes the dialog show a wrong time
    hide_target_until_load: int = 0          # target day empty for the first N loads
    event_link: bool = False                 # confirmation contains a calendar link with eid=
    broken: bool = False                     # simulate a redesigned / error page
    loads: int = 0
    bookings: List[dict] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)


def _slots_for(state: MockState, d: date, loads: int) -> List[time]:
    if d == state.target:
        if loads <= state.hide_target_until_load:
            return []
        times = state.target_times
    elif d < state.target:
        times = ["10:00", "13:00"]
    else:
        times = []  # beyond the booking window
    return [time(int(t[:2]), int(t[3:])) for t in times]


def render(state: MockState, loads: int) -> str:
    if state.broken:
        return "<!doctype html><html><body><main><h1>We are making changes</h1></main></body></html>"
    days = [state.today + timedelta(days=i) for i in range(5)]
    grid = []
    first = state.today.replace(day=1)
    for i in range(42):
        d = first + timedelta(days=i - (first.weekday() + 1) % 7)
        lbl = f"{d.day}, {WEEKDAYS[d.weekday()]}" if d.month == state.today.month \
            else f"{MONTHS[d.month - 1]} {d.day}, {WEEKDAYS[d.weekday()]}"
        if not _slots_for(state, d, loads) or d < state.today:
            lbl += ", no available times"
        grid.append(f'<button type="button" aria-label="{lbl}">{d.day}</button>')

    cols, dialog_lines = [], {}
    for d in days:
        items = []
        for t in _slots_for(state, d, loads):
            ms = epoch_ms(local_dt(d, t, TZ))
            shown = (datetime.combine(d, t) + timedelta(minutes=state.dialog_time_shift_minutes))
            end = shown + timedelta(minutes=90)
            dialog_lines[ms] = (f"{WEEKDAYS[d.weekday()]}, {MONTHS[d.month - 1]} {d.day} · "
                                f"{_range12(shown.time(), end.time())}")
            items.append(
                f'<div role="listitem"><button class="slot" aria-label="{_label12(t)}" '
                f'data-date-time="{ms}" data-hhmm="{t:%H:%M}">'
                f'<span aria-hidden="true">{_label12(t)}</span></button></div>')
        cols.append(f'<h3>{WEEKDAYS[d.weekday()][:3]}{d.day}</h3>'
                    f'<div role="list" aria-label="{list_label(d)}">{"".join(items)}</div>')

    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>Allmandring 1 Gym Booking</title></head><body>
<header><h1>Allmandring 1 Gym Booking</h1>
<div>Please follow the steps to book a gym slot:
<ul><li>Select the date.</li>
<li>Verify if you have received a confirmation mail for the booked time slot.</li></ul>
Note: If multiple slots are booked on the same day, all the slots booked by the user will be deleted without prior notice.</div></header>
<main><h2>Select an appointment time</h2>
<div>(GMT+01:00) Central European Time - Berlin</div>
<button aria-label="Previous month">‹</button><button aria-label="Next month">›</button>
<div role="grid" aria-label="month">{''.join(grid)}</div>
{''.join(cols)}
</main>
<iframe title="reCAPTCHA" src="about:blank" width="256" height="60"></iframe>
<div id="snack"></div>
<script>
const LINES = {json.dumps({str(k): v for k, v in dialog_lines.items()})};
const CAPTCHA = {json.dumps(state.captcha)};
const EVENT_LINK = {json.dumps(state.event_link)};
function openDialog(btn) {{
  const ms = btn.getAttribute('data-date-time');
  const d = document.createElement('div');
  d.setAttribute('role', 'dialog'); d.setAttribute('aria-modal', 'true');
  d.innerHTML = `<span>Book an appointment</span><h2>Allmandring 1 Gym Booking</h2>
    <div>${{LINES[ms]}}</div><div>(GMT+01:00) Central European Time - Berlin</div>
    <form onsubmit="return false"><h3>Your contact info</h3>
      <label id="l1">First name</label><input id="c1" type="text" aria-labelledby="l1" required maxlength="100">
      <label id="l2">Last name</label><input id="c2" type="text" aria-labelledby="l2" required maxlength="100">
      <label id="l3">Email address</label><input id="c3" type="email" aria-labelledby="l3" required>
      <label id="l4">Membership ID</label><textarea id="c4" rows="1" aria-labelledby="l4" required></textarea>
    </form>
    <button id="book" data-progress-announcement="Request is being submitted"><div role="progressbar" aria-label="Request is being submitted"></div><span>Book</span></button>
    <button id="cancel"><span>Cancel</span></button>`;
  document.body.appendChild(d);
  d.querySelector('#cancel').onclick = () => d.remove();
  d.querySelector('#book').onclick = () => book(d, btn);
}}
async function book(d, btn) {{
  if (CAPTCHA) {{
    const f = document.createElement('iframe');
    f.title = 'recaptcha challenge expires in two minutes'; f.src = 'about:blank';
    f.width = 400; f.height = 580; document.body.appendChild(f); return;
  }}
  const body = {{hhmm: btn.getAttribute('data-hhmm'), ms: btn.getAttribute('data-date-time'),
    first: d.querySelector('#c1').value, last: d.querySelector('#c2').value,
    email: d.querySelector('#c3').value, member: d.querySelector('#c4').value}};
  const r = await fetch('/book', {{method: 'POST', body: JSON.stringify(body)}});
  const j = await r.json();
  if (j.result === 'success') {{
    d.innerHTML = `<h2>Booking confirmed</h2><p>You're booked with Kraftraum Allmandring 1</p>
      <p>An invitation has been sent to your email.</p>` + (EVENT_LINK ?
      `<a href="https://calendar.google.com/calendar/event?eid=${{j.eid}}">Open in Google Calendar</a>` : '');
  }} else if (j.result === 'taken') {{
    document.getElementById('snack').textContent =
      'This time is no longer available. Please choose another time.';
  }} else if (j.result === 'error') {{
    document.getElementById('snack').textContent = 'Something went wrong. Try again.';
  }}
}}
document.querySelectorAll('button.slot').forEach(b => b.onclick = () => openDialog(b));
</script></body></html>"""


class MockServer:
    def __init__(self, state: MockState):
        self.state = state
        st = state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # silence
                pass

            def do_GET(self):
                with st.lock:
                    st.loads += 1
                    loads = st.loads
                body = render(st, loads).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                behaviour = st.book_behaviour.get(data["hhmm"], st.default_behaviour)
                with st.lock:
                    st.bookings.append({**data, "behaviour": behaviour})
                if behaviour == "hang":
                    threading.Event().wait(60)
                    return
                out = {"result": behaviour, "eid": f"EVT{data['ms']}"}
                body = json.dumps(out).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/schedule"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self) -> "MockServer":
        self.thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
