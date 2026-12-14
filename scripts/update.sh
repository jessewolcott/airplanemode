#!/bin/sh
# Run on the box while it HAS internet: pulls pinned images, builds the admin service,
# starts everything, and (on the llm profile) lets the model download so the box works offline later.
set -eu
cd "$(dirname "$0")/.."

if [ ! -f .env ]; then
  echo "No .env yet. Pick a hardware profile first, e.g.:  cp hardware/nanopi-r6s.env .env" >&2
  exit 1
fi

# First run: generate an admin password and keep it in .env (which git ignores).
if ! grep -qE '^ADMIN_PASSWORD=.+' .env; then
  pw=$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 16)
  printf '\nADMIN_PASSWORD=%s\n' "$pw" >>.env
  chmod 600 .env
  echo "Generated an admin password: $pw"
  echo "(It's saved in .env. You'll need it for http://<box>:8080/admin/)"
fi
if ! grep -qE '^ROUTER_PASSWORD=.+' .env; then
  echo "warning: no router login in .env yet, so the admin panel can show status but can't change Wi-Fi settings." >&2
  echo "         Run once, as root:  sh scripts/router-setup.sh" >&2
elif grep -qE '^ROUTER_USER=root$' .env; then
  echo "warning: the admin service is using the router's root login. Run 'sh scripts/router-setup.sh'" >&2
  echo "         to switch it to a login limited to Wi-Fi settings." >&2
fi

git pull --ff-only || echo "warning: could not update the repo, using the local copy" >&2

# The router login's access list and helper (decision 0033) only change when router-setup.sh
# runs. If this update brought new ones, say so.
same_helper() {  # the installed helper, minus the two lines router-setup.sh fills in
  [ -x /usr/libexec/rpcd/airplanemode ] || return 1
  grep -vE '^(LAN_IP|HTTP_PORT)=' /usr/libexec/rpcd/airplanemode > /tmp/.am-helper.$$
  grep -vE '^(LAN_IP|HTTP_PORT)=' router/rpcd-airplanemode.sh | cmp -s - /tmp/.am-helper.$$
  r=$?; rm -f /tmp/.am-helper.$$; return $r
}
if [ -f /usr/share/rpcd/acl.d/airplanemode.json ] && grep -qE '^ROUTER_USER=airplanemode$' .env; then
  if ! cmp -s router/rpcd-acl-airplanemode.json /usr/share/rpcd/acl.d/airplanemode.json || ! same_helper; then
    echo "warning: this update changes what the admin service may do on the router. Run once, as root:" >&2
    echo "         sh scripts/router-setup.sh   (until then some admin panel changes will fail)" >&2
  fi
fi

# The HDMI kiosk (decision 0031) needs the display driver's devices; without them compose
# would refuse to start anything. Skip it for this run with a warning instead.
profiles=$(sed -n 's/^COMPOSE_PROFILES=//p' .env | tail -n 1)
case ",$profiles," in
  *,hdmi,*)
    if [ ! -d /dev/dri ]; then
      echo "warning: COMPOSE_PROFILES has \"hdmi\" but this box has no /dev/dri (no display driver)," >&2
      echo "         so the TV kiosk is skipped. Remove \"hdmi\" from .env to silence this." >&2
      COMPOSE_PROFILES=$(printf '%s' "$profiles" | tr ',' '\n' | grep -vx hdmi | tr '\n' ',' | sed 's/,$//')
      export COMPOSE_PROFILES
    fi ;;
esac
# The TV's own remote (HDMI-CEC, decision 0036): hand the kiosk the CEC device if the box has
# one. Without it compose maps /dev/null there and the remote stays off.
if [ -c /dev/cec0 ] && ! grep -q '^KIOSK_CEC=' .env; then
  KIOSK_CEC=/dev/cec0
  export KIOSK_CEC
fi
docker compose pull --ignore-buildable
docker compose up -d --build --remove-orphans

if docker compose config --services | grep -qx llm; then
  echo "Waiting for the model to download and load (first run can take a few minutes)..."
  i=0
  until docker compose exec -T admin python -c "import urllib.request; urllib.request.urlopen('http://llm:8080/health', timeout=3)" 2>/dev/null; do
    i=$((i + 1)); [ "$i" -gt 120 ] && { echo "Model not ready after 10 minutes; check: docker compose logs llm" >&2; exit 1; }
    sleep 5
  done
  echo "Model ready."
fi

if docker compose config --services | grep -qx guide; then
  echo "Waiting for the Travel Guide to download Wikivoyage (~260 MB, first run only)..."
  i=0
  until docker compose exec -T admin python -c "import json, urllib.request, sys; sys.exit(0 if json.load(urllib.request.urlopen('http://guide:8000/health', timeout=3)).get('content_ready') else 1)" 2>/dev/null; do
    i=$((i + 1)); [ "$i" -gt 240 ] && { echo "Travel Guide not ready after 20 minutes; check: docker compose logs guide" >&2; break; }
    sleep 5
  done
  if [ "$i" -le 240 ]; then echo "Travel Guide ready."; fi
fi

if docker compose config --services | grep -qx firstaid; then
  echo "Waiting for First aid to download WikiMed (~175 MB, first run only)..."
  i=0
  until docker compose exec -T admin python -c "import json, urllib.request, sys; sys.exit(0 if json.load(urllib.request.urlopen('http://firstaid:8000/health', timeout=3)).get('content_ready') else 1)" 2>/dev/null; do
    i=$((i + 1)); [ "$i" -gt 240 ] && { echo "WikiMed not ready after 20 minutes (First aid's numbers work without it); check: docker compose logs firstaid" >&2; break; }
    sleep 5
  done
  if [ "$i" -le 240 ]; then echo "First aid ready."; fi
fi

docker image prune -f >/dev/null
port=$(grep -E '^HTTP_PORT=' .env | cut -d= -f2)
echo "AirplaneMode is up: http://<box-ip>:${port:-8080}/  (admin: /admin/)"
