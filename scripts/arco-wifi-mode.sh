#!/bin/bash
# arco-wifi-mode.sh — who does the Wi-Fi handshake: the Wi-Fi service or the chip. With a way back.
#
# WHY. The printer's Wi-Fi chip can do the WPA2 key exchange with the router by itself, and the driver uses
# that as soon as the chip's firmware offers it. On one network that mixes WPA2 and WPA3 a printer did not get
# online that way (2026-12-28). With `feature_disable=0x2000` the driver leaves the exchange to wpa_supplicant,
# the way most Linux computers do it. That is the kit's setting since 1.2.13.
#
# THE WAY BACK. No setting is right for every router, and a printer that falls off the network after an update
# cannot be helped over the network. So the setting is checked at every boot, and the other way is kept only
# after it has really connected:
#   * connected (joined AND an address)            -> nothing to do
#   * the network is not in range                  -> nothing to do, the setting is not the cause
#   * in range, but no connection                  -> try the other way; connected: keep it for good,
#                                                     not connected either: back to the setting as it was
# It works in both directions, so a printer that went back to the chip finds its way to the service as well.
#
#   arco-wifi-mode status    prints "service" or "chip": what is running now (needs no root)
#   arco-wifi-mode other     switch to the other way, until the next restart
#   arco-wifi-mode keep      keep what is running now, also after a restart
#   arco-wifi-mode back      back to the stored setting
#   arco-wifi-mode service   \ set by hand: stored, and switched to at once
#   arco-wifi-mode chip      /
#   arco-wifi-mode boot      the check described above (arco-wifi-mode.service)
#
# Switching reloads the Wi-Fi driver: the Wi-Fi is gone for about ten seconds. Never during a print, never in
# the privacy mode and never while the phone setup portal uses the Wi-Fi.
#
# Exit codes: 0 done, 1 failed, 2 wrong arguments, 3 refused for now (print, privacy mode, portal, other run).
#
# Installed by optimize-boot.sh as a root-owned copy (/usr/local/sbin/arco-wifi-mode) with a sudoers rule for
# status, other, keep and back: the display uses them when joining a network fails (arcoscreen/ownwifi.py). It
# reads no environment variables and takes no other arguments; the paths are fixed and PATH is set here.
#
# Copyright (C) 2027  Arco Unbound contributors — AGPL-3.0, see LICENSE.
set -u
set -o pipefail
umask 022
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH
IFS=$' \t\n'

IFACE=wlan0
CONF=/etc/modprobe.d/arco-wifi.conf
WPA_CONF=/etc/wpa_supplicant/wpa_supplicant-wlan0.conf
UNIT=wpa_supplicant@wlan0.service
SYS_NET=/sys/class/net
PRIVACY_STATE=/var/lib/arco-unbound/privacy
LOG=/var/lib/arco-unbound/wifi-mode.log
LOCK=/run/arco-wifi-mode.lock
PORTAL_RUN_PARENT=/run
MOONRAKER=http://127.0.0.1:7125
BITS=0x2000                 # brcmfmac: the firmware's own supplicant (the WPA2 key exchange in the chip)
# seconds
JOIN_WAIT=45                # from the first sign of the router answering to an address
RANGE_WAIT=300              # for the network to appear at all (a router that starts together with the printer)
TRIAL_WAIT=60               # for the other way to connect
DEV_WAIT=20                 # for wlan0 to come back after the driver was loaded

usage(){ echo "usage: arco-wifi-mode status|other|keep|back|service|chip|boot" >&2; exit 2; }
[ "$#" -eq 1 ] || usage
CMD="$1"
case "$CMD" in status|other|keep|back|service|chip|boot) ;; *) usage ;; esac

# What the driver does now: with the exchange in the chip it announces this ability.
running(){
  local phy
  phy=$(iw phy 2>/dev/null) || return 1
  [ -n "$phy" ] || return 1
  case "$phy" in *4WAY_HANDSHAKE_STA_PSK*) echo chip ;; *) echo service ;; esac
}
stored(){
  if grep -Eqs "^[[:space:]]*options[[:space:]]+brcmfmac[[:space:]]+feature_disable=${BITS}[[:space:]]*\$" "$CONF"; then
    echo service
  else
    echo chip
  fi
}
opposite(){ [ "$1" = chip ] && echo service || echo chip; }

if [ "$CMD" = status ]; then running || { echo unknown; exit 1; }; exit 0; fi

[ "$(id -u)" = 0 ] || { echo "arco-wifi-mode: must run as root" >&2; exit 1; }

say(){
  echo "arco-wifi-mode: $*"
  { printf '%s  %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> "$LOG"; } 2>/dev/null || true
}
trim_log(){
  [ -f "$LOG" ] || return 0
  [ "$(wc -l < "$LOG" 2>/dev/null || echo 0)" -gt 400 ] || return 0
  tail -n 200 "$LOG" > "$LOG.new" 2>/dev/null && mv -f "$LOG.new" "$LOG"
}

store(){     # $1 = service|chip; written beside the file and renamed over it
  local t
  t=$(mktemp "$(dirname "$CONF")/.arco-wifi.XXXXXX") || return 1
  {
    echo "# Arco Unbound: who does the Wi-Fi handshake, the Wi-Fi service or the chip."
    echo "# Written by arco-wifi-mode; change it with: sudo arco-wifi-mode service   (or: chip)"
    if [ "$1" = service ]; then
      echo "options brcmfmac feature_disable=$BITS"
    else
      echo "# set to: chip (the driver's own default, no option)"
    fi
  } > "$t" && chmod 644 "$t" && mv -fT "$t" "$CONF" && sync && return 0
  rm -f "$t"; return 1
}

portal_running(){
  local d
  for d in "$PORTAL_RUN_PARENT"/arco-portal.*; do
    [ -d "$d" ] && [ ! -L "$d" ] && return 0
  done
  pgrep -x hostapd >/dev/null 2>&1
}
printing(){
  curl -fsS -m 4 "$MOONRAKER/printer/objects/query?print_stats" 2>/dev/null \
    | grep -Eq '"state": *"(printing|paused)"'
}
# Only this driver knows the setting, and only while wpa_supplicant@wlan0 is the one in charge of the Wi-Fi.
ours(){
  case "$(readlink "$SYS_NET/$IFACE/device/driver" 2>/dev/null)" in */brcmfmac) return 0 ;; esac
  return 1
}
refusal(){   # prints why the Wi-Fi must be left alone now; 1 = nothing speaks against it
  if [ -e "$PRIVACY_STATE" ]; then echo "the privacy mode is on"; return 0; fi
  if portal_running; then echo "the setup portal uses the Wi-Fi"; return 0; fi
  if printing; then echo "a print is running"; return 0; fi
  return 1
}

# Load the driver the given way and start the Wi-Fi service again. Signals are ignored meanwhile: stopped
# half-way (an SSH session over this very Wi-Fi breaks off here) the printer would stay without a driver.
switch_to(){
  local opt i=0 m rc=0
  trap '' HUP INT TERM PIPE
  if [ "$1" = service ]; then opt="feature_disable=$BITS"; else opt="feature_disable=0"; fi
  systemctl stop "$UNIT" 2>/dev/null
  for m in brcmfmac_wcc brcmfmac_cyw brcmfmac_bca; do modprobe -r "$m" 2>/dev/null; done
  if modprobe -r brcmfmac 2>/dev/null; then
    sleep 1
    # the option on this line comes after the one in the file, and the last one counts
    modprobe brcmfmac "$opt" 2>/dev/null || { rc=1; modprobe brcmfmac 2>/dev/null; }
    while [ ! -e "$SYS_NET/$IFACE" ] && [ "$i" -lt "$DEV_WAIT" ]; do i=$((i + 1)); sleep 1; done
    [ -e "$SYS_NET/$IFACE" ] || rc=1
  else
    modprobe brcmfmac 2>/dev/null        # not unloaded: make sure its helper modules are there again
    rc=1
  fi
  systemctl reset-failed "$UNIT" 2>/dev/null
  systemctl start "$UNIT" 2>/dev/null || rc=1
  trap - HUP INT TERM PIPE
  [ "$rc" = 0 ] && [ "$(running)" = "$1" ]
}

wpa_state(){ wpa_cli -i "$IFACE" status 2>/dev/null | sed -n 's/^wpa_state=//p'; }
has_address(){ ip -4 -o addr show dev "$IFACE" scope global 2>/dev/null | grep -q ' inet '; }

# Watch the Wi-Fi come up. $1 = how long to wait for the router to answer at all.
# 0 = joined and an address, 1 = the router answers but no connection, 2 = never in range,
# 3 = not our business any more (the service was stopped)
watch_join(){
  local i=0 seen=-1 st
  while :; do
    st=$(wpa_state)
    if [ "$st" = COMPLETED ] && has_address; then return 0; fi
    case "$st" in
      AUTHENTICATING|ASSOCIATING|ASSOCIATED|4WAY_HANDSHAKE|GROUP_HANDSHAKE|COMPLETED)
        [ "$seen" -ge 0 ] || seen=$i ;;
    esac
    systemctl is-active --quiet "$UNIT" 2>/dev/null || return 3
    if [ "$seen" -ge 0 ]; then
      [ $((i - seen)) -ge "$JOIN_WAIT" ] && return 1
    elif [ "$i" -ge "$1" ]; then
      return 2
    fi
    i=$((i + 2)); sleep 2
  done
}

# Somebody is choosing a network on the display right now: its page adds a network that is not in the file yet
# and switches the others off while it tries. It asks for the other way itself ("other").
being_edited(){
  local list n_list n_file
  list=$(wpa_cli -i "$IFACE" list_networks 2>/dev/null) || return 1
  n_list=$(printf '%s\n' "$list" | tail -n +2 | grep -c .)
  n_file=$(grep -Ec '^[[:space:]]*network[[:space:]]*=[[:space:]]*\{' "$WPA_CONF" 2>/dev/null)
  [ "$n_list" != "${n_file:-0}" ] && return 0
  case "$list" in *'[DISABLED]'*) return 0 ;; esac
  return 1
}

do_boot(){
  local now alt why rc
  trim_log
  [ -e "$PRIVACY_STATE" ] && { echo "arco-wifi-mode: privacy mode, nothing to check"; return 0; }
  ours || { echo "arco-wifi-mode: another Wi-Fi driver or none, nothing to check"; return 0; }
  grep -Eqs '^[[:space:]]*ssid=' "$WPA_CONF" || { echo "arco-wifi-mode: no Wi-Fi stored, nothing to check"; return 0; }
  now=$(running) || { say "cannot tell who does the handshake (iw gives no answer), nothing changed"; return 0; }
  watch_join "$RANGE_WAIT"; rc=$?
  case "$rc" in
    0) say "connected, handshake by: $now"; return 0 ;;
    2) say "the stored network is not in range, handshake by: $now, nothing changed"; return 0 ;;
    3) return 0 ;;
  esac
  being_edited && { say "a network is being chosen on the display, nothing changed"; return 0; }
  exec 9>"$LOCK" || return 1
  flock -n 9 || return 0
  why=$(refusal) && { say "no connection, but $why: nothing changed"; return 0; }
  alt=$(opposite "$now")
  say "the router answers, but there is no connection with the handshake by: $now. Trying: $alt"
  if switch_to "$alt"; then
    if watch_join "$TRIAL_WAIT"; then
      if store "$alt"; then say "connected with: $alt. Kept from now on"
      else say "connected with: $alt, but it could not be stored in $CONF"; return 1; fi
      return 0
    fi
    say "no connection with: $alt either, so the handshake is not the cause. Back to: $now"
  else
    say "switching to $alt did not work. Back to: $now"
  fi
  # the privacy mode or the portal may have taken the Wi-Fi meanwhile; the next start loads the stored way anyway
  if [ -e "$PRIVACY_STATE" ] || portal_running; then return 0; fi
  switch_to "$now" || { say "going back to $now did not work; a restart of the printer loads it"; return 1; }
}

if [ "$CMD" = boot ]; then do_boot; exit $?; fi

ours || { echo "arco-wifi-mode: this Wi-Fi does not run on the driver with this setting" >&2; exit 1; }
NOW=$(running) || { echo "arco-wifi-mode: cannot tell who does the handshake (iw gives no answer)" >&2; exit 1; }

if [ "$CMD" = keep ]; then
  [ "$(stored)" = "$NOW" ] && [ -e "$CONF" ] && exit 0
  store "$NOW" || { echo "arco-wifi-mode: cannot write $CONF" >&2; exit 1; }
  say "kept: $NOW"
  exit 0
fi

case "$CMD" in
  other) WANT=$(opposite "$NOW") ;;
  back)  WANT=$(stored) ;;
  *)     WANT="$CMD"
         store "$WANT" || { echo "arco-wifi-mode: cannot write $CONF" >&2; exit 1; }
         say "set by hand: $WANT" ;;
esac
[ "$WANT" = "$NOW" ] && exit 0
exec 9>"$LOCK" || exit 1
flock -w 5 9 || { echo "arco-wifi-mode: another switch is still running" >&2; exit 3; }
if WHY=$(refusal); then
  echo "arco-wifi-mode: not switched now: $WHY" >&2
  exit 3
fi
switch_to "$WANT" || { say "switching to $WANT did not work"; exit 1; }
say "switched to: $WANT"
exit 0
