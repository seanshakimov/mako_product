"""Message sources the event planner reads. Each has read(since, cursor) -> (messages, new_cursor)."""

from . import apple_mail, gmail, imessage, whatsapp
from .base import Message, SourceUnavailable

SOURCES = {
    "apple_mail": apple_mail.read,
    "imessage": imessage.read,
    "whatsapp": whatsapp.read,
    "gmail": gmail.read,
}
NAMES = {"apple_mail": "Apple Mail", "imessage": "iMessage", "whatsapp": "WhatsApp", "gmail": "Gmail"}

__all__ = ["SOURCES", "NAMES", "Message", "SourceUnavailable"]
