#!/bin/bash
# apply-selfflash-seed.sh — headless onboarding for the eMMC self-flash path (additive; no effect on the
# normal external-flash path). If the install-unbound self-flash tool left its markers on the USB stick:
#   .arco-skip-portal  -> skip the WiFi captive portal this boot (stamp /run/arco-skip-portal)
#   .arco-wifi.conf    -> apply the captured/seeded WiFi (else leave empty for the display menu)
# (a .arco-consent left on a stick by older tools is simply removed with them; nothing reads it)
# and, as a user-writable RECOVERY path after a bad first boot:
#   wifi-seed.txt      -> plain SSID=/PSK=/COUNTRY= file, applied, then kept as .applied WITHOUT the password
#                         (not while .arco-seed-declined beside it holds its digest: declined at the installation)
# Markers are CONSUMED (one-shot) so a reused stick never re-triggers. No marker => no-op.
# Keyed ONLY off files the self-flash tool writes, so the external-flash user (who never creates them)
# is completely unaffected. Called by arco-firstrun before the portal stage. Runs as root.
# --wifi-seed-only: only a wifi-seed.txt, nothing else on the stick (arco-wifi-rearm.sh at every boot, for the
# USB rescue of a printer that already has a network stored; 2026-11-30).
# The printer's Wi-Fi config is replaced only by take_over_wpa (written, read back, renamed into place), and a
# stick source is consumed only after that worked. Exit non-zero when something could not be written.
set -uo pipefail
SEED_ONLY=0
[ "${1:-}" = --wifi-seed-only ] && SEED_ONLY=1
WPA="${WPA:-/etc/wpa_supplicant/wpa_supplicant-wlan0.conf}"
STAMP="${ARCO_SKIP_STAMP:-/run/arco-skip-portal}"
# While the display's privacy mode is on (scripts/arco-privacy.sh) no network comes up that the owner has not
# switched on. A seed is still written (and consumed), so the Wi-Fi is there once the privacy mode is
# switched off; only the start of wpa_supplicant is left out. ARCO_PRIVACY_STATE only exists for the tests.
PRIVACY_STATE="${ARCO_PRIVACY_STATE:-/var/lib/arco-unbound/privacy}"
start_wifi(){
  if [ -e "$PRIVACY_STATE" ]; then
    echo "[selfflash-seed] privacy mode is on ($PRIVACY_STATE) -- Wi-Fi written to $WPA but not started; it connects once the privacy mode is switched off"
    return 0
  fi
  systemctl reset-failed wpa_supplicant@wlan0 2>/dev/null; systemctl restart wpa_supplicant@wlan0 2>/dev/null || echo "[selfflash-seed] WARN: wpa_supplicant@wlan0 would not start — check: systemctl status wpa_supplicant@wlan0" >&2
  # At the very first start the Wi-Fi check (arco-wifi-mode.sh) has looked before this network was there and has
  # ended with "no Wi-Fi stored". Once more, now that there is one; while it still runs this does nothing.
  systemctl --no-block start arco-wifi-mode.service 2>/dev/null || true
}

SEED_WIFI_APPLIED=0                # set to 1 as soon as a Wi-Fi config has really been written
WIFI_WRITE_FAILED=0                # set to 1 when a usable Wi-Fi source could not be written (exit non-zero)

# The one way a stick source becomes the printer's Wi-Fi config (2026-11-30). It used to be `install` straight
# over the old file: a source the filter had emptied replaced a working config with one that names no network,
# and a write error left half a file or none. Now the old config stays until the new one is complete:
#   * no network block with an ssid= in it -> 2, "nothing usable from this source", nothing touched
#   * a new file beside the old one (same directory, so the rename is atomic), read back against the source,
#     synced, then renamed over it -> 0
#   * anything failing on the way -> 1, the temp file removed, the old config as it was
take_over_wpa(){   # $1 = finished config on the printer
  local src="$1" dir new
  grep -qE '^[[:space:]]*network[[:space:]]*=[[:space:]]*\{' "$src" 2>/dev/null \
    && grep -qE '^[[:space:]]*ssid[[:space:]]*=' "$src" 2>/dev/null || return 2
  dir=$(dirname "$WPA")
  mkdir -p "$dir" 2>/dev/null || return 1
  new=$(mktemp "$dir/.wpa-new.XXXXXX" 2>/dev/null) || return 1
  if cat "$src" > "$new" 2>/dev/null && chmod 600 "$new" 2>/dev/null && cmp -s "$src" "$new" \
     && sync "$new" 2>/dev/null && mv -f "$new" "$WPA" 2>/dev/null; then
    sync "$dir" 2>/dev/null || sync
    return 0
  fi
  rm -f "$new"
  return 1
}
# Which seeds have already been consumed — on the printer, deliberately not on the removable stick.
SEED_STAMP="${ARCO_SEED_STAMP:-/var/lib/arco-unbound/seed-applied}"
# Where the flasher's WiFi decision is kept once the printer is up. printer_data/logs so UNBOUND_SUPPORT
# picks it up with everything else a bug report needs.
WIFI_DECISION_DST="${ARCO_WIFI_DECISION_DST:-/home/mks/printer_data/logs/arco-wifi-seed.log}"

# The rule everything else follows: what the user typed into the portal beats a file that was already on
# the stick when they typed it. The stick can hold more than one source — the flasher captures a
# .arco-wifi.conf at arm time AND the user may leave a wifi-seed.txt — and they get consumed on
# successive boots, each overwriting the network the portal had just written. That is exactly why the
# portal appeared twice: once per stale source.
#
# This is decided by CONTENT, never by timestamps. The first version compared mtimes, and on hardware
# that failed every time: the stick is FAT, Windows writes FAT timestamps in LOCAL time, and Linux reads
# them as UTC — so a file the user created on their PC looks about two hours into the future. Measured on
# the printer: a seed written at 15:36 local read back as 15:36 UTC while the clock said 14:03. Every
# stick file therefore looked newer than anything on the printer, and the rule never protected anything.
# Cross-filesystem mtime comparisons are simply not available to us.
#
# So the portal records the digest of whatever was on the stick when it wrote a network, and those are
# treated as spent. A seed the user adds AFTERWARDS has a different digest and still applies, which is
# what keeps the documented rescue working.
consumed(){      # $1 = digest
  [ -n "$1" ] && [ -f "$SEED_STAMP" ] && grep -qxF "$1" "$SEED_STAMP" 2>/dev/null
}
# sha256 ONLY: portal.py writes sha256 digests into the same file, so a cksum fallback could never match
# and the two halves would disagree in silence forever — stale seeds re-applying on every boot with
# nothing to show for it. If sha256sum is ever missing, say so instead of degrading quietly.
digest_of(){     # $1 = file -> digest on stdout (empty if it cannot be hashed)
  sha256sum < "$1" 2>/dev/null | cut -d' ' -f1
}
command -v sha256sum >/dev/null 2>&1 || \
  echo "[selfflash-seed] WARN: sha256sum missing — cannot tell which WiFi files were already used" >&2

# wpa_supplicant validates the WHOLE configuration file, so one bad passphrase does not just skip one
# network: it makes the service exit 255, and systemd's start limit then keeps it down for the rest of
# the boot. Nothing connects, nothing says why, and a later good config cannot help either. Observed on
# hardware with a 5-character test password. So a seed that cannot produce a valid file is refused here,
# with the reason, instead of being written out and taking the radio down with it.
# The network is written quoted, ssid="..." and psk="...", exactly as before -- the form every existing
# installation runs with. One exception: wpa_supplicant reads no escapes inside the quotes (the value runs to
# the last quote on the line), so a name or password that holds a double quote or a backslash cannot be
# written that way; the backslashes this script used to put in front of them ended up IN the key, and such
# a password never connected. Those values, and only those, go out in the unquoted hex forms: ssid=<hex of
# the name> and psk=<64 hex digits of the key>, as the display's Wi-Fi page computes it (arcoscreen/wifi.py).
hex_of(){ printf '%s' "$1" | od -An -v -tx1 | tr -d ' \n'; }
needs_hex(){ case "$1" in *'"'*|*'\'*|*[[:cntrl:]]*) return 0 ;; esac; return 1; }
is_raw_key(){ case "$1" in *[!0-9A-Fa-f]*) return 1 ;; esac; [ "${#1}" = 64 ]; }
# PBKDF2-HMAC-SHA1(passphrase, SSID, 4096 rounds, 32 bytes) -- what wpa_supplicant derives from psk="...".
# The passphrase goes in on stdin, never on a command line (which every user can read in ps). A passphrase
# that already is 64 hex digits is a finished key and is taken as it is.
psk_of(){        # $1 = SSID, $2 = passphrase -> 64 hex digits on stdout, non-zero if it cannot be computed
  local k
  case "$2" in
    *[!0-9A-Fa-f]*) : ;;
    *) [ "${#2}" = 64 ] && { printf '%s' "$2" | tr 'A-F' 'a-f'; return 0; } ;;
  esac
  k=$(printf '%s' "$2" | python3 -I -c 'import hashlib, sys
print(hashlib.pbkdf2_hmac("sha1", sys.stdin.buffer.read(), bytes.fromhex(sys.argv[1]), 4096, 32).hex())' \
      "$(hex_of "$1")" 2>/dev/null)
  case "$k" in *[!0-9a-f]*|"") return 1 ;; esac
  [ "${#k}" = 64 ] || return 1
  printf '%s' "$k"
}
# A comment naming the network, for whoever reads the file (wpa_supplicant ignores it); readers that look
# for ssid="..." -- the installer's Wi-Fi carry-over among them -- still see a network in the block. Left
# out when the name holds control characters, which a comment line cannot carry.
ssid_label(){ case "$1" in *[[:cntrl:]]*) : ;; *) printf '\t# ssid="%s" (the network name; the line below is the same name in hex)\n' "$1" ;; esac; }
# What replaces the password in wifi-seed.txt.applied once the seed has been used. Longer than 63 characters
# on purpose: if the file is renamed back without the password typed in again, no Wi-Fi tool here takes this
# text for a passphrase (the installer refuses it as too long as well).
PSK_REMOVED='(removed after use: type the Wi-Fi password here again to use this file once more)'
# wpa_supplicant allows at most 32 BYTES of SSID; beyond that the whole file is a parse error.
valid_ssid(){ [ "$(printf '%s' "$1" | wc -c)" -le 32 ] && [ -n "$1" ]; }
valid_psk(){     # $1 = passphrase ("" = open network)
  case "${#1}" in
    0) return 0 ;;                                     # open network -> key_mgmt=NONE
    64) case "$1" in *[!0-9A-Fa-f]*) : ;; *) return 0 ;; esac ;;   # raw 64-hex PSK
  esac
  n=$(printf %s "$1" | wc -c); [ "$n" -ge 8 ] && [ "$n" -le 63 ]   # BYTES: wpa_supplicant counts bytes, not characters
}

# .arco-wifi.conf comes from a removable stick and this runs as root, so it is not installed as it is: a
# wpa_supplicant config can carry global directives (ctrl_interface with another group, driver_param, the
# engine and module paths that load code into wpa_supplicant), and those would land in the printer's own
# config. So the part outside the network blocks is written new, and the blocks are taken as they are:
#   * the header is ours: ctrl_interface=/run/wpa_supplicant, update_config=1 and the file's country= when
#     it is two letters or digits -- the exact header install-unbound.sh writes (wpa_header). Every other
#     line outside a block is left out, named by its key only on stderr;
#   * a network={...} block stays whole, every line byte for byte as it stands. The installer copies the
#     blocks of the system it replaces verbatim (wpa_networks), and a network that worked there has to work
#     here: a hidden one needs its scan_ssid=1, others their priority=, proto= or ieee80211w= lines. A
#     quoted psk is never re-quoted either: that is how such passwords get destroyed;
#   * a block with key_mgmt=...EAP... or disabled=1 goes whole, as the installer's capture drops them, and so
#     does a block without an ssid= line or without its closing brace;
#   * so does a block whose quoted ssid="..." is not 1 to 32 bytes, or whose quoted psk="..." is not 8 to 63
#     (2026-12-14). Blocks written by hand -- the rescue with .arco-skip-portal and .arco-wifi.conf described below
#     apply_from -- are not checked by any tool before this, and wpa_supplicant refuses the WHOLE file over one such
#     line: no Wi-Fi, an empty Wi-Fi page on the display (it needs the running service), and no portal either,
#     because the file names a network. Only the length is said, never the value. Bytes, not characters, as
#     wpa_supplicant counts them (LC_ALL=C);
#   * the country is written in upper case (2026-12-14): the installer used to pass country=de on.
# A file the installer wrote (header + blocks) therefore comes out byte for byte as it went in, which is what
# was installed before.
sanitize_wifi_conf(){             # $1 = .arco-wifi.conf from the stick -> wpa_supplicant config on stdout
  LC_ALL=C awk '
    function key(t) { sub(/^[ \t]*/, "", t); sub(/[ \t]*=.*$/, "", t); return t }
    function note(m) { printf("[selfflash-seed] .arco-wifi.conf: %s\n", m) > "/dev/stderr" }
    # the length of a quoted value: from the first quote to the LAST one on the line (wpa_supplicant reads no
    # escapes inside the quotes); -1 without a closing quote
    function qlen(t,   v) { v = t; sub(/^[^"]*"/, "", v); if (v !~ /"/) return -1; sub(/"[^"]*$/, "", v); return length(v) }
    { t = $0; sub(/\r$/, "", t) }
    !inb && t ~ /^[ \t]*network[ \t]*=[ \t]*\{/ {
      inb = 1; ssid = 0; bad = ""
      buf = (t ~ /^[ \t]*network[ \t]*=[ \t]*\{[ \t]*$/) ? $0 "\n" : "network={\n"
      next
    }
    inb && t ~ /^[ \t]*\}/ {
      inb = 0
      buf = buf ((t ~ /^[ \t]*\}[ \t]*$/) ? $0 "\n" : "}\n")
      if (bad != "")  note("network block left out (" bad ")")
      else if (!ssid) note("network block without ssid= left out")
      else out = out buf
      next
    }
    inb {
      buf = buf $0 "\n"
      if (t ~ /^[ \t]*ssid[ \t]*=/) ssid = 1
      if (t ~ /^[ \t]*key_mgmt[ \t]*=[^#]*EAP/) bad = "WPA-Enterprise"
      if (t ~ /^[ \t]*disabled[ \t]*=[ \t]*1/) bad = "disabled=1"
      if (t ~ /^[ \t]*ssid[ \t]*=[ \t]*"/) {
        n = qlen(t)
        if (n < 0) bad = "ssid= without its closing quote"
        else if (n < 1 || n > 32) bad = "a network name of " n " bytes; 1 to 32 are allowed"
      }
      if (t ~ /^[ \t]*psk[ \t]*=[ \t]*"/) {
        n = qlen(t)
        if (n < 0) bad = "psk= without its closing quote"
        else if (n < 8 || n > 63) bad = "a password of " n " bytes; 8 to 63 are allowed"
      }
      next
    }
    t ~ /^[ \t]*country[ \t]*=/ {
      v = t; sub(/^[ \t]*country[ \t]*=[ \t]*/, "", v); sub(/[ \t]*$/, "", v)
      if (cc == "" && v ~ /^[A-Za-z0-9][A-Za-z0-9]$/) cc = toupper(v)
      else note("country= line left out")
      next
    }
    t ~ /^[ \t]*(#.*)?$/ { next }
    t ~ /^[ \t]*(ctrl_interface|update_config)[ \t]*=/ { next }   # the header is written new, below
    { note("left out: " key(t)) }
    END {
      if (inb) note("unterminated network={ block left out")
      printf("ctrl_interface=/run/wpa_supplicant\nupdate_config=1\n")
      if (cc != "") printf("country=%s\n", cc)
      printf("%s", out)
    }
  ' "$1"
}

apply_from(){                      # $1 = mountpoint that may hold the markers; returns 0 if applied
  local mp="$1" wt="" trc=0
  [ -f "$mp/.arco-skip-portal" ] || return 1
  echo "[selfflash-seed] marker on $mp -> headless onboarding (portal skipped)"
  # The stick's files are consumed (at the end) only when there was nothing to take over or the takeover worked.
  # A source that leaves no network after the filter, or one that could not be written, stays on the stick and
  # the printer's config stays as it was; wifi-seed.txt on the same stick is tried next (2026-11-30).
  if [ -s "$mp/.arco-wifi.conf" ] && consumed "$(digest_of "$mp/.arco-wifi.conf")"; then
    echo "[selfflash-seed] this stick WiFi was already used (or superseded in the setup portal) -> keeping the current one"
  elif [ -s "$mp/.arco-wifi.conf" ] && ! wt=$(mktemp 2>/dev/null); then
    WIFI_WRITE_FAILED=1
    echo "[selfflash-seed] ERROR: no temp file for the stick WiFi -- not applied, .arco-wifi.conf stays on the stick" >&2
    return 0
  elif [ -s "$mp/.arco-wifi.conf" ]; then
    sanitize_wifi_conf "$mp/.arco-wifi.conf" > "$wt" || : > "$wt"
    take_over_wpa "$wt"; trc=$?
    rm -f "$wt"
    if [ "$trc" = 2 ]; then
      echo "[selfflash-seed] .arco-wifi.conf holds no network this printer can use -> the current WiFi stays; trying wifi-seed.txt"
      return 0
    elif [ "$trc" != 0 ]; then
      WIFI_WRITE_FAILED=1
      echo "[selfflash-seed] ERROR: the stick WiFi could not be written to $WPA -- the WiFi there stays as it was," >&2
      echo "[selfflash-seed] .arco-wifi.conf stays on the stick; enter the network on the display" >&2
      return 0
    fi
    SEED_WIFI_APPLIED=1
    # Record it as spent HERE, not only by deleting it below. Deleting is the only thing that stopped
    # this file repeating, and deletion fails silently on a stick that is read-only or not writable yet
    # this early in boot — after which it is applied again on every boot, over whatever the user set in
    # the portal. That is the same trap the wifi-seed.txt path was hardened against; this branch had
    # been left with the old, weaker mechanism. (Found by auditing for the bug class after fixing it.)
    install -d "$(dirname "$SEED_STAMP")" 2>/dev/null || true
    digest_of "$mp/.arco-wifi.conf" >> "$SEED_STAMP" 2>/dev/null || true
    echo "[selfflash-seed] WiFi applied -> $WPA"
    spend_seed_beside "$mp"
    start_wifi
  else
    echo "[selfflash-seed] no WiFi seed -> leaving empty (enter it in the printer's display WiFi menu)"
  fi
  install -d "$(dirname "$STAMP")" 2>/dev/null || true
  : > "$STAMP"                                                   # firstrun reads this to skip the portal
  rm -f "$mp/.arco-skip-portal" "$mp/.arco-wifi.conf" "$mp/.arco-consent"   # one-shot consume (+ an old tool's leftover)
  return 0
}

# --- RECOVERY: a plain wifi-seed.txt the user can write on the stick AFTER a bad first boot -------
# Rescuing a stranded printer from the stick was ALREADY possible: apply_from() above runs on every
# boot, so hand-creating .arco-skip-portal plus a .arco-wifi.conf and power-cycling brings a unit
# back — that is exactly how a printer in the field was recovered in practice, and it stays supported.
# What it asks of the person doing it is the problem: two dot-prefixed filenames (which Windows
# Explorer hides and Notepad silently appends ".txt" to) plus a hand-written wpa_supplicant config
# block with the right quoting and a network={} body. wifi-seed.txt is the same rescue expressed as
# three plain KEY=VALUE lines, and it is the file the portal's error screen and the docs point at —
# so the instruction a stranded user is given now matches a file this system actually reads.
# Windows quirks are normalised exactly as install-unbound.sh does (UTF-8 BOM on line 1 from
# Notepad's "UTF-8", CRLF line endings, leading whitespace), because that is how these files get made.
# After use the seed becomes wifi-seed.txt.applied WITHOUT its password: the stick goes back into a drawer or
# to somebody else, and the Wi-Fi password must not travel with it in plain text. The SSID (and country) stay,
# so the owner can still see which network was set. To use the file again: rename it back to wifi-seed.txt
# and type the password in after PSK= once more.
# Only the three known fields are written back -- never the rest of the old file -- and never THROUGH a link:
# the new contents are prepared in a temp file on the printer (as the Wi-Fi config is), and dd's conv=excl
# creates the file on the stick exclusively (O_EXCL), so a link planted under that name is not followed.
retire_seed(){   # $1 = mountpoint, $2 = SSID, $3 = passphrase ("" = open network), $4 = country
  local mp="$1" t
  t=$(mktemp 2>/dev/null) || t=""
  if [ -n "$t" ]; then
    { printf '# Applied on the printer. The password was taken out of this copy after use; to use the file\n'
      printf '# again, rename it back to wifi-seed.txt and type the password in after PSK= once more.\n'
      printf 'SSID=%s\n' "$2"
      [ -n "$3" ] && printf 'PSK=%s\n' "$PSK_REMOVED"
      [ -n "$4" ] && printf 'COUNTRY=%s\n' "$4"
    } > "$t" 2>/dev/null
    rm -f "$mp/wifi-seed.txt.applied" 2>/dev/null
    dd if="$t" of="$mp/wifi-seed.txt.applied" conv=excl oflag=nofollow status=none 2>/dev/null \
      || echo "[selfflash-seed] NOTE: could not write wifi-seed.txt.applied on the stick"
    rm -f "$t"
  fi
  # The original goes in every case: it is the copy that holds the password.
  rm -f "$mp/wifi-seed.txt" 2>/dev/null && [ ! -e "$mp/wifi-seed.txt" ] \
    || echo "[selfflash-seed] NOTE: could not remove wifi-seed.txt (stick read-only?) — the password stays on the stick; the stamp in $SEED_STAMP is what stops it being applied again"
}

# The installer makes .arco-wifi.conf FROM a wifi-seed.txt and leaves the seed on the stick (2026-12-14). With
# .arco-wifi.conf taken over, that seed is spent as well: stamped and retired exactly like a seed that was applied.
# It used to stay armed, and the rescue at the next start (--wifi-seed-only) applied it over whatever the owner had
# set on the display since -- a corrected password, another network -- and its password stayed on the stick.
# A seed with other contents written later has another digest and still applies. Neither a stamp that cannot be
# written nor a read-only stick fails the takeover that already worked.
spend_seed_beside(){   # $1 = mountpoint
  local mp="$1" seed s p c dg
  [ -f "$mp/wifi-seed.txt" ] && [ ! -L "$mp/wifi-seed.txt" ] || return 0
  seed=$(sed '1s/^\xEF\xBB\xBF//' "$mp/wifi-seed.txt" 2>/dev/null | tr -d '\r')
  s=$(printf '%s\n' "$seed" | sed -n 's/^[[:space:]]*SSID=//p'    | head -1)
  [ -n "$s" ] || return 0              # no network in it: apply_wifi_seed ignores such a file anyway
  p=$(printf '%s\n' "$seed" | sed -n 's/^[[:space:]]*PSK=//p'     | head -1)
  c=$(country_of "$(printf '%s\n' "$seed" | sed -n 's/^[[:space:]]*COUNTRY=//p' | head -1)")
  dg=$(digest_of "$mp/wifi-seed.txt")
  if [ -n "$dg" ] && ! consumed "$dg"; then
    install -d "$(dirname "$SEED_STAMP")" 2>/dev/null || true
    printf '%s\n' "$dg" >> "$SEED_STAMP" 2>/dev/null \
      || echo "[selfflash-seed] WARN: could not record wifi-seed.txt as used in $SEED_STAMP" >&2
  fi
  echo "[selfflash-seed] wifi-seed.txt beside it was taken over with it -> marked as used"
  retire_seed "$mp" "$s" "$p" "$c"
  return 0
}

# A country code counts only as exactly two letters, written in upper case, as the setup portal does (2026-12-14).
# wpa_supplicant refuses the WHOLE file over country=D, the radio does not start, and the display's Wi-Fi page
# cannot help without a running wpa_supplicant; through the rescue at every start one typo replaced a working
# network that way. Anything else gives nothing here, and the caller writes 00 (world roaming).
country_of(){    # $1 = COUNTRY= value -> two upper-case letters on stdout, or nothing
  local v; v=$(printf '%s' "$1" | tr -cd 'A-Za-z' | tr 'a-z' 'A-Z')
  case "$v" in [A-Z][A-Z]) printf '%s' "$v" ;; esac
}

# The installer was told not to use the wifi-seed.txt on its stick (no_wifi.txt beside it) and leaves the digest of
# that file in .arco-seed-declined (2026-12-14). It used to be applied here all the same, and the printer joined the
# network the owner had said no to. A seed with other contents has another digest and applies; a marker whose seed
# is gone or changed is removed.
seed_declined_here(){            # $1 = mountpoint, $2 = digest of its wifi-seed.txt ("" = there is none)
  local mk="$1/.arco-seed-declined" want=""
  [ -e "$mk" ] || [ -L "$mk" ] || return 1
  [ -f "$mk" ] && [ ! -L "$mk" ] && read -r want < "$mk" 2>/dev/null
  # no digest of a seed that is there (sha256sum missing): it cannot be compared, so the "no" stands
  if [ -f "$1/wifi-seed.txt" ] && [ -z "$2" ]; then return 0; fi
  if [ -n "$2" ] && [ "$want" = "$2" ]; then return 0; fi
  rm -f "$mk" 2>/dev/null
  return 1
}

apply_wifi_seed(){
  local mp="$1" seed s p c craw dg="" key=""
  [ -f "$mp/wifi-seed.txt" ] || { seed_declined_here "$mp" ""; return 1; }
  # Never a link: this runs as root, and a linked "seed" would make it read a file somewhere on the printer.
  if [ -L "$mp/wifi-seed.txt" ]; then
    echo "[selfflash-seed] $mp/wifi-seed.txt is a link, not a file -> ignored" >&2
    return 1
  fi
  # "Applied once" is a fact recorded on the PRINTER, keyed by the seed's CONTENT. It used to depend on
  # renaming the file to .applied on the stick, and that rename can fail silently on a FAT stick that is
  # read-only or not yet writable this early in boot — after which the seed was applied again on the next
  # boot, over the network the user had just entered in the portal.
  dg=$(digest_of "$mp/wifi-seed.txt")
  if consumed "$dg"; then
    echo "[selfflash-seed] this wifi-seed.txt was already used (or superseded in the setup portal) -> leaving the current WiFi alone"
    echo "[selfflash-seed] (to use it again, write it onto the stick with different contents, e.g. the corrected password)"
    return 1
  fi
  if seed_declined_here "$mp" "$dg"; then
    echo "[selfflash-seed] this wifi-seed.txt was not to be used (no_wifi.txt at the installation) -> not applied"
    echo "[selfflash-seed] (to use it after all, delete .arco-seed-declined on the stick, or change the file)"
    return 1
  fi
  seed=$(sed '1s/^\xEF\xBB\xBF//' "$mp/wifi-seed.txt" 2>/dev/null | tr -d '\r')
  s=$(printf '%s\n' "$seed" | sed -n 's/^[[:space:]]*SSID=//p'    | head -1)
  p=$(printf '%s\n' "$seed" | sed -n 's/^[[:space:]]*PSK=//p'     | head -1)
  craw=$(printf '%s\n' "$seed" | sed -n 's/^[[:space:]]*COUNTRY=//p' | head -1)
  c=$(country_of "$craw")          # exactly two letters, upper case, or nothing (-> 00); 2026-12-14
  if [ -z "$s" ]; then
    echo "[selfflash-seed] $mp/wifi-seed.txt has no SSID= line -> ignored"
    return 1
  fi
  if ! valid_ssid "$s"; then
    echo "[selfflash-seed] $mp/wifi-seed.txt: SSID is longer than 32 bytes — wpa_supplicant would reject the whole config" >&2
    return 1
  fi
  # Refuse a passphrase wpa_supplicant will reject, rather than writing a file that takes the radio down
  # for the whole boot (see valid_psk). The portal is a better outcome than a dead supplicant.
  if [ "$p" = "$PSK_REMOVED" ]; then
    echo "[selfflash-seed] $mp/wifi-seed.txt: the password was taken out of this file after its last use." >&2
    echo "[selfflash-seed] Type the Wi-Fi password in after PSK= again, then power-cycle." >&2
    return 1
  fi
  if ! valid_psk "$p"; then
    echo "[selfflash-seed] $mp/wifi-seed.txt: PSK is ${#p} characters — WiFi passwords must be 8 to 63" >&2
    echo "[selfflash-seed] refusing to write it: wpa_supplicant rejects the whole config and stops, which would" >&2
    echo "[selfflash-seed] leave the printer with no WiFi at all. Fix the password and power-cycle, or use the setup portal." >&2
    return 1
  fi
  # The temporary file lives on the printer (mktemp: new, exclusive, 0600), not on the stick: this runs as
  # root, and a fixed name on a prepared stick can be a symlink that `>` would follow to any file here.
  # The quoted form stays for every value it can carry -- byte for byte what worked before. Hex only where
  # quoting cannot work: a double quote, a backslash or a control character in the name or the password, or
  # a password that already is a 64-digit key.
  if [ -z "$c" ] && [ -n "$(printf '%s' "$craw" | tr -d '[:space:]')" ]; then
    echo "[selfflash-seed] $mp/wifi-seed.txt: COUNTRY=$(printf '%s' "$craw" | tr -cd '[:print:]' | cut -c1-20) is not a usable country code (two letters, e.g. DE) -> country 00 (world roaming) is written; set the country on the display or correct COUNTRY= on the stick"
  fi
  local hexform=0
  if needs_hex "$s" || needs_hex "$p"; then hexform=1; fi
  if [ -n "$p" ] && { [ "$hexform" = 1 ] || is_raw_key "$p"; }; then
    key=$(psk_of "$s" "$p") || {
      echo "[selfflash-seed] could not compute the Wi-Fi key (python3 missing?) -> wifi-seed.txt not applied" >&2
      return 1
    }
  fi
  # A write that fails on the printer keeps the seed on the stick, unstamped, and the old config in place; the
  # script then ends non-zero. 0 all the same, as for the reflash job: this is the stick (2026-11-30).
  local tmp; tmp=$(mktemp 2>/dev/null) || tmp=""
  if [ -z "$tmp" ]; then
    WIFI_WRITE_FAILED=1
    echo "[selfflash-seed] ERROR: no temp file for wifi-seed.txt -- not applied, it stays on the stick" >&2
    return 0
  fi
  { printf 'ctrl_interface=/run/wpa_supplicant\nupdate_config=1\ncountry=%s\n\nnetwork={\n' "${c:-00}"
    if [ "$hexform" = 1 ]; then
      ssid_label "$s"
      printf '\tssid=%s\n' "$(hex_of "$s")"
    else
      printf '\tssid="%s"\n' "$s"
    fi
    if [ -z "$p" ]; then printf '\tkey_mgmt=NONE\n'
    elif [ -n "${key:-}" ]; then printf '\tpsk=%s\n' "$key"
    else printf '\tpsk="%s"\n' "$p"; fi
    # A name typed into a file may belong to a network that does not broadcast it; without scan_ssid=1
    # wpa_supplicant never finds such a network (2026-12-14). A visible network joins with it as well.
    printf '\tscan_ssid=1\n'
    printf '}\n'
  } > "$tmp" 2>/dev/null && take_over_wpa "$tmp" || {
    rm -f "$tmp"
    WIFI_WRITE_FAILED=1
    echo "[selfflash-seed] ERROR: wifi-seed.txt could not be written to $WPA -- the WiFi there stays as it was," >&2
    echo "[selfflash-seed] wifi-seed.txt stays on the stick" >&2
    return 0
  }
  rm -f "$tmp"
  SEED_WIFI_APPLIED=1
  echo "[selfflash-seed] wifi-seed.txt applied (SSID \"$s\", country ${c:-00}) -> $WPA"
  # One-shot. Record it here FIRST: this is the copy that decides, and it lives on a filesystem we can
  # always write. Re-applying on every boot would silently overwrite whatever the user later set through
  # the setup portal, which would make the portal look broken.
  install -d "$(dirname "$SEED_STAMP")" 2>/dev/null || true
  [ -n "$dg" ] && printf '%s\n' "$dg" >> "$SEED_STAMP" 2>/dev/null
  retire_seed "$mp" "$s" "$p" "$c"
  start_wifi
  return 0
}

# Markers first (self-flash onboarding), then the user-writable recovery file.
# The fall-through is keyed on whether Wi-Fi was ACTUALLY written, not on whether apply_from found a
# marker. A bare .arco-skip-portal with no .arco-wifi.conf otherwise returns success, consumes itself
# and short-circuits the seed file — while leaving the printer with no Wi-Fi at all. That is exactly
# the combination a user following recovery instructions produces, since the older marker route needs
# .arco-skip-portal and it is natural to create it alongside a wifi-seed.txt.
# ---- carry the flasher's WiFi decision into the printer -------------------------------------------
# install-unbound.sh appends which of the four routes it took (no_wifi / wifi-seed / live capture /
# NM fallback) and why to .arco-wifi-decision.log on the stick. Two owners in a row reported "no WiFi
# after flashing" and it could not be reconstructed, because everything the flasher said had scrolled
# past and the reboot took it.
#
# Copied HERE and not inside apply_from(), which returns early when there is no .arco-skip-portal --
# and that is exactly the case this log exists to explain. Also deliberately NOT consumed with the
# other markers: the owner keeps the stick, and reading the same answer twice costs nothing.
#
# Written as the owner of the directory it goes into, not as root followed by chown (2026-12-14, S5-5): root
# writing by name into a directory the owner controls follows whatever link was left there, and the chown then
# hands the file it reached to that owner. write_owned writes with the owner's rights and never through a link.
# A link or a file of someone else under the name is removed first (unlinking does not follow it). Root writes
# itself only into a directory that root owns and that no link led to. stdin = the contents; non-zero = not written.
write_owned(){    # $1 = the file
  local dst="$1" dir real own
  dir=$(dirname "$dst")
  real=$(readlink -f "$dir" 2>/dev/null) && [ -d "$real" ] || return 1
  own=$(stat -c %U "$real" 2>/dev/null) || return 1
  if [ -L "$dst" ] || { [ -e "$dst" ] && [ "$(stat -c %U "$dst" 2>/dev/null)" != "$own" ]; }; then
    rm -f "$dst" 2>/dev/null || return 1
  fi
  if [ "$(id -u)" != 0 ]; then
    dd of="$dst" oflag=nofollow status=none 2>/dev/null
  elif [ "$own" = root ]; then
    [ "$real" = "$dir" ] || return 1
    dd of="$dst" oflag=nofollow status=none 2>/dev/null
  else
    runuser -u "$own" -- dd of="$dst" oflag=nofollow status=none 2>/dev/null
  fi
}

carry_wifi_decision_log(){
  local src="$1/.arco-wifi-decision.log"
  [ -s "$src" ] || return 0
  install -d "$(dirname "$WIFI_DECISION_DST")" 2>/dev/null || true
  cmp -s "$src" "$WIFI_DECISION_DST" 2>/dev/null && [ ! -L "$WIFI_DECISION_DST" ] && return 0
  if write_owned "$WIFI_DECISION_DST" < "$src" && cmp -s "$src" "$WIFI_DECISION_DST" 2>/dev/null; then
    echo "[selfflash-seed] flasher WiFi decision copied -> $WIFI_DECISION_DST"
  fi
}

# --- the installer's display choice: "matching display firmware already installed -- install it anyway?" -------
# Answered yes, it leaves .arco-display-reflash on the stick; here it becomes display-flash.force for arcoscreen
# (arcoscreen/ownfirmware.py), which then flashes even the version the panel already has, once. Consumed like the
# Wi-Fi seed: the marker goes, and its absence on the next boot asks for nothing.
# The marker goes only once the job is really on the printer: written, read back and synced. It used to go after a
# write that failed, with a success message: the owner's yes was gone, and with the same version on the panel
# arcoscreen then flashed nothing. Now a failed write keeps the marker, says so, and the script ends non-zero
# (REFLASH_FAILED); the Wi-Fi from the same stick is applied all the same. (2026-11-30)
FLASH_FORCE="${ARCO_FLASH_FORCE:-/home/mks/.arco-unbound/display-flash.force}"
FLASH_FORCE_TEXT='asked for in the installer: flash the display firmware again'
REFLASH_FAILED=0
apply_display_reflash(){
  local mp="$1"
  [ -f "$mp/.arco-display-reflash" ] || return 1
  install -d -o 1000 -g 1000 "$(dirname "$FLASH_FORCE")" 2>/dev/null || install -d "$(dirname "$FLASH_FORCE")" 2>/dev/null
  # as the home's owner, never through a link (write_owned, 2026-12-14)
  if printf '%s\n' "$FLASH_FORCE_TEXT" | write_owned "$FLASH_FORCE" && [ -f "$FLASH_FORCE" ] && [ ! -L "$FLASH_FORCE" ] \
     && [ "$(cat "$FLASH_FORCE" 2>/dev/null)" = "$FLASH_FORCE_TEXT" ] && sync "$FLASH_FORCE" 2>/dev/null; then
    rm -f "$mp/.arco-display-reflash"
    echo "[selfflash-seed] the installer asked for the display firmware again -> flashed at this first start"
    return 0
  fi
  # Still 0 for apply_any: this is the stick, and trying the other mountpoints or waiting for it again would only
  # repeat a write on the printer that just failed.
  REFLASH_FAILED=1
  echo "[selfflash-seed] ERROR: could not write $FLASH_FORCE -- the installer's request to flash the display firmware" >&2
  echo "[selfflash-seed] again was NOT passed on; .arco-display-reflash stays on the stick. Flash it with unbound -> d." >&2
  return 0
}
# The exit code: non-zero when the installer's display request or a usable Wi-Fi source could not be written.
finish(){ { [ "$REFLASH_FAILED" = 1 ] || [ "$WIFI_WRITE_FAILED" = 1 ]; } && exit 1; exit 0; }

apply_any(){
  local mp="$1" rc=1
  # the rescue at every boot (arco-wifi-rearm.sh): a wifi-seed.txt only, never the installer's markers -- a stick
  # still holding those is not a request to apply them again on a printer that is set up
  if [ "$SEED_ONLY" = 1 ]; then apply_wifi_seed "$mp"; return; fi
  carry_wifi_decision_log "$mp"
  apply_display_reflash "$mp" && rc=0
  apply_from "$mp" && rc=0
  if [ "$SEED_WIFI_APPLIED" != 1 ]; then apply_wifi_seed "$mp" && rc=0; fi
  return "$rc"
}

# --- 1) stick already mounted, or about to be ---
# The automount is a systemd service that udev triggers; firstrun's `udevadm settle` waits for the udev
# events, NOT for that service to finish mounting. So this stage can run in the seconds where the stick
# exists but is not mounted yet — and a perfectly good wifi-seed.txt is then simply not seen, the printer
# raises the setup portal, and the seed sits on the stick still armed. Observed exactly that: the portal
# found the stick (its log is written there) while this stage, moments earlier, had not.
# So wait — but only while there is something to wait FOR: with no USB block device present at all this
# returns immediately, so a boot without a stick is not delayed.
usb_present(){ ls /dev/sd*[0-9] >/dev/null 2>&1; }
try_mountpoints(){
  local mp
  # shellcheck disable=SC2086
  for mp in ${ARCO_USB_DIRS:-/home/mks/printer_data/gcodes/USB /media/* /mnt/* /run/media/*/*}; do
    apply_any "$mp" && return 0
  done
  return 1
}
# At every boot (--wifi-seed-only) the automount has long had its time; a stick that stays in for printing must
# not hold the boot for 15 s each time.
USB_WAIT="${ARCO_USB_WAIT:-15}"
[ "$SEED_ONLY" = 1 ] && USB_WAIT="${ARCO_USB_WAIT:-5}"
i=0
while :; do
  try_mountpoints && finish
  usb_present || break
  [ "$i" -ge "$USB_WAIT" ] && { echo "[selfflash-seed] a USB device is present but nothing is mounted after ${i}s — trying to mount it myself"; break; }
  [ "$i" = 0 ] && echo "[selfflash-seed] USB device present but not mounted yet — waiting for the automount"
  i=$((i+1)); sleep 1
done

# --- 2) NOT mounted -> mount the candidates ourselves. On the self-flash path the stick is ALREADY plugged
# in when the fresh system boots for the very first time, i.e. before firstrun installs the USB automount
# udev rule — udev's coldplug has long passed, so nothing ever mounts it and the markers stay invisible.
# (This is exactly why the first real self-flash boot fell back to the WiFi portal.) Mount rw, since we
# consume the markers, and always put it back afterwards. ---
TMP="${ARCO_SEED_TMP:-/run/arco-seed-usb}"
mkdir -p "$TMP"
for dev in $(blkid -o device 2>/dev/null) $(ls /dev/sd*[0-9] 2>/dev/null); do
  case "$dev" in /dev/sd*) : ;; *) continue ;; esac
  [ -b "$dev" ] || continue
  mount -o rw "$dev" "$TMP" 2>/dev/null || mount -t vfat -o rw "$dev" "$TMP" 2>/dev/null || continue
  if apply_any "$TMP"; then
    sync; umount "$TMP" 2>/dev/null; rmdir "$TMP" 2>/dev/null
    finish
  fi
  umount "$TMP" 2>/dev/null
done
rmdir "$TMP" 2>/dev/null
finish
