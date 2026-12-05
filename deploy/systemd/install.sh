#!/usr/bin/env bash
# Install the gym booker as a systemd timer on Debian/Ubuntu (run with sudo).
set -euo pipefail

APP=/opt/gym-booker
SRC="$(cd "$(dirname "$0")/../.." && pwd)"

if [ "$(id -u)" -ne 0 ]; then echo "Please run with sudo." >&2; exit 1; fi
command -v python3 >/dev/null || { echo "python3 is required" >&2; exit 1; }

echo "==> service user"
id gymbooker >/dev/null 2>&1 || \
  useradd --system --home-dir "$APP/data" --shell /usr/sbin/nologin gymbooker

echo "==> application files -> $APP"
mkdir -p "$APP/data"
cp -r "$SRC/booker.py" "$SRC/gymbooker" "$SRC/requirements.txt" "$SRC/README.md" "$APP/"
if [ ! -f "$APP/config.toml" ]; then cp "$SRC/config.toml" "$APP/config.toml"; fi

echo "==> python virtualenv + dependencies"
python3 -m venv "$APP/.venv"
"$APP/.venv/bin/pip" install --quiet --upgrade pip
"$APP/.venv/bin/pip" install --quiet -r "$APP/requirements.txt"

echo "==> Playwright Chromium (+ system libraries)"
PLAYWRIGHT_BROWSERS_PATH="$APP/ms-playwright" "$APP/.venv/bin/python" -m playwright install --with-deps chromium

echo "==> permissions"
chown -R gymbooker:gymbooker "$APP/data"
chmod 700 "$APP/data"
chown root:gymbooker "$APP/config.toml"; chmod 640 "$APP/config.toml"
mkdir -p /etc/gym-booker
[ -f /etc/gym-booker/secrets.env ] || install -m 600 /dev/null /etc/gym-booker/secrets.env

echo "==> clock synchronisation (the run must start on time)"
timedatectl set-ntp true || true

echo "==> systemd units"
cp "$SRC/deploy/systemd/gym-booker.service" "$SRC/deploy/systemd/gym-booker.timer" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now gym-booker.timer

echo
systemctl list-timers gym-booker.timer --no-pager
echo
echo "Test without booking:"
echo "  sudo -u gymbooker env HOME=$APP/data PLAYWRIGHT_BROWSERS_PATH=$APP/ms-playwright \\"
echo "       $APP/.venv/bin/python $APP/booker.py --config $APP/config.toml run --dry-run"
