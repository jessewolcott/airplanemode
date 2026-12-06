#!/bin/sh
# Runs inside cage as "kiosk": pick the output mode, then Chromium full screen on the page.
url=$1
mode=${KIOSK_MODE:-1920x1080}   # 1080p even on a 4K TV: a quarter of the pixels to draw, same at TV distance
if [ -n "$mode" ]; then
    for out in $(wlr-randr | awk '/^[^ ]/ { print $1 }'); do
        if [ -n "${KIOSK_HEADLESS:-}" ]; then
            wlr-randr --output "$out" --custom-mode "$mode" 2>/dev/null
        else
            wlr-randr --output "$out" --mode "$mode" 2>/dev/null
        fi
    done
fi
# --no-sandbox: Chromium's sandbox needs user namespaces, which the container doesn't have.
# The kiosk only ever opens the box's own pages (policy.json: everything but http://proxy is
# blocked), runs as an unprivileged user in an unprivileged container, and stores nothing.
exec chromium --kiosk --ozone-platform=wayland --no-sandbox --no-first-run --noerrdialogs \
    --disable-infobars --disable-translate --disable-features=Translate,MediaRouter \
    --autoplay-policy=no-user-gesture-required --check-for-update-interval=31536000 \
    --password-store=basic --user-data-dir=/tmp/chromium --disk-cache-size=33554432 \
    --log-level=3 --start-fullscreen --app="$url"
