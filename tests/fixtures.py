"""Small fake copies of the Mail, Messages and WhatsApp databases, with the same tables and columns."""

import os
import sqlite3
from datetime import datetime, timezone

APPLE_EPOCH = datetime(2001, 1, 1, tzinfo=timezone.utc)


def typedstream(text: str) -> bytes:
    raw = text.encode()
    n = len(raw)
    length = bytes([n]) if n < 0x80 else b"\x81" + n.to_bytes(2, "little")
    return b"\x04\x0bstreamtyped\x81\xe8\x03\x84\x01@\x84\x84\x84\x12NSAttributedString\x00\x84\x84\x08NSObject\x00\x85\x92\x84\x84\x84\x08NSString\x01\x94\x84\x01+" + length + raw + b"\x86\x84\x02iI"


def imessage_db(path: str, rows: list[tuple]) -> None:
    """rows: (text_or_None, attributed_text_or_None, sent_datetime, from_me, handle, chat_name)"""
    con = sqlite3.connect(path)
    con.executescript("""
      create table handle (ROWID integer primary key, id text);
      create table chat (ROWID integer primary key, display_name text, chat_identifier text);
      create table chat_message_join (chat_id integer, message_id integer);
      create table message (ROWID integer primary key, guid text, text text, attributedBody blob, date integer,
                            is_from_me integer, handle_id integer);""")
    for i, (text, attr, sent, from_me, handle, chat) in enumerate(rows, 1):
        con.execute("insert into handle values(?,?)", (i, handle))
        con.execute("insert into chat values(?,?,?)", (i, chat, handle))
        con.execute("insert into chat_message_join values(?,?)", (i, i))
        con.execute("insert into message values(?,?,?,?,?,?,?)",
                    (i, f"guid-{i}", text, typedstream(attr) if attr else None,
                     int((sent - APPLE_EPOCH).total_seconds() * 1e9), int(from_me), i))
    con.commit(); con.close()


def whatsapp_db(path: str, rows: list[tuple]) -> None:
    """rows: (text, sent_datetime, from_me, partner_name)"""
    con = sqlite3.connect(path)
    con.executescript("""
      create table ZWACHATSESSION (Z_PK integer primary key, ZPARTNERNAME text, ZCONTACTJID text);
      create table ZWAMESSAGE (Z_PK integer primary key, ZSTANZAID text, ZTEXT text, ZMESSAGEDATE real,
                               ZISFROMME integer, ZFROMJID text, ZCHATSESSION integer);""")
    for i, (text, sent, from_me, partner) in enumerate(rows, 1):
        con.execute("insert into ZWACHATSESSION values(?,?,?)", (i, partner, f"{i}@s.whatsapp.net"))
        con.execute("insert into ZWAMESSAGE values(?,?,?,?,?,?,?)",
                    (i, f"stanza-{i}", text, (sent - APPLE_EPOCH).total_seconds(), int(from_me), f"{i}@s.whatsapp.net", i))
    con.commit(); con.close()


def mail_root(root: str, rows: list[tuple]) -> None:
    """rows: (subject, sender_addr, sender_name, received_datetime, body, mailbox_url, message_id, bulk)"""
    data = os.path.join(root, "V10", "MailData")
    os.makedirs(data)
    con = sqlite3.connect(os.path.join(data, "Envelope Index"))
    con.executescript("""
      create table subjects (ROWID integer primary key, subject text);
      create table addresses (ROWID integer primary key, address text, comment text);
      create table mailboxes (ROWID integer primary key, url text);
      create table summaries (ROWID integer primary key, summary text);
      create table message_global_data (ROWID integer primary key, message_id_header text);
      create table messages (ROWID integer primary key, subject integer, sender integer, mailbox integer,
                             date_received integer, deleted integer, global_message_id integer, summary integer);""")
    for i, (subject, addr, name, received, body, box, msgid, bulk) in enumerate(rows, 1):
        con.execute("insert into subjects values(?,?)", (i, subject))
        con.execute("insert into addresses values(?,?,?)", (i, addr, name))
        con.execute("insert into mailboxes values(?,?)", (i, box))
        con.execute("insert into summaries values(?,?)", (i, body[:40]))
        con.execute("insert into message_global_data values(?,?)", (i, f"<{msgid}>"))
        con.execute("insert into messages values(?,?,?,?,?,?,?,?)", (i, i, i, i, int(received.timestamp()), 0, i, i))
        msgdir = os.path.join(root, "V10", "ACCOUNT", "INBOX.mbox", "UUID", "Data", "Messages")
        os.makedirs(msgdir, exist_ok=True)
        headers = f"From: {name} <{addr}>\r\nSubject: {subject}\r\nMessage-ID: <{msgid}>\r\n" + \
                  ("List-Unsubscribe: <mailto:x@y>\r\n" if bulk else "") + "Content-Type: text/plain; charset=utf-8\r\n\r\n"
        raw = (headers + body).encode()
        with open(os.path.join(msgdir, f"{i}.emlx"), "wb") as f:
            f.write(f"{len(raw)}\n".encode() + raw + b"<?xml version=\"1.0\"?><plist></plist>")
    con.commit(); con.close()
