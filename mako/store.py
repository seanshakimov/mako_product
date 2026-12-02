"""Mako's local memory: where each source left off, what she created, and an activity log you can undo from.

Lives in ~/.mako/mako.db (readable only by you).
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime

from . import config

SCHEMA = """
create table if not exists cursors (source text primary key, data text not null);
create table if not exists seen_keys (key text primary key, at text not null);
create table if not exists items (
  id integer primary key,
  title text not null, start text not null, end_ text, all_day integer not null default 0, location text default '',
  event_id text, reminder_id text, source text, message_id text, evidence text,
  status text not null default 'active', created_at text not null
);
create table if not exists log (
  id integer primary key, run_id text not null, at text not null, action text not null,
  title text not null default '', detail text not null default '{}', undo text not null default '[]',
  undone integer not null default 0
);
"""


class Store:
    def __init__(self, path: str = config.DB):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        new = not os.path.exists(path)
        self.con = sqlite3.connect(path)
        self.con.row_factory = sqlite3.Row
        self.con.executescript(SCHEMA)
        if new:
            os.chmod(path, 0o600)

    # cursors
    def cursor(self, source: str) -> dict:
        r = self.con.execute("select data from cursors where source=?", (source,)).fetchone()
        return json.loads(r["data"]) if r else {}

    def set_cursor(self, source: str, data: dict) -> None:
        self.con.execute("insert into cursors values(?,?) on conflict(source) do update set data=excluded.data",
                         (source, json.dumps(data)))
        self.con.commit()

    # cross-source duplicates (the same email through Apple Mail and Gmail)
    def seen(self, key: str) -> bool:
        if not key:
            return False
        if self.con.execute("select 1 from seen_keys where key=?", (key,)).fetchone():
            return True
        self.con.execute("insert into seen_keys values(?,?)", (key, datetime.now().isoformat()))
        return False

    # items Mako created
    def add_item(self, **kw) -> int:
        kw.setdefault("created_at", datetime.now().astimezone().isoformat())
        cols = ",".join(kw)
        cur = self.con.execute(f"insert into items({cols}) values({','.join('?' * len(kw))})", tuple(kw.values()))
        self.con.commit()
        return cur.lastrowid

    def active_items(self) -> list[sqlite3.Row]:
        return self.con.execute("select * from items where status='active' order by start").fetchall()

    def update_item(self, item_id: int, **kw) -> None:
        sets = ",".join(f"{k}=?" for k in kw)
        self.con.execute(f"update items set {sets} where id=?", (*kw.values(), item_id))
        self.con.commit()

    # activity log
    def log(self, run_id: str, action: str, title: str = "", detail: dict | None = None, undo: list | None = None) -> int:
        cur = self.con.execute("insert into log(run_id,at,action,title,detail,undo) values(?,?,?,?,?,?)",
                               (run_id, datetime.now().astimezone().isoformat(timespec="seconds"), action, title,
                                json.dumps(detail or {}), json.dumps(undo or [])))
        self.con.commit()
        return cur.lastrowid

    def recent(self, n: int = 30) -> list[sqlite3.Row]:
        return self.con.execute("select * from log order by id desc limit ?", (n,)).fetchall()

    def entry(self, log_id: int) -> sqlite3.Row | None:
        return self.con.execute("select * from log where id=?", (log_id,)).fetchone()

    def mark_undone(self, log_id: int) -> None:
        self.con.execute("update log set undone=1 where id=?", (log_id,))
        self.con.commit()
