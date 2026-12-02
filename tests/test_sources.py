from datetime import datetime, timedelta

from mako.sources import apple_mail, imessage, whatsapp
from mako.sources.imessage import decode_attributed_body

from .fixtures import imessage_db, mail_root, typedstream, whatsapp_db

NOW = datetime.now().astimezone()


def test_typedstream_decoding_short_and_long():
    assert decode_attributed_body(typedstream("lunch friday at 1?")) == "lunch friday at 1?"
    long = "x" * 300 + " dinner at 7"
    assert decode_attributed_body(typedstream(long)) == long
    assert decode_attributed_body(None) == ""


def test_imessage_reads_text_and_attributed_body_and_advances(tmp_path):
    db = str(tmp_path / "chat.db")
    imessage_db(db, [
        ("old message", None, NOW - timedelta(days=40), 0, "+15550100", "Sam"),
        (None, "standup moved to 9:30 tomorrow", NOW - timedelta(hours=2), 0, "+15550101", "Work"),
        ("see you friday!", None, NOW - timedelta(hours=1), 1, "+15550102", ""),
    ])
    msgs, cur = imessage.read(NOW - timedelta(days=14), {}, db=db)
    assert [m.text for m in msgs] == ["standup moved to 9:30 tomorrow", "see you friday!"]
    assert msgs[1].from_me and msgs[0].thread == "Work"
    again, _ = imessage.read(NOW - timedelta(days=14), cur, db=db)
    assert again == []


def test_whatsapp(tmp_path):
    db = str(tmp_path / "ChatStorage.sqlite")
    whatsapp_db(db, [("dinner at rosa's thursday 7pm?", NOW - timedelta(hours=3), 0, "Priya")])
    msgs, cur = whatsapp.read(NOW - timedelta(days=14), {}, db=db)
    assert msgs[0].sender == "Priya" and "rosa" in msgs[0].text and cur == {"pk": 1}


def test_apple_mail_reads_body_skips_junk_and_marks_bulk(tmp_path):
    root = str(tmp_path / "Mail")
    mail_root(root, [
        ("Lunch Friday?", "priya@example.com", "Priya Shah", NOW - timedelta(hours=5),
         "Are you free for lunch Friday at 1? Rosa's on 5th.", "imap://x/INBOX", "a1@example.com", False),
        ("WIN A PRIZE", "spam@example.com", "Spam", NOW - timedelta(hours=4), "click now friday", "imap://x/Junk", "a2", False),
        ("Big sale this weekend", "shop@example.com", "Shop", NOW - timedelta(hours=3), "50% off this weekend",
         "imap://x/INBOX", "a3@example.com", True),
    ])
    msgs, cur = apple_mail.read(NOW - timedelta(days=14), {}, root=root)
    assert [m.subject for m in msgs] == ["Lunch Friday?", "Big sale this weekend"]
    assert "Rosa's on 5th" in msgs[0].text and msgs[0].dedupe_key == "a1@example.com"
    assert msgs[1].extra["bulk"] is True
    assert apple_mail.read(NOW - timedelta(days=14), cur, root=root)[0] == []
