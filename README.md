# Bale group moderator

The goal is to help members correct their own posts. For each matching text or caption in one selected Bale group, the bot replies directly with the suggested replacements. It leaves the original message intact and ignores bot posts, edits and private chats.

## Try it offline

Use Python 3.10 or later. No dependencies or credentials are needed for previews and tests.

```sh
python3 -m unittest -v
python3 moderator.py --preview 'سلام خداوند!'
```

> لطفاً پیام‌تان را ویرایش کنید.  
> به‌جای «خداوند» بنویسید «خدا».

Edit rules.json and restart to apply changes. Each entry takes a whole `word` or a trusted Python regex `pattern` and a literal `replacement`. For example, `{"pattern":"foo +bar","replacement":"baz"}` matches variable spacing. Matching ignores case. Repeated matches appear once.

## Live operation

Give the bot access to group messages and permission to reply. Store BALE_BOT_TOKEN in the environment or as a single BALE_BOT_TOKEN=value line in ~/.config/tele_moderator/.env with file mode 600. Keep credentials outside the checkout.

Run `python3 moderator.py --live GROUP_ID` with the numeric Bale group ID. Stop with Ctrl+C. Use a dedicated bot with no webhook or competing poller. Polling acknowledges updates across the bot account, including skipped chats. Only messages with a Unix timestamp strictly after startup qualify, so downtime messages are skipped. The local .offset-* file records progress. A crash between sending and recording progress can interrupt delivery tracking.
