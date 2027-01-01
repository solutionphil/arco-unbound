#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────────────────────────
# support-bundle.sh — everything a bug report needs, in one file next to printer.cfg
#
# WHY. A report in #bugs starts the same way every time: which channel, which kit commit, which
# guards, which AddOn features, and a log. The log alone is the problem -- klippy.log grows past
# 50 MB, which is over Discord's attachment limit and is mostly weeks of lines nobody reads. So this
# takes the tail of it, adds the answers to the questions we always ask anyway, and drops the result
# where Mainsail can hand it over: the config folder, which Moonraker serves like any other root.
#
# WHAT IS DELIBERATELY NOT IN IT. Only three config files travel with their contents -- printer.cfg,
# AddOn.cfg and moonraker.conf. Everything else in the folder is listed by name, size and checksum
# and left behind: anything else in that folder may be somebody else's work or private, and a bundle
# meant to be posted in public is the wrong place to carry it. The inventory still shows a helper
# whether those files are present and whether they have been modified.
#
# The whole thing is overwritten on every run rather than timestamped: an SBC with a full eMMC is a
# worse problem than not having yesterday's bundle.
#
# Env overrides, meant for testing: ARCO_SUPPORT_OUT (target file), ARCO_SUPPORT_LOG_MB (log tail).
# ─────────────────────────────────────────────────────────────────────────────────────────────────
set -u

HOME_DIR="${HOME:-/home/mks}"
CFG="$HOME_DIR/printer_data/config"
LOGS="$HOME_DIR/printer_data/logs"
KIT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${ARCO_SUPPORT_OUT:-$CFG/arco-support.tar.gz}"
LOG_MB="${ARCO_SUPPORT_LOG_MB:-20}"

# Not while a print is running or paused (2026-12-14). UNBOUND_SUPPORT already refused, but
# `RUN_SHELL_COMMAND CMD=arco_support` and a call over SSH went past that macro: packing 20 MB is real work on the
# two service cores, and from Klipper the command holds the G-code lock until it ends, so the print starves. The
# check belongs in the script, as in selfupdate.sh. No answer from Moonraker is no refusal (see _print-guard.sh).
if . "$(dirname "$0")/_print-guard.sh" 2>/dev/null; then
  arco_refuse_if_printing "packing the support bundle would disturb the print" || exit 1
else
  echo "!! scripts/_print-guard.sh is missing -- could not check whether a print is running."
fi

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
D="$STAGE/arco-support"
mkdir -p "$D"

say(){ echo "$*"; }
have(){ command -v "$1" >/dev/null 2>&1; }

# ── the logs, from the end ───────────────────────────────────────────────────────────────────────
# tail -c on a file Klipper is still writing is safe: it reads what is there and stops.
# arcoscreen.log is the display host's log (it lives in the home directory, not in printer_data/logs):
# the answer to every "the display shows X" report.
for pair in "$LOGS/klippy.log:$LOG_MB" "$LOGS/moonraker.log:5" "$HOME_DIR/arcoscreen.log:5"; do
  p="${pair%:*}"; mb="${pair##*:}"; f="$(basename "$p")"
  if [ -f "$p" ]; then
    tail -c "$((mb * 1024 * 1024))" "$p" 2>/dev/null | tail -n +2 > "$D/${f%.log}-tail.log"
    say "  ${f%.log}-tail.log  $(du -h "$D/${f%.log}-tail.log" 2>/dev/null | cut -f1) (last ${mb} MB of $(du -h "$p" | cut -f1))"
  fi
done
# The display log rotates itself since 2026-11-27 (1 MB live, .1 to .3 older): the newest old part travels too,
# and the end of the service's journal, which holds what came before logging was set up (a crash at the start).
[ -f "$HOME_DIR/arcoscreen.log.1" ] && tail -c 1048576 "$HOME_DIR/arcoscreen.log.1" 2>/dev/null | tail -n +2   > "$D/arcoscreen-older-tail.log"
if have journalctl; then
  journalctl --user -u arcoscreen -n 300 --no-pager > "$D/arcoscreen-journal.log" 2>/dev/null
  [ -s "$D/arcoscreen-journal.log" ] || rm -f "$D/arcoscreen-journal.log"
fi
# arco-wifi-seed.log is the flasher's own record of WHICH WiFi route it took. It is the answer to
# "no WiFi after flashing", and that question arrives as a bug report -- so it belongs in the bundle.
for f in arco-reconcile.log arco-update-refresh.log arco-wifi-seed.log arco-wifi-rearm.log; do
  [ -f "$LOGS/$f" ] && tail -c 262144 "$LOGS/$f" > "$D/$f" 2>/dev/null
done
# who does the Wi-Fi handshake on this printer, and what the check at boot found (arco-wifi-mode.sh)
[ -f /var/lib/arco-unbound/wifi-mode.log ] && cp /var/lib/arco-unbound/wifi-mode.log "$D/arco-wifi-mode.log" 2>/dev/null

# ── the three config files that are ours to share ────────────────────────────────────────────────
for f in printer.cfg AddOn.cfg moonraker.conf; do
  [ -f "$CFG/$f" ] && cp "$CFG/$f" "$D/$f" 2>/dev/null
done

# ── and an inventory of everything else, contents left behind ────────────────────────────────────
{
  echo "Files in $CFG — only printer.cfg, AddOn.cfg and moonraker.conf travel with their contents."
  echo
  printf '%-52s %10s  %s\n' "FILE" "BYTES" "SHA256"
  for f in "$CFG"/*; do
    [ -f "$f" ] || continue
    printf '%-52s %10s  %s\n' "$(basename "$f")" "$(wc -c < "$f" | tr -d ' ')" \
      "$(sha256sum "$f" 2>/dev/null | cut -c1-16)"
  done
} > "$D/config-inventory.txt" 2>/dev/null

# ── which kit, which channel, and is it clean ────────────────────────────────────────────────────
# The version as the login banner and channel.sh name it: the kit's VERSION file, with the commit beside it
# (git describe alone can name a tag the kit has moved past, or none at all on a flat copy).
_kver="$(head -n 1 "$KIT/VERSION" 2>/dev/null | tr -dc 'A-Za-z0-9._+-')"
{
  echo "== kit =="
  if [ -d "$KIT/.git" ]; then
    echo "path:    $KIT"
    echo "branch:  $(git -C "$KIT" rev-parse --abbrev-ref HEAD 2>/dev/null)"
    echo "commit:  $(git -C "$KIT" log -1 --format='%h %ci %s' 2>/dev/null)"
    echo "version: ${_kver:-?} @ $(git -C "$KIT" rev-parse --short HEAD 2>/dev/null)"
    echo "describe: $(git -C "$KIT" describe --tags --always 2>/dev/null)"
    echo "remote:  $(git -C "$KIT" config --get remote.origin.url 2>/dev/null)"
    echo
    echo "-- uncommitted changes (empty is good) --"
    git -C "$KIT" status --porcelain 2>/dev/null | head -40
  else
    echo "no git clone at $KIT — this kit is still the image's flat copy"
    echo "version: ${_kver:-?} @ $(tr -dc '0-9a-f' < "$KIT/.kit-commit" 2>/dev/null | head -c 8)"
  fi
  echo
  echo "== AddOn.cfg features present =="
  grep -h '^#@FEAT ' "$CFG/AddOn.cfg" 2>/dev/null | sed 's/^#@FEAT /  /'
  echo
  echo "== features already seeded (never offered again) =="
  sed 's/^/  /' "$HOME_DIR/.arco-unbound/addon-seeded-features" 2>/dev/null || echo "  (no seed file)"
} > "$D/kit.txt" 2>&1

# ── the guards, and what the host looks like ─────────────────────────────────────────────────────
[ -x "$KIT/scripts/guards-toggle.sh" ] && \
  bash "$KIT/scripts/guards-toggle.sh" status > "$D/guards.txt" 2>&1

{
  echo "== host =="; uname -a; echo; uptime; echo
  echo "== memory =="; free -h; echo
  echo "== disk =="; df -h /; echo
  echo "== failed units =="; systemctl --failed --no-pager 2>&1 | head -20; echo
  echo "== slowest units at boot =="; systemd-analyze blame 2>/dev/null | head -25; echo
  echo "== klipper / moonraker =="
  for s in klipper moonraker; do
    printf '%-12s %s\n' "$s" "$(systemctl is-active "$s" 2>/dev/null)"
  done
  echo
  echo "== display =="
  printf '%-22s %s\n' "arcoscreen (user unit)" "$(XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}" systemctl --user is-active arcoscreen 2>/dev/null || echo "?")"
  printf '%-22s %s\n' "firmware in the kit" "$(cat "$KIT/firmware/display/VERSION" 2>/dev/null || echo '?')$([ -f "$KIT/firmware/display/arco-unbound.tft" ] || echo ' (no .tft file)')"
  printf '%-22s %s\n' "panel reports" "$(cat "$HOME_DIR/.config/arcoscreen/display.version" 2>/dev/null || echo '(not recorded)')"
  printf '%-22s %s\n' "last display flash" "$(cat "$HOME_DIR/.arco-unbound/display-flash.state" 2>/dev/null || echo '(none)')"
} > "$D/system.txt" 2>&1

# ── blank anything that reads like a credential ──────────────────────────────────────────────────
# A bundle is made to be posted in public, so this runs over the staged copies, never the originals.
SECRETS='(api[_-]?key|access[_-]?token|token|password|passwd|secret|webhook|bearer|psk)'
# Secrets that carry no keyword in front of them: they sit inside a URL, a log line or a notifier
# config (Moonraker's [notifier] takes an apprise URL), so the keyword rule above never sees them.
# Telegram bot tokens (123456789:AA...), Discord and Slack webhook URLs, Slack and GitHub tokens,
# bearer tokens, and secret-looking query parameters.
TOKENS='([0-9]{6,12}:[A-Za-z0-9_-]{30,}|discord(app)?\.com/api/webhooks/[0-9]+/|hooks\.slack\.com/(services|workflows|triggers)/|xox[abposr]-[A-Za-z0-9-]{10,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|[Bb]earer[[:space:]]+[A-Za-z0-9._~+/=-]{8,}|[?&](token|key|api_?key|access_token|secret|password|passwd)=[^&[:space:]]+)'
HITS=0
redact_file(){   # $1 = a staged copy; blanks what reads like a credential in place, adds to HITS
  local f="$1" n u t
  n=$(grep -EiIc "^[^#;]*${SECRETS}[[:space:]]*[:=]" "$f" 2>/dev/null || true)
  HITS=$((HITS + ${n:-0}))
  u=$(grep -EcI "://[^/[:space:]:]+:[^@[:space:]]+@" "$f" 2>/dev/null || true)
  HITS=$((HITS + ${u:-0}))
  t=$(grep -EcI "$TOKENS" "$f" 2>/dev/null || true)
  HITS=$((HITS + ${t:-0}))
  sed -i -E "s/^([^#;]*${SECRETS}[[:space:]]*[:=][[:space:]]*).+$/\1<removed for sharing>/I" "$f" 2>/dev/null
  sed -i -E 's#(://[^/[:space:]:]+):[^@[:space:]]+@#\1:<removed>@#g' "$f" 2>/dev/null
  sed -i -E -e 's#\b[0-9]{6,12}:[A-Za-z0-9_-]{30,}#<removed>#g' \
            -e 's#(discord(app)?\.com/api/webhooks/)[0-9]+/[A-Za-z0-9_.-]+#\1<removed>#g' \
            -e 's#(hooks\.slack\.com/(services|workflows|triggers)/)[A-Za-z0-9_/-]+#\1<removed>#g' \
            -e 's#xox[abposr]-[A-Za-z0-9-]{10,}#<removed>#g' \
            -e 's#gh[pousr]_[A-Za-z0-9]{30,}#<removed>#g' \
            -e 's#github_pat_[A-Za-z0-9_]{30,}#<removed>#g' \
            -e 's#([Bb]earer[[:space:]]+)[A-Za-z0-9._~+/=-]{8,}#\1<removed>#g' \
            -e 's#([?&](token|key|api_?key|access_token|secret|password|passwd)=)[^&[:space:]]+#\1<removed>#gI' \
            "$f" 2>/dev/null
}
for f in "$D"/*.cfg "$D"/*.conf "$D"/*.txt "$D"/*.log; do
  [ -f "$f" ] || continue
  redact_file "$f"
done

# ── a note for whoever opens it ──────────────────────────────────────────────────────────────────
{
  echo "Arco Unbound support bundle"
  echo "built:   $(date '+%Y-%m-%d %H:%M:%S %z')"
  echo "host:    $(hostname)"
  echo
  echo "klippy-tail.log        the last ${LOG_MB} MB of klippy.log, not the whole file"
  echo "moonraker-tail.log     the last 5 MB of moonraker.log"
  echo "arcoscreen-tail.log    the last 5 MB of the display host's log"
  echo "printer.cfg            as it is on the machine, including the SAVE_CONFIG block at the end"
  echo "AddOn.cfg              the kit's feature config"
  echo "moonraker.conf         Moonrakers own config"
  echo "config-inventory.txt   every other file in the config folder: name, size, checksum only"
  echo "kit.txt                branch, commit, version, uncommitted changes, features"
  echo "guards.txt             which guards are on"
  echo "system.txt             host, memory, disk, failed units, boot times, display state"
  echo
  echo "${HITS} line(s) looked like a key or a password and were blanked out. This is plain text:"
  echo "read it before posting it if you would rather check for yourself."
  echo
  # 2026-12-14: the bundle is meant to be posted in public, and only keys and passwords are blanked. A home
  # network's name can often be placed on a map, so the owner is told what stays in, not left to find it.
  echo "NOT blanked: the name of your Wi-Fi network (in the display and Wi-Fi logs), this printer's"
  echo "host name, and local IP addresses (in the logs). Remove them before posting if you would rather"
  echo "keep them private."
} > "$D/README.txt"

# ── pack it ──────────────────────────────────────────────────────────────────────────────────────
rm -f "$OUT"
if tar -czf "$OUT" -C "$STAGE" arco-support 2>/dev/null; then
  say "  bundle:  $OUT  ($(du -h "$OUT" | cut -f1), ${HITS} line(s) blanked)"
  say "  Mainsail: sidebar -> Machine -> $(basename "$OUT") -> download"
  say "  Not blanked: your Wi-Fi network's name, the host name and local IP addresses (README.txt says where)."
  exit 0
fi
say "  FAILED to write $OUT"
exit 1
