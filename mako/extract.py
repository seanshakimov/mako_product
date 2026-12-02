"""Find upcoming events in messages: a cheap local filter, then Claude reads what's left.

Claude returns events in a fixed JSON shape (structured outputs), so the planner never has to guess.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime

from .sources.base import Message

# --- local pre-filter: only messages that mention a time or date go to Claude -------------------
_DAYS = r"mon(day)?|tue(s|sday)?|wed(nesday)?|thu(r|rs|rsday)?|fri(day)?|sat(urday)?|sun(day)?"
_MONTHS = r"jan(uary)?|feb(ruary)?|mar(ch)?|apr(il)?|may|june?|july?|aug(ust)?|sep(t|tember)?|oct(ober)?|nov(ember)?|dec(ember)?"
CUES = re.compile(
    rf"\b({_DAYS}|{_MONTHS}|today|tonight|tomorrow|tmrw|tmr|next week|this weekend|weekend|noon|midnight|"
    r"\d{1,2}(:\d{2})?\s*(am|pm|a\.m\.|p\.m\.)|\d{1,2}:\d{2}|\d{1,2}(st|nd|rd|th)\b|\d{1,2}/\d{1,2}|"
    r"meeting|meet up|call|zoom|google meet|teams|invite|invitation|calendar|appointment|reservation|booking|"
    r"booked|rsvp|webinar|interview|deadline|due|flight|check-in|standup|stand-up|dinner|lunch|breakfast|party|"
    r"rescheduled?|moved|postponed|cancel(l)?ed)\b",
    re.I)
TRANSACTIONAL = re.compile(r"invit|reservation|booking|booked|appointment|confirm|ticket|itinerary|flight|rsvp|webinar|registration", re.I)


def worth_reading(m: Message) -> bool:
    if len(m.text) < 8 or not CUES.search(m.text):
        return False
    # newsletters and promotions: only keep them if they look like a booking or an invite
    if m.extra.get("bulk") and not TRANSACTIONAL.search(m.subject or m.text[:200]):
        return False
    return True


# --- Claude ---------------------------------------------------------------------------------------
SCHEMA = {
    "type": "object",
    "properties": {
        "events": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "message": {"type": "integer", "description": "number of the message it came from"},
                    "title": {"type": "string"},
                    "start": {"type": "string", "description": "local time YYYY-MM-DDTHH:MM, or YYYY-MM-DD if all day"},
                    "end": {"type": "string", "description": "same format, or empty if unknown"},
                    "all_day": {"type": "boolean"},
                    "location": {"type": "string"},
                    "kind": {"type": "string", "enum": ["meeting", "appointment", "social", "travel", "deadline", "other"]},
                    "status": {"type": "string", "enum": ["new", "rescheduled", "cancelled"]},
                    "confidence": {"type": "number"},
                    "evidence": {"type": "string", "description": "the few words in the message that say it"},
                },
                "required": ["message", "title", "start", "end", "all_day", "location", "kind", "status", "confidence", "evidence"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["events"],
    "additionalProperties": False,
}

INSTRUCTIONS = """You are Mako's event planner. Read the numbered messages below and list every upcoming event, meeting, appointment, reservation, deadline or plan that the person (the owner of this inbox) is part of and would want in their calendar.

Rules:
- Only events that happen after now. Skip anything already in the past.
- It must have at least a day. Resolve relative dates ("tomorrow", "Friday", "next Tuesday") against when each message was sent, not against now.
- Times are the person's local time unless the message clearly says another time zone; convert those to local time.
- Plans the person agreed to or was invited to count. Plans that were only floated with no day ("we should get lunch sometime") don't.
- Ignore marketing, sales, promotions, newsletters and generic reminders that aren't a specific booking or invite.
- If a message moves an earlier plan to a new time, give the new time with status "rescheduled". If it cancels one, status "cancelled" with the original time if known.
- Titles are short and specific, like "Lunch with Priya" or "Dentist, Lakeside Dental" (no dates or times in the title).
- If no end time is given, leave end empty. Use all_day only when there's no time of day.
- confidence: 0.9+ when day and time are explicit, about 0.7 when you had to infer, below 0.5 if unsure.
- If there are no events, return an empty list."""


@dataclass
class Found:
    message: Message
    title: str
    start: datetime
    end: datetime | None
    all_day: bool
    location: str
    kind: str
    status: str
    confidence: float
    evidence: str


def _parse_local(s: str, tz) -> datetime | None:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:19] if "T" in s else s[:10], fmt).replace(tzinfo=tz)
        except ValueError:
            continue
    return None


def format_batch(msgs: list[Message], now: datetime) -> str:
    lines = [f"Now: {now:%A %Y-%m-%d %H:%M} ({now.tzname()})", ""]
    for i, m in enumerate(msgs, 1):
        lines.append(f"--- Message {i}: {m.label()}, sent {m.sent.astimezone():%A %Y-%m-%d %H:%M}"
                     + (f", conversation: {m.thread}" if m.thread and m.source in ("imessage", "whatsapp") else ""))
        lines.append(m.text[:3000])
        lines.append("")
    return "\n".join(lines)


def claude_path() -> str:
    import shutil
    return shutil.which("claude") or os.path.expanduser("~/.local/bin/claude")


def _ask_claude_code(prompt: str, model: str | None) -> dict:
    """Run Claude Code in headless mode (uses your Claude subscription, no API credit), with no tools and no
    saved session, and get the events back as structured output."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "ANTHROPIC_"))}
    cmd = [claude_path(), "-p", "--output-format", "json", "--json-schema", json.dumps(SCHEMA),
           "--system-prompt", INSTRUCTIONS, "--tools", "", "--no-session-persistence", "--strict-mcp-config"]
    if model:
        cmd += ["--model", model]
    r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=300, env=env)
    try:
        out = json.loads(r.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"Claude Code didn't answer ({(r.stderr or r.stdout).strip()[:200]})")
    if out.get("is_error") or out.get("subtype") != "success":
        raise RuntimeError(f"Claude Code: {out.get('result') or out.get('subtype')}")
    return out.get("structured_output") or json.loads(out.get("result") or '{"events": []}')


def extract(client, msgs: list[Message], now: datetime, model: str, effort: str, engine: str = "api") -> list[Found]:
    if not msgs:
        return []
    if engine == "claude_code":
        return _to_found(_ask_claude_code(format_batch(msgs, now), None if model.startswith("claude-opus-5-5") else model), msgs, now)
    resp = client.beta.messages.create(
        model=model,
        max_tokens=8000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": SCHEMA}},
        system=INSTRUCTIONS,
        messages=[{"role": "user", "content": format_batch(msgs, now)}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined to read this batch")
    text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
    return _to_found(json.loads(text or '{"events": []}'), msgs, now)


def _to_found(data: dict, msgs: list[Message], now: datetime) -> list[Found]:
    tz = now.tzinfo
    out: list[Found] = []
    for e in data.get("events", []):
        idx = int(e.get("message", 0)) - 1
        start = _parse_local(e.get("start", ""), tz)
        if not (0 <= idx < len(msgs)) or start is None:
            continue
        out.append(Found(message=msgs[idx], title=e["title"].strip()[:120], start=start,
                         end=_parse_local(e.get("end", ""), tz), all_day=bool(e.get("all_day")),
                         location=(e.get("location") or "").strip()[:200], kind=e.get("kind", "other"),
                         status=e.get("status", "new"), confidence=float(e.get("confidence", 0)),
                         evidence=(e.get("evidence") or "").strip()[:240]))
    return out
