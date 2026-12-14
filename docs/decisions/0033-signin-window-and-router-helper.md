# 0033. Sign-in window for the home VPN, and a router helper for network/firewall changes

Date: 2026-12-13 · Status: accepted · Builds on [0008](0008-least-privilege-router-login.md) and [0010](0010-home-vpn-devices-data-use.md)

## Context

Two follow-ups from earlier decisions:

1. **A full-tunnel VPN can't get past a hotel sign-in page** (0010, consequences). The page
   needs the hotel's network, the tunnel needs the page done first. The landing page told
   people to turn the VPN off in the admin panel, sign in, and turn it back on: a step the
   admin has to do, on every new hotel network.
2. **The restricted router login could still write all of `network` and `firewall`** (0008,
   consequences). rpcd access lists work per config, not per section, so a compromised admin
   service could open the router's firewall to the hotel network or reroute the LAN.

## Decision

### Sign-in window

The admin service watches for a full tunnel (AllowedIPs covers everything) that's on but
stuck on an uplink:
- either the probe sees a sign-in page,
- or the probe gets nowhere and there's been no WireGuard handshake in the last 3 minutes.

After 2 such supervisor ticks (about a minute), it **opens a sign-in window**:

- The tunnel interface `amvpn` is disabled and marked `airplanemode_signin '1'`. The mark
  sits on the router, so an admin service restart doesn't lose it. The admin's own on/off
  choice is unchanged: the API reports the VPN as on, with `signin: true`.
- Two firewall rules from the hotspot to `wan`:
  - `airplanemode_signin_web` lets TCP 80 and 443 through;
  - `airplanemode_signin_block` refuses everything else.

  Pause rules come before both, so a paused device stays paused.
- The landing page shows the usual "Sign-in needed" card and explains that the VPN is paused.

The window closes and the tunnel comes back:

| When | Then |
|---|---|
| the probe gets through | the landing page's own probe closes it at once; otherwise the next tick does |
| the uplink goes away | closes |
| 15 minutes pass | closes |
| 2 minutes pass and no sign-in page was ever seen (the tunnel failed for another reason) | closes, and that network isn't tried again for 10 minutes |

The admin panel has a switch, *Pause it for hotel sign-in pages*, on by default. Turned
off, the tunnel is a strict kill switch again. A split tunnel (only some addresses) is never
touched: the sign-in page already goes around it.

### Router helper

The login's uci write access to `network` and `firewall` is removed. Changes there go
through `router/rpcd-airplanemode.sh`. It's an rpcd plugin, so it runs as root on the router,
and it's installed as `/usr/libexec/rpcd/airplanemode` by `router-setup.sh`, which fills in
`LAN_IP` and `HTTP_PORT`. Its seven methods each do one job:

| Method | What it may change |
|---|---|
| `uplink` | interface `wwan` (dhcp, metric 20) and `wwan` in the `wan` zone's network list |
| `portal {on}` | redirect `airplanemode_portal` (the offline popup's fixed DNAT to `LAN_IP:HTTP_PORT`) |
| `vpn_set {...}` | `amvpn`, `airplanemode_vpn_peer`, zone `airplanemode_vpn`, forwarding `airplanemode_vpn_fwd` |
| `vpn_enabled {enabled}` | `amvpn.disabled` |
| `vpn_remove` | removes the above, and every rule that points at the VPN zone |
| `pause {macs}` | `airplanemode_block_<mac>[_vpn]` REJECT rules, nothing else |
| `signin {on}` | the window above |

- **What it checks:**
  - Section and option names are fixed in the script.
  - Values are checked: MACs, base64 keys, addresses, host names and ports.
  - Anything else gets `{"error": ...}` and changes nothing.
- **How it saves:**
  - It stages in a private uci save directory, so changes someone else has left staged
    (LuCI, `/tmp/.uci`) aren't committed by accident.
  - It commits, then runs `reload_config` in the background, the same steps `uci apply` takes.
- **What the login keeps:** uci write access to `wireless` and `dhcp` only (hotspots, the
  upstream connection, the offline popup's DNS entry), plus read access as before.
- **When the setup is old:** `update.sh` warns when the repo's access list or helper differs
  from the router's (re-run `router-setup.sh`). The admin service says the same when the
  helper is missing.

## Alternatives considered

- **Bypassing the tunnel only for the sign-in page's address.** The page's address isn't
  known ahead of time. Hotels redirect any request, often through several hosts and a CDN,
  and the phone needs DNS for all of them. A short web-only window is what can actually work.
- **Bypassing it only for the device that's signing in** (policy routing by source address).
  That would need `ip rule` plus a second routing table for the uplink: more network state
  on the router, and harder to undo cleanly. The hotel lets the box in by the box's MAC, so
  one device signing in is enough anyway, and with web only for a few minutes there's little
  to gain.
- **Leaving it manual.** It's safe, but it fails exactly when it matters most: a phone with
  no admin password in a hotel lobby.
- **A ucode rpcd plugin** instead of shell. ucode plugins arrived with OpenWrt 22.03, and
  GL.iNet's firmware is older. Shell with `jshn` works on every OpenWrt.

## Consequences

- **While a window is open, web traffic from the hotspot goes out unencrypted around the
  VPN.** That's at most 15 minutes, and usually only until someone signs in. Behind a sign-in
  page the hotel intercepts it anyway. The admin can turn the window off.
- **DNS during the window comes from the hotel.** When `amvpn` is down, its `DNS =` line
  goes with it.
- A compromised admin service can still point the VPN at an endpoint of its choice, pause
  devices, or open a window. It can't touch other interfaces, zones or rules, or open ports
  from `wan`.
- Two places know the section names: `admin/router.py` and the helper. Keep them in step.
  The live test checks both.
- **Verified:**
  - On OpenWrt 24.10.4 in Docker, as the restricted login: every admin feature through the
    helper; the window's rules and their order behind pause rules; bad input refused; direct
    `uci set`/`add`/`delete` on `network` and `firewall` refused.
  - `fw4 print` plus `nft -c` accepts the ruleset with the VPN zone, a pause rule, the popup
    and an open window together.
  - The mock dev stack ran a full hotel sign-in with the VPN on.
- **Not yet on hardware:**
  - whether the tunnel really comes back after the window;
  - how long netifd takes to reload;
  - how real hotel pages behave in the window;
  - whether FriendlyWrt's and GL.iNet's rpcd pick up the plugin.

  See the checklist in [docs/testing.md](../testing.md).
