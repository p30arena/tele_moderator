# Bale group moderator

The goal is to help members correct their own posts. For each matching text or caption in one selected Bale group, the bot replies directly with the suggested replacements. It leaves the original message intact and ignores bot posts, edits and private chats.

## Try it offline

Use Python 3.10 or later. No dependencies or credentials are needed for previews and tests.

```sh
python3 -m unittest -v
# Create a demo file only if no private rules exist
test -e rules.json || printf '%s\n' '[{"word":"teh","replacement":"the"}]' > rules.json
python3 moderator.py --preview 'teh'
```

> لطفاً پیام‌تان را ویرایش کنید.  
> به‌جای «teh» بنویسید «the».

Keep rules.json private and ignored by Git. Edit it and restart to apply changes. Each entry takes a whole `word`, a parenthesized `abbreviation` (either direction, optional spaces and dots), or a trusted Python regex `pattern` and a literal `replacement`. For example, `{"pattern":"foo +bar","replacement":"baz"}` matches variable spacing. Matching ignores case. Repeated matches appear once.

## Live operation

Give the bot access to group messages and permission to reply. Store BALE_BOT_TOKEN in the environment or as a single BALE_BOT_TOKEN=value line in ~/.config/tele_moderator/.env with file mode 600. Keep credentials outside the checkout.

Run `python3 moderator.py --live GROUP_ID` with the numeric Bale group ID. Stop with Ctrl+C. Use a dedicated bot with no webhook or competing poller. Polling acknowledges updates across the bot account, including skipped chats. Only messages with a Unix timestamp strictly after startup qualify, so downtime messages are skipped. The local .offset-* file records progress. Keep the state directory across deployments.

## Linux service

On a systemd host with Python 3.9+ at /usr/bin/python3, run these commands from the checkout. The installer leaves activation to you.

```sh
sudo sh deploy/install.sh
sudoedit /etc/tele-moderator.env
```

Set BALE_BOT_TOKEN and BALE_GROUP_ID in that root-only file. Use sudoedit to populate /opt/tele-moderator/rules.json (initially an empty JSON array, loaded as a systemd credential) before going live. Then run

```sh
sudo systemctl enable --now tele-moderator
sudo systemctl status tele-moderator
sudo journalctl -u tele-moderator -n 30
```

The service uses a dynamic account and stores progress in /var/lib/tele-moderator. To update, rerun the installer and use `sudo systemctl restart tele-moderator`. Existing rules and credentials are preserved. To stop and disable it, use `sudo systemctl disable --now tele-moderator`.

## Languages

Persian (`fa`) is the default. Set `BOT_LANGUAGE=en` in /etc/tele-moderator.env and restart the service for English. One language applies to the whole group. Use `--language en --preview 'teh'` to test locally.

A rules array applies to all languages. For separate rule sets, use an object such as `{"fa": [], "en": [{"word":"teh","replacement":"the"}]}` in the private rules.json. Include each language you intend to run. To add a language, translate a copy of locales/fa.json under its language code, preserve both placeholders, and rerun the installer.

## Customize replies

Edit /opt/tele-moderator/templates/fa.json for Persian or en.json for English. The installer preserves these files. In a checkout, copy the corresponding locales file into the ignored templates directory.

- `reply` wraps the full message. Put `{suggestions}` where the correction list should appear.
- `suggestion` formats each line with `{old}` and `{new}`.
- `no_matches` is used only for offline previews.

Use `\n` for line breaks and double literal braces. Preview with a known match before restarting. Invalid placeholders prevent startup.

```sh
sudoedit /opt/tele-moderator/templates/fa.json
sudo python3 /opt/tele-moderator/moderator.py --language fa --preview 'sample text'
sudo systemctl restart tele-moderator
```

Single alphanumeric words and parenthesized abbreviations tolerate horizontal spaces, common hyphens, dashes and zero-width marks between letters. Replies quote the original spelling. Abbreviations also accept dots. Words retain their outer boundaries. Phrases and punctuated words match literally. Custom regex rules control their own spacing.

## Delivery and retries

Polling failures retry with backoff. Before sending, the bot commits the group and original message IDs to a per-bot SQLite file next to the offset. This uses Python's built-in sqlite3 module. The file retains IDs indefinitely without message text. Keep it private and use one persistent state directory per bot.

Only an explicit 429 rejection releases the claim for another attempt. The bot respects numeric retry hints. After a timeout, server error or crash the claim remains, even if delivery failed. This prioritizes avoiding duplicate replies over guaranteed delivery. Deleting the database or using independent copies removes this protection.

## Anti-spam limits

The default is one bot reply per sender every 30 seconds and five across the group in any rolling 60 seconds. Excess replies are skipped permanently. Members can keep posting. Messages without sender IDs share one cooldown.

Set positive integers for `USER_COOLDOWN_SECONDS` and `GROUP_REPLIES_PER_MINUTE` in /etc/tele-moderator.env and restart the service to adjust the limits. SQLite stores recent sender IDs and timestamps across restarts. On each matching message it removes records older than both windows. Attempts with uncertain delivery count toward both limits. An explicit 429 releases both reservations.
