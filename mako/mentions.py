"""WhatsApp mentions: every message where someone @mentions you or says your name.

WhatsApp keeps no list of mentions; an @mention is "@" plus the person's ID inside the message text.
Your own IDs are found automatically: you're listed as a member of every group you're in, but you never
appear as the sender of someone else's message.
"""

from __future__ import annotations

import collections
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .sources import whatsapp
from .sources.base import SourceUnavailable

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)
AT = re.compile(r"@(\d{6,})")


@dataclass
class Mention:
    pk: int
    chat: str
    sender: str
    sent: datetime
    text: str          # with @numbers replaced by names, and yours by "@you"
    how: str           # "@mentioned you" or "said your name"


def _open(db: str) -> sqlite3.Connection:
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        con.execute("select 1 from ZWAMESSAGE limit 1")
        return con
    except sqlite3.Error as e:
        raise SourceUnavailable(f"can't read WhatsApp's history ({e})") from e


def find_me(con: sqlite3.Connection) -> tuple[set[str], str]:
    """Your WhatsApp IDs (digits only) and, if WhatsApp knows it, your first name."""
    groups: dict[str, set[int]] = collections.defaultdict(set)
    for chat, jid in con.execute("select ZCHATSESSION, ZMEMBERJID from ZWAGROUPMEMBER where ZMEMBERJID is not null"):
        groups[jid].add(chat)
    if not groups:
        return set(), ""
    senders = {j for (j,) in con.execute(
        "select m.ZMEMBERJID from ZWAMESSAGE x join ZWAGROUPMEMBER m on m.Z_PK = x.ZGROUPMEMBER where x.ZISFROMME = 0")}
    most = max(len(c) for c in groups.values())
    mine = {j for j, chats in groups.items() if len(chats) == most and j not in senders}
    if len(groups) > 1 and len(mine) > 3:  # couldn't tell you apart from the others
        return set(), ""
    name = ""
    for j in mine:
        r = con.execute("select ZPUSHNAME from ZWAPROFILEPUSHNAME where ZJID = ?", (j,)).fetchone()
        if r and _real(r[0]):
            name = _real(r[0]).split()[0]
            break
    return {j.split("@")[0] for j in mine}, name


ENCODED = re.compile(r"^[A-Za-z0-9+/]{1,12}={1,2}$")  # WhatsApp sometimes stores an encoded placeholder, not a name


def _real(name) -> str:
    name = (name or "").strip() if isinstance(name, str) else ""
    return "" if not name or ENCODED.match(name) else name


def _names(con: sqlite3.Connection) -> dict[str, str]:
    """ID digits -> a readable name. Your own name for a one-to-one chat wins (e.g. "Mom"), then contact
    names from group records, then the name people set in WhatsApp."""
    out: dict[str, str] = {}
    for jid, push in con.execute("select ZJID, ZPUSHNAME from ZWAPROFILEPUSHNAME where ZPUSHNAME is not null"):
        if _real(push):
            out[jid.split("@")[0]] = _real(push)
    for jid, cname, first in con.execute("select ZMEMBERJID, ZCONTACTNAME, ZFIRSTNAME from ZWAGROUPMEMBER where ZMEMBERJID is not null"):
        if _real(cname) or _real(first):
            out[jid.split("@")[0]] = _real(cname) or _real(first)
    for jid, partner in con.execute("select ZCONTACTJID, ZPARTNERNAME from ZWACHATSESSION where ZSESSIONTYPE = 0 and ZCONTACTJID is not null"):
        if _real(partner):
            out[jid.split("@")[0]] = _real(partner)
    return out


def scan(days: int = 14, after_pk: int = 0, names: list[str] | None = None,
         db: str = whatsapp.DB) -> tuple[list[Mention], int, str]:
    """Mentions of you in the last `days` (and after message `after_pk`). Returns (mentions, newest pk, how you were found)."""
    con = _open(db)
    me, first = find_me(con)
    words = [n for n in (names or ([first] if first else [])) if n and len(n) >= 3]
    if not me and not words:
        con.close()
        raise SourceUnavailable("couldn't work out which WhatsApp account is yours; set your name with --name")
    who = _names(con)
    name_re = re.compile(r"\b(" + "|".join(map(re.escape, words)) + r")\b", re.I) if words else None
    since = (datetime.now(timezone.utc) - timedelta(days=days) - APPLE_EPOCH).total_seconds()
    rows = con.execute(
        """select x.Z_PK, x.ZTEXT, x.ZMESSAGEDATE, coalesce(s.ZPARTNERNAME, ''), s.ZSESSIONTYPE,
                  coalesce(m.ZCONTACTNAME, m.ZFIRSTNAME, x.ZPUSHNAME, ''), coalesce(m.ZMEMBERJID, x.ZFROMJID, '')
           from ZWAMESSAGE x
           left join ZWACHATSESSION s on s.Z_PK = x.ZCHATSESSION
           left join ZWAGROUPMEMBER m on m.Z_PK = x.ZGROUPMEMBER
           where x.ZISFROMME = 0 and x.ZTEXT is not null and x.ZMESSAGEDATE > ? and x.Z_PK > ?
           order by x.ZMESSAGEDATE asc""", (since, after_pk)).fetchall()
    newest = after_pk
    out: list[Mention] = []
    for pk, text, date, chat, kind, sender_name, sender_jid in rows:
        newest = max(newest, pk)
        tagged = any(d in me for d in AT.findall(text))
        named = bool(name_re and name_re.search(text))
        if not (tagged or named):
            continue
        readable = AT.sub(lambda m: "@you" if m.group(1) in me else "@" + who.get(m.group(1), "…" + m.group(1)[-4:]), text)
        sender = who.get(sender_jid.split("@")[0], "") or _real(sender_name) or (chat if kind == 0 else "someone")
        out.append(Mention(pk=pk, chat=chat or "(unnamed chat)", sender=sender,
                           sent=(APPLE_EPOCH + timedelta(seconds=float(date))).astimezone(), text=readable.strip(),
                           how="@mentioned you" if tagged else "said your name"))
    con.close()
    how_found = f"{len(me)} of your WhatsApp IDs" + (f" and your name ({', '.join(words)})" if words else "")
    return out, newest, how_found


def render(mentions: list[Mention], days: int, how_found: str, only_new: bool) -> str:
    if not mentions:
        return f"No {'new ' if only_new else ''}mentions of you on WhatsApp in the last {days} days. (Looked for {how_found}.)"
    by_chat: dict[str, list[Mention]] = collections.defaultdict(list)
    for m in mentions:
        by_chat[m.chat].append(m)
    lines = [f"{len(mentions)} {'new ' if only_new else ''}WhatsApp message{'s' if len(mentions) != 1 else ''} mentioning you "
             f"in the last {days} days, in {len(by_chat)} chat{'s' if len(by_chat) != 1 else ''}:", ""]
    for chat, ms in sorted(by_chat.items(), key=lambda kv: -kv[1][-1].sent.timestamp()):
        lines.append(f"{chat}  ({len(ms)})")
        for m in ms:
            body = m.text.replace("\n", "\n" + " " * 8)
            lines.append(f"  {m.sent:%a %-d %b %H:%M}  {m.sender} {m.how}:")
            lines.append(f"        {body}")
        lines.append("")
    return "\n".join(lines).rstrip()
