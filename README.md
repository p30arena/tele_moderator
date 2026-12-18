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

## Warning follow-up and private reports

The bot records new warnings acknowledged with a Bale message ID. It stores group, sender and original message IDs, suggested replacements, warning time, last edit update ID, current status and reporting time in the private SQLite database. These records persist until removed by the operator. Full posts and revision bodies are not archived. Skipped and unconfirmed sends are excluded.

The latest observed edit is checked against current rules without another public reply. No observed correction is inconclusive, since deleted posts and missed edits may be invisible. Edits arriving after a report update the record without sending another report.

Set these in /etc/tele-moderator.env and restart the service.

- `REPORT_TARGET=GROUP_ID:ADMIN_USER_ID` binds one group to one human admin. Leave it empty to disable delivery while continuing tracking. Have the admin start the bot privately.
- `CORRECTION_HOURS=24` sets the minimum age of a warning in hours.
- `REPORT_HOUR=21` schedules a daily digest at 21:00 Asia/Tehran.

At the first poll following the scheduled time, the bot reports previously unreported warnings old enough at that time, including missed batches after downtime. It sends nothing for empty batches. Each Persian message summarizes up to 6 warnings and lists only unresolved or unconfirmed cases. Delivery checks private chat identity and current group administrator membership. A failed identity check leaves the report pending. Uncertain sends are never repeated. Only a confirmed rate-limit rejection releases a report for retry.

## Error handling

Keep diagnostics in the server journal. Never send exceptions, API failures, debug output or fallback alerts to any chat, including the reporting admin. The only outgoing messages are moderation replies, scheduled private reports private closure confirmations and originals explicitly requested by the verified recipient.

## Reading private reports

New warnings retain sanitized sender names, group titles and public group handles alongside the existing metadata. Sender names use Bale UID mentions. Public group titles use the group handle when supplied. Private groups display their title without exposing an invitation link.

For unresolved entries, the private recipient can tap the Persian action to request a forwarded copy of the original in that same private chat. This uses Bale's send link syntax and a random reference bound to the report recipient. The bot checks current administrator membership again. Deleted or protected messages may be unavailable. No message bodies are saved. Previously delivered reports are unchanged.

## Closing a warning

In the private report, tap **تأیید اصلاح** to confirm a correction or **صرف‌نظر از تذکر** to dismiss the warning. Bale may ask you to send the generated command. The first accepted choice is final. A private reply confirms success. The original report remains a snapshot.

The bot checks the recipient and current group administrator role. SQLite keeps the decision, administrator ID and timestamp. Closed messages are excluded from edit tracking and future digests. Other messages by the same sender are still moderated.
