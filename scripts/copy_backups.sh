#!/bin/bash
# Copies the Pi's database backups (bot/backup.py) to this Mac, in
# ~/Capybabot-sauvegardes, where the last 60 are kept.
#   scripts/copy_backups.sh            copy now
#   scripts/copy_backups.sh --install  copy now, then every day at 13:00 (or
#                                      when the Mac wakes up, if it slept)
#   scripts/copy_backups.sh --uninstall
set -euo pipefail

PI="${PI:-kolya@capybabot.local}"
FROM="${FROM:-animal-bot/backups/}"
TO="${TO:-$HOME/Capybabot-sauvegardes}"
KEEP=60
LABEL=capybabot.backups
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if [ "${1:-}" = "--uninstall" ]; then
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "Copie automatique retirée. Les sauvegardes restent dans $TO"
    exit 0
fi

mkdir -p "$TO"
chmod 700 "$TO"
rsync -rt -e "ssh -o BatchMode=yes -o ConnectTimeout=20" \
    --include='bot-*.db.gz' --exclude='*' "$PI:$FROM" "$TO/"

# Names carry the date, so their order is the days'.
copies=("$TO"/bot-[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].db.gz)
[ -e "${copies[0]}" ] || { echo "Aucune sauvegarde trouvée sur le Pi." >&2; exit 1; }
for ((i = 0; i < ${#copies[@]} - KEEP; i++)); do rm "${copies[$i]}"; done
latest="${copies[${#copies[@]} - 1]}"
gzip -t "$latest"
echo "Dernière sauvegarde : $latest"

if [ "${1:-}" = "--install" ]; then
    # macOS keeps background jobs out of Documents: run a copy of this script.
    cp "$0" "$TO/copy_backups.sh"
    mkdir -p "$(dirname "$PLIST")"
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
    <key>Label</key><string>$LABEL</string>
    <key>ProgramArguments</key><array><string>/bin/bash</string><string>$TO/copy_backups.sh</string></array>
    <key>StartCalendarInterval</key><dict><key>Hour</key><integer>13</integer><key>Minute</key><integer>0</integer></dict>
    <key>StandardOutPath</key><string>$TO/copie.log</string>
    <key>StandardErrorPath</key><string>$TO/copie.log</string>
</dict></plist>
EOF
    launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    echo "Copie automatique installée, chaque jour à 13 h."
fi
