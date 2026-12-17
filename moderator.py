import argparse
from functools import lru_cache
import json
import os
from pathlib import Path
from string import Formatter
import re
import time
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


def correction(text, rules, language="fa"):
    suggestions = {}
    for regex, replacement in rules:
        for match in regex.finditer(text):
            original = match.group()
            if original and original != replacement:
                suggestions.setdefault(original, replacement)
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


def bale(token, method, **body):
    request = Request(f"https://tapi.bale.ai/bot{token}/{method}",
                      json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urlopen(request, timeout=35) as response:
        data = json.load(response)
    if not data.get("ok"):
        raise RuntimeError("Bale rejected the request")
    return data["result"]


def poll(call, group, rules, checkpoint, started, language="fa"):
    params = {"timeout": 20}
    if checkpoint.exists():
        params["offset"] = int(checkpoint.read_text())
    for update in call("getUpdates", **params):
        next_id = update["update_id"] + 1
        if next_id <= params.get("offset", -1):
            continue
        payload = reply(update, group, rules, language)
        if payload and (update["message"].get("date") or 0) > started:
            call("sendMessage", **payload)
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
    token = os.getenv("BALE_BOT_TOKEN")
    if not token:
        token = dict(line.split("=", 1) for line in (Path.home() / ".config/tele_moderator/.env").read_text().splitlines()
                     if "=" in line)["BALE_BOT_TOKEN"].strip()
    if not token:
        parser.error("Missing BALE_BOT_TOKEN")
    checkpoint = Path(os.getenv("STATE_DIRECTORY", ROOT)) / (".offset-" + token.split(":")[0])
    started = int(time.time())
    while True:
        try:
            poll(lambda method, **body: bale(token, method, **body),
                 str(args.live), rules, checkpoint, started, language)
        except (OSError, RuntimeError, json.JSONDecodeError) as error:
            print("Bale request failed", type(error).__name__, getattr(error, "code", ""), flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
