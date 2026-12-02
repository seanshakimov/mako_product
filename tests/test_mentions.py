import sqlite3
from datetime import datetime, timedelta, timezone

from mako import mentions

E = datetime(2001, 1, 1, tzinfo=timezone.utc)
NOW = datetime.now(timezone.utc)


def wa_db(path):
    con = sqlite3.connect(path)
    con.executescript("""
      create table ZWACHATSESSION (Z_PK integer primary key, ZPARTNERNAME text, ZSESSIONTYPE integer, ZCONTACTJID text);
      create table ZWAGROUPMEMBER (Z_PK integer primary key, ZCHATSESSION integer, ZMEMBERJID text, ZCONTACTNAME text, ZFIRSTNAME text);
      create table ZWAPROFILEPUSHNAME (Z_PK integer primary key, ZJID text, ZPUSHNAME text);
      create table ZWAMESSAGE (Z_PK integer primary key, ZCHATSESSION integer, ZGROUPMEMBER integer, ZISFROMME integer,
                               ZTEXT text, ZMESSAGEDATE real, ZFROMJID text, ZPUSHNAME text, ZSTANZAID text);""")
    con.execute("insert into ZWACHATSESSION values (1,'Family',1,'g1@g.us'),(2,'Gym crew',1,'g2@g.us'),(3,'Mom',0,'222222222@lid')")
    me, artur, mom = "95502926360730@lid", "111111111@lid", "222222222@lid"
    pk = 1
    for chat in (1, 2):
        for jid, name in ((me, ""), (artur, "Artur"), (mom, "+IAE=")):  # WhatsApp's encoded placeholder
            con.execute("insert into ZWAGROUPMEMBER values (?,?,?,?,?)", (pk, chat, jid, name, None)); pk += 1
    con.execute("insert into ZWAPROFILEPUSHNAME values (1,?,'Sean Shak')", (me,))
    t = lambda h: (NOW - timedelta(hours=h) - E).total_seconds()
    rows = [  # chat, member pk, from_me, text, hours ago
        (1, 2, 0, "@95502926360730 can you help with moving tomorrow? @222222222 says hi", 30),
        (1, 3, 0, "dinner at 7", 20),                       # not about you
        (2, 6, 0, "is sean coming to the gym?", 10),         # your name
        (2, 5, 0, "@111111111 you coming?", 5),                    # mentions someone else
        (1, None, 1, "@95502926360730 note to self", 4),     # from you
        (1, 2, 0, "@95502926360730 old one", 24 * 40),       # too old
    ]
    for i, (chat, mem, fromme, text, h) in enumerate(rows, 1):
        con.execute("insert into ZWAMESSAGE values (?,?,?,?,?,?,?,?,?)", (i, chat, mem, fromme, text, t(h), None, None, f"s{i}"))
    con.commit(); con.close()


def test_finds_you_and_your_mentions(tmp_path):
    db = str(tmp_path / "ChatStorage.sqlite"); wa_db(db)
    con = sqlite3.connect(db)
    me, first = mentions.find_me(con)
    assert me == {"95502926360730"} and first == "Sean"
    found, newest, how = mentions.scan(days=14, db=db)
    assert [(m.chat, m.sender, m.how) for m in found] == [("Family", "Artur", "@mentioned you"), ("Gym crew", "Mom", "said your name")]
    assert found[0].text == "@you can you help with moving tomorrow? @Mom says hi"
    assert newest == 4  # 5 is yours and 6 is too old, so 4 is the newest one checked
    assert mentions.scan(days=14, after_pk=newest, db=db)[0] == []
    out = mentions.render(found, 14, how, False)
    assert "2 WhatsApp messages mentioning you" in out and "Artur @mentioned you" in out
