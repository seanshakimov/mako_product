"""WhatsApp: reads the WhatsApp desktop app's local chat history.

WhatsApp can change this format without notice; if it does, this source reports itself unavailable
instead of failing the run. Needs Full Disk Access (granted to Mako Helper). Opened read-only.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime, timedelta, timezone

from .base import Message, SourceUnavailable

DB = os.path.expanduser("~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared/ChatStorage.sqlite")
APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)


def read(since: datetime, cursor: dict, limit: int = 1000, db: str = DB) -> tuple[list[Message], dict]:
    if not os.path.exists(db):
        raise SourceUnavailable("no WhatsApp desktop history on this Mac (open WhatsApp once and sign in)")
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        con.execute("select 1 from ZWAMESSAGE limit 1")
    except sqlite3.Error as e:
        raise SourceUnavailable(f"can't read WhatsApp's history ({e})") from e
    last = int(cursor.get("pk", 0))
    since_s = (since - APPLE_EPOCH).total_seconds()
    try:
        rows = con.execute(
            """select m.Z_PK, coalesce(m.ZSTANZAID,''), m.ZTEXT, m.ZMESSAGEDATE, m.ZISFROMME,
                      coalesce(m.ZFROMJID,''), coalesce(s.ZPARTNERNAME,''), coalesce(s.ZCONTACTJID,'')
               from ZWAMESSAGE m left join ZWACHATSESSION s on s.Z_PK = m.ZCHATSESSION
               where m.Z_PK > ? and m.ZMESSAGEDATE > ? and m.ZTEXT is not null
               order by m.Z_PK asc limit ?""",
            (last, since_s if not last else -1e12, limit)).fetchall()
    except sqlite3.Error as e:
        raise SourceUnavailable(f"WhatsApp's storage format changed ({e})") from e
    finally:
        con.close()
    out, newest = [], last
    for pk, stanza, text, date, from_me, from_jid, partner, chat_jid in rows:
        newest = max(newest, pk)
        if not (text or "").strip():
            continue
        out.append(Message(source="whatsapp", id=stanza or str(pk),
                           sent=(APPLE_EPOCH + timedelta(seconds=float(date or 0))).astimezone(),
                           sender=partner or from_jid or chat_jid, text=text.strip(), from_me=bool(from_me),
                           thread=partner or chat_jid))
    return out, {"pk": newest}
