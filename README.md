# Mako (product)

The working product behind [the Mako site](https://github.com/seanshakimov/Mako). The site's Mission page is the plan; this repo builds it, one goal at a time.

| Mission goal | Status here |
|---|---|
| **Never miss an invite**: scan email and messages, add upcoming events to Calendar and Reminders, flag clashes | **Built (v0.1), event planner below** |
| Ask before anything big | Built into the planner: it adds and updates on its own, but never deletes; cancellations are flagged for you |
| An activity log you can read and undo | Built: `mako events log`, `mako undo <id>` |
| Ask from anywhere (hold-to-talk shortcut) | Next |
| Find the error, then fix it | Next |
| Keep working with the lid closed | Later |
| Use your computer the way you do | Later |

## WhatsApp mentions

```sh
uv run mako mentions            # messages in the last 14 days that @mention you, grouped by chat
uv run mako mentions --new      # only ones since you last checked
uv run mako mentions --days 30 --name Sean   # look further back, and also flag messages that say your name
```

To always catch your name, set `"my_names": ["Sean"]` in `~/.mako/config.json` (add nicknames or other spellings too).

```sh
```

WhatsApp keeps no list of mentions, so Mako finds them in the message text. Your own WhatsApp IDs are worked out automatically (you're listed in every group you're in but never appear as the sender of someone else's message), and senders are shown by the names you gave them in your one-to-one chats. Read-only, nothing leaves your Mac.

## The event planner

Every 30 minutes, in the background, Mako:

1. Reads messages that arrived since her last run from **Apple Mail** (every account in Mail.app), **iMessage/SMS**, **WhatsApp** (desktop app) and **Gmail** (optional, via Google sign-in). The same email seen through both Mail and Gmail counts once.
2. Skips anything that doesn't mention a day or time, and newsletters that aren't a booking or invite. Only what's left is sent to Claude.
3. Asks Claude (through Claude Code on your subscription by default, or the API) for the upcoming events in those messages, as structured data: title, local start and end, all-day, location, and whether it's new, rescheduled or cancelled, with the words that prove it.
4. Drops past events, unsure ones (confidence under 0.6) and anything more than 180 days out.
5. Checks your existing Calendar and Reminders, so nothing you already have is added twice.
6. Adds each new event to a **Mako** calendar and a **Mako** reminders list (alert an hour before, 9am on the day for all-day events), with a note saying where she found it, and flags clashes with your other events.
7. If a message moves something she added, she moves it. If a message cancels something, she flags it in the notes and leaves deleting it to you.
8. Logs every action. Anything she added or moved can be undone.

A notification tells you what she added.

### How it's built

| Piece | What it does |
|---|---|
| `helper/MakoHelper.swift` → `~/Applications/Mako Helper.app` | A small signed app that owns the macOS permissions (Full Disk Access, Calendars, Reminders, notifications), talks to Calendar and Reminders through EventKit, and launches the planner as its child so the planner inherits those permissions. It can only delete items in Mako's own calendar and list. |
| `mako/sources/` | Read-only readers for Apple Mail (`Envelope Index` + `.emlx` files), iMessage (`chat.db`, including the newer encoded message text), WhatsApp (`ChatStorage.sqlite`) and Gmail (API, read-only scope). |
| `mako/extract.py` | The local pre-filter and the Claude call (structured outputs, server-side refusal fallback). |
| `mako/planner.py` | Dedupe, clash checks, moves, cancellations, writing and undo. |
| `mako/store.py` | `~/.mako/mako.db`: where each source left off, what Mako created, and the activity log. |
| `mako/service.py` | The launchd agent (`com.mako.planner`) that runs it every 30 minutes. |

Your Anthropic API key lives in the macOS login Keychain, never in a file. Nothing is stored except where each source left off, the events Mako created and the log; message text is sent to Claude to find events and isn't kept.

## Set up

Needs macOS 14 or later, the Xcode command line tools (`xcode-select --install`) and [uv](https://docs.astral.sh/uv/) (`brew install uv`).

```sh
cd mako_product
uv sync --extra gmail
uv run mako setup
```

`mako setup` builds Mako Helper, asks macOS for Calendar, Reminders and notification access (allow each prompt), opens System Settings so you can switch on **Full Disk Access** for Mako Helper (needed to read Mail, Messages and WhatsApp), stores your Anthropic API key in the Keychain, and starts the 30-minute schedule.

Then:

```sh
uv run mako doctor                    # is everything allowed and running?
uv run mako events run --dry-run      # what she'd add and why she'd skip the rest, changing nothing
uv run mako events run                # run now
uv run mako events log                # what she did
uv run mako undo 12                   # undo log entry 12
uv run mako service uninstall         # stop the schedule
```

### Gmail (optional)

If your Gmail is already in Apple Mail, you don't need this. Otherwise: in Google Cloud, enable the Gmail API, create an OAuth client of type **Desktop app**, download its JSON, then:

```sh
uv run mako gmail connect ~/Downloads/client_secret_XXXX.json
```

### Which Claude does the reading

By default Mako uses **Claude Code** (`claude -p`, headless, no tools, no saved session), so it runs on your existing Claude subscription with no API credit. To use the API instead, set `"engine": "api"` in `~/.mako/config.json` and save a key with `uv run mako key`.

### Settings

`~/.mako/config.json` (created on setup): turn sources on or off, choose Calendar and/or Reminders, change the schedule, the alert time, the confidence bar or the model. The default model is `claude-opus-5-5` at low effort; set `"model": "claude-haiku-5-5"` for a cheaper, faster planner.

Rebuilding Mako Helper changes its signature, so macOS may ask for its permissions again.

## Tests

```sh
uv run pytest
```

The tests use small fake copies of the Mail, Messages and WhatsApp databases (same tables and columns) and a fake Claude and Calendar, so they never touch your real data or spend API credit.
