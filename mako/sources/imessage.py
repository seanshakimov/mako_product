"""iMessage and SMS: reads the Messages app's local database (~/Library/Messages/chat.db).

Needs Full Disk Access (granted to Mako Helper). Opened read-only.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone

from .base import Message, SourceUnavailable

DB = os.path.expanduser("~/Library/Messages/chat.db")
APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)


def apple_time(v: int | float | None) -> datetime:
    """Messages stores seconds (older) or nanoseconds (newer) since 2001-01-01."""
    v = float(v or 0)
    if v > 1e12:
        v /= 1e9
    return (APPLE_EPOCH + timedelta(seconds=v)).astimezone()


def to_apple(dt: datetime) -> int:
    return int((dt - APPLE_EPOCH).total_seconds() * 1e9)


def decode_attributed_body(blob: bytes | None) -> str:
    """Pull the plain string out of an NSAttributedString 'typedstream' blob (newer macOS leaves `text` empty)."""
    if not blob:
        return ""
    i = blob.find(b"NSString")
    if i < 0:
        return ""
    i = blob.find(b"+", i)  # the '+' marks the start of the C string
    if i < 0 or i + 1 >= len(blob):
        return ""
    i += 1
    n = blob[i]
    i += 1
    if n == 0x81:      # 2-byte little-endian length
        n = int.from_bytes(blob[i:i + 2], "little"); i += 2
    elif n == 0x82:    # 3-byte
        n = int.from_bytes(blob[i:i + 3], "little"); i += 3
    elif n == 0x83:    # 4-byte
        n = int.from_bytes(blob[i:i + 4], "little"); i += 4
    return blob[i:i + n].decode("utf-8", errors="replace")


def read(since: datetime, cursor: dict, limit: int = 1000, db: str = DB) -> tuple[list[Message], dict]:
    if not os.path.exists(db):
        raise SourceUnavailable("no Messages history on this Mac")
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        con.execute("select 1 from message limit 1")
    except sqlite3.Error as e:
        raise SourceUnavailable(f"can't open Messages ({e}); grant Full Disk Access to Mako Helper") from e
    last = int(cursor.get("rowid", 0))
    rows = con.execute(
        """select m.ROWID, m.guid, m.text, m.attributedBody, m.date, m.is_from_me, coalesce(h.id,''),
                  coalesce(c.display_name,''), coalesce(c.chat_identifier,'')
           from message m
           left join handle h on h.ROWID = m.handle_id
           left join chat_message_join cmj on cmj.message_id = m.ROWID
           left join chat c on c.ROWID = cmj.chat_id
           where m.ROWID > ? and m.date > ?
           order by m.ROWID asc limit ?""",
        (last, to_apple(since) if not last else 0, limit)).fetchall()
    con.close()
    out, newest = [], last
    for rowid, guid, text, body, date, from_me, handle, chat_name, chat_id in rows:
        newest = max(newest, rowid)
        text = (text or decode_attributed_body(body)).replace("￼", "").strip()
        if not text:
            continue
        out.append(Message(source="imessage", id=guid or str(rowid), sent=apple_time(date), sender=handle,
                           text=text, from_me=bool(from_me), thread=chat_name or chat_id or handle))
    return out, {"rowid": newest}
