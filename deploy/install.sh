#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
/usr/bin/python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,9) else "Python 3.9+ required")'
root=${DESTDIR:-}
app="$root/opt/tele-moderator"
envfile="$root/etc/tele-moderator.env"
units="$root/etc/systemd/system"
install -d -m 755 "$app" "$units"
install -d -m 755 "$app/locales"
install -m 644 locales/*.json "$app/locales/"
install -d -m 755 "$app/templates"
for file in locales/*.json; do
    target="$app/templates/${file##*/}"
    if [ ! -e "$target" ]; then
        install -m 644 "$file" "$target"
    fi
done
install -m 644 moderator.py reporting.py "$app/"
if [ ! -e "$app/rules.json" ]; then
    (umask 077; echo "[]" > "$app/rules.json")
fi
chmod 600 "$app/rules.json"
if [ ! -e "$envfile" ]; then
    install -m 600 deploy/config.example "$envfile"
fi
install -m 644 deploy/tele-moderator.service "$units/"
if [ -z "$root" ]; then
    systemctl daemon-reload
fi
echo 'Installed. Configure /etc/tele-moderator.env before starting the service.'
