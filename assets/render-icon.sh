#!/usr/bin/env bash
# Renders icon.html (1024 x 1024, transparent) with headless Chrome into AppIcon/, at
# every size a macOS app icon needs. The app's AppIcon.appiconset links to these files.
#   assets/render-icon.sh
set -euo pipefail
dir="$(cd "$(dirname "$0")" && pwd)"
chrome="${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}"
out="$dir/AppIcon"
mkdir -p "$out"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

# The virtual time budget lets the web font load before the screenshot.
"$chrome" --headless --disable-gpu --hide-scrollbars --force-device-scale-factor=1 \
    --default-background-color=00000000 --window-size=1024,1024 \
    --virtual-time-budget=10000 --user-data-dir="$tmp/profile" \
    --screenshot="$tmp/icon.png" "file://$dir/icon.html" 2>/dev/null

for size in 16 32 128 256 512; do
    sips -z "$size" "$size" "$tmp/icon.png" --out "$out/icon_${size}x${size}.png" >/dev/null
    double=$((size * 2))
    sips -z "$double" "$double" "$tmp/icon.png" --out "$out/icon_${size}x${size}@2x.png" >/dev/null
done
echo "$out"
