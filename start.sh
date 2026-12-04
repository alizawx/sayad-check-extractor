#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if [[ ! -x "$DIR/ocr_helper" || "$DIR/ocr_helper.m" -nt "$DIR/ocr_helper" ]]; then
  echo "Compiling native macOS Vision OCR helper..."
  clang -O2 -fmodules -framework Foundation -framework Vision -framework CoreGraphics -framework CoreText -framework ImageIO -framework UniformTypeIdentifiers "$DIR/ocr_helper.m" -o "$DIR/ocr_helper"
fi

# Stop any previous instance of this project's server so port 8765 is clean
pkill -f "$DIR/server.py" >/dev/null 2>&1 || true
sleep 0.3

PORT="${PORT:-8765}"
HOST="${HOST:-127.0.0.1}"
echo "Starting Sayad Check Extractor at http://$HOST:$PORT"
exec python3 "$DIR/server.py"
