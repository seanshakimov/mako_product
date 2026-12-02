import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from mako import config, planner
from mako.extract import worth_reading
from mako.planner import Planner, is_duplicate, similarity, undo
from mako.sources.base import Message
from mako.store import Store

NOW = datetime(2026, 12, 1, 18, 0).astimezone()  # a Tuesday evening


class FakeClaude:
    def __init__(self, events):
        self.events, self.calls = events, []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **kw):
        self.calls.append(kw)
        return SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps({"events": self.events}))])


class FakeCal:
    def __init__(self, events=(), reminders=()):
        self.events, self.reminders, self.ops, self.n = list(events), list(reminders), [], 0

    def list_items(self, a, b):
        return {"events": list(self.events), "reminders": list(self.reminders)}

    def add_event(self, **kw):
        self.n += 1; self.ops.append(("add-event", kw)); return f"E{self.n}"

    def add_reminder(self, **kw):
        self.n += 1; self.ops.append(("add-reminder", kw)); return f"R{self.n}"

    def update(self, kind, i, **kw):
        self.ops.append(("update", kind, i, kw))

    def delete(self, kind, i):
        self.ops.append(("delete", kind, i)); return {"deleted": True}


def ev(msg=1, title="Lunch with Priya", start="2026-12-04T13:00", status="new", conf=0.9, all_day=False, end=""):
    return {"message": msg, "title": title, "start": start, "end": end, "all_day": all_day, "location": "", "kind": "social",
            "status": status, "confidence": conf, "evidence": "lunch Friday at 1"}


def msg(text="Lunch Friday at 1?", source="imessage", i="m1"):
    return Message(source=source, id=i, sent=NOW - timedelta(hours=1), sender="Priya", text=text)


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", str(tmp_path))

    def go(events, msgs, cal=None, dry=False, store=None):
        st = store or Store(str(tmp_path / "m.db"))
        monkeypatch.setattr(planner, "SOURCES", {"imessage": lambda since, cur: (msgs, {"rowid": 99})})
        s = config.Settings(); s.sources = {"imessage": True}; s.engine = "api"
        cal = cal or FakeCal()
        rep = Planner(s, st, client=FakeClaude(events), cal=cal, now=NOW).run(dry_run=dry)
        return rep, cal, st
    return go


def test_prefilter():
    assert worth_reading(msg("Lunch Friday at 1?"))
    assert not worth_reading(msg("lol ok"))
    promo = Message(source="apple_mail", id="x", sent=NOW, sender="shop", subject="Weekend sale", text="Sale this weekend", extra={"bulk": True})
    assert not worth_reading(promo)
    booking = Message(source="apple_mail", id="y", sent=NOW, sender="x", subject="Your reservation is confirmed",
                      text="Table for 2, Friday 7pm", extra={"bulk": True})
    assert worth_reading(booking)


def test_similarity_and_duplicates():
    assert similarity("Lunch with Priya", "Priya lunch") >= 0.5
    assert similarity("Dentist", "Team standup") == 0
    existing = [{"title": "Lunch w/ Priya", "start": "2026-12-04T13:00:00-07:00"}]
    from mako.extract import Found
    f = Found(msg(), "Lunch with Priya", datetime(2026, 12, 4, 13, 0).astimezone(), None, False, "", "social", "new", .9, "")
    assert is_duplicate(f, existing)


def test_adds_event_and_reminder_with_note_and_logs_undo(run):
    rep, cal, st = run([ev()], [msg()])
    kinds = [o[0] for o in cal.ops]
    assert kinds == ["add-event", "add-reminder"]
    assert "Found by Mako in iMessage from Priya" in cal.ops[0][1]["notes"]
    assert rep.added and st.cursor("imessage") == {"rowid": 99}
    entry = st.recent(1)[0]
    assert entry["action"] == "added" and len(json.loads(entry["undo"])) == 2
    print(undo(st, entry["id"], cal=cal))
    assert [o[0] for o in cal.ops[-2:]] == ["delete", "delete"]


def test_skips_what_is_already_on_the_calendar(run):
    cal = FakeCal(events=[{"title": "Lunch - Priya", "start": "2026-12-04T13:00:00", "end": "2026-12-04T14:00:00"}])
    rep, cal, _ = run([ev()], [msg()], cal=cal)
    assert not [o for o in cal.ops if o[0].startswith("add")] and rep.duplicates


def test_past_low_confidence_and_far_future_are_dropped(run):
    rep, cal, _ = run([ev(start="2026-11-20T10:00"), ev(title="Maybe coffee", conf=0.3), ev(title="Wedding", start="2028-06-01")], [msg()])
    assert not cal.ops and not rep.added


def test_flags_clash(run):
    cal = FakeCal(events=[{"title": "Design review", "start": "2026-12-04T12:30:00", "end": "2026-12-04T13:30:00", "allDay": False}])
    rep, cal, _ = run([ev()], [msg()], cal=cal)
    assert rep.added[0][2] == "Design review"
    assert "Clashes with: Design review" in cal.ops[0][1]["notes"]


def test_reschedule_moves_makos_own_items(run, tmp_path):
    rep, cal, st = run([ev(title="Team standup", start="2026-12-02T09:00")], [msg("standup tomorrow at 9")])
    rep2, cal2, _ = run([ev(title="Team standup", start="2026-12-02T09:30", status="rescheduled")],
                        [msg("standup moved to 9:30 tomorrow", i="m2")], store=st)
    assert [o[0] for o in cal2.ops] == ["update", "update"] and rep2.updated


def test_cancellation_is_flagged_not_deleted(run):
    rep, cal, st = run([ev(title="Dentist", start="2026-12-03T16:15")], [msg("dentist thursday 4:15")])
    rep2, cal2, _ = run([ev(title="Dentist", start="2026-12-03T16:15", status="cancelled")], [msg("dentist cancelled", i="m3")], store=st)
    assert not [o for o in cal2.ops if o[0] == "delete"] and rep2.flagged


def test_dry_run_changes_nothing(run):
    rep, cal, st = run([ev()], [msg()], dry=True)
    assert rep.added and not cal.ops and st.cursor("imessage") == {}


def test_failed_extraction_keeps_cursor(run, tmp_path, monkeypatch):
    def boom(**kw):
        raise RuntimeError("network down")
    st = Store(str(tmp_path / "x.db"))
    monkeypatch.setattr(planner, "SOURCES", {"imessage": lambda since, cur: ([msg()], {"rowid": 5})})
    s = config.Settings(); s.sources = {"imessage": True}; s.engine = "api"
    client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=boom)))
    rep = Planner(s, st, client=client, cal=FakeCal(), now=NOW).run()
    assert rep.errors and st.cursor("imessage") == {}


def test_claude_code_engine_parses_structured_output(monkeypatch):
    from mako import extract as ex
    seen = {}

    def fake_run(cmd, input, capture_output, text, timeout, env):
        seen["cmd"], seen["env"] = cmd, env
        return SimpleNamespace(returncode=0, stderr="", stdout=json.dumps(
            {"type": "result", "subtype": "success", "is_error": False, "structured_output": {"events": [ev()]}}))
    monkeypatch.setattr(ex.subprocess, "run", fake_run)
    monkeypatch.setenv("CLAUDECODE", "1")
    found = ex.extract(None, [msg()], NOW, "claude-opus-5-5", "low", engine="claude_code")
    assert found[0].title == "Lunch with Priya" and "--json-schema" in seen["cmd"] and '--tools' in seen["cmd"]
    assert "CLAUDECODE" not in seen["env"]
