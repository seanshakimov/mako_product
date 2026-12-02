"""What every message source hands to the planner."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class Message:
    source: str            # "apple_mail", "imessage", "whatsapp", "gmail"
    id: str                # stable id within the source (used to skip messages already read)
    sent: datetime         # timezone-aware
    sender: str
    text: str              # subject + body for email, the message for chats
    subject: str = ""
    from_me: bool = False
    thread: str = ""       # chat name or email subject, for context
    dedupe_key: str = ""   # e.g. RFC Message-ID, so the same email via Mail and Gmail counts once
    extra: dict = field(default_factory=dict)

    def label(self) -> str:
        who = "me" if self.from_me else (self.sender or "unknown")
        where = {"apple_mail": "Email", "gmail": "Email", "imessage": "iMessage", "whatsapp": "WhatsApp"}.get(self.source, self.source)
        return f"{where} from {who}"


class SourceUnavailable(Exception):
    """The source can't be read right now (not set up, no permission, app not installed)."""
