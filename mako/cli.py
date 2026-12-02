"""`mako`: set up and run Mako's event planner.

  mako setup                 build Mako Helper, grant permissions, store your API key, start the schedule
  mako doctor                check permissions, sources and the schedule
  mako key                   save or replace your Anthropic API key
  mako events run            find events now (add --dry-run to only show what she'd add)
  mako events log            what Mako did, newest first
  mako mentions              WhatsApp messages that @mention you or say your name
  mako undo <id>             undo one action from the log
  mako service install|uninstall|status
  mako gmail connect <client.json>
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

from . import config, helper, service
from .sources import NAMES

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _client(settings):
    if settings.engine == "claude_code":
        return None  # Claude Code uses your own sign-in
    import anthropic
    key = config.api_key()
    if not key:
        raise SystemExit("No Anthropic API key: run `mako setup` (or set ANTHROPIC_API_KEY).")
    return anthropic.Anthropic(api_key=key)


def cmd_run(a) -> int:
    from .planner import Planner, RunLock
    from .store import Store
    if not helper.under_helper():
        # Run inside Mako Helper so macOS applies its permissions, not your terminal's.
        argv = ["events", "run"] + (["--since-days", str(a.since_days)] if a.since_days else []) + (["--dry-run"] if a.dry_run else []) \
            + (["--sources", a.sources] if a.sources else [])
        return helper.relaunch_under_helper(argv)
    s = config.Settings.load()
    if a.sources:
        wanted = {x.strip() for x in a.sources.split(",") if x.strip()}
        unknown = wanted - set(s.sources)
        if unknown:
            raise SystemExit(f"Unknown source(s): {', '.join(sorted(unknown))}. Choose from: {', '.join(s.sources)}")
        s.sources = {k: k in wanted for k in s.sources}
    with RunLock():
        planner = Planner(s, Store(), client=_client(s))
        report = planner.run(dry_run=a.dry_run, since_days=a.since_days)
    print(("[dry run] " if a.dry_run else "") + report.summary(verbose=a.dry_run), flush=True)
    if a.background and report.added:
        names = ", ".join(t for t, _, _ in report.added[:3]) + ("…" if len(report.added) > 3 else "")
        helper.notify("Mako added " + (f"{len(report.added)} events" if len(report.added) > 1 else "an event"), names)
    return 1 if report.errors and not (report.added or report.updated) else 0


def cmd_mentions(a) -> int:
    from . import mentions
    from .sources.base import SourceUnavailable
    from .store import Store
    st = Store()
    after = st.cursor("whatsapp_mentions").get("pk", 0) if a.new else 0
    try:
        found, newest, how = mentions.scan(days=a.days, after_pk=after, names=a.name or config.Settings.load().my_names or None)
    except SourceUnavailable as e:
        if not helper.under_helper():
            # WhatsApp's folder may need Mako Helper's Full Disk Access on this Mac
            return helper.relaunch_under_helper(["mentions", "--days", str(a.days)] + (["--new"] if a.new else [])
                                                + sum((["--name", n] for n in (a.name or [])), []))
        raise SystemExit(f"WhatsApp: {e}")
    print(mentions.render(found, a.days, how, a.new))
    st.set_cursor("whatsapp_mentions", {"pk": max(newest, after)})
    return 0


def cmd_log(a) -> int:
    from .store import Store
    rows = Store().recent(a.n)
    if not rows:
        print("Nothing in the log yet.")
    for r in rows:
        d = json.loads(r["detail"])
        extra = d.get("when") or d.get("to") or d.get("why") or ""
        flag = " (undone)" if r["undone"] else (f"  undo: mako undo {r['id']}" if json.loads(r["undo"]) else "")
        print(f"{r['id']:>4}  {r['at'][:16].replace('T', ' ')}  {r['action']:<7} {r['title']}  {extra}{flag}")
        if d.get("source"):
            print(f"        from {d['source']}" + (f': "{d["evidence"]}"' if d.get("evidence") else ""))
    return 0


def cmd_undo(a) -> int:
    from .planner import undo
    from .store import Store
    if not helper.under_helper():
        return helper.relaunch_under_helper(["undo", str(a.id)])
    print(undo(Store(), a.id))
    return 0


def cmd_doctor(_a) -> int:
    s = config.Settings.load()
    ok = True

    def line(good, label, note=""):
        nonlocal ok
        ok &= bool(good)
        print(f"  {'✓' if good else '✗'} {label}" + (f": {note}" if note else ""))

    print("Mako doctor")
    line(helper.installed(), "Mako Helper installed", config.HELPER_APP if helper.installed() else "run `mako setup`")
    st = {}
    if helper.installed():
        try:
            st = helper.call_as_app("status")  # ask as the app, not as this terminal
        except helper.HelperError as e:
            print("   ", e)
    line(st.get("fullDiskAccess"), "Full Disk Access (Mail, Messages, WhatsApp)",
         "" if st.get("fullDiskAccess") else "System Settings > Privacy & Security > Full Disk Access > add Mako Helper")
    line(st.get("calendar") == "full", "Calendar access", st.get("calendar", "unknown"))
    line(st.get("reminders") == "full", "Reminders access", st.get("reminders", "unknown"))
    if s.engine == "claude_code":
        from .extract import claude_path
        line(os.path.exists(claude_path()), "Claude Code (reads messages using your Claude subscription)", claude_path())
    else:
        line(bool(config.api_key()), "Anthropic API key", "in Keychain" if config.api_key() else "run `mako key`")
    for name, on in s.sources.items():
        if not on:
            print(f"  - {NAMES[name]}: turned off")
    gm = os.path.exists(os.path.join(config.HOME, "gmail_token.json"))
    print(f"  {'✓' if gm else '-'} Gmail: {'connected' if gm else 'not connected (optional): mako gmail connect <client.json>'}")
    print(f"  Schedule: {service.status()} (every {s.interval_minutes} min)")
    print(f"  Engine: {s.engine}" + (f", model {s.model}, effort {s.effort}" if s.engine == "api" else ""))
    return 0 if ok else 1


def cmd_setup(a) -> int:
    s = config.Settings.load()
    s.save()
    print("1/5  Building Mako Helper…")
    subprocess.run([os.path.join(ROOT, "scripts", "build_helper.sh")], check=True)
    print("2/5  Asking macOS for Calendar, Reminders and notification access (allow each prompt)…")
    try:
        print("     ", helper.call_as_app("auth"))
    except Exception as e:
        print("      couldn't ask:", e)
    print("3/5  Full Disk Access lets Mako read Mail, Messages and WhatsApp.")
    if not helper.call_as_app("fda-check").get("fullDiskAccess"):
        print("      Opening System Settings: click +, choose ~/Applications/Mako Helper.app, and switch it on.")
        subprocess.run(["open", "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles"])
        subprocess.run(["open", "-R", config.HELPER_APP])
        input("      Press Return once Mako Helper is switched on… ")
    print("4/5  Anthropic API key (stored in your login Keychain, typed twice, hidden).")
    if config.api_key() and not a.new_key:
        print("      Already stored. (Use `mako setup --new-key` to replace it.)")
    elif not config.store_api_key_interactively():
        print("      Not stored; run `mako setup --new-key` later.")
    if a.no_schedule:
        print("5/5  Schedule not started (--no-schedule). Start it later with `mako service install`.")
    else:
        print(f"5/5  Starting the schedule (every {s.interval_minutes} minutes)…")
        print("     ", service.install(s.interval_minutes))
    print()
    return cmd_doctor(a)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="mako", description="Mako's event planner")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("setup"); sp.add_argument("--new-key", action="store_true")
    sp.add_argument("--no-schedule", action="store_true", help="set up, but don't start the background schedule yet")
    sp.set_defaults(fn=cmd_setup)
    sub.add_parser("doctor").set_defaults(fn=cmd_doctor)
    sub.add_parser("key", help="save or replace your Anthropic API key (nothing else changes)").set_defaults(
        fn=lambda a: 0 if config.store_api_key_interactively() else 1)
    ev = sub.add_parser("events").add_subparsers(dest="sub", required=True)
    r = ev.add_parser("run")
    r.add_argument("--dry-run", action="store_true", help="show what would be added, change nothing")
    r.add_argument("--since-days", type=int, help="re-read the last N days instead of only new messages")
    r.add_argument("--sources", help="only these sources this time, e.g. whatsapp,gmail")
    r.add_argument("--background", action="store_true", help=argparse.SUPPRESS)
    r.set_defaults(fn=cmd_run)
    lg = ev.add_parser("log"); lg.add_argument("-n", type=int, default=30); lg.set_defaults(fn=cmd_log)
    mn = sub.add_parser("mentions", help="WhatsApp messages that @mention you or say your name")
    mn.add_argument("--days", type=int, default=14, help="how far back to look (default 14)")
    mn.add_argument("--new", action="store_true", help="only mentions since you last checked")
    mn.add_argument("--name", action="append", help="also flag messages that say this name (repeatable)")
    mn.set_defaults(fn=cmd_mentions)
    u = sub.add_parser("undo"); u.add_argument("id", type=int); u.set_defaults(fn=cmd_undo)
    sv = sub.add_parser("service")
    sv.add_argument("action", choices=["install", "uninstall", "status"])
    sv.set_defaults(fn=lambda a: (print(service.install(config.Settings.load().interval_minutes)) if a.action == "install"
                                  else service.uninstall() if a.action == "uninstall" else print(service.status())) or 0)
    gm = sub.add_parser("gmail"); gm.add_argument("action", choices=["connect"]); gm.add_argument("client_json")
    gm.set_defaults(fn=lambda a: print("Connected:", __import__("mako.sources.gmail", fromlist=["x"]).connect(a.client_json)) or 0)
    a = p.parse_args(argv)
    return a.fn(a) or 0


if __name__ == "__main__":
    sys.exit(main())
