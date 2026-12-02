"""The background schedule: a launchd agent that starts Mako Helper, which runs the planner."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys

from . import config

LABEL = "com.mako.planner"
PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")


def _domain() -> str:
    return f"gui/{os.getuid()}"


def install(interval_minutes: int) -> str:
    os.makedirs(config.LOGS, exist_ok=True)
    os.makedirs(os.path.dirname(PLIST), exist_ok=True)
    plist = {
        "Label": LABEL,
        "ProgramArguments": [config.HELPER_BIN, "run", "--", sys.executable, "-m", "mako", "events", "run", "--background"],
        "StartInterval": int(interval_minutes) * 60,
        "RunAtLoad": True,
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "StandardOutPath": os.path.join(config.LOGS, "planner.log"),
        "StandardErrorPath": os.path.join(config.LOGS, "planner.log"),
        "EnvironmentVariables": {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin"},
    }
    subprocess.run(["launchctl", "bootout", f"{_domain()}/{LABEL}"], capture_output=True)
    with open(PLIST, "wb") as f:
        plistlib.dump(plist, f)
    r = subprocess.run(["launchctl", "bootstrap", _domain(), PLIST], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "launchctl bootstrap failed")
    return PLIST


def uninstall() -> None:
    subprocess.run(["launchctl", "bootout", f"{_domain()}/{LABEL}"], capture_output=True)
    if os.path.exists(PLIST):
        os.remove(PLIST)


def status() -> str:
    if not os.path.exists(PLIST):
        return "not installed"
    r = subprocess.run(["launchctl", "print", f"{_domain()}/{LABEL}"], capture_output=True, text=True)
    if r.returncode != 0:
        return "installed but not loaded"
    state = next((l.split("=", 1)[1].strip() for l in r.stdout.splitlines() if l.strip().startswith("state =")), "loaded")
    runs = next((l.split("=", 1)[1].strip() for l in r.stdout.splitlines() if l.strip().startswith("runs =")), "?")
    last = next((l.split("=", 1)[1].strip() for l in r.stdout.splitlines() if "last exit code" in l), "")
    return f"{state}, {runs} runs" + (f", last exit {last}" if last else "")
