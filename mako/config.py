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
    my_names: list = field(default_factory=list)  # your name(s), so Mako notices when people say them
    engine: str = "claude_code"     # "claude_code": your Claude subscription via the claude CLI; "api": API credit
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
    """Ask for the Anthropic API key (hidden), check it's real, then save it in the login Keychain.

    The key is passed to `security` on stdin, so it never appears in the process list."""
    import getpass
    print("      Paste your Anthropic API key. It starts with sk-ant- (console.anthropic.com > API keys).")
    print("      This is NOT your Mac password. Nothing shows while you paste.")
    for _ in range(3):
        key = getpass.getpass("      API key: ").strip()
        if not key:
            return False
        if not key.startswith("sk-ant-") or len(key) < 40:
            print("      That doesn't look like an Anthropic API key (it should start with sk-ant-). Try again.")
            continue
        try:
            import anthropic
            anthropic.Anthropic(api_key=key).models.list(limit=1)
        except Exception as e:
            print(f"      Anthropic didn't accept that key ({type(e).__name__}). Try again.")
            continue
        esc = key.replace("\\", "\\\\").replace('"', '\\"')
        r = subprocess.run(["security", "-i"], input=f'add-generic-password -U -s {KEYCHAIN_SERVICE} -a {KEYCHAIN_ACCOUNT} '
                           f'-l "Mako (Anthropic API key)" -w "{esc}"\n', text=True, capture_output=True)
        if r.returncode == 0 and api_key() == key:
            print("      Key checked and saved to your Keychain.")
            return True
        print("      Couldn't save it to the Keychain:", r.stderr.strip())
        return False
    return False
