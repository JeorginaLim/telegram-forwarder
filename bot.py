"""Owner-controlled Telegram forwarding bot. Run one process per bot token."""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


MANILA = timezone(timedelta(hours=8))
INTERVALS = {"once": 0, "5m": 300, "15m": 900, "hourly": 3600,
             "daily": 86400, "weekly": 604800}


@dataclass
class Draft:
    message: int
    selected: set[int] = field(default_factory=set)
    all_groups: bool = False
    interval: int = 0
    start: int = 0
    page: int = 0
    panel: int = 0
    awaiting: str = ""


class TelegramError(Exception):
    pass


class Bot:
    def __init__(self, token, owner, db):
        self.url = f"https://api.telegram.org/bot{token}/"
        self.owner = owner
        self.db = db
        self.draft = None
        db.executescript("""
            CREATE TABLE IF NOT EXISTS groups (
                alias TEXT PRIMARY KEY, chat_id INTEGER UNIQUE, title TEXT
            );
            CREATE TABLE IF NOT EXISTS schedules (
                id INTEGER PRIMARY KEY AUTOINCREMENT, source INTEGER,
                message INTEGER, targets TEXT, interval_seconds INTEGER, due INTEGER
            );
            CREATE TABLE IF NOT EXISTS folders (
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE COLLATE NOCASE
            );
            CREATE TABLE IF NOT EXISTS folder_groups (
                folder_id INTEGER, chat_id INTEGER, PRIMARY KEY (folder_id, chat_id)
            );
            CREATE TABLE IF NOT EXISTS polling (id INTEGER PRIMARY KEY, offset INTEGER);
        """)

    def api(self, method, **data):
        request = Request(
            self.url + method, json.dumps(data).encode(),
            {"Content-Type": "application/json"},
        )
        try:
            with urlopen(request, timeout=15) as response:
                result = json.load(response)
        except HTTPError as error:
            try:
                result = json.load(error)
            except (ValueError, OSError):
                raise TelegramError(f"HTTP {error.code}") from None
        except (URLError, OSError, ValueError):
            raise TelegramError("Telegram connection failed") from None
        if not result.get("ok"):
            raise TelegramError(result.get("description", "Telegram request failed"))
        return result["result"]

    def forward(self, source, message, targets):
        groups = self.db.execute("SELECT alias, chat_id FROM groups ORDER BY alias").fetchall()
        if targets != "all":
            selected = set(targets.split(","))
            groups = [group for group in groups if str(group[1]) in selected]
        if not groups:
            return "No matching registered groups."
        sent = 0
        failures = []
        for alias, chat_id in groups:
            try:
                self.api("forwardMessage", chat_id=chat_id, from_chat_id=source,
                         message_id=message)
                sent += 1
            except TelegramError as error:
                failures.append(f"{alias}: {error}")
            time.sleep(0.05)
        return "\n".join([f"Forwarded to {sent}/{len(groups)} groups.", *failures])

    def command(self, message, username):
        parts = message.get("text", "").split()
        if not parts:
            return None
        command, _, mention = parts[0].lower().partition("@")
        if mention and mention != username.lower():
            return None
        chat = message["chat"]
        args = parts[1:]
        if chat["type"] in {"group", "supergroup"}:
            if command != "/register":
                return None
            if len(args) != 1 or not re.fullmatch(r"[a-z0-9_-]{1,32}", args[0]) or args[0] == "all":
                return "Use /register alias (lowercase letters, digits, _ or -)."
            with self.db:
                try:
                    self.db.execute("""
                        INSERT INTO groups VALUES (?, ?, ?)
                        ON CONFLICT(chat_id) DO UPDATE SET alias=excluded.alias, title=excluded.title
                    """, (args[0], chat["id"], chat["title"]))
                except sqlite3.IntegrityError:
                    return "That alias is already registered to another group."
            return f"Registered as {args[0]}."
        if chat["type"] != "private":
            return None
        if command == "/groups":
            rows = self.db.execute("SELECT alias, title FROM groups ORDER BY alias")
            return "\n".join(f"{alias} — {title}" for alias, title in rows) or "No registered groups."
        if command == "/schedules":
            rows = self.db.execute("SELECT id, targets, interval_seconds, due FROM schedules ORDER BY id")
            return "\n".join(
                f"#{number} → {self.destination_label(targets)}, "
                f"{f'every {interval // 60} min' if interval else 'once'}, next "
                f"{time.strftime('%Y-%m-%d %H:%M PHT', time.gmtime(due + 8 * 3600))}"
                for number, targets, interval, due in rows
            ) or "No active schedules."
        if command in {"/cancel", "/unregister"} and len(args) == 1:
            with self.db:
                if command == "/cancel":
                    removed = self.db.execute("DELETE FROM schedules WHERE id=?", args).rowcount
                else:
                    removed = self.db.execute("DELETE FROM groups WHERE alias=?", args).rowcount
            return "Removed." if removed else "No matching entry."
        if command in {"/send", "/repeat"}:
            repeated = command == "/repeat"
            if len(args) != (2 if repeated else 1):
                return "Reply with /send all or /repeat 1440 group1,group2."
            original = message.get("reply_to_message")
            if not original:
                return "Reply directly to the message you want to forward."
            targets = args[-1].lower()
            aliases = {row[0] for row in self.db.execute("SELECT alias FROM groups")}
            if not aliases or (targets != "all" and not set(targets.split(",")) <= aliases):
                return "Use /groups to check your registered aliases."
            source, original_id = chat["id"], original["message_id"]
            if targets != "all":
                targets = ",".join(str(chat_id) for alias, chat_id in self.groups()
                                   if alias in set(targets.split(",")))
            if not repeated:
                return self.forward(source, original_id, targets)
            if not re.fullmatch(r"[0-9]{1,6}", args[0]) or not 5 <= int(args[0]) <= 525600:
                return "Enter an interval from 5 to 525600 minutes."
            interval = int(args[0]) * 60
            with self.db:
                row = self.db.execute(
                    "INSERT INTO schedules (source,message,targets,interval_seconds,due) VALUES (?,?,?,?,?)",
                    (source, original_id, targets, interval, int(time.time()) + interval),
                )
            return f"Schedule #{row.lastrowid} saved. First delivery in {args[0]} minutes."
        return (
            "Register a group with /register alias in the group.\n"
            "In this chat, reply to a message with /send all or /send group1,group2.\n"
            "Use /repeat 1440 all or /repeat 1440 group1,group2 to repeat daily.\n"
            "/groups · /schedules · /cancel ID · /unregister alias"
        ) if command in {"/start", "/help"} else None

    def groups(self):
        return self.db.execute("SELECT alias,chat_id FROM groups ORDER BY title").fetchall()

    def destination_label(self, targets):
        if targets == "all":
            return "all registered groups"
        ids = set(targets.split(","))
        return ", ".join(alias for alias, chat_id in self.groups() if str(chat_id) in ids) or "no active groups"

    def handle_message(self, message, username):
        if message.get("from", {}).get("id") != self.owner:
            return
        chat = message["chat"]
        text = message.get("text", "").strip()
        if chat["type"] == "private":
            shared = message.get("chat_shared")
            if shared and shared["request_id"] == 1:
                group = self.api("getChat", chat_id=shared["chat_id"])
                if group["type"] in {"group", "supergroup"}:
                    with self.db:
                        self.db.execute("INSERT INTO groups VALUES (?, ?, ?) "
                                        "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title",
                                        (f"group{abs(group['id'])}", group["id"], group["title"]))
                    self.notify(chat["id"], f"Added {group['title']} to your checklist.")
                    self.show_panel(refresh=True)
                return
            if text in {"/start", "/help"}:
                self.api("sendMessage", chat_id=chat["id"], text=(
                    "Telegram Forwarder\n\n"
                    "Send or forward a message here to choose where and when it goes. "
                    "To add a destination, invite the bot first, then tap Select group."
                ), reply_markup={"resize_keyboard": True, "is_persistent": True, "keyboard": [
                    ["New delivery", "Schedules"],
                    ["Groups", "Invite bot"],
                    [{"text": "Select group", "request_chat": {
                        "request_id": 1, "chat_is_channel": False, "bot_is_member": True,
                        "request_title": True,
                    }}],
                ]})
                return
            if text == "Invite bot":
                self.api("sendMessage", chat_id=chat["id"], text=(
                    "If the group restricts adding bots, share this invite link with a group admin.\n"
                    f"https://t.me/{username}?startgroup=add"
                ), reply_markup={"inline_keyboard": [[{
                    "text": "Add bot to a group", "url": f"https://t.me/{username}?startgroup=add",
                }]]})
                return
            if text == "New delivery":
                if self.draft:
                    self.draft.awaiting = ""
                self.notify(chat["id"], "Send or forward the message you want to deliver.")
                return
            if text in {"Schedules", "Groups"}:
                reply = self.command(dict(message, text="/" + text.lower()), username)
                if text == "Schedules" and reply != "No active schedules.":
                    reply += "\n\nUse /cancel ID to cancel a schedule."
                self.notify(chat["id"], reply)
                return
            if self.draft and self.draft.awaiting and text and not text.startswith("/"):
                self.accept_input(text)
                return
            if text == "/compose" and message.get("reply_to_message"):
                self.draft = Draft(message["reply_to_message"]["message_id"])
                self.show_panel()
                return
            if not text.startswith("/") and any(
                key in message for key in ("text", "photo", "video", "document", "audio",
                                           "voice", "animation", "sticker", "video_note")
            ):
                self.draft = Draft(message["message_id"])
                self.show_panel()
                return
        reply = self.command(message, username)
        if reply:
            self.notify(chat["id"], reply)

    def show_panel(self, refresh=False):
        draft = self.draft
        if draft is None:
            return

        def button(label, action):
            return {"text": label, "callback_data": action}

        groups = self.db.execute("SELECT chat_id,title FROM groups ORDER BY title,chat_id").fetchall()
        folders = self.db.execute("SELECT id,name FROM folders ORDER BY name").fetchall()
        entries = [(chat_id, title, "g") for chat_id, title in groups]
        entries.extend((folder_id, name, "f") for folder_id, name in folders)
        draft.page = min(draft.page, max(0, (len(entries) - 1) // 8))
        first = draft.page * 8
        selected = set(chat_id for chat_id, _ in groups) if draft.all_groups else draft.selected
        rows = []
        for identifier, name, kind in entries[first:first + 8]:
            label = f"{'☑' if identifier in selected else '☐'} {name}" if kind == "g" else f"Folder · {name}"
            rows.append([button(label[:55], f"{kind}:{identifier}")])
        if len(entries) > 8:
            rows.append([button("Previous", "prev"), button("Next", "next")])
        rows += [
            [button("☑ All groups" if draft.all_groups else "All groups", "all"),
             button("Clear selection", "clear"), button("Save folder", "folder")],
            [button("Start now", "now"), button("Set start time", "start")],
            [button("Once", "once"), button("Every 5 min", "5m"), button("Every 15 min", "15m")],
            [button("Hourly", "hourly"), button("Daily", "daily"), button("Weekly", "weekly")],
            [button("Discard draft", "discard"), button("Confirm delivery", "confirm")],
        ]
        start = datetime.fromtimestamp(draft.start, MANILA).strftime("%Y-%m-%d %H:%M PHT") if draft.start else "Now"
        repeat = {0: "Once", 300: "Every 5 min", 900: "Every 15 min", 3600: "Hourly",
                  86400: "Daily", 604800: "Weekly"}[draft.interval]
        caption = f"Destinations: {'All groups' if draft.all_groups else len(selected)}\nStart: {start}\nRepeat: {repeat}"
        if not groups:
            caption += "\nTap Invite bot, then Select group."
        options = {"chat_id": self.owner, "text": caption, "reply_markup": {"inline_keyboard": rows}}
        if refresh:
            try:
                self.api("editMessageText", message_id=draft.panel, **options)
            except TelegramError as error:
                if "message is not modified" not in str(error).lower():
                    raise
        else:
            draft.panel = self.api("sendMessage", **options)["message_id"]

    def accept_input(self, text):
        draft = self.draft
        if draft.awaiting == "folder":
            if len(text) > 40:
                self.notify(self.owner, "Use a folder name of 40 characters or fewer.")
                return
            with self.db:
                self.db.execute("INSERT INTO folders(name) VALUES (?) ON CONFLICT(name) DO NOTHING", (text,))
                folder = self.db.execute("SELECT id FROM folders WHERE name=?", (text,)).fetchone()[0]
                self.db.execute("DELETE FROM folder_groups WHERE folder_id=?", (folder,))
                selected = {chat_id for _, chat_id in self.groups()} if draft.all_groups else draft.selected
                self.db.executemany("INSERT INTO folder_groups VALUES (?,?)",
                                    ((folder, chat_id) for chat_id in selected))
        else:
            try:
                start = int(datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=MANILA).timestamp())
                if start <= time.time():
                    raise ValueError
            except (ValueError, OverflowError, OSError):
                self.notify(self.owner, "Enter a future Manila time as YYYY-MM-DD HH:MM.")
                return
            draft.start = start
        draft.awaiting = ""
        self.show_panel(refresh=True)

    def callback(self, query):
        message = query.get("message", {})
        if query["from"]["id"] != self.owner or message.get("chat", {}).get("type") != "private":
            return
        draft = self.draft
        if draft is None or message.get("message_id") != draft.panel:
            self.api("answerCallbackQuery", callback_query_id=query["id"], text="Open a new checklist.")
            return
        self.api("answerCallbackQuery", callback_query_id=query["id"])
        action = query["data"]
        if action == "discard":
            self.draft = None
            self.api("editMessageText", chat_id=self.owner, message_id=draft.panel,
                     text="Draft discarded.", reply_markup={"inline_keyboard": []})
            return
        active = {chat_id for _, chat_id in self.groups()}
        draft.selected &= active
        if action.startswith("g:"):
            group = int(action[2:])
            if group in active:
                if draft.all_groups:
                    draft.selected = active
                    draft.all_groups = False
                draft.selected ^= {group}
        elif action.startswith("f:"):
            draft.all_groups = False
            draft.selected = active.intersection(row[0] for row in self.db.execute(
                "SELECT chat_id FROM folder_groups WHERE folder_id=?", (int(action[2:]),)))
        elif action in {"prev", "next"}:
            draft.page = max(0, draft.page + (1 if action == "next" else -1))
        elif action in {"all", "clear"}:
            draft.all_groups = action == "all"
            draft.selected.clear()
        elif action in INTERVALS:
            draft.interval = INTERVALS[action]
        elif action == "now":
            draft.start = 0
            draft.awaiting = ""
        elif action in {"start", "folder"}:
            if action == "folder" and not (active if draft.all_groups else draft.selected):
                self.notify(self.owner, "Select at least one group first.")
                return
            draft.awaiting = action
            self.notify(self.owner, "Type the folder name. An existing name updates that folder." if action == "folder"
                        else "Enter Manila start time as YYYY-MM-DD HH:MM.")
            return
        elif action == "confirm":
            if draft.awaiting:
                self.notify(self.owner, "Finish entering the requested value first.")
                return
            if not (active if draft.all_groups else draft.selected):
                self.notify(self.owner, "Select at least one group first.")
                return
            if draft.start and draft.start <= time.time():
                self.notify(self.owner, "Choose a future start time or tap Start now.")
                return
            targets = "all" if draft.all_groups else ",".join(map(str, sorted(draft.selected)))
            if draft.start or draft.interval:
                with self.db:
                    row = self.db.execute(
                        "INSERT INTO schedules (source,message,targets,interval_seconds,due) VALUES (?,?,?,?,?)",
                        (self.owner, draft.message, targets, draft.interval, draft.start or int(time.time())),
                    )
                report = f"Schedule #{row.lastrowid} saved."
            else:
                report = self.forward(self.owner, draft.message, targets)
            self.draft = None
            self.api("editMessageText", chat_id=self.owner, message_id=draft.panel,
                     text=report[:4000], reply_markup={"inline_keyboard": []})
            return
        self.show_panel(refresh=True)

    def deliver_due(self):
        now = int(time.time())
        schedules = self.db.execute(
            "SELECT id,source,message,targets,interval_seconds,due FROM schedules WHERE due<=?",
            (now,),
        ).fetchall()
        for number, source, message, targets, interval, due in schedules:
            # Advance before sending to avoid repeating a partially delivered batch after restart.
            with self.db:
                if interval:
                    next_due = due + ((now - due) // interval + 1) * interval
                    self.db.execute("UPDATE schedules SET due=? WHERE id=?", (next_due, number))
                else:
                    self.db.execute("DELETE FROM schedules WHERE id=?", (number,))
            report = self.forward(source, message, targets)
            if "/" not in report or "\n" in report:
                self.notify(self.owner, f"Schedule #{number}\n{report}")

    def notify(self, chat_id, text):
        try:
            for start in range(0, len(text), 4000):
                self.api("sendMessage", chat_id=chat_id, text=text[start:start + 4000])
        except TelegramError as error:
            logging.warning("Could not send bot status: %s", error)

    def run(self):
        username = self.api("getMe")["username"]
        row = self.db.execute("SELECT offset FROM polling WHERE id=1").fetchone()
        offset = row[0] if row else 0
        while True:
            self.deliver_due()
            try:
                updates = self.api("getUpdates", offset=offset, timeout=5, allowed_updates=["message", "callback_query"])
            except TelegramError as error:
                logging.warning("Polling failed: %s", error)
                time.sleep(5)
                continue
            for update in updates:
                offset = update["update_id"] + 1
                with self.db:
                    self.db.execute("INSERT OR REPLACE INTO polling VALUES (1,?)", (offset,))
                try:
                    if "callback_query" in update:
                        self.callback(update["callback_query"])
                    else:
                        self.handle_message(update.get("message", {}), username)
                except TelegramError as error:
                    self.notify(self.owner, str(error))


def main():
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    owner = os.environ.get("TELEGRAM_OWNER_ID", "")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token) or not owner.isdecimal() or int(owner) <= 0:
        raise SystemExit("Set TELEGRAM_BOT_TOKEN and a positive TELEGRAM_OWNER_ID.")
    default_db = Path(__file__).resolve().parent / "data" / "bot.sqlite3"
    db_path = Path(os.environ.get("TELEGRAM_BOT_DB", default_db))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with sqlite3.connect(db_path) as db:
            Bot(token, int(owner), db).run()
    except TelegramError as error:
        raise SystemExit(str(error)) from None
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
