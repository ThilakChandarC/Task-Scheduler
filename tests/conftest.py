import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from gymbooker.config import load_config  # noqa: E402


def write_config(tmp_path: Path, url: str, **overrides) -> Path:
    """Test config: local mock URL, short timeouts, system Chrome if present."""
    o = {
        "channel": "chrome" if Path("/usr/bin/google-chrome").exists() else "",
        "confirm_timeout_seconds": 3,
        "release_poll_seconds": 4,
        "release_poll_interval_seconds": 0.3,
        "max_attempts": 2,
        "base_delay_seconds": 0.1,
        "navigation_timeout_ms": 8000,
        "action_timeout_ms": 4000,
        "email_enabled": "false",
    }
    o.update(overrides)
    text = f"""
[booking]
url = "{url}"
timezone = "Europe/Berlin"
days_ahead = 2
preferred_time = "19:00"
fallback_time = "20:30"
release_poll_seconds = {o['release_poll_seconds']}
release_poll_interval_seconds = {o['release_poll_interval_seconds']}
force_english_ui = true

[customer]
first_name = "Thilak Chandar"
last_name = "Chandrasekar"
email = "thilakchandar.tc@gmail.com"
membership_id = "THCHA000143"

[browser]
headless = true
channel = "{o['channel']}"
use_persistent_profile = false
navigation_timeout_ms = {o['navigation_timeout_ms']}
action_timeout_ms = {o['action_timeout_ms']}
confirm_timeout_seconds = {o['confirm_timeout_seconds']}
save_screenshots = true

[retry]
max_attempts = {o['max_attempts']}
base_delay_seconds = {o['base_delay_seconds']}
max_delay_seconds = 1
run_deadline_seconds = 60

[storage]
data_dir = "data"

[email_verification]
enabled = {o['email_enabled']}
"""
    path = tmp_path / "config.toml"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def make_cfg(tmp_path):
    def _make(url: str, **overrides):
        return load_config(write_config(tmp_path, url, **overrides))
    return _make
