"""Private reports for acknowledged warnings. No message bodies are retained."""
from datetime import datetime, timedelta
import os
from zoneinfo import ZoneInfo

TEHRAN = ZoneInfo("Asia/Tehran")


def initialize(db):
    db.execute("CREATE TABLE IF NOT EXISTS contacts (admin TEXT PRIMARY KEY)")
    db.execute("""CREATE TABLE IF NOT EXISTS warnings (
        chat TEXT, message TEXT, sender TEXT, terms TEXT, warned INTEGER,
        revision INTEGER DEFAULT -1, status TEXT DEFAULT 'pending', reported INTEGER,
        PRIMARY KEY(chat, message)) WITHOUT ROWID""")
    db.execute("CREATE INDEX IF NOT EXISTS due ON warnings(chat, reported, warned)")


def confirm_contact(db, group, msg):
    try:
        config = settings(group)
    except ValueError:
        return
    if not config:
        return
    admin = config[0]
    chat = msg.get("chat") or {}
    sender = msg.get("from") or {}
    if (chat.get("type") == "private" and chat.get("id") == admin
            and sender.get("id") == admin and not sender.get("is_bot")):
        initialize(db)
        with db:
            db.execute("INSERT OR IGNORE INTO contacts VALUES (?)", (str(admin),))


def record(db, key, sender, terms, now):
    initialize(db)
    with db:
        db.execute("""INSERT OR IGNORE INTO warnings
            (chat,message,sender,terms,warned) VALUES (?,?,?,?,?)""",
                   (*key, str(sender) if sender is not None else "?", terms, int(now)))


def edit(db, group, update, matches):
    msg = update["edited_message"]
    chat = msg.get("chat") or {}
    if str(chat.get("id")) != group or chat.get("type") not in ("group", "supergroup"):
        return
    body = msg.get("text") or msg.get("caption")
    if not isinstance(body, str):
        return
    initialize(db)
    key = (group, str(msg.get("message_id")))
    row = db.execute("SELECT sender,warned FROM warnings WHERE chat=? AND message=?", key).fetchone()
    if not row:
        return
    sender = (msg.get("from") or {}).get("id")
    if sender is not None and row[0] not in ("?", str(sender)):
        return
    if (msg.get("edit_date") or row[1]) < row[1]:
        return
    status = "violating" if matches(body) else "resolved"
    with db:
        db.execute("""UPDATE warnings SET status=?, revision=? WHERE chat=? AND message=?
                      AND revision < ?""", (status, update["update_id"], *key, update["update_id"]))


def settings(group):
    target = os.getenv("REPORT_TARGET", "").strip()
    if not target:
        return
    source, admin = map(int, target.split(":"))
    if str(source) != group or admin == source or admin <= 0:
        raise ValueError("Invalid group or private recipient")
    hours = int(os.getenv("CORRECTION_HOURS", "24"))
    hour = int(os.getenv("REPORT_HOUR", "21"))
    if hours < 1 or not 0 <= hour <= 23:
        raise ValueError("Invalid report schedule")
    return admin, hours, hour


def render(group, rows, hours):
    labels = {"pending": "اصلاحی مشاهده نشد", "violating": "پس از ویرایش همچنان نیازمند اصلاح"}
    resolved = sum(row[4] == "resolved" for row in rows)
    violating = sum(row[4] == "violating" for row in rows)
    lines = [f"گزارش گروه {group} | مهلت {hours} ساعت",
             f"تذکرها: {len(rows)} | اصلاح‌شده: {resolved}",
             f"پس از ویرایش نیازمند اصلاح: {violating} | نامشخص: {len(rows)-resolved-violating}"]
    for message, sender, terms, warned, status in rows:
        if status != "resolved":
            stamp = datetime.fromtimestamp(warned, TEHRAN).strftime("%Y-%m-%d %H:%M")
            lines.append(f"کاربر {sender} | پیام {message} | {stamp}\n{terms} — {labels[status]}")
    return "\n".join(lines)


def deliver(db, call, group, config, now):
    admin, hours, hour = config
    local = datetime.fromtimestamp(now, TEHRAN)
    slot = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if slot > local:
        slot -= timedelta(days=1)
    cutoff = int(slot.timestamp()) - hours * 3600
    initialize(db)
    query = """SELECT message,sender,terms,warned,status FROM warnings
               WHERE chat=? AND reported IS NULL AND warned<=? ORDER BY warned,message LIMIT 15"""
    rows = db.execute(query, (group, cutoff)).fetchall()
    if not rows:
        return False
    if not db.execute("SELECT 1 FROM contacts WHERE admin=?", (str(admin),)).fetchone():
        dest = call("getChat", chat_id=admin)
        if dest.get("type") != "private" or str(dest.get("id")) != str(admin):
            raise ValueError("Unverified private recipient")
    admins = call("getChatAdministrators", chat_id=int(group))
    if not any(a.get("status") in ("administrator", "creator")
               and str(a["user"]["id"]) == str(admin) and not a["user"].get("is_bot")
               for a in admins):
        raise ValueError("Recipient no longer administers this group")
    text = render(group, rows, hours)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if rows != db.execute(query, (group, cutoff)).fetchall():
            return False
        db.executemany("UPDATE warnings SET reported=? WHERE chat=? AND message=?",
                       [(int(now), group, row[0]) for row in rows])
    # Never resend personal details after an ambiguous network failure.
    try:
        call("sendMessage", chat_id=admin, text=text)
    except Exception as error:
        if getattr(error, "code", None) == 429:
            with db:
                db.executemany("UPDATE warnings SET reported=NULL WHERE chat=? AND message=?",
                               [(group, row[0]) for row in rows])
        raise
    return True
