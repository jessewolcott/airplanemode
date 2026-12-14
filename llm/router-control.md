# Router control (`admin/router.py`) and the restricted login

## Why ubus (decisions 0006, 0008, 0033)

The admin container is unprivileged: no host network, no `/etc/config` mount, no Docker
socket. It changes the router through **OpenWrt's ubus over HTTP**, the JSON-RPC endpoint
that uhttpd serves at `/ubus` and that LuCI itself uses. It logs in as the rpcd user
`airplanemode`, whose ACL allows only Wi-Fi-related configs. It writes `wireless` and `dhcp`
itself. `network` and `firewall` it may only read: changes there go through the router's
helper (rpcd plugin `airplanemode`, [below](#the-router-helper-routerrpcd-airplanemodesh)),
which touches only AirplaneMode's own sections. So a bug in the admin service can rearrange
hotspots and DHCP, point the VPN somewhere, pause devices or open a sign-in window, but it
can't touch other interfaces, zones or rules, run commands, read files, or touch system,
SSH or passwords.

## Two backends, one interface

`main.py:131-137` picks `MockRouter()` when `ROUTER_BACKEND=mock`, else
`OpenWrtRouter(ROUTER_URL, ROUTER_USER, ROUTER_PASSWORD, client, lan_ip, http_port, wan_iface)`.
Both implement the same async methods:

`overview, upstream_status, ethernet_status, portal_mode, set_offline_portal, scan, join,
leave, save_hotspot, add_hotspot, delete_hotspot, devices, stations, set_device_paused,
uplink_counters, vpn_config, vpn_status, set_vpn, set_vpn_enabled, set_signin, remove_vpn`, plus `name`
(`"openwrt"`/`"mock"`). The mock adds `internet()` and `clear_portal()`.

Terms: **hotspot** = `wifi-iface` with `mode ap` (your network). **Upstream** = the one
`wifi-iface` with `mode sta` that the service manages (the hotel network).

## JSON-RPC client (`router.py:150-228`)

- `_rpc(sid, obj, method, args, timeout=20)` POSTs
  `{"jsonrpc":"2.0","id":1,"method":"call","params":[sid, obj, method, args]}`.
  - Network errors, HTTP errors or bad JSON raise `UbusError("Can't reach the router's API at ...")`.
  - A JSON-RPC `error` raises `UbusError("Router API refused obj.method: msg", code)`.
  - A `result[0] != 0` (ubus status) raises `UbusError(..., status)`. Otherwise it returns `result[1]` or `{}`.
- `login()` calls `session.login` with the anonymous sid `"0"*32` and
  `{username, password, timeout: 3600}`. Status 6 means "The router rejected ROUTER_USER /
  ROUTER_PASSWORD in .env.". A missing password raises before any call.
- `call(obj, method, args, timeout)` logs in lazily. On code `-32002` (access denied /
  expired session) or `6` (permission denied) it logs in again and retries once.
- `_uci(config, **kw)` is `uci get {config}` and returns `values` (dict section → options; each
  section has `.type`, `.name`, ...). Values are strings, or lists for list options. Use
  `as_list()` (`router.py:105`) to normalise.
- `_apply(*configs)` is `uci apply {"rollback": false}`. Status 5 ("no data", nothing staged) is
  ignored. The `configs` args are documentation only: apply covers everything staged in the
  session. **Never `uci commit`**: ubus sessions are not allowed to commit (found on real
  OpenWrt). `apply` commits the session's staged changes and reloads the affected services.
  Rollback is off on purpose. LuCI-style "confirm within N seconds" would revert a hotspot
  password change before the user could reconnect, and the lockout guard covers the worst case
  (decision 0006). *Untested on hardware:* whether apply really reloads the radios (the
  checklist item suggests adding `network reload` to `_apply()` if not). Only `wireless` and
  `dhcp` are staged this way now.
- `_helper(method, args)` is `call("airplanemode", method, args)`: the router helper. It
  returns `bool(changed)`. `{"error": ...}` raises `RouterError("The router refused: ...")`.
  ubus codes 3, 4 or 6 (no such object/method, not allowed) raise "The router's AirplaneMode
  helper is missing or out of date: re-run scripts/router-setup.sh on the router." The
  helper commits and reloads by itself, so no `_apply` follows it.

Short timeouts (5 s) are used on the status calls the landing page waits on.

## Sections the service owns (don't touch anything else)

Constants at `router.py:18-53`. The `network` and `firewall` rows are written by the router
helper, which has its own copy of these names (`router/rpcd-airplanemode.sh`): keep the two in
step. The live test checks both.

| Config | Section (name) | Type | Purpose |
|---|---|---|---|
| wireless | `airplanemode_up` (`UPSTREAM_SECTION`) | wifi-iface, `mode sta` | Upstream client |
| network | `wwan` (`UPSTREAM_NET`) | interface, `proto dhcp`, `metric 20` | Upstream's L3 interface. Added to the existing firewall zone named `wan` |
| network | `wan` (`WAN_IFACE`) | (existing) | Only read, plus metric 10 set by `router-setup.sh` |
| firewall | `airplanemode_portal` (`PORTAL_RULE`) | redirect (DNAT) | Offline popup |
| dhcp | first `dnsmasq` section, list `address` entry `/#/10.255.255.1` (`PORTAL_DNS`) | list item | Offline popup wildcard DNS |
| network | `amvpn` (`VPN_NET`) | interface `proto wireguard`, `metric 5` | Home VPN |
| network | `airplanemode_vpn_peer` (`VPN_PEER`) | `wireguard_amvpn` | VPN peer |
| firewall | `airplanemode_vpn` (`VPN_ZONE`), zone name `vpn` | zone | VPN zone (masq, mtu_fix) |
| firewall | `airplanemode_vpn_fwd` (`VPN_FWD`) | forwarding lan → vpn | |
| firewall | `airplanemode_block_<mac-no-colons>` and `..._vpn` (`BLOCK_PREFIX`) | rule REJECT | Device pause (`block_rule_name()`, `router.py:112`) |
| network | option `airplanemode_signin '1'` on `amvpn` (`SIGNIN_FLAG`) | option | Sign-in window open: the tunnel is disabled by the window, not the admin (decision 0033) |
| firewall | `airplanemode_signin_web` (`SIGNIN_WEB`) | rule ACCEPT lan → wan, TCP 80 443 | Sign-in window: web may pass |
| firewall | `airplanemode_signin_block` (`SIGNIN_BLOCK`) | rule REJECT lan → wan, proto all | Sign-in window: nothing else |
| wireless | existing AP `wifi-iface`s (e.g. `default_radio0`) + new anonymous ones | wifi-iface `mode ap` | Hotspots (the user owns them; the service edits ssid/encryption/key/disabled) |
| dhcp | `/airplane.mode/<LAN_IP>` address entry | list item | Set by `router-setup.sh`, preserved by popup on/off |

**Rule:** a firewall rule must never reference a zone that doesn't exist. fw4 then refuses
the *entire* ruleset. That's why pause rules for `vpn` are created only when the VPN zone
exists, and are removed with the VPN (the sign-in rules go with it too). fw4 checks rules in
config order, so pause rules must come before `airplanemode_signin_web`: the helper moves the
two sign-in rules to the end whenever it adds a pause rule.

## Validation helpers (`router.py:61-102`)

- `check_ssid`: a non-empty string, ≤ 32 bytes UTF-8, no control chars (< 0x20).
- `check_key(encryption, key, allowed)`: the encryption must be in `allowed`. `none` returns `None`.
  Otherwise 64 hex chars (raw PSK) or 8-63 printable ASCII (0x20-0x7E).
- `check_mac`: empty returns `None`. It lowercases and turns `-` into `:`, matches `aa:bb:cc:dd:ee:ff`, and
  refuses multicast (low bit of the first octet set).
- `guard_last_hotspot(overview, removing_id)`: raises unless some *other* hotspot is
  enabled **and on a radio that isn't disabled**. A hotspot on a switched-off radio doesn't count.
- `scan_security(enc)` maps an iwinfo scan's `encryption` object: not enabled → `none`.
  `802.1x` → `None` (unsupported). sae+psk → `sae-mixed`. sae → `sae`. wpa {1} → `psk`.
  wpa {1,2} → `psk-mixed`. Anything else → `psk2`.
- `band_of(radio)`: `band` 2g/5g/6g/60g gives a label. Otherwise it's inferred from the legacy `hwmode`.

## OpenWrt backend, method by method

| Method | ubus / uci calls |
|---|---|
| `overview()` | `uci get wireless`. Radios = `wifi-device` sections (`id, band, channel, disabled`). Hotspots = `wifi-iface` with `mode ap` (`id, radio, ssid, encryption, key, disabled, network`). Upstream = `airplanemode_up` (`radio, ssid, encryption, macaddr, disabled`, **no key**) |
| `upstream_status()` | `network.interface status {interface: wwan}` (5 s). On error it returns `{configured: false, connected: false}`. `connected = up`, `ip` = first IPv4. Then `iwinfo info {device: l3_device or device}` for `ssid, signal` (errors ignored) |
| `ethernet_status()` | `network.interface status {interface: WAN_IFACE}` (5 s) gives `{present, connected, ip}`. On error `{present: false, connected: false}` |
| `portal_mode()` | `uci get dhcp`. True if the first dnsmasq section's `address` contains `/#/10.255.255.1` |
| `set_offline_portal(on)` | Reads dhcp and computes the address list without/with the portal entry. If it differs: `uci set dhcp.<dnsmasq> address=[...]`, or `uci delete ... option address` when the list becomes empty. Then helper `portal {on}` for the DNAT rule (see the helper table). It applies dhcp only if something changed and **returns whether anything changed** (dhcp or the helper; idempotent) |
| `scan(radio)` | `iwinfo scan {device: radio}` (20 s). Status 4/5 means "radio didn't answer a scan. Is its Wi-Fi adapter plugged in". Results are deduplicated by SSID, keeping the strongest, sorted by signal, with hidden SSIDs dropped |
| `join(radio, ssid, enc, key, mac)` | Validates again. `uci get wireless` (the radio must be a `wifi-device`). Helper `uplink` (the `wwan` interface and its place in the `wan` zone). Then sets/adds `airplanemode_up` = `{device, mode sta, network wwan, ssid, encryption, disabled 0, key?, macaddr?}` and deletes stale `key`/`macaddr` options when not given. `uci apply` (wireless) |
| `leave()` | `uci set wireless.airplanemode_up disabled=1`, apply (only if the section exists) |
| `save_hotspot(hid, ssid, enc, key, disabled)` | Validates. The section must be a `wifi-iface` with `mode ap`. Runs the lockout guard if disabling. Then `uci set {ssid, encryption, disabled, key?}`, deletes `key` if none, applies |
| `add_hotspot(radio, ssid, enc, key)` | Validates, the radio must exist. `uci add wireless wifi-iface {device, mode ap, network lan, ssid, encryption, key?}` (anonymous section) and applies. Returns the new section name |
| `delete_hotspot(hid)` | The section must have `mode ap`. Lockout guard, `uci delete`, apply |
| `devices()` | `luci-rpc getDHCPLeases {family: 4}` (5 s). Failure means "luci-rpc API isn't available (is LuCI installed?)". Paused MACs come from firewall sections with `BLOCK_PREFIX` and `src_mac`. The result merges leases + paused-without-lease, sorted named-first then by name/MAC. Fields `mac, ip, name, expires, paused` |
| `stations()` | `iwinfo devices`, `iwinfo info` per device (keep mode Master/ap), `iwinfo assoclist` (5 s each) → `[{mac, signal}]`. Raises if AP interfaces exist but none answered (lost & found, decision 0025) |
| `set_device_paused(mac, paused)` | `check_mac`. Reads the paused set from firewall, computes the wanted set and returns if unchanged. Otherwise helper `pause {macs: sorted(want)}` (the whole set) |
| `uplink_counters()` | For `ethernet`→`WAN_IFACE` and `wifi`→`wwan`: `network.interface status`. If up with a device: `network.device status {name}` → `statistics.rx_bytes/tx_bytes`. Returns only the uplinks that are up |
| `vpn_config()` | `uci get network`. `None` unless both `amvpn` and `airplanemode_vpn_peer` exist. Returns `{enabled, signin, addresses, dns, endpoint "host:port", public_key, allowed_ips}` (no private/preshared key). `signin` = `amvpn.airplanemode_signin == '1'`; `enabled` is true while a window is open even though `amvpn` is disabled (the admin's choice is unchanged) |
| `vpn_status()` | `luci.wireguard getWgInstances` (5 s). An error gives `{up: None}` (unknown: luci-proto-wireguard missing). No `amvpn` instance gives `{up: false}`. Otherwise `{up: true, handshake (epoch or None), rx, tx}` from the first peer |
| `set_vpn(cfg, enabled)` | Helper `vpn_set {private_key, addresses, dns, mtu (0 = none), public_key, preshared_key ("" = none), endpoint_host, endpoint_port, allowed_ips, keepalive, enabled}` |
| `set_vpn_enabled(enabled)` | Helper `vpn_enabled {enabled}` ("No home VPN is set up yet." if `amvpn` is missing). Also ends an open sign-in window |
| `set_signin(on)` | Helper `signin {on}`. Idempotent, returns whether anything changed. Opening needs a tunnel that's on; closing turns it back on only if the window had turned it off |
| `remove_vpn()` | Helper `vpn_remove` |

## The router helper (`router/rpcd-airplanemode.sh`)

Decision 0033. An rpcd plugin (shell + `jshn`, so it also runs on older GL.iNet firmware
without ucode), ubus object `airplanemode`. rpcd runs it as root. `router-setup.sh` installs it
as `/usr/libexec/rpcd/airplanemode` with `@LAN_IP@` and `@HTTP_PORT@` filled in from `.env`
(an uninstalled copy refuses every call). Every method answers `{"changed": true|false}` or
`{"error": "..."}`; an error changes nothing.

| Method | What it may change |
|---|---|
| `uplink {}` | interface `wwan` (`proto dhcp`, `metric 20`), and `wwan` added to the `wan` zone's `network` list (no duplicates; error if there's no zone named `wan`) |
| `portal {on}` | redirect `airplanemode_portal` = `{name "AirplaneMode offline popup", src lan, proto tcp, src_dip 10.255.255.1, src_dport 80, dest_ip LAN_IP, dest_port HTTP_PORT, target DNAT, enabled 1/0}`. Created only when turning on; later toggled with `enabled`, never deleted. `proto tcp` + `src_dport 80` are required: fw4/nftables can't DNAT to a port without a protocol+port match |
| `vpn_set {...}` | `amvpn` `{proto wireguard, private_key, addresses, metric 5, disabled, dns?, mtu?}` (drops stale dns/mtu and the sign-in mark). `airplanemode_vpn_peer` (`wireguard_amvpn`) `{description, public_key, endpoint_host, endpoint_port, allowed_ips, route_allowed_ips 1, persistent_keepalive, preshared_key?}`. Zone `airplanemode_vpn` `{name vpn, network amvpn, input REJECT, output ACCEPT, forward REJECT, masq 1, mtu_fix 1}`, forwarding `airplanemode_vpn_fwd` lan → vpn. Drops the sign-in rules, re-syncs pause rules (adds the `_vpn` ones) |
| `vpn_enabled {enabled}` | `amvpn.disabled`; clears the sign-in mark and rules |
| `vpn_remove {}` | deletes peer, interface, forwarding, zone and the sign-in rules; re-syncs pause rules without the `_vpn` ones (none may point at the missing zone) |
| `pause {macs}` | the whole paused set (≤ 256): one REJECT rule per MAC for `wan`, plus `_vpn` if the VPN zone exists: `{name "AirplaneMode pause <mac>", src lan, dest <zone>, src_mac, proto all, target REJECT}`. Deletes other `airplanemode_block_*` rules. A new one moves the sign-in rules behind it |
| `signin {on}` | on (only if `amvpn` exists and is on, or already in a window): `amvpn.disabled 1` + `airplanemode_signin 1`, rules `airplanemode_signin_web` (lan → wan, TCP, `dest_port 80 443`, ACCEPT) and `airplanemode_signin_block` (lan → wan, all, REJECT). Off: re-enables `amvpn` only if it carries the mark, drops the mark and both rules |

- **Checks:** section and option names are fixed in the script. Values are checked: MACs,
  base64 keys (44 chars), IPs/CIDRs, DNS servers, host names (`[A-Za-z0-9.:-]`), ports,
  keepalive, MTU 1280-9000.
- **Saving:** it stages in a private uci save dir (`uci -t /tmp/.uci-airplanemode`), so changes
  someone else left staged (LuCI) aren't committed by accident. Then `uci commit network` +
  `firewall` and `reload_config` in the background (what `uci apply` does). The admin service
  reads the state back later.
- *Untested on hardware:* whether FriendlyWrt's and GL.iNet's rpcd pick up the plugin, and how
  long netifd takes to reload after it.

## MockRouter (`router.py:517-728`)

An in-memory router for laptops, demos and tests:
- Radios `radio0` (2.4 GHz) and `radio1` (5 GHz). Hotspots `default_radio1` (sae-mixed) and
  `default_radio0` (psk2), both "airplane.mode-3FA2C1" with key `k7mp-2xqa-9fhd`, as
  router-setup.sh would leave them (decision 0028). `default_ssid` (class attribute) is the same
  name; the admin service uses it when `DEFAULT_SSID` isn't set.
- `NEARBY` networks: `Harbor_Hotel_Guest` (open, captive portal, -48), `Harbor_Hotel_Staff`
  (sae-mixed, password `staffonly123`, -61), `Gate 14 Free WiFi` (open, portal, -72),
  `CoffeeCorner` (psk2, `latte2024`, -80), and two names from the known list (decision 0029):
  `Hilton Honors` (open, portal, -76) and `Marriott_STAFF` (psk2, `backoffice9`, -58, matches
  the `Marriott_` prefix but has a password). `in_range` controls what's visible.
- `upstream_status()` reports connected only if the SSID is in range, not disabled and the key
  matches. It **reconnects automatically** when the network comes back in range, like real
  OpenWrt STA.
- `internet()`: Ethernet → `online`. Otherwise the upstream state. A portal network not yet
  `clear_portal()`ed → `captive`, or `offline` if a VPN is on and no sign-in window is open (a
  full tunnel can't pass a sign-in page).
- `set_signin(on)` flips `vpn["signin"]` (only with a VPN that's on); `set_vpn_enabled` clears it.
- `uplink_counters()` adds 3 MB/0.4 MB (ethernet) and 1.5 MB/0.2 MB (wifi) per call.
- Four fake DHCP devices (iPhone, MacBook-Air, Pixel-8, unnamed). `vpn_status()` gives a
  handshake 20 s ago when the internet is online.
- Hotspot ids for new hotspots: `cfg01`, `cfg02`, ...
- The mock's `overview()` strips `_`-prefixed upstream fields (`_key`), mirroring OpenWrt's
  "never hand out the upstream key".

## The rpcd ACL (`router/rpcd-acl-airplanemode.json`)

Installed to `/usr/share/rpcd/acl.d/airplanemode.json` by `router-setup.sh`, group name
`airplanemode`:

| | ubus objects/methods | uci configs |
|---|---|---|
| read | `uci`: get, changes · `iwinfo`: info, scan, devices, assoclist · `network.interface`: status, dump · `network.device`: status · `luci-rpc`: getDHCPLeases · `luci.wireguard`: getWgInstances | wireless, network, firewall, dhcp |
| write | `uci`: set, add, delete, apply, revert · `airplanemode` (the helper): uplink, portal, vpn_set, vpn_enabled, vpn_remove, pause, signin | wireless, dhcp |

Not every allowed call is used today (`uci changes`/`revert`,
`network.interface dump` are spare). Everything else is denied, including `file`, `system`,
`rc`, other uci configs (`system`, `rpcd`, `dropbear`), `luci.wireguard generateKeyPair`,
`network.device set_state`, `luci-rpc getBoardJSON`, and direct `uci set`/`add`/`delete` on
`network` or `firewall`. The live test checks 15 such refusals.

`session.login` with the anonymous sid is always allowed by rpcd itself.

The rpcd login section (`/etc/config/rpcd`, `config login`) gets `username airplanemode`,
`password <uhttpd -m hash>`, `list read airplanemode`, `list write airplanemode`.
See [deployment.md](deployment.md#scriptsrouter-setupsh) for the script. The ACL and the
helper change on the router only when `router-setup.sh` runs again; `update.sh` warns when
either differs from the repo's.
