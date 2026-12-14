#!/bin/sh
# AirplaneMode router helper: an rpcd plugin, ubus object "airplanemode" (decision 0033).
#
# The admin service's restricted login may not write the router's `network` and `firewall`
# configs directly (uci access lists work per config, not per section). Everything it needs
# to change there goes through the methods below instead. Each method touches only the
# sections AirplaneMode owns, with fixed option names, and checks every value it is given.
# Runs as root (rpcd runs plugins as root). Installed by scripts/router-setup.sh as
# /usr/libexec/rpcd/airplanemode, with LAN_IP and HTTP_PORT filled in from .env.
#
#   uplink       {}                         the `wwan` interface (dhcp, metric 20) in the wan zone
#   portal       {on}                       the offline popup's DNAT rule
#   vpn_set      {private_key, addresses, dns, mtu, public_key, preshared_key,
#                 endpoint_host, endpoint_port, allowed_ips, keepalive, enabled}
#   vpn_enabled  {enabled}
#   vpn_remove   {}
#   pause        {macs}                     the paused devices, all of them
#   signin       {on}                       the sign-in window: tunnel paused, web only
#
# Every call answers {"changed": true|false} or {"error": "..."}.

. /usr/share/libubox/jshn.sh

LAN_IP='@LAN_IP@'
HTTP_PORT='@HTTP_PORT@'

SAVE=/tmp/.uci-airplanemode
UCI="uci -q -t $SAVE"

WWAN=wwan
WWAN_METRIC=20
PORTAL_RULE=airplanemode_portal
PORTAL_IP=10.255.255.1
VPN_NET=amvpn
VPN_PEER=airplanemode_vpn_peer
VPN_ZONE=airplanemode_vpn
VPN_ZONE_NAME=vpn
VPN_FWD=airplanemode_vpn_fwd
VPN_METRIC=5
SIGNIN_FLAG=airplanemode_signin
SIGNIN_WEB=airplanemode_signin_web
SIGNIN_BLOCK=airplanemode_signin_block
BLOCK_PREFIX=airplanemode_block_

CHANGED=0

# ---------- answers ----------
fail() {
	json_init
	json_add_string error "$1"
	json_dump
	rm -rf "$SAVE"
	exit 0
}

finish() {
	if [ "$CHANGED" = 1 ]; then
		$UCI commit network
		$UCI commit firewall
		# like "uci apply": reload whatever's config changed, without waiting for it
		# (netifd can take a while; the admin service reads the state back later)
		( /sbin/reload_config ) </dev/null >/dev/null 2>&1 &
	fi
	rm -rf "$SAVE"
	json_init
	json_add_boolean changed "$CHANGED"
	json_dump
}

# ---------- checks ----------
matches() { printf '%s' "$1" | grep -Eq "$2"; }
is_key() { matches "$1" '^[A-Za-z0-9+/]{43}=$'; }
is_mac() { matches "$1" '^[0-9a-f]{2}(:[0-9a-f]{2}){5}$'; }
is_num() { matches "$1" '^[0-9]{1,5}$' && [ "$1" -ge "$2" ] && [ "$1" -le "$3" ]; }
is_ip() { matches "$1" '^[0-9]{1,3}(\.[0-9]{1,3}){3}$' || matches "$1" '^[0-9a-fA-F:]{2,39}$'; }
is_cidr() {
	case "$1" in
	*/*) is_ip "${1%/*}" && is_num "${1##*/}" 0 128 ;;
	*) is_ip "$1" ;;
	esac
}
is_host() { matches "$1" '^[A-Za-z0-9.:-]{1,253}$'; }

# ---------- uci helpers (only ever called with fixed config, section and option names) ----------
# section CONFIG NAME TYPE: make sure the named section exists with this type
section() {
	t=$($UCI get "$1.$2")
	[ "$t" = "$3" ] && return
	[ -n "$t" ] && $UCI delete "$1.$2"
	$UCI set "$1.$2=$3"
	CHANGED=1
}
opt() {  # opt CONFIG SECTION OPTION VALUE
	[ "$($UCI get "$1.$2.$3")" = "$4" ] && return
	$UCI set "$1.$2.$3=$4"
	CHANGED=1
}
list() {  # list CONFIG SECTION OPTION VALUE... (replaces the whole list)
	c=$1 s=$2 o=$3
	shift 3
	[ "$($UCI get "$c.$s.$o")" = "$*" ] && return
	$UCI delete "$c.$s.$o"
	for v in "$@"; do $UCI add_list "$c.$s.$o=$v"; done
	CHANGED=1
}
unset_opt() {  # unset_opt CONFIG SECTION OPTION
	$UCI get "$1.$2.$3" >/dev/null || return 0
	$UCI delete "$1.$2.$3"
	CHANGED=1
}
drop() {  # drop CONFIG SECTION...
	c=$1
	shift
	for s in "$@"; do
		$UCI get "$c.$s" >/dev/null || continue
		$UCI delete "$c.$s"
		CHANGED=1
	done
}
has() { $UCI get "$1.$2" >/dev/null; }

# a firewall rule with exactly these options
rule() {  # rule NAME TYPE key=value...
	n=$1 t=$2
	shift 2
	section firewall "$n" "$t"
	for kv in "$@"; do opt firewall "$n" "${kv%%=*}" "${kv#*=}"; done
}

signin_rules() {
	rule "$SIGNIN_WEB" rule "name=AirplaneMode sign-in page: web only" src=lan dest=wan proto=tcp \
		"dest_port=80 443" target=ACCEPT
	rule "$SIGNIN_BLOCK" rule "name=AirplaneMode sign-in page: nothing else" src=lan dest=wan proto=all \
		target=REJECT
}

wan_zone() {  # the firewall section of the zone named "wan"
	i=0
	while z=$($UCI get "firewall.@zone[$i].name"); do
		[ "$z" = wan ] && { echo "@zone[$i]"; return; }
		i=$((i + 1))
	done
}

# the pause rules for these MACs (and the VPN zone's too, if it exists); nothing else
pause_rules() {  # pause_rules MAC...
	want=""
	vpn=0
	has firewall "$VPN_ZONE" && vpn=1
	for mac in "$@"; do
		id=$(echo "$mac" | tr -d :)
		want="$want ${BLOCK_PREFIX}$id"
		[ "$vpn" = 1 ] && want="$want ${BLOCK_PREFIX}${id}_vpn"
	done
	for s in $($UCI show firewall | sed -n "s/^firewall\.\(${BLOCK_PREFIX}[a-z0-9_]*\)=rule$/\1/p"); do
		case " $want " in *" $s "*) ;; *) drop firewall "$s" ;; esac
	done
	added=0
	for mac in "$@"; do
		id=$(echo "$mac" | tr -d :)
		for zone in wan $([ "$vpn" = 1 ] && echo "$VPN_ZONE_NAME"); do
			n="${BLOCK_PREFIX}$id"
			[ "$zone" = wan ] || n="${n}_$zone"
			has firewall "$n" || added=1
			rule "$n" rule "name=AirplaneMode pause $mac" src=lan "dest=$zone" "src_mac=$mac" proto=all target=REJECT
		done
	done
	# fw4 checks rules in config order: a pause rule must come before the sign-in window's
	# "web may pass", so a new one moves those two to the end
	if [ "$added" = 1 ] && has firewall "$SIGNIN_WEB"; then
		drop firewall "$SIGNIN_WEB" "$SIGNIN_BLOCK"
		signin_rules
	fi
}

current_pauses() {
	$UCI show firewall | sed -n "s/^firewall\.${BLOCK_PREFIX}[0-9a-f]*\.src_mac='\(.*\)'$/\1/p" | sort -u
}

bool() {  # bool NAME: the boolean argument NAME as 1 or 0
	json_get_var v "$1"
	[ "$v" = 1 ] && echo 1 || echo 0
}

array() {  # array NAME: the string array argument NAME, one item per line
	json_select "$1" 2>/dev/null || return 0
	json_get_keys keys
	for k in $keys; do
		json_get_var v "$k"
		echo "$v"
	done
	json_select ..
}

# ---------- methods ----------
m_uplink() {
	section network "$WWAN" interface
	opt network "$WWAN" proto dhcp
	opt network "$WWAN" metric "$WWAN_METRIC"
	z=$(wan_zone)
	[ -n "$z" ] || fail "The router has no firewall zone named wan."
	nets=$($UCI get "firewall.$z.network")
	case " $nets " in
	*" $WWAN "*) ;;
	*) $UCI add_list "firewall.$z.network=$WWAN"; CHANGED=1 ;;
	esac
}

m_portal() {
	on=$(bool on)
	if [ "$on" = 0 ] && ! has firewall "$PORTAL_RULE"; then return; fi
	# Phones check for sign-in pages over plain HTTP (port 80). The port match also gives
	# fw4 the TCP match nftables needs before it can DNAT to a port.
	rule "$PORTAL_RULE" redirect "name=AirplaneMode offline popup" src=lan proto=tcp "src_dip=$PORTAL_IP" \
		src_dport=80 "dest_ip=$LAN_IP" "dest_port=$HTTP_PORT" target=DNAT "enabled=$on"
}

m_vpn_set() {
	json_get_vars private_key public_key preshared_key endpoint_host endpoint_port keepalive mtu
	enabled=$(bool enabled)
	is_key "$private_key" || fail "Bad private key."
	is_key "$public_key" || fail "Bad public key."
	[ -z "$preshared_key" ] || is_key "$preshared_key" || fail "Bad preshared key."
	is_host "$endpoint_host" || fail "Bad endpoint host."
	is_num "$endpoint_port" 1 65535 || fail "Bad endpoint port."
	is_num "${keepalive:-0}" 0 65535 || fail "Bad keepalive."
	[ -z "$mtu" ] || [ "$mtu" = 0 ] || is_num "$mtu" 1280 9000 || fail "Bad MTU."
	addresses=$(array addresses)
	dns=$(array dns)
	allowed=$(array allowed_ips)
	[ -n "$addresses" ] && [ -n "$allowed" ] || fail "Addresses and allowed IPs are needed."
	for a in $addresses $allowed; do is_cidr "$a" || fail "Bad address: $a"; done
	for a in $dns; do is_ip "$a" || fail "Bad DNS server: $a"; done

	section network "$VPN_NET" interface
	opt network "$VPN_NET" proto wireguard
	opt network "$VPN_NET" private_key "$private_key"
	# shellcheck disable=SC2086
	list network "$VPN_NET" addresses $addresses
	opt network "$VPN_NET" metric "$VPN_METRIC"
	opt network "$VPN_NET" disabled "$([ "$enabled" = 1 ] && echo 0 || echo 1)"
	unset_opt network "$VPN_NET" "$SIGNIN_FLAG"
	# shellcheck disable=SC2086
	if [ -n "$dns" ]; then list network "$VPN_NET" dns $dns; else unset_opt network "$VPN_NET" dns; fi
	if [ -n "$mtu" ] && [ "$mtu" != 0 ]; then opt network "$VPN_NET" mtu "$mtu"; else unset_opt network "$VPN_NET" mtu; fi

	section network "$VPN_PEER" "wireguard_$VPN_NET"
	opt network "$VPN_PEER" description "AirplaneMode home VPN"
	opt network "$VPN_PEER" public_key "$public_key"
	opt network "$VPN_PEER" endpoint_host "$endpoint_host"
	opt network "$VPN_PEER" endpoint_port "$endpoint_port"
	# shellcheck disable=SC2086
	list network "$VPN_PEER" allowed_ips $allowed
	opt network "$VPN_PEER" route_allowed_ips 1
	opt network "$VPN_PEER" persistent_keepalive "${keepalive:-0}"
	if [ -n "$preshared_key" ]; then opt network "$VPN_PEER" preshared_key "$preshared_key"
	else unset_opt network "$VPN_PEER" preshared_key; fi

	section firewall "$VPN_ZONE" zone
	opt firewall "$VPN_ZONE" name "$VPN_ZONE_NAME"
	list firewall "$VPN_ZONE" network "$VPN_NET"
	opt firewall "$VPN_ZONE" input REJECT
	opt firewall "$VPN_ZONE" output ACCEPT
	opt firewall "$VPN_ZONE" forward REJECT
	opt firewall "$VPN_ZONE" masq 1
	opt firewall "$VPN_ZONE" mtu_fix 1
	rule "$VPN_FWD" forwarding src=lan "dest=$VPN_ZONE_NAME"
	drop firewall "$SIGNIN_WEB" "$SIGNIN_BLOCK"
	# shellcheck disable=SC2046
	pause_rules $(current_pauses)
}

m_vpn_enabled() {
	has network "$VPN_NET" || fail "No home VPN is set up yet."
	opt network "$VPN_NET" disabled "$([ "$(bool enabled)" = 1 ] && echo 0 || echo 1)"
	unset_opt network "$VPN_NET" "$SIGNIN_FLAG"
	drop firewall "$SIGNIN_WEB" "$SIGNIN_BLOCK"
}

m_vpn_remove() {
	pauses=$(current_pauses)
	drop network "$VPN_PEER" "$VPN_NET"
	# rules must never point at a zone that doesn't exist (fw4 refuses the whole ruleset)
	drop firewall "$VPN_FWD" "$VPN_ZONE" "$SIGNIN_WEB" "$SIGNIN_BLOCK"
	# shellcheck disable=SC2086
	pause_rules $pauses
}

m_pause() {
	macs=$(array macs)
	for m in $macs; do is_mac "$m" || fail "Bad MAC address: $m"; done
	[ "$(echo "$macs" | grep -c .)" -le 256 ] || fail "Too many paused devices."
	# shellcheck disable=SC2086
	pause_rules $macs
}

m_signin() {
	if [ "$(bool on)" = 1 ]; then
		has network "$VPN_NET" || return 0
		# only a tunnel that's on (or already paused by a window) can be paused
		if [ "$($UCI get "network.$VPN_NET.disabled")" = 1 ] && \
			[ "$($UCI get "network.$VPN_NET.$SIGNIN_FLAG")" != 1 ]; then
			return 0
		fi
		opt network "$VPN_NET" disabled 1
		opt network "$VPN_NET" "$SIGNIN_FLAG" 1
		signin_rules
	else
		if [ "$($UCI get "network.$VPN_NET.$SIGNIN_FLAG")" = 1 ]; then
			opt network "$VPN_NET" disabled 0
			unset_opt network "$VPN_NET" "$SIGNIN_FLAG"
		fi
		drop firewall "$SIGNIN_WEB" "$SIGNIN_BLOCK"
	fi
}

case "$1" in
list)
	cat <<'EOF'
{"uplink":{},"portal":{"on":true},"vpn_set":{"private_key":"str","addresses":[],"dns":[],"mtu":0,"public_key":"str","preshared_key":"str","endpoint_host":"str","endpoint_port":0,"allowed_ips":[],"keepalive":0,"enabled":true},"vpn_enabled":{"enabled":true},"vpn_remove":{},"pause":{"macs":[]},"signin":{"on":true}}
EOF
	;;
call)
	case "$LAN_IP$HTTP_PORT" in *@*) fail "The helper wasn't installed by scripts/router-setup.sh." ;; esac
	rm -rf "$SAVE"
	mkdir -p "$SAVE"
	json_load "$(cat)" 2>/dev/null || json_init
	case "$2" in
	uplink | portal | vpn_set | vpn_enabled | vpn_remove | pause | signin) "m_$2" ;;
	*) fail "Unknown method." ;;
	esac
	finish
	;;
esac
