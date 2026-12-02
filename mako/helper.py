"""Talk to Mako Helper (the signed app that holds Calendar, Reminders and Full Disk Access permissions)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime

from . import config


class HelperError(Exception):
    pass


def helper_bin() -> str:
    return os.environ.get("MAKO_HELPER_BIN") or config.HELPER_BIN


def installed() -> bool:
    return os.path.exists(config.HELPER_BIN)


def under_helper() -> bool:
    return os.environ.get("MAKO_UNDER_HELPER") == "1"


def call(*args: str, payload: dict | None = None) -> dict:
    """Run a helper command directly (inherits our permissions, so use this inside a helper-launched run)."""
    if not os.path.exists(helper_bin()):
        raise HelperError("Mako Helper isn't installed: run `mako setup`")
    r = subprocess.run([helper_bin(), *args], input=json.dumps(payload) if payload is not None else None,
                       capture_output=True, text=True, timeout=60)
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    except json.JSONDecodeError:
        out = {}
    if r.returncode != 0 or "error" in out:
        raise HelperError(out.get("error") or r.stderr.strip() or f"helper exited {r.returncode}")
    return out


def call_as_app(*args: str) -> dict:
    """Run a helper command launched as the app, so macOS attributes permission prompts to Mako Helper."""
    if not installed():
        raise HelperError("Mako Helper isn't installed: run `mako setup`")
    fd, out = tempfile.mkstemp(prefix="mako-", suffix=".json")
    os.close(fd)
    try:
        subprocess.run(["open", "-W", "-n", "-a", config.HELPER_APP, "--args", *args, "--out", out], check=True, timeout=300)
        with open(out) as f:
            data = json.loads(f.read() or "{}")
    finally:
        os.unlink(out)
    if "error" in data:
        raise HelperError(data["error"])
    return data


def relaunch_under_helper(argv: list[str]) -> int:
    """Re-run this command as a child of Mako Helper (launched through LaunchServices) and stream its output."""
    fd, log = tempfile.mkstemp(prefix="mako-run-", suffix=".log")
    os.close(fd)
    cmd = ["open", "-W", "-n", "-a", config.HELPER_APP, "--stdout", log, "--stderr", log,
           "--args", "run", "--", sys.executable, "-m", "mako", *argv]
    p = subprocess.Popen(cmd)
    pos = 0
    import time
    while True:
        done = p.poll() is not None
        with open(log, errors="replace") as f:
            f.seek(pos)
            chunk = f.read()
            pos = f.tell()
        if chunk:
            sys.stdout.write(chunk)
            sys.stdout.flush()
        if done:
            break
        time.sleep(0.2)
    os.unlink(log)
    return p.returncode or 0


def iso(dt: datetime) -> str:
    return dt.astimezone().isoformat(timespec="seconds")


# typed wrappers
def list_items(start: datetime, end: datetime) -> dict:
    return call("list", "--from", iso(start), "--to", iso(end))


def add_event(**kw) -> str:
    return call("add-event", payload=kw)["id"]


def add_reminder(**kw) -> str:
    return call("add-reminder", payload=kw)["id"]


def update(kind: str, item_id: str, **kw) -> None:
    call("update", payload={"kind": kind, "id": item_id, **kw})


def delete(kind: str, item_id: str) -> dict:
    return call("delete", "--kind", kind, "--id", item_id)


def notify(title: str, body: str) -> None:
    try:
        call("notify", "--title", title, "--body", body)
    except HelperError:
        pass
