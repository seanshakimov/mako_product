"""The event planner: read new messages, find upcoming events, skip what's already on the calendar or in
Reminders, add the rest to Mako's calendar and Reminders list, and log every action so it can be undone."""

from __future__ import annotations

import fcntl
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from . import config, helper
from .extract import Found, extract, worth_reading
from .sources import NAMES, SOURCES, Message, SourceUnavailable
from .store import Store

STOP = {"the", "a", "an", "with", "and", "at", "for", "of", "to", "on", "in", "my", "your", "our", "w", "re", "fwd"}


def words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", (s or "").lower()) if w not in STOP and len(w) > 1}


def similarity(a: str, b: str) -> float:
    A, B = words(a), words(b)
    if not A or not B:
        return 0.0
    if A <= B or B <= A:
        return max(len(A & B) / min(len(A), len(B)) * 0.9, len(A & B) / len(A | B))
    return len(A & B) / len(A | B)


def _dt(s) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone()
    except ValueError:
        return None


def is_duplicate(f: Found, existing: list[dict]) -> dict | None:
    """Already on the calendar or in Reminders? Same day and a similar title, or close in time and related."""
    for x in existing:
        when = _dt(x.get("start") or x.get("due"))
        if when is None:
            continue
        sim = similarity(f.title, x.get("title", ""))
        same_day = when.date() == f.start.date()
        close = abs((when - f.start).total_seconds()) <= 90 * 60
        if (same_day and sim >= 0.5) or (close and sim >= 0.25) or (sim >= 0.8 and abs((when.date() - f.start.date()).days) <= 1):
            return x
    return None


def clashes(f: Found, events: list[dict]) -> list[dict]:
    if f.all_day:
        return []
    start, end = f.start, f.end or f.start + timedelta(hours=1)
    out = []
    for e in events:
        if e.get("allDay"):
            continue
        s, t = _dt(e.get("start")), _dt(e.get("end"))
        if s and t and s < end and start < t and similarity(e.get("title", ""), f.title) < 0.5:
            out.append(e)
    return out


@dataclass
class Report:
    run_id: str
    read: dict = field(default_factory=dict)          # source -> messages read
    skipped_sources: dict = field(default_factory=dict)  # source -> reason
    added: list = field(default_factory=list)
    updated: list = field(default_factory=list)
    duplicates: list = field(default_factory=list)
    flagged: list = field(default_factory=list)
    errors: list = field(default_factory=list)
    dropped: list = field(default_factory=list)       # (title, when, reason, source) Claude found but Mako didn't add
    considered: int = 0                               # messages that mentioned a time and went to Claude

    def summary(self, verbose: bool = False) -> str:
        parts = [f"Read {sum(self.read.values())} new messages ({', '.join(f'{NAMES[k]} {v}' for k, v in self.read.items()) or 'none'})."]
        for title, when, clash in self.added:
            parts.append(f"  + {title}, {when}" + (f"  (clashes with {clash})" if clash else ""))
        for title, when in self.updated:
            parts.append(f"  ~ {title}, moved to {when}")
        for title, note in self.flagged:
            parts.append(f"  ! {title}: {note}")
        for title, existing in self.duplicates:
            parts.append(f"  = {title}: already there ({existing})")
        if verbose:
            parts.insert(1, f"  {self.considered} mentioned a day, time or plan and went to Claude.")
            for title, when, why, src in self.dropped:
                parts.append(f"  - {title}, {when} ({src}): skipped, {why}")
        for k, why in self.skipped_sources.items():
            parts.append(f"  {NAMES[k]} skipped: {why}")
        for e in self.errors:
            parts.append(f"  Error: {e}")
        if not (self.added or self.updated or self.flagged):
            parts.append("  Nothing new to add.")
        return "\n".join(parts)


def when_text(f: Found) -> str:
    return f"{f.start:%a %-d %b}" if f.all_day else f"{f.start:%a %-d %b, %-I:%M %p}"


class Planner:
    def __init__(self, settings: config.Settings, store: Store, client=None, cal=helper, now: datetime | None = None):
        self.s, self.store, self.client, self.cal = settings, store, client, cal
        self.now = now or datetime.now().astimezone()

    # --- reading ---------------------------------------------------------------------------------
    def collect(self, report: Report, since_days: int | None) -> list[Message]:
        msgs: list[Message] = []
        for name, read in SOURCES.items():
            if not self.s.sources.get(name):
                continue
            cursor = {} if since_days else self.store.cursor(name)
            since = self.now - timedelta(days=since_days or self.s.first_run_days)
            try:
                got, new_cursor = read(since, cursor)
            except SourceUnavailable as e:
                report.skipped_sources[name] = str(e)
                continue
            except Exception as e:  # one broken source never stops the others
                report.skipped_sources[name] = f"unexpected error: {e}"
                continue
            report.read[name] = len(got)
            self.pending_cursors[name] = new_cursor
            msgs += [m for m in got if not (m.dedupe_key and self.store.seen(m.dedupe_key))]
        return msgs

    # --- the run ---------------------------------------------------------------------------------
    def run(self, dry_run: bool = False, since_days: int | None = None) -> Report:
        report = Report(run_id=uuid.uuid4().hex[:8])
        self.pending_cursors: dict[str, dict] = {}
        msgs = [m for m in self.collect(report, since_days) if worth_reading(m)]
        found: list[Found] = []
        for i in range(0, len(msgs), 15):
            try:
                found += extract(self.client, msgs[i:i + 15], self.now, self.s.model, self.s.effort, self.s.engine)
            except Exception as e:
                report.errors.append(f"reading messages failed: {e}")
                return report  # keep cursors where they were, so these messages are read again next time
        horizon = self.now + timedelta(days=self.s.horizon_days)
        report.considered = len(msgs)
        kept = []
        for f in found:
            past = f.start.date() < self.now.date() if f.all_day else f.start < self.now
            why = ("already happened" if past else f"not sure enough ({f.confidence:.1f})" if f.confidence < self.s.min_confidence
                   else "too far ahead" if f.start > horizon else "")
            (report.dropped.append((f.title, when_text(f), why, f.message.label())) if why else kept.append(f))
        found = kept
        found = self._dedupe_batch(found)

        if found:
            lo = min(f.start for f in found) - timedelta(days=1)
            hi = max(f.start for f in found) + timedelta(days=2)
            existing = self.cal.list_items(lo, hi)
            events, reminders = existing.get("events") or [], existing.get("reminders") or []
        else:
            events, reminders = [], []

        for f in found:
            try:
                self._handle(f, events, reminders, report, dry_run)
            except Exception as e:
                report.errors.append(f"{f.title}: {e}")
        if not dry_run:
            for name, cur in self.pending_cursors.items():
                self.store.set_cursor(name, cur)
            self.store.con.commit()
        return report

    def _dedupe_batch(self, found: list[Found]) -> list[Found]:
        out: list[Found] = []
        for f in sorted(found, key=lambda f: -f.confidence):
            if not any(f.start.date() == g.start.date() and similarity(f.title, g.title) >= 0.5 and f.status == g.status for g in out):
                out.append(f)
        return sorted(out, key=lambda f: f.start)

    def _mine(self, f: Found):
        """One of Mako's own items that this message is about (for moves and cancellations)."""
        best, score = None, 0.0
        for it in self.store.active_items():
            st = _dt(it["start"])
            if st is None or abs((st - f.start).days) > 21:
                continue
            sim = similarity(f.title, it["title"])
            if sim >= 0.5 and sim > score:
                best, score = it, sim
        return best

    def _handle(self, f: Found, events: list[dict], reminders: list[dict], report: Report, dry: bool) -> None:
        src = f"Found by Mako in {f.message.label()}"
        note = f'{src}: "{f.evidence}"' if f.evidence else src
        if f.status == "rescheduled" and (it := self._mine(f)):
            if not dry:
                undo = []
                if it["event_id"]:
                    self.cal.update("event", it["event_id"], start=helper.iso(f.start), end=helper.iso(f.end) if f.end else None)
                    undo.append({"op": "update", "kind": "event", "id": it["event_id"], "start": it["start"], "end": it["end_"]})
                if it["reminder_id"]:
                    self.cal.update("reminder", it["reminder_id"], due=helper.iso(f.start), allDay=f.all_day,
                                    alertMinutes=self.s.reminder_alert_minutes)
                    undo.append({"op": "update", "kind": "reminder", "id": it["reminder_id"], "due": it["start"]})
                self.store.update_item(it["id"], start=f.start.isoformat(), end_=f.end.isoformat() if f.end else None)
                self.store.log(report.run_id, "moved", it["title"], {"to": f.start.isoformat(), "source": f.message.label(),
                                                                     "evidence": f.evidence}, undo)
            report.updated.append((it["title"], when_text(f)))
            return
        if f.status == "cancelled":
            it = self._mine(f)
            # Removing things is a big action: Mako flags it and leaves the decision to you.
            if it and not dry:
                for kind, key in (("event", "event_id"), ("reminder", "reminder_id")):
                    if it[key]:
                        self.cal.update(kind, it[key], notes=f'Possibly cancelled. {src}: "{f.evidence}"')
                self.store.log(report.run_id, "flagged", it["title"], {"why": "possibly cancelled", "evidence": f.evidence})
            report.flagged.append((it["title"] if it else f.title, "message says it's cancelled; left for you to remove"))
            return

        dup = is_duplicate(f, events + reminders)
        if dup:
            report.duplicates.append((f.title, dup.get("title")))
            return
        if any(similarity(f.title, it["title"]) >= 0.5 and _dt(it["start"]) and _dt(it["start"]).date() == f.start.date()
               for it in self.store.active_items()):
            report.duplicates.append((f.title, "already added by Mako"))
            return

        clash = clashes(f, events)
        clash_name = clash[0].get("title") if clash else ""
        notes = note + (f"\nClashes with: {', '.join(c.get('title', '') for c in clash)}" if clash else "")
        report.added.append((f.title, when_text(f), clash_name))
        if dry:
            return
        event_id = reminder_id = None
        undo = []
        if self.s.add_to_calendar:
            event_id = self.cal.add_event(title=f.title, start=helper.iso(f.start),
                                          end=helper.iso(f.end) if f.end and f.end > f.start else None,
                                          allDay=f.all_day, location=f.location, notes=notes)
            undo.append({"op": "delete", "kind": "event", "id": event_id})
            events.append({"title": f.title, "start": helper.iso(f.start),
                           "end": helper.iso(f.end or f.start + timedelta(hours=1)), "allDay": f.all_day})
        if self.s.add_to_reminders:
            reminder_id = self.cal.add_reminder(title=f.title, due=helper.iso(f.start), allDay=f.all_day,
                                                alertMinutes=self.s.reminder_alert_minutes, notes=notes)
            undo.append({"op": "delete", "kind": "reminder", "id": reminder_id})
        self.store.add_item(title=f.title, start=f.start.isoformat(), end_=f.end.isoformat() if f.end else None,
                            all_day=int(f.all_day), location=f.location, event_id=event_id, reminder_id=reminder_id,
                            source=f.message.source, message_id=f.message.id, evidence=f.evidence)
        self.store.log(report.run_id, "added", f.title,
                       {"when": when_text(f), "location": f.location, "source": f.message.label(), "evidence": f.evidence,
                        "clashes": [c.get("title") for c in clash]}, undo)


def undo(store: Store, log_id: int, cal=helper) -> str:
    e = store.entry(log_id)
    if e is None:
        return f"No log entry {log_id}."
    if e["undone"]:
        return f"Entry {log_id} was already undone."
    import json
    steps = json.loads(e["undo"])
    if not steps:
        return f"Entry {log_id} ({e['action']}) has nothing to undo."
    for st in steps:
        if st["op"] == "delete":
            cal.delete(st["kind"], st["id"])
        elif st["op"] == "update":
            if st["kind"] == "event":
                cal.update("event", st["id"], start=st["start"], end=st.get("end"))
            else:
                cal.update("reminder", st["id"], due=st["due"])
    for it in store.active_items():
        if e["action"] == "added" and any(st["id"] in (it["event_id"], it["reminder_id"]) for st in steps):
            store.update_item(it["id"], status="undone")
    store.mark_undone(log_id)
    return f"Undid {e['action']}: {e['title']}."


class RunLock:
    """Only one planner run at a time (the schedule and a manual run can't overlap)."""

    def __enter__(self):
        os.makedirs(config.HOME, exist_ok=True)
        self.f = open(os.path.join(config.HOME, "planner.lock"), "w")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("Another Mako run is in progress.")
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()
