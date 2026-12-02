"""Gmail over the internet, with a Google sign-in (read-only scope).

Setup, once: create an OAuth client (Desktop app) in Google Cloud with the Gmail API enabled,
download its JSON, then run `mako gmail connect <path-to-client.json>`. The sign-in token is kept
in ~/.mako/gmail_token.json. Install the extra packages with `uv sync --extra gmail`.
"""

from __future__ import annotations

import base64
import os
from datetime import datetime, timezone

from .apple_mail import html_to_text
from .base import Message, SourceUnavailable

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
MAKO_DIR = os.path.expanduser("~/.mako")
TOKEN = os.path.join(MAKO_DIR, "gmail_token.json")
CLIENT = os.path.join(MAKO_DIR, "gmail_client.json")
MAX_BODY = 6000


def _libs():
    try:
        from google.auth.transport.requests import Request  # noqa: F401
        from google.oauth2.credentials import Credentials  # noqa: F401
        from google_auth_oauthlib.flow import InstalledAppFlow  # noqa: F401
        from googleapiclient.discovery import build  # noqa: F401
    except ImportError as e:
        raise SourceUnavailable("Gmail support isn't installed: run `uv sync --extra gmail`") from e


def connect(client_json: str) -> str:
    """Run the Google sign-in in the browser and save the token. Returns the signed-in address."""
    _libs()
    import shutil

    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    os.makedirs(MAKO_DIR, exist_ok=True)
    shutil.copyfile(client_json, CLIENT)
    os.chmod(CLIENT, 0o600)
    creds = InstalledAppFlow.from_client_secrets_file(CLIENT, SCOPES).run_local_server(port=0)
    with open(TOKEN, "w") as f:
        f.write(creds.to_json())
    os.chmod(TOKEN, 0o600)
    return build("gmail", "v1", credentials=creds).users().getProfile(userId="me").execute().get("emailAddress", "")


def _service():
    _libs()
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    if not os.path.exists(TOKEN):
        raise SourceUnavailable("Gmail isn't connected: run `mako gmail connect <client.json>`")
    creds = Credentials.from_authorized_user_file(TOKEN, SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            with open(TOKEN, "w") as f:
                f.write(creds.to_json())
        else:
            raise SourceUnavailable("Gmail sign-in expired: run `mako gmail connect` again")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def _text(payload: dict) -> str:
    plain, html = [], []

    def walk(p):
        mime, data = p.get("mimeType", ""), p.get("body", {}).get("data")
        if data:
            s = base64.urlsafe_b64decode(data + "===").decode("utf-8", "replace")
            (plain if mime == "text/plain" else html if mime == "text/html" else plain if mime == "text/calendar" else []).append(s)
        for c in p.get("parts", []) or []:
            walk(c)
    walk(payload)
    return ("\n".join(plain) or html_to_text("\n".join(html)))[:MAX_BODY]


def read(since: datetime, cursor: dict, limit: int = 200) -> tuple[list[Message], dict]:
    svc = _service()
    after = int(cursor.get("internal_ms", since.timestamp() * 1000))
    q = f"after:{after // 1000} -in:spam -in:trash"
    ids, page = [], None
    while len(ids) < limit:
        r = svc.users().messages().list(userId="me", q=q, maxResults=min(100, limit), pageToken=page).execute()
        ids += [m["id"] for m in r.get("messages", [])]
        page = r.get("nextPageToken")
        if not page:
            break
    out, newest = [], after
    for mid in ids[:limit]:
        m = svc.users().messages().get(userId="me", id=mid, format="full").execute()
        internal = int(m.get("internalDate", 0))
        if internal <= after:
            continue
        newest = max(newest, internal)
        h = {x["name"].lower(): x["value"] for x in m.get("payload", {}).get("headers", [])}
        subject = h.get("subject", "")
        out.append(Message(
            source="gmail", id=mid, sent=datetime.fromtimestamp(internal / 1000, tz=timezone.utc).astimezone(),
            sender=h.get("from", ""), subject=subject, thread=subject,
            text=f"Subject: {subject}\n\n{_text(m.get('payload', {})) or m.get('snippet', '')}".strip(),
            from_me="SENT" in m.get("labelIds", []), dedupe_key=h.get("message-id", "").strip("<> "),
            extra={"bulk": "list-unsubscribe" in h}))
    return out, {"internal_ms": newest}
