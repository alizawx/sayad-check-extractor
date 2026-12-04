#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PLIST_PATH="$HOME/Library/LaunchAgents/com.sayad.extractor.plist"
PYTHON_BIN="$(command -v python3 || echo /usr/local/bin/python3)"

if [[ "${1:-}" == "--uninstall" ]]; then
  launchctl unload "$PLIST_PATH" >/dev/null 2>&1 || true
  rm -f "$PLIST_PATH"
  echo "اجرای خودکار پس‌زمینه غیرفعال و حذف شد."
  exit 0
fi

mkdir -p "$HOME/Library/LaunchAgents" "$DIR/data"
pkill -f "$DIR/server.py" >/dev/null 2>&1 || true

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.sayad.extractor</string>
  <key>ProgramArguments</key>
  <array>
    <string>${PYTHON_BIN}</string>
    <string>${DIR}/server.py</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${DIR}</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${DIR}/data/server.log</string>
  <key>StandardErrorPath</key>
  <string>${DIR}/data/server.log</string>
</dict>
</plist>
EOF

launchctl unload "$PLIST_PATH" >/dev/null 2>&1 || true
launchctl load "$PLIST_PATH"
sleep 0.5
open "http://127.0.0.1:8765"
echo "سرویس پس‌زمینه نصب و فعال شد! از این به بعد کافیست لینک http://127.0.0.1:8765 را در مرورگر بوکمارک کنید."
