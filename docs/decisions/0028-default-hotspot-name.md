# 0028. The box's own hotspot name and a generated password

Date: 2026-12-05 · Status: accepted

## Context

Until now setup left the firmware's hotspots as they came. FriendlyWrt broadcasts `FriendlyWrt`
and `FriendlyWrt-2G` with the password `password`, stock OpenWrt broadcasts an open `OpenWrt`,
and GL.iNet uses `GL-<model>-xxx`. The installer's last line asked people to rename the hotspot
and set a password in the admin panel. Until they did, anyone nearby could join with a password
printed in every FriendlyWrt guide, and every AirplaneMode box looked like any other router.

## Decision

- **The name is `airplane.mode-XXXXXX`**: the last 6 hex digits of the LAN MAC (`br-lan`,
  falling back to `eth0`/`eth1`/`lan1`), in capitals, e.g. `airplane.mode-3FA2C1`. It's 20
  bytes, so it fits the 32-byte limit. Both radios get the same name, so phones pick the better
  band themselves. The LAN MAC was chosen over a radio's MAC because it stays the same when a
  USB Wi-Fi adapter is swapped.
- **Setup also makes a password**: 12 characters from an alphabet without look-alikes (no
  0/O, 1/l/i), shown as `xxxx-xxxx-xxxx` (about 59 bits). One password for all renamed
  hotspots. An open hotspot becomes WPA2 (`psk2`); otherwise its security type is kept.
- **Only firmware defaults are renamed** (`OpenWrt*`, `FriendlyWrt*`, `ImmortalWrt*`, `GL-*`),
  and only hotspots on the `lan` network, so a guest network keeps its own name. A name the
  owner picked is never touched, so re-running setup or updating changes nothing.
- **Wi-Fi switches at the end**: `router-setup.sh` commits the wireless change only after its
  network reload. Run by hand, it switches the Wi-Fi 10 seconds after it finishes. The
  installer runs it with `DEFER_WIFI_RELOAD=1` and switches at its own end, after the downloads,
  so an SSH session over the old hotspot isn't cut off halfway. Both print the new name and
  password first. If the installer stops early, it says what the hotspot will become at the
  next Wi-Fi restart.
- **The admin panel can put it back**: setup writes `DEFAULT_SSID` to `.env`, the admin service
  returns it as `default_ssid` in `GET /api/admin/wifi`, and each hotspot form gets a *default
  name* button. A *new password* button fills in a password made the same way. Both only fill
  the form; nothing changes until *Save*.

## Consequences

- The password is in the router's own `/etc/config/wireless`, like any hotspot password, and in
  the admin panel. It isn't written to `.env` or anywhere else.
- GL.iNet models that print a unique Wi-Fi password on the label get a new one too, because the
  name changes with it. The installer prints both.
- An owner who swaps the LAN MAC (rare) keeps the old name until they press *default name*.
- **Untested on hardware**: checked against OpenWrt 24.10 in Docker (defaults renamed, a guest
  network and an owner's own name left alone, a second run changes nothing) and in the dev stack.
  Whether the Wi-Fi switch at the end of the installer behaves on FriendlyWrt with USB adapters
  is on the on-device checklist.
