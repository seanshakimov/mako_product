"""Apple Mail: reads the local mail index and message files, so it covers every account in Mail.app.

Needs Full Disk Access (granted to Mako Helper). Read-only: the database is opened in read-only mode.
"""

from __future__ import annotations

import email
import email.policy
import glob
import os
import re
import sqlite3
from datetime import datetime, timezone
from html import unescape

from .base import Message, SourceUnavailable

MAIL_ROOT = os.path.expanduser("~/Library/Mail")
MAX_BODY = 6000


def find_index(root: str = MAIL_ROOT) -> str:
    """The newest V*/MailData/Envelope Index."""
    cands = sorted(glob.glob(os.path.join(root, "V*", "MailData", "Envelope Index")),
                   key=lambda p: int(re.sub(r"\D", "", p.split(os.sep)[-3]) or 0))
    if not cands:
        if os.path.isdir(root) and not os.access(root, os.R_OK):
            raise SourceUnavailable("Apple Mail needs Full Disk Access for Mako Helper")
        raise SourceUnavailable("no Apple Mail data found (is Mail set up on this Mac?)")
    return cands[-1]


def _ro(path: str) -> sqlite3.Connection:
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        con.execute("select 1")
        return con
    except sqlite3.Error as e:
        raise SourceUnavailable(f"can't open Apple Mail's index ({e}); grant Full Disk Access to Mako Helper") from e


def html_to_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", html)
    html = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", html)
    text = unescape(re.sub(r"<[^>]+>", " ", html))
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n\n", text)).strip()


def body_from_emlx(path: str) -> tuple[str, dict]:
    """Plain text of an .emlx file (a byte count line, then the RFC 822 message), plus a few headers."""
    with open(path, "rb") as f:
        first = f.readline()
        try:
            n = int(first.strip())
            raw = f.read(n)
        except ValueError:
            raw = first + f.read()
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    headers = {k: str(msg.get(k, "")) for k in ("Message-ID", "List-Unsubscribe", "Content-Type")}
    text = ""
    try:
        part = msg.get_body(preferencelist=("plain", "html"))
        if part is not None:
            content = part.get_content()
            text = html_to_text(content) if part.get_content_subtype() == "html" else content
    except Exception:
        pass
    if not text:
        for part in msg.walk():
            if part.get_content_type() == "text/calendar":
                try:
                    text = part.get_content()
                except Exception:
                    pass
    return text[:MAX_BODY], headers


def index_emlx(root: str = MAIL_ROOT) -> dict[int, str]:
    """Map message ROWID -> .emlx path (full messages preferred over .partial.emlx)."""
    found: dict[int, str] = {}
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            if not name.endswith(".emlx"):
                continue
            stem = name.split(".")[0]
            if stem.isdigit():
                rid = int(stem)
                if rid not in found or ".partial." in found[rid]:
                    found[rid] = os.path.join(dirpath, name)
    return found


def read(since: datetime, cursor: dict, limit: int = 400, root: str = MAIL_ROOT) -> tuple[list[Message], dict]:
    """Messages received after the cursor (or `since` on the first run). Returns (messages, new cursor)."""
    con = _ro(find_index(root))
    after = float(cursor.get("date_received", since.timestamp()))
    cols = {r[1] for r in con.execute("pragma table_info(messages)")}
    has_global = "global_message_id" in cols
    q = f"""
      select m.ROWID, m.date_received, coalesce(s.subject,''), coalesce(a.address,''), coalesce(a.comment,''),
             coalesce(mb.url,''), {"coalesce(g.message_id_header,'')" if has_global else "''"},
             coalesce(su.summary,'')
      from messages m
      left join subjects s on s.ROWID = m.subject
      left join addresses a on a.ROWID = m.sender
      left join mailboxes mb on mb.ROWID = m.mailbox
      {"left join message_global_data g on g.ROWID = m.global_message_id" if has_global else ""}
      left join summaries su on su.ROWID = m.summary
      where m.date_received > ? and coalesce(m.deleted,0) = 0
      order by m.date_received asc limit ?"""
    try:
        rows = con.execute(q, (after, limit)).fetchall()
    except sqlite3.Error:
        # older/newer schemas without summaries
        rows = con.execute(q.replace("left join summaries su on su.ROWID = m.summary", "").replace("coalesce(su.summary,'')", "''"),
                           (after, limit)).fetchall()
    con.close()
    paths = index_emlx(root) if rows else {}
    out: list[Message] = []
    newest = after
    for rid, received, subject, addr, name, mailbox, msgid, summary in rows:
        newest = max(newest, float(received or 0))
        box = mailbox.lower()
        if any(k in box for k in ("junk", "spam", "trash", "deleted", "drafts")):
            continue
        body, headers = ("", {})
        if rid in paths:
            try:
                body, headers = body_from_emlx(paths[rid])
            except Exception:
                body = ""
        body = body or summary
        out.append(Message(
            source="apple_mail", id=str(rid), sent=datetime.fromtimestamp(float(received), tz=timezone.utc).astimezone(),
            sender=f"{name} <{addr}>".strip() if name else addr, subject=subject, thread=subject,
            text=f"Subject: {subject}\n\n{body}".strip(), from_me="sent" in box,
            dedupe_key=(msgid or headers.get("Message-ID", "")).strip("<> "),
            extra={"bulk": bool(headers.get("List-Unsubscribe"))},
        ))
    return out, {"date_received": newest}
