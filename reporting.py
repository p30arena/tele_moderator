"""Private reports for acknowledged warnings. No message bodies are retained."""
from datetime import datetime, timedelta
import os
import re
import secrets
import time
from zoneinfo import ZoneInfo

TEHRAN = ZoneInfo("Asia/Tehran")


def initialize(db):
    db.execute("CREATE TABLE IF NOT EXISTS contacts (admin TEXT PRIMARY KEY)")
    db.execute("""CREATE TABLE IF NOT EXISTS warnings (
        chat TEXT, message TEXT, sender TEXT, terms TEXT, warned INTEGER,
        revision INTEGER DEFAULT -1, status TEXT DEFAULT 'pending', reported INTEGER,
        PRIMARY KEY(chat, message)) WITHOUT ROWID""")
    db.execute("""CREATE TABLE IF NOT EXISTS report_details (
        chat TEXT, message TEXT, name TEXT, title TEXT, handle TEXT,
        token TEXT UNIQUE, recipient TEXT, PRIMARY KEY(chat,message)) WITHOUT ROWID""")
    db.execute("CREATE TABLE IF NOT EXISTS view_requests (admin TEXT, request TEXT, "
               "PRIMARY KEY(admin, request)) WITHOUT ROWID")
    db.execute("""CREATE TABLE IF NOT EXISTS closures (
        chat TEXT, message TEXT, action TEXT, admin TEXT, closed_at INTEGER,
        PRIMARY KEY(chat,message)) WITHOUT ROWID""")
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
    # A private copy of an admin's own warning can carry a recipient-bound action.
    match = re.fullmatch(r"/(?:view|resolve|dismiss)_([a-f0-9]{24})", msg.get("text") or "")
    actor = sender.get("id")
    if (match and actor and actor != admin and not sender.get("is_bot")
            and chat.get("type") == "private" and chat.get("id") == actor):
        initialize(db)
        if db.execute("""SELECT 1 FROM report_details JOIN warnings USING(chat,message)
                         WHERE chat=? AND token=? AND recipient=? AND sender=?
                         AND reported IS NOT NULL""",
                      (group, match[1], str(actor), str(actor))).fetchone():
            return actor
    if (chat.get("type") == "private" and chat.get("id") == admin
            and sender.get("id") == admin and not sender.get("is_bot")):
        initialize(db)
        with db:
            db.execute("INSERT OR IGNORE INTO contacts VALUES (?)", (str(admin),))
        return admin


def label(value):
    # Prevent display names from injecting markup, links or direction overrides.
    return " ".join(re.sub(r"[^\w\s\u200c-]", " ", value or "").split())[:48]


def record(db, key, sender, terms, now, source=None):
    source = source or {}
    user = source.get("from") or {}
    chat = source.get("chat") or {}
    name = label(" ".join(filter(None, (user.get("first_name"), user.get("last_name")))))
    handle = chat.get("username") or ""
    if not re.fullmatch(r"[a-zA-Z0-9_]+", handle):
        handle = ""
    initialize(db)
    with db:
        db.execute("INSERT OR IGNORE INTO report_details VALUES (?,?,?,?,?,?,NULL)",
                   (*key, name or label(user.get("username")), label(chat.get("title")),
                    handle, secrets.token_hex(12)))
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
    if db.execute("SELECT 1 FROM closures WHERE chat=? AND message=?", key).fetchone():
        return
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
                      AND revision < ? AND NOT EXISTS (
                          SELECT 1 FROM closures c WHERE c.chat=warnings.chat
                          AND c.message=warnings.message)""", (status, update["update_id"], *key, update["update_id"]))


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


def require_admin(call, group, admin):
    admins = call("getChatAdministrators", chat_id=int(group))
    if not any(a.get("status") in ("administrator", "creator")
               and str(a["user"]["id"]) == str(admin) and not a["user"].get("is_bot")
               for a in admins):
        raise ValueError("Recipient no longer administers this group")


def handle_action(db, call, group, admin, incoming):
    match = re.fullmatch(r"/(resolve|dismiss)_([a-f0-9]{24})", incoming.get("text") or "")
    if not match:
        return view_original(db, call, group, admin, incoming)
    action, token = match.groups()
    if incoming.get("message_id") is None or incoming.get("forward_date"):
        return
    row = db.execute("""SELECT message FROM report_details JOIN warnings USING(chat,message)
                        WHERE chat=? AND token=? AND recipient=? AND reported IS NOT NULL""",
                     (group, token, str(admin))).fetchone()
    if not row:
        return
    require_admin(call, group, admin)
    with db:
        inserted = db.execute("INSERT OR IGNORE INTO closures VALUES (?,?,?,?,?)",
                              (group, row[0], action, str(admin), int(time.time())))
    if inserted.rowcount:
        confirmation = ("✅ اصلاح تأیید شد و پرونده بسته شد." if action == "resolve"
                        else "تذکر نادیده گرفته شد و پرونده بسته شد.")
        call("sendMessage", chat_id=admin, reply_to_message_id=incoming["message_id"],
             text=confirmation)


def view_original(db, call, group, admin, incoming):
    match = re.fullmatch(r"/view_([a-f0-9]{24})", incoming.get("text") or "")
    request = incoming.get("message_id")
    if not match or request is None:
        return
    row = db.execute("""SELECT message FROM report_details JOIN warnings USING(chat,message)
                        WHERE chat=? AND token=? AND recipient=? AND reported IS NOT NULL""",
                     (group, match[1], str(admin))).fetchone()
    if not row:
        return
    require_admin(call, group, admin)
    with db:
        if not db.execute("INSERT OR IGNORE INTO view_requests VALUES (?,?)",
                          (str(admin), str(request))).rowcount:
            return
    call("forwardMessage", chat_id=admin, from_chat_id=int(group), message_id=int(row[0]))


def render(group, rows, hours):
    labels = {"pending": "اصلاحی مشاهده نشد", "violating": "پس از ویرایش همچنان نیازمند اصلاح"}
    resolved = sum(row[4] == "resolved" for row in rows)
    violating = sum(row[4] == "violating" for row in rows)
    title = next((r[6] for r in rows if r[6]), "گروه تحت نظارت")
    handle = next((r[7] for r in rows if r[7]), "")
    if handle:
        title = f"[{title}](https://ble.ir/{handle})"
    lines = [f"گزارش تذکرها | {title}", f"مهلت اصلاح {hours} ساعت | زمان‌ها به وقت تهران",
             f"تذکرها: {len(rows)} | اصلاح‌شده: {resolved}",
             f"پس از ویرایش نیازمند اصلاح: {violating} | نامشخص: {len(rows)-resolved-violating}"]
    for message, sender, terms, warned, status, name, _, _, token in rows:
        if status == "resolved":
            continue
        stamp = datetime.fromtimestamp(warned, TEHRAN).strftime("%Y-%m-%d %H:%M")
        person = name or "نمایهٔ کاربر"
        if re.fullmatch(r"[0-9]+", sender):
            person = f"[{person}](uid:{sender})"
        lines.extend(["", f"{person} | {stamp}", terms, labels[status]])
        if token:
            lines.append(f"[دریافت پیام اصلی در این گفتگو](send:/view_{token})")
            lines.append(f"[✅ تأیید اصلاح](send:/resolve_{token}) | "
                         f"[🚫 صرف‌نظر از تذکر](send:/dismiss_{token})")
    return "\n".join(lines)


def deliver(db, call, group, config, now):
    admin, hours, hour = config
    local = datetime.fromtimestamp(now, TEHRAN)
    slot = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if slot > local:
        slot -= timedelta(days=1)
    cutoff = int(slot.timestamp()) - hours * 3600
    initialize(db)
    query = """SELECT message,sender,terms,warned,status,name,title,handle,token
               FROM warnings LEFT JOIN report_details USING(chat,message)
               WHERE chat=? AND reported IS NULL AND warned<=?
               AND NOT EXISTS (SELECT 1 FROM closures c WHERE c.chat=warnings.chat
                               AND c.message=warnings.message)
               ORDER BY warned,message LIMIT 6"""
    rows = db.execute(query, (group, cutoff)).fetchall()
    if not rows:
        return False
    if not db.execute("SELECT 1 FROM contacts WHERE admin=?", (str(admin),)).fetchone():
        dest = call("getChat", chat_id=admin)
        if dest.get("type") != "private" or str(dest.get("id")) != str(admin):
            raise ValueError("Unverified private recipient")
    require_admin(call, group, admin)
    text = render(group, rows, hours)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if rows != db.execute(query, (group, cutoff)).fetchall():
            return False
        db.executemany("UPDATE warnings SET reported=? WHERE chat=? AND message=?",
                       [(int(now), group, row[0]) for row in rows])
        db.executemany("UPDATE report_details SET recipient=? WHERE chat=? AND message=?",
                       [(str(admin), group, row[0]) for row in rows if row[4] != "resolved"])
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
