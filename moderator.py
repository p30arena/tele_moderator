import argparse
import reporting
from contextlib import closing
import sqlite3
from functools import lru_cache
import json
import os
from pathlib import Path
from string import Formatter
import re
import time
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent


LOCALES = {path.stem: path for path in (ROOT / "locales").glob("*.json")}


def load_template(path):
    messages = json.loads(path.read_text(encoding="utf8"))
    for key, required in [("reply", {"suggestions"}), ("suggestion", {"old", "new"})]:
        fields = set()
        for _, name, spec, conversion in Formatter().parse(messages[key]):
            if name is not None:
                if spec or conversion or name not in required:
                    raise ValueError(f"Invalid placeholder in {key}")
                fields.add(name)
        if fields != required:
            raise ValueError(f"Expected {sorted(required)} in {key}")
    return messages


@lru_cache(maxsize=None)
def translations(language):
    custom = ROOT / "templates" / f"{language}.json"
    return load_template(custom if custom.exists() else LOCALES[language])


# Horizontal spacing, zero-width marks, soft hyphens and common dashes.
SEPARATORS = r" \t\u00a0\u00ad\u2000-\u200f\u202f\u2060\ufeff\u2010-\u2015\u2212\-"
LETTER_GAP = f"[{SEPARATORS}]*"


def compile_rules(entries, language="fa"):
    if isinstance(entries, dict):
        if language not in entries:
            raise ValueError(f"No rules for {language}")
        entries = entries[language]
    rules = []
    for entry in entries:
        replacement = entry["replacement"].strip()
        if len(entry.keys() & {"word", "pattern", "abbreviation"}) != 1 or not replacement:
            raise ValueError("Provide one word, abbreviation or pattern and a replacement")
        if "abbreviation" in entry:
            letters = entry["abbreviation"].strip()
            if not letters:
                raise ValueError("Empty abbreviation")
            gap = f"[{SEPARATORS}.]*"
            body = gap + gap.join(map(re.escape, letters)) + gap
            pattern = rf"(?:\({body}\)|\){body}\()"
        elif "word" in entry:
            word = entry["word"].strip()
            if not word:
                raise ValueError("Empty word")
            # Keep explicit punctuation and phrase boundaries in configured terms.
            body = LETTER_GAP.join(word) if word.isalnum() else re.escape(word)
            pattern = r"(?<!\w)" + body + r"(?!\w)"
        else:
            pattern = entry["pattern"]
        rules.append((re.compile(pattern, re.IGNORECASE), replacement))
    return rules


def matches(text, rules):
    suggestions = {}
    for regex, replacement in rules:
        for match in regex.finditer(text):
            original = match.group()
            if original and original != replacement:
                suggestions.setdefault(original, replacement)
    return suggestions


def correction(text, rules, language="fa"):
    suggestions = matches(text, rules)
    if suggestions:
        messages = translations(language)
        lines = "\n".join(
            messages["suggestion"].format(old=old, new=new) for old, new in suggestions.items()
        )
        return messages["reply"].format(suggestions=lines)


def reply(update, group, rules, language="fa"):
    message = update.get("message") or {}
    chat = message.get("chat") or {}
    if chat.get("type") not in ("group", "supergroup") or str(chat.get("id")) != group:
        return
    if (message.get("from") or {}).get("is_bot") or message.get("message_id") is None:
        return
    text = correction(message.get("text") or message.get("caption") or "", rules, language)
    if text:
        return dict(chat_id=chat["id"], reply_to_message_id=message["message_id"], text=text)


class BaleError(RuntimeError):
    def __init__(self, code, retry_after=0):
        super().__init__("Bale rejected the request")
        self.code = int(code) if str(code).isdigit() else 0
        self.retry_after = int(retry_after) if str(retry_after).isdigit() else 0


def bale(token, method, **body):
    request = Request(f"https://tapi.bale.ai/bot{token}/{method}",
                      json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=35) as response:
            data = json.load(response)
    except HTTPError as error:
        with error:
            retry_after = (error.headers or {}).get("Retry-After")
            if error.code == 429 and not retry_after:
                try:
                    retry_after = json.load(error).get("parameters", {}).get("retry_after")
                except (ValueError, AttributeError):
                    pass
            raise BaleError(error.code, retry_after) from None
    if not isinstance(data, dict):
        raise BaleError(0)
    if not data.get("ok"):
        params = data.get("parameters") or {}
        raise BaleError(data.get("error_code"), params.get("retry_after"))
    if "result" not in data or (method == "getUpdates" and not isinstance(data["result"], list)):
        raise BaleError(0)
    return data["result"]


def reply_limits():
    cooldown = int(os.getenv("USER_COOLDOWN_SECONDS", "30"))
    maximum = int(os.getenv("GROUP_REPLIES_PER_MINUTE", "5"))
    if cooldown < 1 or maximum < 1:
        raise ValueError("Reply limits must be positive integers")
    return cooldown, maximum


def send_once(call, checkpoint, payload, sender, terms, source):
    # Commit before the network call so concurrent workers and restarts see the claim.
    key = (str(payload["chat_id"]), str(payload["reply_to_message_id"]))
    with closing(sqlite3.connect(str(checkpoint) + ".sqlite3")) as db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("CREATE TABLE IF NOT EXISTS attempts ("
                   "chat TEXT, message TEXT, PRIMARY KEY(chat, message)) WITHOUT ROWID")
        cooldown, maximum = reply_limits()
        db.execute("CREATE TABLE IF NOT EXISTS recent (chat TEXT, message TEXT, "
                   "sender TEXT, ts REAL, PRIMARY KEY(chat, message)) WITHOUT ROWID")
        with db:
            db.execute("BEGIN IMMEDIATE")
            now = time.time()
            db.execute("DELETE FROM recent WHERE ts <= ?", (now - max(60, cooldown),))
            if not db.execute("INSERT OR IGNORE INTO attempts VALUES (?, ?)", key).rowcount:
                return
            count, last = db.execute(
                "SELECT COUNT(CASE WHEN ts > ? THEN 1 END), "
                "MAX(CASE WHEN sender = ? THEN ts END) FROM recent WHERE chat = ?",
                (now - 60, str(sender), key[0])).fetchone()
            if count >= maximum or (last is not None and last > now - cooldown):
                return  # Keep the attempt recorded so replay cannot queue a late reply.
            db.execute("INSERT INTO recent VALUES (?, ?, ?, ?)", (*key, str(sender), now))
        try:
            result = call("sendMessage", **payload)
        except BaleError as error:
            if error.code == 429:
                # A rate-limit rejection confirms this attempt was not accepted.
                with db:
                    db.execute("DELETE FROM recent WHERE chat=? AND message=?", key)
                    db.execute("DELETE FROM attempts WHERE chat=? AND message=?", key)
                raise
            print("Reply not retried, Bale status", error.code, flush=True)
        except (OSError, HTTPException, ValueError):
            print("Delivery uncertain, suppressing repeat send", flush=True)
        else:
            if isinstance(result, dict) and result.get("message_id") is not None:
                reporting.record(db, key, sender, terms, time.time(), source)


def poll(call, group, rules, checkpoint, started, language="fa"):
    params = {"timeout": 20}
    if checkpoint.exists():
        params["offset"] = int(checkpoint.read_text())
    updates = call("getUpdates", **params)
    for update in sorted(updates, key=lambda item: item["update_id"]):
        next_id = update["update_id"] + 1
        if next_id <= params.get("offset", -1):
            continue
        incoming = update.get("message") or {}
        if (incoming.get("chat") or {}).get("type") == "private" and os.getenv("REPORT_TARGET"):
            with closing(sqlite3.connect(str(checkpoint) + ".sqlite3")) as db:
                admin = reporting.confirm_contact(db, group, incoming)
                if admin and (incoming.get("date") or 0) > started:
                    try:
                        reporting.view_original(db, call, group, admin, incoming)
                    except (OSError, HTTPException, ValueError, BaleError, sqlite3.Error) as error:
                        print("Private lookup failed", type(error).__name__, flush=True)
        if update.get("edited_message"):
            with closing(sqlite3.connect(str(checkpoint) + ".sqlite3")) as db:
                reporting.edit(db, group, update, lambda text: matches(text, rules))
        sent_at = (update.get("message") or {}).get("date")
        if isinstance(sent_at, int) and sent_at > started:
            payload = reply(update, group, rules, language)
            if payload:
                sender = (update["message"].get("from") or {}).get("id")
                msg = update["message"]
                found = matches(msg.get("text") or msg.get("caption"), rules)
                terms = "، ".join(dict.fromkeys(found.values()))[:64]
                send_once(call, checkpoint, payload, sender, "پیشنهاد: " + terms, msg)
        temp = checkpoint.with_suffix(".tmp")
        temp.write_text(str(next_id))
        temp.replace(checkpoint)
        params["offset"] = next_id


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", metavar="TEXT")
    mode.add_argument("--live", metavar="GROUP_ID", type=int)
    parser.add_argument("--language", choices=sorted(LOCALES))
    args = parser.parse_args()
    language = args.language or os.getenv("BOT_LANGUAGE", "fa")
    if language not in LOCALES:
        parser.error("Unsupported BOT_LANGUAGE")
    messages = translations(language)
    path = Path(os.getenv("CREDENTIALS_DIRECTORY", ROOT)) / "rules.json"
    rules = compile_rules(json.loads(path.read_text(encoding="utf8")), language)
    if args.preview is not None:
        print(correction(args.preview, rules, language) or messages["no_matches"])
        return
    reply_limits()  # Validate configuration before polling.
    token = os.getenv("BALE_BOT_TOKEN")
    if not token:
        token = dict(line.split("=", 1) for line in (Path.home() / ".config/tele_moderator/.env").read_text().splitlines()
                     if "=" in line)["BALE_BOT_TOKEN"].strip()
    if not token:
        parser.error("Missing BALE_BOT_TOKEN")
    checkpoint = Path(os.getenv("STATE_DIRECTORY", ROOT)) / (".offset-" + token.split(":")[0])
    started = int(time.time())
    delay = 5
    next_report = 0
    def call(method, **body):
        return bale(token, method, **body)

    while True:
        try:
            poll(call, str(args.live), rules, checkpoint, started, language)
            delay = 5
            if os.getenv("REPORT_TARGET", "").strip() and time.time() >= next_report:
                try:
                    config = reporting.settings(str(args.live))
                    with closing(sqlite3.connect(str(checkpoint) + ".sqlite3")) as db:
                        sent = reporting.deliver(db, call, str(args.live), config, time.time())
                    next_report = time.time() + (1 if sent else 60)
                except (OSError, HTTPException, BaleError, ValueError, sqlite3.Error) as error:
                    print("Report failed", type(error).__name__, getattr(error, "code", ""), flush=True)
                    next_report = time.time() + max(300, getattr(error, "retry_after", 0))
        except (OSError, HTTPException, BaleError, ValueError, sqlite3.Error) as error:
            print("Bale request failed", type(error).__name__, getattr(error, "code", ""), flush=True)
            time.sleep(max(delay, getattr(error, "retry_after", 0)))
            delay = min(60, delay * 2)


if __name__ == "__main__":
    main()
