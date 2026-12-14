# Testing

## On a laptop (no hardware)

```sh
python admin/tests/test_admin.py        # admin API against the mock router (also runs in CI)
docker compose -f compose.yaml -f compose.dev.yaml up -d --build
```

Then try the flow in a browser at `http://localhost:8080` (admin password: `dev`):
admin → Scan → `Harbor_Hotel_Guest` → Connect → landing page shows **Sign-in needed** →
Open the sign-in page → accept → **Online**.

## Against a real OpenWrt API (no Wi-Fi hardware)

OpenWrt's official root filesystem runs in Docker with the real ubus, rpcd and uhttpd. That
checks every router call the admin service makes, apart from anything touching real radios.
Use a throwaway container, never a router you depend on.

```sh
docker run -d --name owrt-test --network airplanemode openwrt/rootfs:x86-64-24.10.4 /sbin/init
docker exec owrt-test sh -c 'printf "testpw\ntestpw\n" | passwd root'
# give it two pretend radios and two hotspots:
docker exec -i owrt-test sh -c 'cat > /etc/config/wireless' <<'EOF'
config wifi-device 'radio0'
	option type 'mac80211'
	option band '2g'
	option channel '6'
config wifi-device 'radio1'
	option type 'mac80211'
	option band '5g'
	option channel '36'
config wifi-iface 'default_radio0'
	option device 'radio0'
	option network 'lan'
	option mode 'ap'
	option ssid 'FriendlyWrt-2G'
	option encryption 'psk2'
	option key 'password'
config wifi-iface 'default_radio1'
	option device 'radio1'
	option network 'lan'
	option mode 'ap'
	option ssid 'FriendlyWrt'
	option encryption 'sae-mixed'
	option key 'password'
EOF
# network/firewall changes go through the router helper (decision 0033), even as root:
sed -e s/@LAN_IP@/192.168.2.1/ -e s/@HTTP_PORT@/8080/ router/rpcd-airplanemode.sh | docker exec -i owrt-test \
  sh -c 'mkdir -p /usr/libexec/rpcd && cat > /usr/libexec/rpcd/airplanemode && chmod 755 /usr/libexec/rpcd/airplanemode && /etc/init.d/rpcd restart'
docker compose build admin
docker run --rm --network airplanemode -v "$PWD/admin:/app:ro" \
  -e ROUTER_URL=http://owrt-test/ubus -e ROUTER_PASSWORD=testpw \
  airplanemode-admin:local python tests/test_openwrt_live.py
```

To test the **restricted login** too, install it the way a real router would, then run the
same test as that user. It adds checks that out-of-scope calls are refused. The test expects
a fresh router, so start from a new container (`docker rm -f owrt-test`, then repeat the
`docker run`, `passwd` and wireless steps above) if you've already run it as root:

```sh
docker exec owrt-test mkdir -p /opt/airplanemode/scripts /opt/airplanemode/router
docker cp scripts/router-setup.sh owrt-test:/opt/airplanemode/scripts/
docker cp router/rpcd-acl-airplanemode.json owrt-test:/opt/airplanemode/router/
docker cp router/rpcd-airplanemode.sh owrt-test:/opt/airplanemode/router/
docker cp hardware/nanopi-r6s.env owrt-test:/opt/airplanemode/.env
docker exec owrt-test sh -c 'SKIP_WIREGUARD=1 sh /opt/airplanemode/scripts/router-setup.sh'
PW=$(docker exec owrt-test sh -c 'grep ^ROUTER_PASSWORD= /opt/airplanemode/.env | cut -d= -f2')
docker run --rm --network airplanemode -v "$PWD/admin:/app:ro" \
  -e ROUTER_URL=http://owrt-test/ubus -e ROUTER_USER=airplanemode -e "ROUTER_PASSWORD=$PW" \
  airplanemode-admin:local python tests/test_openwrt_live.py
docker rm -f owrt-test
```

Last run (2026-11-21, OpenWrt 24.10.4): all checks pass. That covers login and bad
passwords, joining an open network and a WPA2 network with MAC clone, the `wwan` interface
plus firewall zone, leaving, saving/adding/deleting hotspots, the lockout guard, and changes
being committed. Since decision 0010 it also covers the WireGuard interface, peer, zone and
forwarding, device pause rules, and the three extra read calls (DHCP leases, WireGuard status,
device counters), and checks 11 out-of-scope calls are refused. Since decision 0025 (run
2026-11-24) it also reads the hotspots' station lists (`iwinfo assoclist`). Since decision
0033 (run 2026-12-13, restricted login) every network/firewall change goes through the router
helper; it also checks the sign-in window (tunnel paused, web-only rules after the pause
rules, closing), that the helper refuses bad MACs, keys, addresses and hosts, and 15
out-of-scope calls including direct `uci` writes to `network` and `firewall`. `fw4 print` plus
`nft -c` accepted the ruleset with the VPN zone, a pause rule, the popup and an open window.
In an unprivileged container netifd itself hangs, so live link status and Wi-Fi reloads can't
be checked there.

## On the device: checklist

Things only real hardware can prove. Tick them off here as they're verified.

- [ ] `sh scripts/router-setup.sh` works on the real firmware. It needs `uhttpd` (for
      `uhttpd -m` and the `/ubus` endpoint): if this build serves LuCI with nginx instead,
      check where `/ubus` lives and how to hash the password.
- [ ] Both USB adapters appear as `radio0` / `radio1` in LuCI and in the admin panel.
- [ ] **Hotspot name** (decision 0028): on a fresh FriendlyWrt with both adapters in, the
      installer prints `airplane.mode-XXXXXX` with a password, and 10 seconds after it finishes
      both radios broadcast that name. An SSH session over the old hotspot lasted until the end.
      `XXXXXX` matches the end of `br-lan`'s MAC. A second run leaves the name alone, and the
      admin panel's *default name* button puts it back after a rename.
- [ ] The admin container can reach `ROUTER_URL` (the admin panel loads Wi-Fi settings).
- [ ] **Scan** lists nearby networks on each radio.
- [ ] **Connect** to an open network: `wwan` gets an address within ~20 s, and the landing
      page shows the right state.
- [ ] Saving Wi-Fi changes actually reloads the radios (`uci apply` triggers netifd). If
      not, add an explicit `network reload` to `_apply()` in `admin/router.py`.
- [ ] A real captive portal (hotel or café) is detected, **Open the sign-in page** loads it
      from a phone on the hotspot, and after signing in a second device is online without
      signing in.
- [ ] **Passthrough popup:** a phone that joins the hotspot *after* the box is on the hotel
      network shows the hotel's own "Sign in to network" popup, and the page loads (this is
      what DNS rebind protection used to break).
- [ ] The admin container's DNS (`dns: LAN_IP`) works: `/api/status` says *captive*, not
      *offline*, at a hotel before signing in.
- [ ] **Offline popup:** with no uplink, after ~1 minute an iPhone and an Android phone
      joining the hotspot show the AirplaneMode page as a sign-in screen; it stops as soon
      as Ethernet or Wi-Fi comes back. Check `fw4 print` contains `jump dstnat_lan` for the
      LAN interface (an unprivileged container can't show that).
- [ ] **Known networks** (decision 0029): at a hotel, airport or on a train from the list, the
      scan labels the network and *Join* works in one tap. Note every listed name that's wrong or
      missing and fix `admin/known_networks.json`. With the entry ticked and nothing saved in
      range, the box joins it by itself within a minute and the landing page asks for the sign-in.
- [ ] **Auto-join:** move between two saved networks (or switch one off): the box joins the
      one in range within ~1 minute, and skips one whose password changed.
- [ ] **Ethernet first:** with Wi-Fi up, plug a cable into WAN. The landing page says *Online
      via Ethernet* and traffic leaves via the cable (`ip route` shows metric 10 before 20).
- [ ] MAC clone: a network that only lets one signed-in phone through works after cloning
      that phone's MAC.
- [ ] Changing the hotspot you're connected to: devices drop, reconnect with the new
      settings, and the change survives a reboot.
- [ ] **Port 8080 is not reachable from the upstream side** (from another device on the
      hotel network, `http://<box-upstream-ip>:8080` must fail).
- [ ] **Home VPN:** paste a real WireGuard config; the handshake shows in the admin panel
      within ~10 s, a phone on the hotspot shows the home IP (e.g. on an IP-lookup site),
      and turning the VPN off goes back to the hotel's IP. With the tunnel's far end
      unreachable, nothing leaks (traffic stops). Check DNS (does dnsmasq still ask the
      hotel's resolver?) and whether the box's own Docker traffic goes through the tunnel.
- [ ] **VPN behind a sign-in page** (decision 0033): with the VPN on, join a hotel network
      with a sign-in page. Within about a minute the landing page shows *Sign-in needed* with
      "the home VPN is paused"; the hotel's page opens; ping or a non-web app from a phone
      gets nothing meanwhile. After signing in, the VPN is back within seconds (admin panel:
      handshake; IP-lookup site: home IP). Note how long netifd takes to bring `amvpn` down and up.
      With *Pause it for hotel sign-in pages* off, nothing goes out until the VPN is turned off.
- [ ] **Router helper:** `ubus -v list airplanemode` shows its seven methods after
      `router-setup.sh` (on FriendlyWrt and on GL.iNet's firmware); joining a network,
      pausing a device and the offline popup all still work.
- [ ] **Devices:** the admin panel lists phones on the hotspot with names, and marks
      *this device*. Pausing one stops its internet but `http://airplane.mode:8080` still
      works on it; resuming brings it back. Also with the VPN on.
- [ ] **Who's who:** pick a name on an iPhone in Safari; the same phone's captive-portal
      popup and a second browser show the same name (found by MAC through the DHCP lease), and
      the admin panel's device list shows it. Note whether iOS/Android rotate the hotspot's
      private MAC over a few days (the cookie keeps the name in that browser if they do).
- [ ] **Lost & found:** re-run `scripts/router-setup.sh` (new `iwinfo assoclist` permission). A
      phone on the hotspot shows *here since*; switch its Wi-Fi off and within a minute it moves
      to *Lost & found* with the right *last seen* time. Check `iwinfo` reports the hotspot
      interfaces as mode *Master* on FriendlyWrt, and whether a locked phone stays listed as here.
- [ ] **TV Board:** `/tv/screen` on a real TV (a laptop over HDMI, and a smart TV's own browser
      if it has one): readable from across the room, nothing cut off by overscan, the slideshow
      smooth, the screen doesn't sleep. Two named phones show under *Home*; one leaving the
      hotspot drops off within a minute; unticking *Show me on the TV* hides it.
- [ ] **TV mode (HDMI kiosk):** `ls /dev/dri` and `ls /sys/class/drm` on FriendlyWrt (a `card*`,
      a `renderD*` and `card*-HDMI-A-1`?). With `hdmi` in `COMPOSE_PROFILES`, plug in a TV: within
      ~10 s it shows TV Board full screen at 1080p, nothing cut off by overscan, the clock in
      the phones' time zone and the box's address in the hint. Unplug: `docker compose logs kiosk`
      says *stopping*. The admin panel's *TV on the HDMI port* card shows the state and its switch
      works. Note whether Chromium uses the GPU (`chrome://gpu` is blocked: check CPU in `top`
      while the slideshow runs) and the kiosk's memory (`docker stats`). Also a 4K TV.
- [ ] **Films on the TV (decision 0032):** from Cinema on a phone, *On the TV* starts the film on
      the TV within a few seconds, with sound over HDMI (if not, set `KIOSK_AUDIO_DEVICE`, see
      `hardware/nanopi-r6s.env`). The *Now on the TV* bar on a second phone pauses, seeks, changes
      the sound/subtitle track and stops it; the board is back after *Stop*. Note CPU (`top`: mpv)
      and the kiosk's memory for a 1080p H.264 and a 1080p HEVC file, and whether mpv's log shows
      a hardware decoder. **Jellyfin:** sign in from the admin panel with the home VPN on; the
      official Jellyfin app on a phone lists *AirplaneMode TV* under "Play on"; a film plays,
      the app's remote works, and the app shows the position. Try a 4K film (should transcode).
- [ ] **More for the TV (decision 0036):** switching between TV Board, Party Quiz's board (from
      the quiz lobby or TV Board's *On the TV*) and back is instant, with no black screen, and a
      film keeps playing through it. Photos from Drop (*On the TV*, *Slideshow on the TV*) fill
      the screen and step on; the remote bar on a second phone follows. Music shows the
      now-playing bar. Quiet hours: the screen goes dark 10 min after the last thing on it, and a
      film sent from a phone wakes it. **HDMI-CEC:** does FriendlyWrt have `/dev/cec0`
      (`ls /dev/cec*`)? After `update.sh`, `docker compose logs kiosk` says *listening to the TV's
      remote*; the TV's OK pauses a film, left/right skip, back stops; the TV turns on when a
      film starts and goes to standby at the start of quiet hours. If `cec-ctl --monitor` is
      refused (it may need `CAP_NET_ADMIN`), note it here: the rest works without CEC.
- [ ] **First aid:** on the R6S, WikiMed downloads during `update.sh` and First aid's memory stays
      under its limit while reading articles. Online through a hotel or phone hotspot, `GET /api/where`
      gives the right country within a minute; behind a sign-in page it stays empty, then fills in
      after signing in; with the home VPN on it doesn't change. Abroad with real phones: the page
      shows the country you're in from the phone's time zone; the call buttons open the dialler.
- [ ] **Sync Watch:** four to six phones in one Cinema watch party on the same film over the
      hotspot. They stay within about a tenth of a second (listen with earbuds side by side);
      pause and skip from any phone; up next moves everyone. Note whether the R6S keeps every
      stream smooth (Caddy sends the bytes since decision 0024; `top` shows caddy, not Drop's
      python, busy), and what happens on iOS when the first play needs a tap.
- [ ] **Data use:** downloading a known-size file on a phone shows up in the panel within a
      minute, under the right network name.
- [ ] **Doom:** on an Android phone and an iPhone (home-screen web app), Layover starts, the
      touch controls feel right (move, turn, fire, use, menus, saving), sound and music play
      after the first tap, and a save survives closing the tab. Note the frame rate on a
      mid-range phone at "Balanced". A `.wad` uploaded to Drop shows **Play in Doom**.
- [ ] **Gate Change and Passport:** three phones at one table plus a bot. Moves show up on the
      other phones within a second or two, a locked phone rejoins its seat, and a phone that leaves is
      played by a bot until it comes back. Card fan and market are comfortable to use by touch.
- [ ] **Wayfarer:** a round on a phone, the daily flight matches on two phones, and a score
      survives `docker compose restart wayfarer`. *Read it in the Travel Guide* opens the article.
- [ ] **The Couch:** replies stream with the R6S model (note seconds to first word), the
      offline mind takes over while the guide's "ask" keeps the model busy, and a crisis
      message shows the resources card.
- [ ] The model's speed on the R6S (tokens/s, Gemma 4 E2B) and its memory under `LLM_MEM=3500m`,
      including the first answers after a reboot (the 3.1 GB file is read from eMMC as needed).
      Record the numbers in a new decision (see 0018, 0024):
  - `grep "CPU part" /proc/cpuinfo`: cores 4-7 should be `0xd0b` (A76); fix `LLM_CPUS` if not.
  - Tokens/s with `LLM_CPUS=4-7` against an empty `LLM_CPUS` (all eight cores).
  - Google's QAT Q4_0 build (`LLM_MODEL=google/gemma-4-E2B-it-qat-q4_0-gguf`): speed, and
    the three model apps' evals (decision 0020).
  - Seconds to the first word of each model app's first answer (its prompt read once) and of
    its second (from the prompt cache). If the first is long, try a bigger `LLM_CACHE_RAM`
    and a warm-up of each app's prompt.
- [ ] Temperature and power draw with both adapters and the model busy.
