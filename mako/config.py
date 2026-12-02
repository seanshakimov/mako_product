"""Settings, paths and the API key (kept in the macOS Keychain, never in a file)."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import asdict, dataclass, field

HOME = os.path.expanduser("~/.mako")
CONFIG = os.path.join(HOME, "config.json")
DB = os.path.join(HOME, "mako.db")
LOGS = os.path.join(HOME, "logs")
HELPER_APP = os.path.expanduser("~/Applications/Mako Helper.app")
HELPER_BIN = os.path.join(HELPER_APP, "Contents/MacOS/mako-helper")
KEYCHAIN_SERVICE = "com.mako.helper"
KEYCHAIN_ACCOUNT = "anthropic"


@dataclass
class Settings:
    sources: dict = field(default_factory=lambda: {"apple_mail": True, "imessage": True, "whatsapp": True, "gmail": True})
    add_to_calendar: bool = True
    add_to_reminders: bool = True
    first_run_days: int = 14          # how far back to look the first time
    horizon_days: int = 180           # ignore events further out than this
    interval_minutes: int = 30        # background schedule
    reminder_alert_minutes: int = 60  # reminder alert before a timed event
    min_confidence: float = 0.6
    model: str = "claude-opus-5-5"
    effort: str = "low"

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        if os.path.exists(CONFIG):
            with open(CONFIG) as f:
                data = json.load(f)
            for k, v in data.items():
                if hasattr(s, k):
                    setattr(s, k, {**getattr(s, k), **v} if isinstance(v, dict) and isinstance(getattr(s, k), dict) else v)
        if os.environ.get("MAKO_MODEL"):
            s.model = os.environ["MAKO_MODEL"]
        return s

    def save(self) -> None:
        os.makedirs(HOME, exist_ok=True)
        with open(CONFIG, "w") as f:
            json.dump(asdict(self), f, indent=2)


def api_key() -> str | None:
    if os.environ.get("ANTHROPIC_API_KEY"):
        return os.environ["ANTHROPIC_API_KEY"]
    r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT, "-w"],
                       capture_output=True, text=True)
    return (r.stdout.strip() or None) if r.returncode == 0 else None


def store_api_key_interactively() -> bool:
    """macOS asks for the key twice in the terminal (hidden); it goes straight into the login Keychain."""
    r = subprocess.run(["security", "add-generic-password", "-U", "-s", KEYCHAIN_SERVICE, "-a", KEYCHAIN_ACCOUNT,
                        "-l", "Mako (Anthropic API key)", "-w"])
    return r.returncode == 0
