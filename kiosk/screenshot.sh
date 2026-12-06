#!/bin/sh
# What the TV shows right now, as a PNG (for tests: KIOSK_BACKEND=headless).
#   docker exec <kiosk container> /kiosk/screenshot.sh > screen.png
exec su-exec kiosk env XDG_RUNTIME_DIR=/run/kiosk WAYLAND_DISPLAY=wayland-0 grim -
