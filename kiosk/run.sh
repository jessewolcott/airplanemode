#!/bin/sh
# HDMI kiosk supervisor (decision 0031). Every few seconds it asks the admin service whether a
# TV is plugged into the box's HDMI port and should show TV Board (GET /api/tv-out: "show"),
# then starts or stops cage + Chromium to match. "tz" is the time zone the phones on the hotspot
# report (TV Board's clock); Chromium restarts when it changes.
#
# Runs as root only to start seatd (which hands the display device to cage) and to match the
# display and sound devices' groups; cage, Chromium and the TV player (tvplayer.py: films from
# Cinema and Jellyfin in mpv, decision 0032) run as the unprivileged "kiosk" user.
#
# KIOSK_BACKEND=headless (tests): no display hardware; cage draws into memory and
# /kiosk/screenshot.sh saves what the TV would show.
set -u
ADMIN_URL=${ADMIN_URL:-http://admin:8000}
BOX_URL=${BOX_URL:-http://proxy}        # Chromium's policy only allows this host
POLL=${KIOSK_POLL:-5}
BACKEND=${KIOSK_BACKEND:-drm}
RUNTIME=/run/kiosk
pid=""
fails=0
started=0

log() { echo "kiosk: $*"; }

mkdir -p "$RUNTIME" && chown kiosk "$RUNTIME" && chmod 700 "$RUNTIME"
mkdir -p /data && chown kiosk /data && chmod 700 /data

if [ "$BACKEND" = drm ]; then
    # Chromium's GPU process opens the render node itself: give "kiosk" its group, whatever
    # number the host uses for it.
    for dev in /dev/dri/renderD* /dev/dri/card* /dev/snd/*; do
        [ -e "$dev" ] || continue
        gid=$(stat -c %g "$dev")
        grp=$(awk -F: -v g="$gid" '$3 == g { print $1 }' /etc/group)
        [ -n "$grp" ] || { grp="dri$gid"; addgroup -g "$gid" "$grp" 2>/dev/null; }
        addgroup kiosk "$grp" 2>/dev/null
    done
    seatd -u kiosk -l error &
    sleep 1
fi

# Prints "<page> <time zone>" when the TV should show something. Exit 1 = show nothing,
# 2 = the admin service didn't answer.
wanted() {
    j=$(wget -qO- -T 3 "$ADMIN_URL/api/tv-out" 2>/dev/null) || return 2
    case "$j" in *'"show":true'*) ;; *) return 1 ;; esac
    page=$(printf '%s' "$j" | sed -n 's/.*"page":"\([^"]*\)".*/\1/p')
    tz=$(printf '%s' "$j" | sed -n 's/.*"tz":"\([^"]*\)".*/\1/p')
    case "$tz" in
        [A-Za-z]*) case "$tz" in *[!A-Za-z0-9/_+-]*) tz=UTC ;; esac ;;
        *) tz=UTC ;;
    esac
    case "$page" in
        /*[!A-Za-z0-9/_.:?=-]*) return 1 ;;
        /*) echo "$page $tz" ;;
        *) return 1 ;;
    esac
}

# start <page> <time zone>
start() {
    url="$BOX_URL$1"
    log "showing $url (time zone $2)"
    if [ "$BACKEND" = headless ]; then
        extra="WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_HEADLESS_OUTPUTS=1 KIOSK_HEADLESS=1"
    else
        extra="LIBSEAT_BACKEND=seatd"
    fi
    # shellcheck disable=SC2086  # $extra is a list of NAME=value words
    su-exec kiosk env $extra XDG_RUNTIME_DIR="$RUNTIME" WLR_LIBINPUT_NO_DEVICES=1 HOME=/tmp \
        TZ="$2" KIOSK_MODE="${KIOSK_MODE-1920x1080}" cage -d -- /kiosk/session.sh "$url" &
    pid=$!
    started=$(date +%s)
}

stop() {
    [ -n "$pid" ] || return 0
    log "stopping"
    kill "$pid" 2>/dev/null
    i=0
    while kill -0 "$pid" 2>/dev/null && [ "$i" -lt 10 ]; do sleep 1; i=$((i + 1)); done
    kill -9 "$pid" 2>/dev/null
    wait "$pid" 2>/dev/null
    pid=""
}

player=""
start_player() {
    if [ "$BACKEND" = headless ]; then
        extra="KIOSK_VO=wlshm KIOSK_AO=null"
    else
        extra=""
    fi
    # shellcheck disable=SC2086  # $extra is a list of NAME=value words
    su-exec kiosk env $extra XDG_RUNTIME_DIR="$RUNTIME" HOME=/tmp DATA_DIR=/data ADMIN_URL="$ADMIN_URL" \
        BOX_URL="$BOX_URL" KIOSK_AUDIO_DEVICE="${KIOSK_AUDIO_DEVICE:-}" python3 /kiosk/tvplayer.py &
    player=$!
}

trap 'stop; [ -n "$player" ] && kill "$player" 2>/dev/null; exit 0' INT TERM
start_player

shown=""
while :; do
    want=$(wanted)
    rc=$?
    if [ "$rc" = 2 ]; then
        :                                   # admin restarting: keep whatever is on screen
    elif [ -n "$want" ] && [ "$want" != "$shown" ]; then
        stop
        # shellcheck disable=SC2086  # "<page> <tz>": two words
        start $want
        shown=$want
    elif [ -z "$want" ] && [ -n "$shown" ]; then
        stop
        shown=""
    fi
    # cage or Chromium died while it should be showing: start again, slower after repeated crashes
    if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
        wait "$pid" 2>/dev/null
        pid=""
        if [ $(($(date +%s) - started)) -lt 60 ]; then fails=$((fails + 1)); else fails=0; fi
        log "the browser stopped (crash $fails in a row)"
        [ "$fails" -ge 5 ] && { log "waiting a minute before trying again"; sleep 60; }
        shown=""
    fi
    if ! kill -0 "$player" 2>/dev/null; then
        wait "$player" 2>/dev/null
        log "the TV player stopped; starting it again"
        start_player
    fi
    sleep "$POLL"
done
