#!/bin/bash
# optimize-boot.sh — run as root (called via sudo from the System-prep step, by arco-firstrun, by the
# root hook after a kit update, and by repair-guards.sh).
#
# KIAUH installs klipper.service + moonraker.service tied to network-online.target
# (klipper: After=; moonraker: Requires= AND After=). Neither needs the network to run:
# Klipper only talks to the local MCUs, and Moonraker + the display host (arcoscreen) talk over
# localhost (127.0.0.1:7125). On this board network-online (WiFi DHCP) isn't reached until
# ~13s into boot, so the After= held both services back (~1s, as much boot time as is safely
# recoverable — the rest is the inherent MCU connect).
#
# We comment out EVERY network-online dependency line (After/Requires/Wants):
#   - After=    -> the ~1s boot win (no waiting for WiFi)
#   - Requires= -> robustness: without it, Moonraker survives a network-less boot instead of
#                  being stopped if network-online ever fails (e.g. WiFi down) — the display
#                  keeps working over localhost.
#
# NOTE: a systemd drop-in with an empty "After=" does NOT reset the list on this systemd
# version — the line has to be edited in the unit file itself. A Klipper/Moonraker reinstall
# via KIAUH would re-add it; just re-run this (or the whole System-prep) afterwards. Idempotent.
set -uo pipefail
# Overridable so the drop-in logic can be exercised against a fake tree. Nothing but a test ever sets
# it: the cleanup below deletes unit files and drop-ins, and "it looked right when I read it" is not
# how this project has been finding its bugs.
SD="${ARCO_SYSTEMD_DIR:-/etc/systemd/system}"

# THE OWNER'S HOME, DERIVED — never $HOME. systemd does not set HOME for root services, and firstrun
# runs this script directly (`bash optimize-boot.sh`), not through a login shell. With `set -u` the first
# $HOME reference therefore aborted the entire script part-way, and every guard after that point was
# silently never installed: on two consecutive flashes the printer came up with the first guards only,
# without the rest and without the moonraker update-manager drop-in, and nothing said why.
#
# It took a log on the USB stick to see it, because journald here is volatile and firstrun reboots.
# An earlier attempt to reproduce it ran the script under `env -i HOME=/root` — which supplied the
# very variable that was missing, and so proved the opposite of what it was asked.
KITDIR="$(cd "$(dirname "$0")/.." && pwd)"          # <home>/arco-unbound
AHOME="$(dirname "$KITDIR")"
AUSER="$(stat -c%U "$KITDIR" 2>/dev/null || echo mks)"
# Set once, here, where it cannot be skipped. It used to be assigned only inside the `if` blocks that
# used it -- under `set -u` that is a variable which exists only when some earlier branch happened to
# run, the identical shape as the $HOME failure above.
SELFDIR="$(cd "$(dirname "$0")" && pwd)"

# ── failed steps ─────────────────────────────────────────────────────────────────────────────────
# The run ends by stamping .arco-reconcile-done with the kit's commit, and that stamp tells
# apply-reconcile-check.sh "the root side of this kit is in place". It used to be written however the
# run went, so a drop-in that could not be written stayed missing until the next kit update. Every
# install(1) below goes through this wrapper, the WARN branches count themselves, and the stamp is only
# written when nothing failed -- otherwise the next klipper start arms the reconcile again.
FAILS=0
step_failed(){ FAILS=$((FAILS + 1)); }
# ── writing into the owner's folders (2026-12-14, audit 5 S5-5) ──────────────────────────────────
# This runs as root, and the home, printer_data and the logs belong to the printer's user. root writing there with
# tools that follow links (printf >, chown, git config --file) lets a link the user put in place beforehand turn
# the write into one on any file of the system: the reconcile stamp below, written and then handed over with
# chown, could have been /usr/local/sbin/arco-privacy. So those writes are done AS the owner, and a link then
# leads only where the owner may write anyway. Not as root (the tests, a run by hand as the owner): as before.
as_owner(){
  if [ "$(id -u)" = 0 ] && [ "$AUSER" != root ] && command -v runuser >/dev/null 2>&1; then
    runuser -u "$AUSER" -- "$@"
  else
    "$@"
  fi
}
# stdin -> $1, written by the owner. A leftover the owner cannot write (root's, from an older kit) is removed
# first; rm takes the name away and follows no link.
owner_write(){
  if [ -e "$1" ] && [ ! -L "$1" ] && [ "$(stat -c %U "$1" 2>/dev/null)" != "$AUSER" ]; then
    rm -f "$1" 2>/dev/null
  fi
  as_owner tee "$1" >/dev/null
}

install(){
  command install "$@" && return 0
  local rc=$?
  step_failed
  echo "  FAILED: install $*" >&2
  return "$rc"
}

# ── the off switch only works if the writer respects it ──────────────────────────────────────────
# 🔴 guards-toggle.sh turns a guard off by renaming NN-x.conf to NN-x.conf.disabled, and this script
# once rewrote every drop-in unconditionally. So every kit update quietly put back what the owner had
# switched off, because the root hook (root-hook.sh) fires this script on the boot after an update,
# and check-guards.sh --fix runs it too. Afterwards BOTH readers reported the guard as on, since both
# test .conf before .conf.disabled -- so the owner was not even told. A switch that flips itself back
# is worse than no switch, and check-guards.sh promises in writing that --fix will not do this.
#
# The heredoc must still be consumed when we stand aside, or the shell hands its body to whatever
# runs next.
dropin(){
  if [ -e "$1.disabled" ]; then
    cat >/dev/null
    _dropin_wrote=0
    echo "  $(basename "$1"): switched off by the owner — left alone"
    return 0
  fi
  install -Dm644 /dev/stdin "$1"
  _dropin_wrote=1
}
# Every caller reports "installed" on the line after its heredoc, and that line has to answer to the
# helper -- otherwise the log claims both "left alone" and "installed" for the same file. Nothing
# machine-parses this output, but a bug report is read by a person, and a log that contradicts itself
# is what sends the reader down the wrong path.
wrote(){ [ "${_dropin_wrote:-1}" = 1 ]; }

# ── ONE RUN AT A TIME ────────────────────────────────────────────────────────────────────────────
# Three callers can fire within a minute of each other: the root hook's detached `systemd-run` for an
# armed reconcile, the boot-time guard repair, and an owner at an SSH prompt. A full run takes up to a
# minute, so "they will not overlap" is not true and was never checked.
#
# Two at once is not merely wasteful. Most of what this writes is a small install(1) and survives any
# interleaving, but the parts that are not atomic do not: `git checkout HEAD -- klippy/mcu.py` below
# contends on index.lock, and the loser takes the "could not restore mcu.py, Klipper updates stay
# blocked" branch — turning a redundant run into a printer that cannot update. Same for the sed -i
# edits further down.
#
# REFUSE rather than wait. Waiting would only move the second full run later and pay its cost anyway;
# the work is already being done by whoever holds the lock. And the lock is taken HERE, in the one
# place all callers pass through, rather than in each of them: a caller that holds it while starting
# this script would deadlock against its own child.
# [ -w /run ] first: `exec 9>` on a path we cannot open kills a non-interactive shell outright, and
# `|| true` does not catch it. Root can always write /run; a non-root caller skips the lock and fails
# on the first install(1) anyway, which is the honest error rather than a bogus "already running".
if command -v flock >/dev/null 2>&1 && [ -w /run ]; then
  exec 9>/run/arco-optimize-boot.lock
  if ! flock -n 9; then
    echo "  another optimize-boot run is in progress — leaving the work to it."
    # 75, not 0: repair-guards.sh decides "did the repair take?" by re-testing the damage, so a run
    # that never started looked exactly like one that failed -- and it then recorded the damage
    # signature as unrepairable, suppressing the genuine repair for that kit commit. EX_TEMPFAIL says
    # "not attempted", which is a different thing from "attempted and did not work".
    exit 75
  fi
fi
changed=0
for unit in klipper.service moonraker.service; do
  f="$SD/$unit"
  [ -f "$f" ] || { echo "  $unit: not found (skipped)"; continue; }
  n=$(grep -cE '^(After|Requires|Wants)=network-online\.target[[:space:]]*$' "$f" 2>/dev/null || true)
  if [ "${n:-0}" -gt 0 ]; then
    sed -i -E 's@^(After|Requires|Wants)=network-online\.target[[:space:]]*$@#&  # arco: local MCUs / localhost, no WiFi wait@' "$f"
    echo "  $unit: commented $n network-online dependency line(s)"
    changed=1
  elif grep -qE '^#(After|Requires|Wants)=network-online' "$f"; then
    echo "  $unit: already done"
  else
    echo "  $unit: no network-online dependency (nothing to do)"
  fi
done
[ "$changed" = 1 ] && { systemctl daemon-reload; echo "  daemon-reload"; }

# ── Leftovers of the older Arco Unleashed kit ────────────────────────────────────────────────────
# A printer that ran Arco Unleashed carries guards, units and files for software Arco Unbound does not
# have. Each one either points at a script that no longer exists -- a guard that fails on every klipper
# start -- or keeps a service around that has nothing left to serve. Removed here, on every run; on a
# printer that never had them each test is a single stat.
#
# The .conf.disabled twins go too: Unbound never installs those guards again, so the owner's "off" has
# nothing left to protect, and a .disabled file for a guard that cannot exist only confuses the
# guard screens.
_old_rm=0
for _g in 13-arco-phrozen-restore 14-arco-core-restore 17-arco-config-patches 18-arco-phrozen-patches \
          21-kaos-guard 23-arco-test-print; do
  for _x in "$SD/klipper.service.d/$_g.conf" "$SD/klipper.service.d/$_g.conf.disabled"; do
    if [ -e "$_x" ]; then rm -f "$_x"; _old_rm=1; echo "  removed old drop-in $(basename "$_x")"; fi
  done
done
# Drop-in 19 changes name and loses its first job (/etc/ImageId.json); the root hook is what it still
# did besides. An owner who had switched the old 19 off had switched that hook off with it, so the off
# state is carried over to the new name instead of being silently undone.
_old19="$SD/klipper.service.d/19-arco-imageid.conf"
_new19="$SD/klipper.service.d/19-arco-root-hook.conf"
if [ -e "$_old19.disabled" ] && [ ! -e "$_new19" ] && [ ! -e "$_new19.disabled" ]; then
  printf '[Service]\nExecStartPre=+-/usr/bin/timeout 30 /bin/bash %s/root-hook.sh\n' "$SELFDIR" > "$_new19.disabled"
  echo "  19-arco-imageid was switched off -> 19-arco-root-hook stays off (guards-toggle: root_hook)"
fi
for _x in "$_old19" "$_old19.disabled"; do
  if [ -e "$_x" ]; then rm -f "$_x"; _old_rm=1; echo "  removed old drop-in $(basename "$_x")"; fi
done
# Old display stack drop-ins (CPU affinity, LD_PRELOAD relay). The manager-wide fence below still
# keeps anything that is left of it off the real-time cores.
if [ -d "$SD/KlipperScreen.service.d" ]; then
  rm -rf "$SD/KlipperScreen.service.d"; _old_rm=1; echo "  removed old drop-in directory KlipperScreen.service.d"
fi
# Units of the old display stack and of the old kit. arco-console-filters.service is not gone, it is
# renamed: arco-web-seeds.service below does what it still did (macro groups, Fluidd card).
for _u in arco-splash.service arco-wsrelay.service arco-voronfdm-watchdog.timer arco-voronfdm-watchdog.service \
          arco-reprint-bridge.service arco-console-filters.service; do
  [ -e "$SD/$_u" ] || continue
  systemctl disable --now "$_u" >/dev/null 2>&1 || true
  rm -f "$SD/$_u"; _old_rm=1; echo "  removed old unit $_u"
done
# The Unleashed first-boot unit, recognised by where it points; Unbound's own arco-firstrun.service
# has the same name and is left alone.
if [ -f "$SD/arco-firstrun.service" ] && grep -q '/arco-unleashed/' "$SD/arco-firstrun.service" 2>/dev/null; then
  systemctl disable arco-firstrun.service >/dev/null 2>&1 || true
  rm -f "$SD/arco-firstrun.service"; _old_rm=1; echo "  removed the old kit's arco-firstrun.service"
fi
for _x in /etc/ImageId.json /var/lib/arco-unleashed/phrozen-consent /etc/logrotate.d/arco-vfdm-capture \
          /etc/update-motd.d/05-arco-unleashed /etc/arco-unleashed.motd; do
  if [ -e "$_x" ]; then rm -f "$_x"; _old_rm=1; echo "  removed $_x"; fi
done
[ "$_old_rm" = 1 ] && { systemctl daemon-reload 2>/dev/null || true; echo "  old kit leftovers cleaned up"; }

# klippy scheduling priority: Nice=-19 so the host scheduler favours Klipper under a sudden load burst
# (helps avoid "MCU: Timer too close"). A drop-in survives a KIAUH reinstall of the unit body. Idempotent.
if [ -f "$SD/klipper.service" ]; then
  dropin "$SD/klipper.service.d/arco-nice.conf" <<'EOF'
[Service]
Nice=-19
EOF
  systemctl daemon-reload 2>/dev/null || true
  wrote && echo "  klipper: Nice=-19 drop-in installed"
fi

# MCU host timing: RETIRED as a file patch. It used to sed three values into klippy/mcu.py before every
# klipper start, which worked -- but mcu.py is TRACKED by Klipper, so the repo was permanently dirty and
# Moonraker refuses to update a dirty repo ("Update aborted, repo has been modified"). The printer could
# therefore never take a Klipper update at all. The same values now come from the untracked extra
# klippy/extras/arco_mcu_timing.py (installed by apply-arco-extras.sh, enabled via [arco_mcu_timing]),
# which leaves Klipper's tree pristine.
#
# Migration for printers built before this: drop the old ExecStartPre and put mcu.py back the way Klipper
# shipped it -- otherwise the guard keeps re-dirtying the repo on every start and nothing is gained.
# Only touched when the file really is our patched version, so a Klipper that legitimately changed those
# lines is never clobbered.
# The nice drop-in used to be called 10-arco-nice.conf. Both names set the same thing, so a printer that
# has seen both just carries a harmless duplicate — but "harmless duplicate" is how a config becomes
# unreadable. Drop the old name once the current one exists.
[ -f "$SD/klipper.service.d/arco-nice.conf" ] && rm -f "$SD/klipper.service.d/10-arco-nice.conf"

if [ -f "$SD/klipper.service.d/15-arco-mcu-timing.conf" ]; then
  rm -f "$SD/klipper.service.d/15-arco-mcu-timing.conf"
  systemctl daemon-reload 2>/dev/null || true
  echo "  klipper: removed the old mcu.py timing ExecStartPre (superseded by [arco_mcu_timing])"
fi
_MCU="$AHOME/klipper/klippy/mcu.py"
if [ -f "$_MCU" ] && grep -q '^    TIMEOUT_TIME = 10.0$' "$_MCU" 2>/dev/null; then
  if git -C "$AHOME/klipper" checkout HEAD -- klippy/mcu.py 2>/dev/null; then
    echo "  klipper: mcu.py restored to pristine — repo is clean again, updates are possible"
  else
    echo "  klipper: WARN could not restore mcu.py; repo stays dirty and Klipper updates stay blocked"
    step_failed
  fi
fi

# ── The self-heal guards ─────────────────────────────────────────────────────────────────────────
# Every guard is called through its interpreter (/bin/bash <script>) rather than by path, so a kit
# whose files lost the exec bit -- a flat copy, a tarball, a checkout made on Windows -- still runs its
# guards instead of failing every one of them with 203/EXEC.

# Arco Unbound's own Klipper extras (the arco_ams package, arco_mcu_timing, ...): installed as COPIES
# into klippy/extras before EVERY klipper start. They are untracked in Klipper's tree, so Moonraker's
# "hard recover" (git reset --hard + git clean) and a re-clone delete them -- and printer.cfg declares
# [arco_ams], so klippy would then refuse the config outright. Running before every start also keeps
# the installed copies in step with the kit after an update. '-' = non-fatal; runs once per start.
if [ -f "$SD/klipper.service" ]; then
  dropin "$SD/klipper.service.d/16-arco-extras.conf" <<EOF
[Service]
ExecStartPre=-/usr/bin/timeout 30 /bin/bash $SELFDIR/apply-arco-extras.sh
EOF
  systemctl daemon-reload 2>/dev/null || true
  wrote && echo "  klipper: arco extras install (ExecStartPre) installed"
fi

# The root hook. The only guard with the '+' prefix, i.e. the only one that runs as root, and the only
# way a kit update -- which arrives as the printer user -- gets its root-side work done without
# somebody opening an SSH session: it arms the reconcile when the kit moved and starts this script
# detached when it is armed. See root-hook.sh. '+-': the hook exits 0 by design, but a timeout (124) or a
# missing script (127) must not keep Klipper from starting; systemd takes the prefixes in any order.
if [ -f "$SD/klipper.service" ]; then
  dropin "$SD/klipper.service.d/19-arco-root-hook.conf" <<EOF
[Service]
ExecStartPre=+-/usr/bin/timeout 30 /bin/bash $SELFDIR/root-hook.sh
EOF
  systemctl daemon-reload 2>/dev/null || true
  wrote && echo "  klipper: root hook (ExecStartPre, root) installed"
fi

# AddOn.cfg feature delivery. New features ship as new #@FEAT blocks, and AddOn.cfg is never regenerated
# on a printer that already has one -- it holds the owner's settings. The merge used to run only from
# selfupdate.sh, which Moonraker's update manager does not use: a web-interface update is a plain
# `git pull`, so the browser button delivered the scripts and skipped the config entirely. As a guard it
# runs whichever way the update arrived. Numbered 24 so it comes after 16 (extras are on disk before a
# block that declares them arrives). When there is nothing new, which is every boot but a handful, the
# wrapper starts python only for the short compare of the pieces the kit owns during the beta (addon_merge.py,
# KIT_OWNED: the update console and support_bundle, refreshed whatever was edited in them). '-' = non-fatal.
if [ -f "$SD/klipper.service" ] && [ -f "$SELFDIR/apply-addon-merge.sh" ]; then
  dropin "$SD/klipper.service.d/24-arco-addon-merge.conf" <<EOF
[Service]
ExecStartPre=-/usr/bin/timeout 30 /bin/bash $SELFDIR/apply-addon-merge.sh
EOF
  systemctl daemon-reload 2>/dev/null || true
  wrote && echo "  klipper: AddOn.cfg feature-merge guard (ExecStartPre) installed"
fi

# Moonraker update-manager entry. The only guard on moonraker.service rather than klipper -- it edits
# moonraker.conf, which only Moonraker reads, and an ExecStartPre there lands the change before it is
# read. That also makes it self-healing against anything that replaces the config (a restore from an
# old backup, for one): the entry is back on the next Moonraker start, including the one Moonraker
# performs after updating itself. The script decides for itself whether the entry belongs there at
# all -- see its header; it is a no-op while the kit is a flat copy.
if [ -f "$SD/moonraker.service" ]; then
  dropin "$SD/moonraker.service.d/22-arco-update-manager.conf" <<EOF
[Service]
ExecStartPre=-/usr/bin/timeout 20 /bin/bash $SELFDIR/apply-update-manager.sh
EOF
  systemctl daemon-reload 2>/dev/null || true
  wrote && echo "  moonraker: update-manager entry guard (ExecStartPre) installed"
fi

# ── Real-time isolation for the Klipper step generator (40k-accel headroom) ──
# klippy -> CPU2+3, klipper-mcu -> CPU2 (with the F407 USB IRQ and the toolhead UART IRQ), background -> CPU0-1.
# TWO cores for klippy, not one (measured on the test printer, 2026-11-22, in a tuning run): klippy's Python
# main thread alone fills a core at high command rates, and whatever shares that core with it -- the serial
# threads to the MCUs, the per-stepper step-generation threads Klipper runs since 2025 -- comes too late: the
# F407 reports "Timer too close". 0.1 mm circles at 400 mm/s failed every time on CPU3 alone and held 18 of 18
# on CPU2+3; pinning single threads by hand (serial or stepper threads on their own core) failed too. The
# kernel spreading klippy over two cores is what works. The fence itself stays: with services allowed on all
# cores, homing under load died with "Communication timeout during homing".
# Drop-ins survive a KIAUH unit-body reinstall; re-run this if KIAUH ever rewrites a unit. Idempotent.
# WRITTEN OUT, NOT LOOPED — and through dropin() like every other drop-in in this file. A loop that
# builds the path from a variable leaves the full path nowhere in this script's text, and
# repair-guards.sh finds what to watch by READING this script -- so it could not see the CPU fence at
# all: a truncated copy of it would have cost klippy its reserved core with every checker still
# reporting health. Going through dropin() also means an owner who disables one of these gets the same
# treatment as everywhere else.
if [ -f "$SD/klipper.service" ]; then
  dropin "$SD/klipper.service.d/20-arco-affinity.conf" <<'EOF'
[Service]
CPUAffinity=2 3
EOF
fi
if [ -f "$SD/klipper-mcu.service" ]; then
  dropin "$SD/klipper-mcu.service.d/20-arco-affinity.conf" <<'EOF'
[Service]
CPUAffinity=2
EOF
fi
if [ -f "$SD/moonraker.service" ]; then
  dropin "$SD/moonraker.service.d/20-arco-affinity.conf" <<'EOF'
[Service]
CPUAffinity=0 1
EOF
fi
if [ -f "$SD/crowsnest.service" ]; then
  dropin "$SD/crowsnest.service.d/20-arco-affinity.conf" <<'EOF'
[Service]
CPUAffinity=0 1
EOF
fi
echo "  affinity drop-ins installed (klippy->CPU2+3, klipper-mcu->CPU2, background->CPU0-1)"

# ...and the other half of the lines above: pinning klippy TO CPU3 and klipper-mcu TO CPU2 never kept
# anyone else OFF those cores. With no manager default every unit may roam all four, so nginx, chronyd,
# cron, journald, sshd and the display host -- none of which we ship a drop-in for -- land wherever.
# Measured on hardware: a background relay service at ~4% ON CPU3, MCU perfectly healthy (retransmit 9,
# mcu_task_avg 4µs), Klipper dead with "Timer too close" at homing. "background -> CPU0-1" was the stated
# design for weeks; nothing enforced it. This does.
#
# The value must match that design EXACTLY: 0 1, not 0 1 2. Fencing to "0 1 2" looks harmless but hands
# every service klipper-mcu's core — measured: Spoolman's uvicorn, four nginx workers and journald all
# sharing CPU2 with the F407 comms, and homing died again the moment one more service (Spoolman) joined.
# Delaying the MCU link starves the step queue exactly like delaying klippy does.
# Each of the four cores has one job: 0+1 everything, 2 the F407 link, 3 the step generator.
#
# klipper's and klipper-mcu's own CPUAffinity= drop-ins override this default, which is what puts them on
# their reserved cores. Covers anything installed later (user services included -- user@.service is a
# system unit) with no new drop-in to remember.
# TWO TRAPS: read ONLY when PID 1 starts — daemon-reexec does nothing, it needs a REBOOT; and systemd 252
# does not expose it, `systemctl show --property=CPUAffinity` prints nothing even when active. The only
# honest check is `taskset -cp 1` (must be 0-1). Kernel threads ignore it — that is arco-wq-cpumask's job.
install -Dm644 /dev/stdin /etc/systemd/system.conf.d/arco-affinity.conf <<'EOF'
[Manager]
CPUAffinity=0 1
EOF
echo "  manager-wide CPUAffinity=0 1 installed (leaves CPU2+3 to klippy and klipper-mcu; needs a reboot)"

# THE PRICE OF THE FENCE, AND WHAT TO DO ABOUT IT. The fence above is not negotiable -- it is what keeps
# "Timer too close" away -- but it means every service on this printer shares TWO cores while two sit
# reserved. A load average that looks mild against four cores is not mild: 1.67 measured on 2026-08-12
# is ~83% of what is actually available, and it showed as an ssh banner taking 7.5-9.9 s for the first
# five minutes after a flash. Same machine, 170 ms once the burst was over.
#
# The burst is Moonraker's own startup update check -- git fetches plus PackageKit. Worth being precise
# about the blame: arco-update-refresh was suspected first and is innocent. Its log that boot reads
# "nudge timed out - moonraker is busy with its own check" twice, so both of our POSTs were refused and
# contributed nothing; delaying or dropping them would change nothing at all. The work happens either
# way. What can change is who yields, and on two cores that is the only lever there is.
#
# So: PackageKit down, ssh up. Not moonraker -- the display host talks to it, and throttling it would
# move the stutter from the console to the display, which is worse. Nothing here touches CPU2 or CPU3,
# the affinities, or klipper in any way; it only orders the queue on the two cores that were already
# shared.
# WHAT ACTUALLY CARRIES THIS, checked rather than assumed. CPUWeight needs the cpu controller in
# system.slice and this image has it (cgroup2, controllers "cpu memory pids"); without it the line would
# be ignored in silence. IOSchedulingClass=idle, on the other hand, does NOTHING on this board, and the
# honest place to say so is beside it: /sys/block/mmcblk1/queue/scheduler is [none], and `none` ignores
# ioprio classes entirely. Only the USB stick runs bfq, and PackageKit never writes there. It stays
# because it costs nothing and would take effect under a different scheduler, but every bit of the
# measured improvement comes from Nice=10 and CPUWeight=20.
install -Dm644 /dev/stdin /etc/systemd/system/packagekit.service.d/20-arco-background.conf <<'EOF'
[Service]
Nice=10
IOSchedulingClass=idle
CPUWeight=20
EOF
install -Dm644 /dev/stdin /etc/systemd/system/ssh.service.d/20-arco-interactive.conf <<'EOF'
[Service]
CPUWeight=300
EOF
# ...and user.slice, which is the half of it that is easy to miss. ssh.service covers the LOGIN -- the
# pre-auth child that sends the banner lives in its cgroup -- but the shell you get afterwards does not:
# it is moved to /user.slice/user-1000.slice/session-N.scope. Weighting only ssh.service would have made
# connecting fast and left the console exactly as slow, which was the actual complaint.
#
# Safe here specifically because of the fence above: a logged-in human now outranks background
# maintenance on cores 0-1, while klippy and the MCU links on CPU2+3 are untouchable
# either way. Without the fence this would be a bad idea; with it, the print cannot be affected by what
# somebody does in a shell. (The display host is a user service of the printer user and lives in
# user.slice too, so it shares this weight -- which is the right side of the queue for it.)
install -Dm644 /dev/stdin /etc/systemd/system/user.slice.d/20-arco-interactive.conf <<'EOF'
[Slice]
CPUWeight=300
EOF
systemctl daemon-reload 2>/dev/null || true
echo "  background work yields to the console (packagekit nice+idle-IO, ssh + user.slice weight 300)"

# Webcam: bound how far a viewer may fall behind. Every Arco has the same Sonix UVC camera and the same
# BCM43430 radio, so every Arco has the same arithmetic: the camera emits ~146 KB per 720p frame with no
# quality control to turn down (it exposes none), and the SoC has no JPEG encoder to re-compress with --
# only decoders. One viewer therefore costs 16-21 Mbit/s of a link that carries 37. Two viewers do not fit.
#
# The default tcp_wmem ceiling of 4 MB lets a single slow viewer queue 28 frames. Measured during a print
# with three browser tabs open: 1.6 MB backed up per connection, the picture running ~0.7 s behind and
# drifting, then the browser giving up and reconnecting -- while a fourth viewer was starved down to
# 0.4 fps because the others had already claimed the buffers.
#
# 1 MB is the measured optimum, not a guess. Under four viewers, against the 4 MB default: throughput
# unchanged (36.3 vs 37.3 Mbit/s), latency down from 0.7 s to 0.18-0.28 s, and the bandwidth shared fairly
# (5.7/7.4/11.5 fps) instead of one viewer being starved. A single viewer gets 26 fps at 0.13 s.
#
# Do NOT tighten this further. 256 KB was tried and cost two thirds of the throughput (11.3 Mbit/s,
# 9.7 frames/s total): camera-streamer serves every viewer from one capture loop and does not release a
# capture buffer until the frame is written, so too small a socket buffer stalls the capture itself and
# starves everyone. The generous buffer is what decouples the loop from a slow client; the point here is
# only to stop it from becoming a latency reservoir.
#
# Global rather than per-listener on purpose: the ceiling is the autotuner's upper bound, not an
# allocation, and 1 MB is ~20x this LAN's bandwidth-delay product -- nothing else (ssh, uploads, an eMMC
# backup over scp) can notice it.
install -Dm644 /dev/stdin /etc/sysctl.d/98-arco-webcam.conf <<'EOF'
# Cap how many frames a slow webcam viewer may queue. See optimize-boot.sh for the measurements.
net.ipv4.tcp_wmem = 4096 16384 1048576
EOF
sysctl -q -p /etc/sysctl.d/98-arco-webcam.conf 2>/dev/null || true
echo "  webcam: viewer backlog capped at 1 MB (~7 frames) instead of 4 MB (~28)"

# A short way into the setup menu: `unbound` instead of the full path. The menu is the one thing a new
# owner is told to open, and it was a 45-character line to retype every time.
#
# A WRAPPER, deliberately not a symlink. unbound_setup.sh finds its own library with
# `DIR="$(cd "$(dirname "$0")" && pwd)"; source "$DIR/_arco-lib.sh"` and never calls readlink -- through a
# symlink, $0 is /usr/local/bin/unbound, so it would look for _arco-lib.sh there and abort on the first
# line. Writing the path out costs two lines and cannot break that way.
#
# The kit is located from SUDO_USER, never from $HOME. Under `sudo unbound` HOME is /root, and a kit
# that is not there would send the wrapper to a path that does not exist. /home/mks stays as the
# fallback for the factory user.
install -Dm755 /dev/stdin /usr/local/bin/unbound <<'EOF'
#!/bin/sh
# Arco Unbound setup menu. Generated by optimize-boot.sh — change it there, not here.
if [ -n "${SUDO_USER:-}" ]; then
  home=$(getent passwd "$SUDO_USER" | cut -d: -f6)
else
  home="${HOME:-}"
fi
for kit in "$home/arco-unbound" /home/mks/arco-unbound; do
  [ -f "$kit/scripts/unbound_setup.sh" ] && exec bash "$kit/scripts/unbound_setup.sh" "$@"
done
echo "unbound: no kit found (looked in $home/arco-unbound and /home/mks/arco-unbound)" >&2
exit 1
EOF
# The old name keeps working for anyone who learned it, and says on every call what the new one is.
# Written unconditionally: it replaces the old kit's wrapper of the same name, which points at a
# directory that no longer exists.
install -Dm755 /dev/stdin /usr/local/bin/unleashed <<'EOF'
#!/bin/sh
# Old name of the Arco Unbound setup menu. Generated by optimize-boot.sh — change it there, not here.
echo "renamed: use unbound" >&2
exec /usr/local/bin/unbound "$@"
EOF

# ...and tell people it exists: the SSH login banner. Written whole from here on every run, so a kit
# update corrects the banner of a printer already in the field.
#
# /etc/update-motd.d scripts run under /bin/sh, which is dash here. dash's printf implements only POSIX
# escapes, so \xHH does nothing and the bytes are printed verbatim -- an SSH login once showed a literal
# "\xc2\xb7" where a separator dot belonged. Non-ASCII in a printf FORMAT is therefore written in octal
# (\302\267 is U+00B7 MIDDLE DOT), which POSIX printf guarantees.
#
# The version is the kit's VERSION file, read here (as root, with safe.directory for git) rather than
# at every login: a git process per SSH login is worth avoiding, and git as the wrong user would refuse
# the clone as "dubious ownership" and print that instead of a banner. A kit update re-runs this script
# (reconcile), so the version follows the kit. git describe is only an addition, shown when it says
# something else: the last tag can be releases behind (v1.0.6 on a kit that is 1.0.8), so on its own it
# named the wrong version. Without a VERSION file it is the tag, as before. The CHANNEL is read at
# login from .git/HEAD with one sed, because channel.sh can move it at any time: main is stable, beta
# and alpha are themselves. A flat copy has no .git and a detached HEAD holds a sha, not a ref -- both
# read as stable.
_ver="$(head -n 1 "$KITDIR/VERSION" 2>/dev/null | tr -dc 'A-Za-z0-9._+-')"
_desc="$(git -c safe.directory='*' -C "$KITDIR" describe --tags 2>/dev/null | head -n 1 | tr -dc 'A-Za-z0-9._+-')"
if [ -n "$_ver" ]; then
  if [ -n "$_desc" ] && [ "$_desc" != "v$_ver" ] && [ "$_desc" != "$_ver" ]; then _ver="$_ver ($_desc)"; fi
else
  _ver="$(git -c safe.directory='*' -C "$KITDIR" describe --tags --abbrev=0 2>/dev/null || true)"
  [ -n "$_ver" ] || _ver="$(tr -dc '0-9a-f' < "$KITDIR/.kit-commit" 2>/dev/null | head -c 7)"
  _ver="$(printf '%s' "${_ver:-dev}" | tr -dc 'A-Za-z0-9._+-')"
fi
install -Dm644 /dev/stdin /etc/arco-unbound.motd <<'ART'
 ═════════════════════════════════════════════════════════════════
  █████╗ ██████╗  ██████╗ ██████╗
 ██╔══██╗██╔══██╗██╔════╝██╔═══██╗
 ███████║██████╔╝██║     ██║   ██║
 ██╔══██║██╔══██╗██║     ██║   ██║
 ██║  ██║██║  ██║╚██████╗╚██████╔╝
 ╚═╝  ╚═╝╚═╝  ╚═╝ ╚═════╝ ╚═════╝
 ██╗   ██╗███╗   ██╗██████╗  ██████╗ ██╗   ██╗███╗   ██╗██████╗
 ██║   ██║████╗  ██║██╔══██╗██╔═══██╗██║   ██║████╗  ██║██╔══██╗
 ██║   ██║██╔██╗ ██║██████╔╝██║   ██║██║   ██║██╔██╗ ██║██║  ██║
 ██║   ██║██║╚██╗██║██╔══██╗██║   ██║██║   ██║██║╚██╗██║██║  ██║
 ╚██████╔╝██║ ╚████║██████╔╝╚██████╔╝╚██████╔╝██║ ╚████║██████╔╝
  ╚═════╝ ╚═╝  ╚═══╝╚═════╝  ╚═════╝  ╚═════╝ ╚═╝  ╚═══╝╚═════╝
 ═════════════════════════════════════════════════════════════════
ART
_motd=/etc/update-motd.d/05-arco-unbound
install -Dm755 /dev/stdin "$_motd.arco-new" <<EOF
#!/bin/sh
# Arco Unbound login banner. Generated by optimize-boot.sh — change it there, not here.
printf '\033[1;34m'; cat /etc/arco-unbound.motd; printf '\033[0m\n'
_ch=\$(sed -n "s|^ref: refs/heads/||p" $KITDIR/.git/HEAD 2>/dev/null)
[ "\${_ch:-main}" = main ] && _ch=stable
printf '\033[1;34m   Bookworm Edition %s \302\267 %s\033[0m\n' "$_ver" "\$_ch"
printf '\033[0;37m   Setup menu: \033[1;34munbound\033[0m\n\n'
EOF
if cmp -s "$_motd.arco-new" "$_motd"; then
  rm -f "$_motd.arco-new"
  echo "  console: 'unbound' opens the setup menu"
else
  mv -f "$_motd.arco-new" "$_motd"
  echo "  console: 'unbound' opens the setup menu (login banner written, Bookworm Edition $_ver)"
fi

# numpy/OpenBLAS -> single thread. The input-shaper FFT is post-motion (printer idle) and would otherwise
# spawn one worker per core, stealing the cores klippy + comms need. Bundled scipy-OpenBLAS (cortexa53
# kernel) honours OPENBLAS_NUM_THREADS; the rest are harmless no-ops on aarch64 (no MKL/VECLIB/BLIS).
if [ -f "$SD/klipper.service" ]; then
  dropin "$SD/klipper.service.d/20-arco-numpy.conf" <<'EOF'
[Service]
Environment=OPENBLAS_NUM_THREADS=1
Environment=OMP_NUM_THREADS=1
Environment=MKL_NUM_THREADS=1
Environment=NUMEXPR_NUM_THREADS=1
Environment=VECLIB_MAXIMUM_THREADS=1
Environment=BLIS_NUM_THREADS=1
EOF
  wrote && echo "  numpy single-thread drop-in installed"
fi

# IRQ affinity: keep the F407 USB-comms IRQ (dwc2) and the toolhead UART IRQ (ttyS0, MKS_THR) on CPU2, a
# Klipper core, and shove the hottest background IRQs (dw-mci = WiFi-SDIO ~2400/s, ehci = webcam + AMS)
# onto CPU0-1, off the real-time cores. Matched by IRQ NAME (numbers can differ between units).
# The toolhead IRQ used to be free on all cores and landed on CPU0 with the services: under full load
# (webcam stream, Spoolman, CPU0+1 busy) the stress test then failed at 400 mm/s; on CPU2 or CPU3 it held
# (test printer, 2026-11-22). Klipper keeps all MCUs in step, so a late toolhead answer slows the whole chain.
# The same script switches the CPU's deep idle state (cpu-sleep, 370 us to wake) off on every core
# (2026-11-22: it saves next to nothing, so it is not worth any risk of a late interrupt). No
# measurable gain in the tests, kept as a free precaution; WFI stays. oneshot, re-applies every boot.
install -Dm755 /dev/stdin /usr/local/bin/arco-irq-affinity.sh <<'EOF'
#!/bin/bash
# F407 USB comms -> CPU2 (clean, away from the WiFi-SDIO IRQ that otherwise shares CPU0)
for i in $(awk -F: '/dwc2_hsotg|ff580000\.usb/{gsub(/ /,"",$1);print $1}' /proc/interrupts); do
  echo 2 > /proc/irq/$i/smp_affinity_list 2>/dev/null
done
# toolhead UART (MKS_THR on ttyS0) -> CPU2 too, a Klipper core (not ttyS1: that is the display)
for i in $(awk -F: '/[[:space:]]ttyS0$/{gsub(/ /,"",$1);print $1}' /proc/interrupts); do
  echo 2 > /proc/irq/$i/smp_affinity_list 2>/dev/null
done
# hottest background IRQs (WiFi-SDIO / eMMC + webcam EHCI) -> CPU0-1, off the real-time cores
for i in $(awk -F: '/dw-mci|ehci_hcd|ohci_hcd/{gsub(/ /,"",$1);print $1}' /proc/interrupts); do
  echo 0-1 > /proc/irq/$i/smp_affinity_list 2>/dev/null
done
# deep CPU idle off: every cpuidle state except WFI (here cpu-sleep) disabled on every core
for st in /sys/devices/system/cpu/cpu[0-9]*/cpuidle/state[0-9]*; do
  [ "$(cat "$st/name" 2>/dev/null)" = WFI ] && continue
  echo 1 > "$st/disable" 2>/dev/null
done
logger "arco: IRQ affinity set (F407+toolhead->CPU2, dw-mci/ehci->CPU0-1), deep CPU idle off"
EOF
install -Dm644 /dev/stdin "$SD/arco-irq-affinity.service" <<'EOF'
[Unit]
Description=Arco Unbound - IRQ affinity (F407 USB + toolhead UART->CPU2, background IRQs->CPU0-1), deep CPU idle off
After=multi-user.target klipper.service
[Service]
Type=oneshot
ExecStart=/usr/local/bin/arco-irq-affinity.sh
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
EOF
systemctl enable arco-irq-affinity.service 2>/dev/null || true
# re-run it now: a kit update that changes the script must not wait for the next boot to take effect
systemctl restart --no-block arco-irq-affinity.service 2>/dev/null || true
echo "  IRQ-affinity service installed + enabled"

# Unbound kernel workqueues (esp. the WiFi worker brcmf_wq) IGNORE IRQ smp_affinity and land on ANY core
# by default -- including CPU3, a core klippy reserves for real-time step generation. Under WiFi load
# brcmf_wq on CPU3 preempts klippy -> the F407 sees a step scheduled "too close" -> MCU shutdown during
# homing/printing (MCU + klippy otherwise healthy; the smoking gun is a kworker on CPU3). Restrict the
# global unbound-workqueue cpumask to CPU0-1 -> off klippy and klipper-mcu/F407 comms (CPU2+3).
# oneshot, re-applies every boot. This is a SEPARATE lever from arco-irq-affinity (IRQs vs workqueues).
# ("Unbound" here is the kernel's term for workqueues not bound to a CPU, not the product name.)
install -Dm755 /dev/stdin /usr/local/bin/arco-wq-cpumask.sh <<'EOF'
#!/bin/bash
# Keep unbound workqueues (e.g. WiFi brcmf_wq) off the real-time cores. cpumask 3 = CPU0 + CPU1.
echo 3 > /sys/devices/virtual/workqueue/cpumask           2>/dev/null || true
echo 3 > /sys/devices/virtual/workqueue/writeback/cpumask 2>/dev/null || true
logger "arco: unbound workqueue cpumask -> CPU0-1 (off real-time cores)"
EOF
install -Dm644 /dev/stdin "$SD/arco-wq-cpumask.service" <<'EOF'
[Unit]
Description=Arco Unbound - kernel workqueue cpumask off real-time cores (CPU0-1)
After=multi-user.target
[Service]
Type=oneshot
ExecStart=/usr/local/bin/arco-wq-cpumask.sh
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
EOF
systemctl enable arco-wq-cpumask.service 2>/dev/null || true
echo "  workqueue-cpumask service installed + enabled (brcmf_wq off CPU2/3)"

# CPU governor -> performance. The unit file carries the reasoning (DVFS ramp-lag at a move start starves
# the F407 step queue at 40k accel). Installed from the kit and kept current, so a kit update that
# changes it reaches printers already in the field; cmp-gated, a no-op when nothing changed.
if [ -f "$KITDIR/system/arco-cpu-governor.service" ]; then
  if ! cmp -s "$KITDIR/system/arco-cpu-governor.service" "$SD/arco-cpu-governor.service"; then
    install -Dm644 "$KITDIR/system/arco-cpu-governor.service" "$SD/arco-cpu-governor.service"
    systemctl daemon-reload 2>/dev/null || true
    systemctl start --no-block arco-cpu-governor.service 2>/dev/null || true
    echo "  CPU governor service installed (performance)"
  fi
  systemctl enable arco-cpu-governor.service >/dev/null 2>&1 || true
fi

# SSH host keys: the image ships WITHOUT them on purpose (the image build strips /etc/ssh/ssh_host_*, or
# every printer in the field would share one identity and no host-key warning would mean anything). Distros
# that strip them ship a regeneration unit to match -- this base image does NOT (nothing in any unit or init
# script calls ssh-keygen), so without this, the ONLY thing creating them is arco-firstrun's first stage.
# That runs After=network.target, i.e. alongside/after sshd's own first start attempt: sshd finds no keys,
# its ExecStartPre=sshd -t fails, Restart=on-failure burns through the start limit in under a second, and
# the unit is refused until reset-failed -- so a later "systemctl restart ssh" cannot revive it. SSH is then
# silently dead for that whole boot. Generate the keys BEFORE sshd is ever started instead, so none of that
# race exists. ConditionPathExists=! makes it a no-op once keys are present (a skipped condition still
# satisfies the Before= ordering, so sshd is never held up).
install -Dm644 /dev/stdin "$SD/arco-ssh-hostkeys.service" <<'EOF'
[Unit]
Description=Arco Unbound - generate SSH host keys before sshd (image ships without them)
Before=ssh.service sshd.service
After=local-fs.target
ConditionPathExists=!/etc/ssh/ssh_host_ed25519_key
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/ssh-keygen -A
[Install]
WantedBy=multi-user.target
EOF
systemctl enable arco-ssh-hostkeys.service 2>/dev/null || true
echo "  ssh-hostkey service installed + enabled (generates keys before sshd's first start)"

# F407 USB MCU: never autosuspend (prevents "Got EOF when reading from device" / MCU shutdown at idle).
# Host-side udev rule keyed to the standard Klipper USB-serial VID:PID, so it survives any F407 reflash
# (the rule re-applies on every USB connect). Idempotent.
install -Dm644 /dev/stdin /etc/udev/rules.d/99-arco-f407-no-suspend.rules <<'EOF'
# Arco Unbound: F407 Klipper MCU (1d50:614e) must never USB-autosuspend.
ACTION=="add|change", SUBSYSTEM=="usb", ATTR{idVendor}=="1d50", ATTR{idProduct}=="614e", ATTR{power/control}="on"
EOF
udevadm control --reload-rules 2>/dev/null || true
echo "  F407 USB no-suspend udev rule installed"

# Wired / USB-Ethernet: give it an address.
# systemd-networkd only touches interfaces it has a .network for, and the image ships exactly one:
# 20-wlan.network, Name=wlan0. NetworkManager -- which brought up a wired NIC by itself on the factory
# system -- is disabled here on purpose (one owner for wlan0, no contention). The result was that a USB
# Ethernet adapter enumerated fine, got an interface, and then sat there with no DHCP, no address
# and no route. From the outside that reads as "the adapter stopped being recognised after the
# migration", which sent an owner looking at the dongle and the hub. It was neither: the USB stick
# on the SAME hub mounted normally, which is what proves the hub and the USB path were fine.
# The match is deliberately broad. A USB NIC's name depends on udev's naming policy and on the
# adapter's own MAC, so it can be end0, eth0 or enx<mac>; pinning one name would fix exactly one
# dongle and leave the next owner in the same place. DHCP only -- no static addressing, ever.
_WN="$KITDIR/config/templates/25-wired.network"
if [ ! -f "$_WN" ]; then
  echo "  wired/USB-Ethernet: SKIPPED — $_WN is missing from the kit"
elif cmp -s "$_WN" /etc/systemd/network/25-wired.network; then
  :                                  # already current — say nothing on the happy path
else
  install -Dm644 "$_WN" /etc/systemd/network/25-wired.network
  # Reload rather than restart: restarting systemd-networkd on a printer that is reachable only
  # over WiFi would drop the very connection the operator is using to run this.
  networkctl reload 2>/dev/null || true
  echo "  wired/USB-Ethernet DHCP installed (25-wired.network) — a dongle now gets an address"
fi

# ── Wi-Fi: what the move from NetworkManager to systemd-networkd left behind ───────────────────────
# The image runs systemd-networkd + systemd-resolved + wpa_supplicant@wlan0 and keeps NetworkManager
# disabled on purpose. Everything Wi-Fi-facing that still assumed NetworkManager, or that assumed a
# root-owned control socket was fine, quietly stopped working. All found 2026-08-06.

# 1. wpa_supplicant's control socket is root:root 0750, and the display host (arcoscreen) runs as the
#    printer user and lists networks with wpa_cli. So `wpa_cli -i wlan0 scan_results` answers
#    "Permission denied" and the display's network page stays EMPTY. The user is already in netdev;
#    only the directory never carried the group. Done as ExecStartPost rather than GROUP= in the .conf
#    so the file holding the credentials is never rewritten: getting that wrong costs the printer its
#    network, and there is no easy way back from that.
if [ -f /lib/systemd/system/wpa_supplicant@.service ] || [ -f "$SD/wpa_supplicant@.service" ]; then
  # UMask: the display saves a network with `wpa_cli save_config`, and wpa_supplicant writes that as a new
  # file and renames it over the old one -- with the service's umask (022), i.e. the pre-shared key
  # world-readable at 0644. 0077 keeps it 0600; the ExecStartPost below still opens the control socket to
  # the netdev group. The chmod after this block puts a file already written at 0644 right.
  install -Dm644 /dev/stdin "$SD/wpa_supplicant@wlan0.service.d/10-arco-netdev.conf" <<'EOF'
[Service]
UMask=0077
ExecStartPost=/bin/sh -c 'sleep 1; chgrp -R netdev /run/wpa_supplicant 2>/dev/null; chmod 750 /run/wpa_supplicant 2>/dev/null; chmod g+rw /run/wpa_supplicant/* 2>/dev/null; true'
EOF
  # Apply it to the RUNNING supplicant too. Restarting it would drop the very connection an owner is
  # most likely running this over, and these are permissions on a runtime directory -- nothing to lose.
  if [ -d /run/wpa_supplicant ]; then
    chgrp -R netdev /run/wpa_supplicant 2>/dev/null || true
    chmod 750 /run/wpa_supplicant 2>/dev/null || true
    chmod g+rw /run/wpa_supplicant/* 2>/dev/null || true
  fi
  for _wc in /etc/wpa_supplicant/wpa_supplicant-wlan0.conf /etc/wpa_supplicant/wpa_supplicant.conf; do
    [ -f "$_wc" ] && [ ! -L "$_wc" ] && chmod 600 "$_wc" 2>/dev/null || true
  done
  echo "  wpa_supplicant: ctrl-interface group netdev (display can list networks now, no restart needed)"
fi

# 2. No fallback nameserver. A router that hands out DHCP without a DNS server takes the printer off the
#    internet completely -- update manager "INVALID", and `apt` cannot fetch stm32flash for the MCU
#    flash, which is the one step nobody can skip. FallbackDNS, not DNS: it is consulted only when
#    nothing else is configured, so a working router still wins.
if [ -d /etc/systemd ] && systemctl list-unit-files systemd-resolved.service >/dev/null 2>&1; then
  install -Dm644 /dev/stdin /etc/systemd/resolved.conf.d/arco-fallback-dns.conf <<'EOF'
[Resolve]
FallbackDNS=1.1.1.1 9.9.9.9 8.8.8.8
EOF
  systemctl try-restart systemd-resolved 2>/dev/null || true
  echo "  systemd-resolved: FallbackDNS installed (DHCP without a nameserver no longer kills the network)"
fi

# 3. /boot/arco-wifi.txt -- the PC-editable last way in -- was driven by nmcli only in the base image,
#    so on the full image it did nothing whatsoever. The kit's replacement detects the stack and is
#    correct on both.
_FW="$SELFDIR/arco-firstwifi"
if [ -f "$_FW" ]; then
  if ! cmp -s "$_FW" /usr/local/sbin/arco-base-firstwifi; then
    install -Dm755 "$_FW" /usr/local/sbin/arco-base-firstwifi
    echo "  /boot/arco-wifi.txt: helper replaced with the stack-aware one (nmcli-only version was a no-op here)"
  fi
  # 2026-12-14 (audit 5 W5-7): the helper no longer switches its unit off after the first success; it records the
  # file's digest instead, so an edited file is read again. An older helper did switch it off, and nothing switched
  # it on again. Switched on here once more -- with the file that is there now recorded as used first, because that
  # one was applied (or left unused on purpose) under the old rule and must not overwrite the network set since.
  # ARCO_FIRSTWIFI_STAMP / ARCO_BOOT_DIRS only exist for the tests.
  if [ "$(systemctl is-enabled arco-base-firstwifi.service 2>/dev/null)" = disabled ]; then
    _fwstamp="${ARCO_FIRSTWIFI_STAMP:-/var/lib/arco-unbound/firstwifi-applied}"
    _fwok=1
    for _fwdir in ${ARCO_BOOT_DIRS:-/boot /boot/firmware}; do
      _fwsrc="$_fwdir/arco-wifi.txt"
      [ -f "$_fwsrc" ] || continue
      _fwdg=$(sha256sum "$_fwsrc" 2>/dev/null | cut -d' ' -f1)
      if [ -n "$_fwdg" ] && ! grep -qx "$_fwdg" "$_fwstamp" 2>/dev/null; then
        mkdir -p "$(dirname "$_fwstamp")" 2>/dev/null
        printf '%s\n' "$_fwdg" >> "$_fwstamp" 2>/dev/null || _fwok=0
      fi
    done
    if [ "$_fwok" != 1 ]; then
      # switched on without that record, it would write the old file over the current network at the next boot
      echo "  /boot/arco-wifi.txt: WARN could not record the file as used ($_fwstamp) -- the helper unit stays off"
      step_failed
    elif systemctl enable arco-base-firstwifi.service >/dev/null 2>&1; then
      echo "  /boot/arco-wifi.txt: helper unit on again (an edited file is read once at the next boot)"
    fi
  fi
fi

# 4. Nothing ever re-armed the setup portal. See arco-wifi-rearm.sh for what it does and, just as
#    important, what it deliberately refuses to do.
if [ -f "$SELFDIR/arco-wifi-rearm.sh" ]; then
  install -Dm644 /dev/stdin "$SD/arco-wifi-rearm.service" <<EOF
[Unit]
Description=Arco Unbound - re-arm the Wi-Fi setup portal when no network is configured
After=network.target wpa_supplicant@wlan0.service
Wants=network.target

[Service]
Type=oneshot
RemainAfterExit=no
ExecStart=/bin/bash $SELFDIR/arco-wifi-rearm.sh

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload 2>/dev/null || true
  systemctl enable arco-wifi-rearm.service 2>/dev/null || true
  echo "  wifi-rearm service installed + enabled (setup portal returns if the config is ever lost)"
fi

# 4b. Who does the Wi-Fi handshake (2027-01-01): the Wi-Fi service instead of the chip, with a check at every
#     boot that goes back by itself when a printer does not get online that way. All of it is explained in
#     arco-wifi-mode.sh. Here: the root-owned copy, the sudoers rule for the display's four calls, the unit, and the
#     setting -- written once and never again, because from then on the file says what works on THIS printer. It
#     takes effect when the driver is loaded at the next start; a running Wi-Fi is not touched. An owner's own
#     brcmfmac options in another file win: then the kit sets nothing.
#     ARCO_MODPROBE_DIR only exists for the tests.
_WM_SRC="$SELFDIR/arco-wifi-mode.sh"
if [ -f "$_WM_SRC" ] && [ -d /usr/local/sbin ]; then
  _mp="${ARCO_MODPROBE_DIR:-/etc/modprobe.d}"
  if ! cmp -s "$_WM_SRC" /usr/local/sbin/arco-wifi-mode; then
    install -o root -g root -m 755 "$_WM_SRC" /usr/local/sbin/arco-wifi-mode \
      && echo "  Wi-Fi handshake: root helper /usr/local/sbin/arco-wifi-mode installed"
  fi
  _wm_rule="$AUSER ALL=(root) NOPASSWD: /usr/local/sbin/arco-wifi-mode status, /usr/local/sbin/arco-wifi-mode other, /usr/local/sbin/arco-wifi-mode keep, /usr/local/sbin/arco-wifi-mode back"
  if [ -d /etc/sudoers.d ] && [ "$(cat /etc/sudoers.d/arco-wifi-mode 2>/dev/null)" != "$_wm_rule" ]; then
    _wm_tmp="$(mktemp)"
    printf '%s\n' "$_wm_rule" > "$_wm_tmp"
    if ! command -v visudo >/dev/null 2>&1 || visudo -cqf "$_wm_tmp"; then
      install -o root -g root -m 440 "$_wm_tmp" /etc/sudoers.d/arco-wifi-mode \
        && echo "  Wi-Fi handshake: sudoers rule for $AUSER (status/other/keep/back of the helper only, no password)"
    else
      echo "  Wi-Fi handshake: WARN the sudoers rule did not pass visudo -- not installed"
      step_failed
    fi
    rm -f "$_wm_tmp"
  fi
  # the check first, the setting after it: without the way back the setting is not made
  install -Dm644 /dev/stdin "$SD/arco-wifi-mode.service" <<'EOF'
[Unit]
Description=Arco Unbound - check that the Wi-Fi connects, and try the other handshake if it does not
After=network.target wpa_supplicant@wlan0.service

[Service]
Type=simple
ExecStart=/usr/local/sbin/arco-wifi-mode boot

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload 2>/dev/null || true
  if [ ! -x /usr/local/sbin/arco-wifi-mode ] || [ ! -s "$SD/arco-wifi-mode.service" ] \
     || ! systemctl enable arco-wifi-mode.service >/dev/null 2>&1; then
    echo "  Wi-Fi handshake: WARN the check at boot could not be switched on -- the setting stays as it is"
    step_failed
  elif [ -e "$_mp/arco-wifi.conf" ]; then
    echo "  Wi-Fi handshake: already decided on this printer ($_mp/arco-wifi.conf) -- left alone"
  elif grep -Eqsr '^[[:space:]]*options[[:space:]]+brcmfmac[[:space:]]' "$_mp"; then
    echo "  Wi-Fi handshake: own brcmfmac options found in $_mp -- nothing set"
  else
    install -Dm644 /dev/stdin "$_mp/arco-wifi.conf" <<'EOF'
# Arco Unbound: who does the Wi-Fi handshake, the Wi-Fi service or the chip.
# Written by arco-wifi-mode; change it with: sudo arco-wifi-mode service   (or: chip)
options brcmfmac feature_disable=0x2000
EOF
    echo "  Wi-Fi handshake: by the Wi-Fi service from the next start on, with a way back"
  fi
fi

# 5. unbound.local — so nobody has to go hunting in a router's device list.
#    Finding the printer is the first wall a new owner hits, and the router's list is the last resort.
#    systemd-resolved already speaks mDNS -- it is simply switched off per-link, so nothing answers for
#    the host name. Turning it on makes `ssh mks@unbound.local` work from Windows, macOS and Linux
#    alike, with no extra package. (When avahi is installed, tools/arco-mdns.sh switches resolved's mDNS
#    off globally and avahi answers instead; the per-link setting below is then simply not used.)
#
#    The name published is the HOST NAME, and resolved has no notion of an alias -- so the host name is
#    what changes. The factory value is `mkspi`, which is Makerbase's board, not this printer; `unleashed` is what
#    the older Arco Unleashed kit renamed it to. Renaming is safe here: nothing in the kit or the
#    Klipper config refers to it; only /etc/hostname and /etc/hosts do, and they must move together or
#    every sudo waits on a name that no longer resolves.
#
#    🔴 ONLY when it is still one of those two names. An owner who named their printer themselves keeps
#    it -- we are replacing a default, not claiming the field.
_hn="$(cat /etc/hostname 2>/dev/null)"
if [ "$_hn" = "mkspi" ] || [ "$_hn" = "unleashed" ]; then
  if hostnamectl set-hostname unbound 2>/dev/null || printf 'unbound\n' > /etc/hostname; then
    # 127.0.1.1 is what sudo and friends resolve; leave 127.0.0.1/localhost alone.
    sed -i -e "s/^\(127\.0\.1\.1[[:space:]]\+\)$_hn\b/\1unbound/" \
           -e "s/\b$_hn\b/unbound/g" /etc/hosts 2>/dev/null || true
    hostname unbound 2>/dev/null || true
    echo "  host name $_hn -> unbound (so the printer answers to unbound.local)"
  fi
fi

#    And the belt to that brace: a note on the USB stick. mDNS is blocked on plenty of routers and on
#    nearly every guest network, and then the router's device list is the only way left — which assumes
#    the owner can get into their router. The stick is already in the printer during setup and is read on
#    the machine they are sitting at, so it is the one channel that always works.
if [ -f "$SELFDIR/arco-write-ip.sh" ]; then
  install -Dm644 /dev/stdin "$SD/arco-write-ip.service" <<EOF
[Unit]
Description=Arco Unbound - write the printer's address onto the USB stick
After=network.target
Wants=network.target

[Service]
# simple, for the same reason as arco-update-refresh: the script polls for an address up to 40 times
# at 3 s, so as a oneshot under multi-user.target it can hold the boot for two minutes -- and it does
# that precisely on the printer that has no Wi-Fi yet, which is the first boot of every new owner.
# Nothing waits on this unit's result; the file it writes is read later, by a human, off the stick.
Type=simple
ExecStart=/bin/bash $SELFDIR/arco-write-ip.sh

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload 2>/dev/null || true
  systemctl enable arco-write-ip.service 2>/dev/null || true
  systemctl start --no-block arco-write-ip.service 2>/dev/null || true
  echo "  write-ip service installed + started (drops ip.txt on the stick, refreshed every boot)"
fi

if [ -f /etc/systemd/network/20-wlan.network ]; then
  install -Dm644 /dev/stdin /etc/systemd/network/20-wlan.network.d/10-arco-mdns.conf <<'EOF'
[Network]
MulticastDNS=yes
EOF
  networkctl reload 2>/dev/null || true
  # resolved reads the per-link setting from networkd, so it needs to be told to look again.
  systemctl try-restart systemd-resolved 2>/dev/null || true
  echo "  mDNS on wlan0 (the printer answers to its host name .local — no router lookup needed)"
fi

# 6. Seed the web interfaces: macro groups in Mainsail and Fluidd, and the Fluidd dashboard card. Both
#    keep their settings in Moonraker's database rather than a file, so this cannot be dropped in at
#    bake time -- it needs Moonraker answering.
#
#    Type=simple, never a oneshot: a oneshot under multi-user.target counts as started only once it has
#    exited, so the ~20 s this polls for Moonraker held "Startup finished" on a printer with nothing left
#    to seed (measured 2026-09-05: 22.9 s of 82 s). The seeds run in order from apply-web-seeds.sh, the
#    one ExecStart a simple unit allows. (This unit was called arco-console-filters.service in the older
#    Arco Unleashed kit; the cleanup at the top removes that name.)
if [ -f "$SELFDIR/apply-web-seeds.sh" ]; then
  install -Dm644 /dev/stdin "$SD/arco-web-seeds.service" <<EOF
[Unit]
Description=Arco Unbound - seed macro groups and the dashboard into Mainsail and Fluidd
After=moonraker.service network.target
Wants=moonraker.service

[Service]
# simple, NOT oneshot: a oneshot under multi-user.target holds the boot until it exits, and this one
# spends its life waiting for Moonraker. The unit going inactive afterwards is the correct end state.
Type=simple
ExecStart=/bin/bash $SELFDIR/apply-web-seeds.sh
Nice=10
IOSchedulingClass=idle

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload 2>/dev/null || true
  systemctl enable arco-web-seeds.service >/dev/null 2>&1 || true
  echo "  web-interface seeder installed + enabled (macro groups + dashboard, both UIs)"
fi

# ── heal a truncated guard set BEFORE klipper starts ─────────────────────────────────────────────
# The drop-ins above are what makes this kit self-healing, and commit=120 plus the power-cycle we ask
# for can leave them present and empty -- taking out the only root-privileged ExecStartPre and with it
# the ability to reinstall anything. The sync at the end of this script stops that happening again;
# this unit is what fixes it when it already has. It is a FULL unit file on purpose: that is exactly
# the shape the failure does not touch.
#
# Ordered Before=klipper so a damaged printer is whole in the SAME boot rather than the next one. On a
# healthy printer it is a stat over a dozen files and klipper waits microseconds for it. TimeoutStartSec
# is not decoration: a repair that hung would otherwise hold up the boot with no way to see why.
#
# repair-guards.sh is ALSO called (with --detach) from apply-web-seeds.sh, the way in for a printer that
# has the seeder unit but not this one. The two are kept apart by ORDER and by a LOCK, not by hope:
# Before=arco-web-seeds.service settles the ordering; the flock at the top of this script settles the
# rest, including the root hook's detached reconcile run.
if [ -f "$SELFDIR/repair-guards.sh" ]; then
  install -Dm644 /dev/stdin "$SD/arco-guard-repair.service" <<EOF
[Unit]
Description=Arco Unbound - put the self-heal guards back if a power-cycle truncated them
After=local-fs.target
Before=klipper.service
Before=arco-web-seeds.service

[Service]
Type=oneshot
TimeoutStartSec=180
ExecStart=-/bin/bash $SELFDIR/repair-guards.sh

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload 2>/dev/null || true
  systemctl enable arco-guard-repair.service >/dev/null 2>&1 || true
  echo "  guard self-repair installed + enabled (runs before klipper)"
fi

# 7. The update manager shows INVALID after every fresh flash, and stays that way. Moonraker's first
#    update check runs before Wi-Fi and DNS are up, fails on "Could not resolve host: github.com", and
#    CACHES that. It never retries by itself. Proven on hardware 2026-08-07: DNS resolving fine while
#    the panel still said INVALID, one refresh flipping both components to valid with real versions.
#    Two owners reported it as a fault. The danger is not the label -- it is that INVALID is exactly
#    the state in which Moonraker offers "Hard Recover", which wipes every untracked file in
#    klippy/extras (arco_ams and arco_mcu_timing with it; guard 16 puts them back on the next start).
if [ -f "$SELFDIR/arco-update-refresh.sh" ]; then
  install -Dm644 /dev/stdin "$SD/arco-update-refresh.service" <<EOF
[Unit]
Description=Arco Unbound - re-check the update manager once the network is really up
After=moonraker.service network.target
Wants=moonraker.service

[Service]
# Type=simple, NOT oneshot -- and this is the whole point of the unit's shape. A oneshot pulled in by
# multi-user.target holds that target until the process exits, and this process is a WATCHER that may
# legitimately sit for fifteen minutes. Measured on the first boot after the 2026-08-11 flash:
# "Startup finished in 5.067s (kernel) + 8min 36.217s (userspace)", of which 8min 22.156s was this
# unit alone -- the printer felt broken for the whole window (an ssh login took 15 s), and the only
# thing wrong was that we were waiting for ourselves. With simple, systemd calls the unit started the
# moment it is exec'd, the boot carries on, and the watcher keeps watching in the background where its
# patience costs nobody anything.
Type=simple
ExecStart=/bin/bash $SELFDIR/arco-update-refresh.sh
# It talks to the network and to git the whole time it runs. Off the boot's critical path it is no
# longer urgent, so let everything else have the machine first.
Nice=10
IOSchedulingClass=idle

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload 2>/dev/null || true
  systemctl enable arco-update-refresh.service 2>/dev/null || true
  # ...and start it NOW, not only from the next boot. An owner who updates the kit on a printer that is
  # already showing INVALID would otherwise have to reboot before the fix they just installed does
  # anything. The unit stamps itself done, so this costs nothing on a printer that is already fine.
  # --no-block matters: this same script also runs inside arco-firstrun, and blocking the first-boot
  # setup behind a watcher that waits for moonraker and name resolution would be a self-inflicted stall.
  systemctl start --no-block arco-update-refresh.service 2>/dev/null || true
  echo "  update-refresh service installed + started (clears the post-flash INVALID by itself)"
fi

# ── The display host: arcoscreen, a systemd USER service of the printer user ──────────────────────
# It drives the panel on /dev/ttyS1 and talks to Klipper through Moonraker. A user service, not a system
# one, because everything it does is the printer user's business (Moonraker's socket, the kit clone,
# its own log in the home directory) -- and lingering makes the user manager start at boot without
# anybody logging in, so the display comes up with the printer.
#
# Installed as a plain copy plus the enable symlink rather than through `systemctl --user enable`:
# that needs the user's own manager running, which is not true inside the image build nor on the very
# first boot. The symlink is all that enable writes for WantedBy=default.target.
#
# Never RESTARTED from here: this runs after every kit update, possibly during a print, and arcoscreen
# may be in the middle of flashing the panel. `start` on a running unit is a no-op; a changed unit file
# takes effect the next time arcoscreen starts (the next boot, or a restart from the menu).
_AS_SRC="$KITDIR/system/arcoscreen.service"
if [ -f "$_AS_SRC" ] && id "$AUSER" >/dev/null 2>&1; then
  _udir="$AHOME/.config/systemd/user"
  _AS="$_udir/arcoscreen.service"
  _ASW="$_udir/default.target.wants/arcoscreen.service"
  _as_new=0
  for _d in "$AHOME/.config" "$AHOME/.config/systemd" "$_udir" "$_udir/default.target.wants"; do
    [ -d "$_d" ] || { mkdir -p "$_d" && chown -h "$AUSER:$AUSER" "$_d"; }   # -h: a link put there is not followed
  done
  if ! cmp -s "$_AS_SRC" "$_AS"; then
    install -o "$AUSER" -g "$AUSER" -m 644 "$_AS_SRC" "$_AS"
    _as_new=1
    echo "  arcoscreen: user service file installed"
  fi
  if [ "$(readlink "$_ASW" 2>/dev/null)" != "$_AS" ]; then
    ln -sfn "$_AS" "$_ASW" && chown -h "$AUSER:$AUSER" "$_ASW"
    _as_new=1
    echo "  arcoscreen: enabled (default.target)"
  fi
  # Linger: the user manager (and with it arcoscreen) starts at boot, not at the first login.
  # loginctl needs logind; inside the image build it is not running, and the marker file is exactly
  # what enable-linger leaves behind.
  if [ ! -e "/var/lib/systemd/linger/$AUSER" ]; then
    loginctl enable-linger "$AUSER" 2>/dev/null \
      || { mkdir -p /var/lib/systemd/linger && touch "/var/lib/systemd/linger/$AUSER"; }
    echo "  arcoscreen: linger on for $AUSER (the display starts at boot without a login)"
  fi
  # The log (2026-11-27). Until then the unit appended stdout and stderr to it and nothing rotated it, so on
  # an installed printer it can be many MB. arcoscreen rotates it itself now (1 MB live, see the unit), but
  # only from its next start. Cut once to the last 1 MB, kept as .1 where the rotation keeps old files. The
  # live file is emptied in place, not replaced: an arcoscreen still running from the old unit appends, so
  # it simply goes on writing at the new end. mktemp, not a fixed name. Every step as the owner (2026-12-14, audit 5
  # S5-5): the "no link" test and the emptying that followed it as root were two steps, and a link put in between
  # would have had root empty whatever it pointed at.
  _ASLOG="$AHOME/arcoscreen.log"
  if [ -f "$_ASLOG" ] && [ ! -L "$_ASLOG" ] && [ "$(stat -c %s "$_ASLOG" 2>/dev/null || echo 0)" -gt 2097152 ]; then
    _ast="$(as_owner mktemp "$AHOME/.arcoscreen.log.XXXXXX" 2>/dev/null)" || _ast=""
    if [ -n "$_ast" ] && as_owner tail -c 1048576 "$_ASLOG" | owner_write "$_ast" \
       && as_owner chmod 644 "$_ast" && as_owner mv -f "$_ast" "$_ASLOG.1"; then
      as_owner truncate -s 0 "$_ASLOG"
      echo "  arcoscreen: log cut down to its last 1 MB (now arcoscreen.log.1)"
    else
      [ -n "$_ast" ] && as_owner rm -f "$_ast"
    fi
  fi
  _uid="$(id -u "$AUSER")"
  if systemctl is-active --quiet "user@$_uid.service" 2>/dev/null; then
    [ "$_as_new" = 1 ] && systemctl --user -M "$AUSER@" daemon-reload 2>/dev/null
    systemctl --user -M "$AUSER@" start --no-block arcoscreen.service 2>/dev/null || true
  fi
fi

# ── Flashing the MCUs from the display ─────────────────────────────────────────────────────────────
# arcoscreen runs as the printer user, whose sudo wants a password the panel cannot type. Three pieces
# let the display drive the flash (2026-11-13), each as narrow as it can be:
#   * a ROOT-OWNED COPY of scripts/arco-mcuflash-root.sh in /usr/local/sbin -- a copy, so editing the
#     kit clone does not change what root runs until this script copies it again;
#   * a sudoers rule for exactly that file, no password (checked with visudo before it goes live: a
#     broken file in sudoers.d breaks sudo for everybody);
#   * a udev rule giving the dialout group the STM32 DFU device (0483:df11), so the F407's firmware
#     write runs as the printer user like every other step.
_MF_SRC="$SELFDIR/arco-mcuflash-root.sh"
if [ -f "$_MF_SRC" ] && [ -d /usr/local/sbin ]; then
  if ! cmp -s "$_MF_SRC" /usr/local/sbin/arco-mcuflash; then
    install -o root -g root -m 755 "$_MF_SRC" /usr/local/sbin/arco-mcuflash \
      && echo "  MCU flash: root helper /usr/local/sbin/arco-mcuflash installed"
  fi
  _mf_rule="$AUSER ALL=(root) NOPASSWD: /usr/local/sbin/arco-mcuflash"
  if [ -d /etc/sudoers.d ] && [ "$(cat /etc/sudoers.d/arco-mcuflash 2>/dev/null)" != "$_mf_rule" ]; then
    _mf_tmp="$(mktemp)"
    printf '%s\n' "$_mf_rule" > "$_mf_tmp"
    if ! command -v visudo >/dev/null 2>&1 || visudo -cqf "$_mf_tmp"; then
      install -o root -g root -m 440 "$_mf_tmp" /etc/sudoers.d/arco-mcuflash \
        && echo "  MCU flash: sudoers rule for $AUSER (the helper only, no password)"
    else
      echo "  MCU flash: WARN the sudoers rule did not pass visudo -- not installed"
      step_failed
    fi
    rm -f "$_mf_tmp"
  fi
fi
# ── USB automount: the installed copies follow the kit ───────────────────────────────────────────
# The first start installs the mount helper, its unit and the udev rule once (system/install-usb-automount.sh,
# only when the rule is missing). After that nothing brought a newer helper to a printer: a kit update changed
# the file in the clone, root kept running the copy of the day of the install -- without the mount options
# added since, and without the way out of the privacy mode (arco-privacy-off.txt on a stick). So the three
# files are compared here and replaced when they differ. Only on a printer that has the automount already (the
# rule is there): installing it for the first time stays with the first start. A stick that is mounted right
# now is not touched -- no unmount, no trigger, a print from it carries on; the new helper serves the next
# plug-in.
_UM_SRC="$SELFDIR/../system"
if [ -f /etc/udev/rules.d/99-arco-usb-automount.rules ] && [ -f "$_UM_SRC/arco-usb-mount" ]; then
  _um_changed=0
  if ! cmp -s "$_UM_SRC/arco-usb-mount" /usr/local/bin/arco-usb-mount; then
    install -o root -g root -m 755 "$_UM_SRC/arco-usb-mount" /usr/local/bin/arco-usb-mount && _um_changed=1
  fi
  if [ -f "$_UM_SRC/arco-usb-mount@.service" ] \
     && ! cmp -s "$_UM_SRC/arco-usb-mount@.service" "$SD/arco-usb-mount@.service"; then
    install -o root -g root -m 644 "$_UM_SRC/arco-usb-mount@.service" "$SD/arco-usb-mount@.service" && _um_changed=1
  fi
  if [ -f "$_UM_SRC/99-arco-usb-automount.rules" ] \
     && ! cmp -s "$_UM_SRC/99-arco-usb-automount.rules" /etc/udev/rules.d/99-arco-usb-automount.rules; then
    install -o root -g root -m 644 "$_UM_SRC/99-arco-usb-automount.rules" /etc/udev/rules.d/99-arco-usb-automount.rules \
      && _um_changed=1
    udevadm control --reload-rules 2>/dev/null || true
  fi
  [ "$_um_changed" = 1 ] && echo "  USB automount: helper, unit and rule brought in line with the kit (a mounted stick is left alone)"
fi
# ── Privacy mode from the display ──────────────────────────────────────────────────────────────────
# The display's privacy button (arcoscreen/ownpages.py) switches every network off and on again through
# scripts/arco-privacy.sh. Same shape as the MCU flash helper: a ROOT-OWNED COPY in /usr/local/sbin (editing
# the kit clone does not change what root runs), and a sudoers rule for exactly its four calls -- on, off,
# status, and wifi-reset for the factory reset (2026-12-14) -- with no password, checked with visudo before it
# goes live.
_PV_SRC="$SELFDIR/arco-privacy.sh"
if [ -f "$_PV_SRC" ] && [ -d /usr/local/sbin ]; then
  if ! cmp -s "$_PV_SRC" /usr/local/sbin/arco-privacy; then
    install -o root -g root -m 755 "$_PV_SRC" /usr/local/sbin/arco-privacy \
      && echo "  privacy mode: root helper /usr/local/sbin/arco-privacy installed"
    # A newer helper may hold more units than the one that switched the mode on. While the mode is on, apply it
    # again with the new helper, so the files that keep the network off are complete. It never switches the mode
    # on by itself: without the state file (every fresh install) nothing happens here.
    if [ -e /var/lib/arco-unbound/privacy ]; then
      /usr/local/sbin/arco-privacy on >/dev/null 2>&1 \
        && echo "  privacy mode: is on - applied again with the new helper" || true
    fi
  fi
  _pv_rule="$AUSER ALL=(root) NOPASSWD: /usr/local/sbin/arco-privacy on, /usr/local/sbin/arco-privacy off, /usr/local/sbin/arco-privacy status, /usr/local/sbin/arco-privacy wifi-reset"
  if [ -d /etc/sudoers.d ] && [ "$(cat /etc/sudoers.d/arco-privacy 2>/dev/null)" != "$_pv_rule" ]; then
    _pv_tmp="$(mktemp)"
    printf '%s\n' "$_pv_rule" > "$_pv_tmp"
    if ! command -v visudo >/dev/null 2>&1 || visudo -cqf "$_pv_tmp"; then
      install -o root -g root -m 440 "$_pv_tmp" /etc/sudoers.d/arco-privacy \
        && echo "  privacy mode: sudoers rule for $AUSER (on/off/status/wifi-reset of the helper only, no password)"
    else
      echo "  privacy mode: WARN the sudoers rule did not pass visudo -- not installed"
      step_failed
    fi
    rm -f "$_pv_tmp"
  fi
fi
# ── Root login with the base image's default password ───────────────────────────────────────────────
# The base image ships root with the distribution's default password, and its SSH server accepts root with a
# password. scripts/lock-default-root.sh locks that password once per printer, and only while it is still the
# default: a password the owner set is left alone, and so is everything after the first look (a stamp in
# /var/lib/arco-unbound). Nothing in the kit logs in as root. It runs in the image bake as well, so a new image
# comes with root locked.
_RL_SRC="$SELFDIR/lock-default-root.sh"
if [ -f "$_RL_SRC" ]; then
  bash "$_RL_SRC" || step_failed
fi
# ── Time zone from the display's setup ─────────────────────────────────────────────────────────────
# The setup's time zone ran `timedatectl set-timezone` as the printer user, and polkit wants a password
# the panel cannot type ("Interactive authentication required", test printer 2026-11-16): the system -- logs,
# Moonraker, print history -- stayed on UTC, only the display showed local time. A polkit rule for exactly
# that one action and that one user; nothing else of timedate1 (clock, NTP, RTC) is opened.
_TZ_RULE=/etc/polkit-1/rules.d/50-arco-timezone.rules
_tz_rule="// Arco Unbound: the display's setup sets the system time zone (arcoscreen runs as $AUSER)
polkit.addRule(function(action, subject) {
    if (action.id == \"org.freedesktop.timedate1.set-timezone\" && subject.user == \"$AUSER\") {
        return polkit.Result.YES;
    }
});"
if [ -d /etc/polkit-1/rules.d ] && [ "$(cat "$_TZ_RULE" 2>/dev/null)" != "$_tz_rule" ]; then
  printf '%s\n' "$_tz_rule" > "$_TZ_RULE" && chmod 644 "$_TZ_RULE"
  echo "  time zone: polkit rule, $AUSER may set the system time zone (the display's setup)"
fi
_MF_UDEV=/etc/udev/rules.d/60-arco-stm32-dfu.rules
_mf_udev='SUBSYSTEM=="usb", ATTR{idVendor}=="0483", ATTR{idProduct}=="df11", MODE="0660", GROUP="dialout"'
if [ -d /etc/udev/rules.d ] && [ "$(cat "$_MF_UDEV" 2>/dev/null)" != "$_mf_udev" ]; then
  printf '%s\n' "$_mf_udev" > "$_MF_UDEV" && chmod 644 "$_MF_UDEV"
  udevadm control --reload 2>/dev/null || true
  echo "  MCU flash: udev rule, STM32 DFU device for the dialout group"
fi

# ── AMS firmware update from the display ───────────────────────────────────────────────────────────
# A ROOT-OWNED, READ-ONLY COPY of scripts/ams-update.py, so nobody changes what the display runs by
# accident. It needs no root itself (the printer user reaches the AMS port through dialout); the display
# runs it only after checking the copy's checksum against arcoscreen/updatepkg.py (AMS_UPDATER_SHA256).
_AU_SRC="$SELFDIR/ams-update.py"
_AU_DST=/usr/local/lib/arco-unbound/ams-update.py
if [ -f "$_AU_SRC" ] && ! cmp -s "$_AU_SRC" "$_AU_DST"; then
  install -d -o root -g root -m 755 /usr/local/lib/arco-unbound \
    && install -o root -g root -m 644 "$_AU_SRC" "$_AU_DST" \
    && echo "  AMS update: tool installed read-only as $_AU_DST"
fi

# Reconcile guard: install it, and record which kit version root has now seen.
#
# The stamp is the whole mechanism. apply-reconcile-check.sh compares the kit's current commit against
# it before every klipper start and arms the reconcile when they differ -- which is how a kit updated
# from Mainsail or Fluidd (a plain `git pull`, never calling after_update()) still gets its root-side
# work done. Written LAST, so it only ever records a run that actually reached the end.
#
# The check runs twice per klipper start on purpose (checked 2026-11-27): root-hook.sh (drop-in 19) calls
# it first and acts on it in the same pass, and this drop-in runs it again as the owner. On a healthy printer
# the second run cannot arm anything the first did not (19 runs before 25; while the setup it started is
# still running, the check yields to arco-reconcile.service), and it costs one git rev-parse and a compare.
# It is kept for the printers where 19 does NOT run the check: root_hook switched off in guards-toggle.sh
# (this then is the only thing that still says a root-side setup is due), or a 19 that a power cut left
# present but wrong. In that second case only the marker armed here lets repair-guards.sh see "a reconcile
# with no root consumer" and reinstall 19 after a web update. Removing either run loses one of those paths.
if [ -f "$SD/klipper.service" ] && [ -f "$SELFDIR/apply-reconcile-check.sh" ]; then
  dropin "$SD/klipper.service.d/25-arco-reconcile-check.conf" <<EOF
[Service]
ExecStartPre=-/usr/bin/timeout 20 /bin/bash $SELFDIR/apply-reconcile-check.sh
EOF
  wrote && echo "  klipper: reconcile check (ExecStartPre) installed"
fi

# Mainsail theme refresh. Deliberately LAST of the drop-ins and outside the config chain: it writes
# nothing klippy reads, so a slow or failing run must not stand between the printer and its start.
#
# It closes the delivery gap a theme has by nature. Mainsail reads the theme from
# printer_data/config/.theme/ -- which is exactly why it survives a Mainsail update -- but a copy made
# ONCE, at install, never sees a later change in the kit, while the printer goes on serving its old copy
# and the update reports success. The script only refreshes a theme that is already installed, and
# never deletes.
if [ -f "$SD/klipper.service" ] && [ -f "$SELFDIR/apply-theme-variants.sh" ]; then
  dropin "$SD/klipper.service.d/26-arco-theme.conf" <<EOF
[Service]
ExecStartPre=-/usr/bin/timeout 20 /bin/bash $SELFDIR/apply-theme-variants.sh
EOF
  systemctl daemon-reload 2>/dev/null || true
  wrote && echo "  klipper: Mainsail theme refresh (ExecStartPre) installed"
fi

# ── git over HTTPS: force HTTP/1.1 ─────────────────────────────────────────────────────────────────
# WHAT BREAKS WITHOUT IT. git's protocol v2 over HTTP/2 gets a 401 from GitHub on the second request.
# The ref listing succeeds anonymously, and then the POST that actually fetches is answered with
# "www-authenticate: Basic realm=GitHub" -- so git asks for a username and password for a repository it
# may read. Every git operation on the printer is affected, not just ours: Klipper and Moonraker fail
# the same way, which takes Moonraker's update manager down with them. What the owner sees is a
# credential prompt every time they open the setup menu, and updates that never arrive.
#
# ISOLATED RATHER THAN GUESSED, on 2026-09-02:
#   curl, same POST, anonymous            -> HTTP 200
#   git -c protocol.version=0             -> works
#   git -c protocol.version=2             -> 401, asks for credentials
#   git -c protocol.version=2 http/1.1    -> works
# So it is neither the repository, nor credentials, nor the network -- it is that one combination.
# Forcing HTTP/1.1 keeps protocol v2 and everything it gives; the only cost is a slightly less
# efficient transport, which for a handful of fetches is nothing.
#
# WRITTEN INTO THE OWNER'S FILE, NOT ROOT'S. This script runs as root, so `git config --global` would
# land in /root/.gitconfig and help nobody: every git command that matters here runs as the printer
# user, from the menu, from Moonraker, or from a guard.
# Run as the owner (2026-12-14, audit 5 S5-5): root's git config --file wrote through a link at that name, and the
# chown after it handed the target to the owner. HOME is the owner's, so git does not try root's own config.
# From the owner's home as the working directory (2026-12-14): runuser keeps root's, and git run by the owner in a
# directory only root may enter (0700, e.g. /root) dies at once ("Unable to read current working directory"), so
# http.version was never set and the run only warned.
owner_git(){ ( cd "$AHOME" 2>/dev/null || cd /; as_owner env HOME="$AHOME" git "$@" ); }
if [ -n "${AHOME:-}" ] && command -v git >/dev/null 2>&1; then
  _gcfg="$AHOME/.gitconfig"
  if [ "$(owner_git config --file "$_gcfg" --get http.version 2>/dev/null)" != "HTTP/1.1" ]; then
    if owner_git config --file "$_gcfg" http.version HTTP/1.1 2>/dev/null; then
      echo "  git: http.version=HTTP/1.1 for $AUSER (GitHub refuses git's protocol-v2 POST over HTTP/2)"
    else
      echo "  git: WARN could not write $_gcfg — fetches may still ask for GitHub credentials"
      step_failed
    fi
  fi
fi

# The Theme Painter (colours of the display) in the web interface: two include lines in the nginx sites, checked with
# nginx -t and taken back when it does not pass. Not in a test tree (ARCO_SYSTEMD_DIR).
if [ -z "${ARCO_SYSTEMD_DIR:-}" ] && [ -f "$SELFDIR/setup-theme-painter.sh" ]; then
  /bin/bash "$SELFDIR/setup-theme-painter.sh" 2>&1 | sed 's/^/  web: /'
  [ "${PIPESTATUS[0]}" = 0 ] || step_failed
fi

_kit_commit=""
if [ -d "$KITDIR/.git" ] && command -v git >/dev/null 2>&1; then
  git config --global --add safe.directory "$KITDIR" 2>/dev/null || true
  # -c safe.directory, not just the --global write above. This runs as ROOT against a clone owned by
  # the printer's user, and git refuses that as "dubious ownership" unless it is allowed. The --global
  # write needs a HOME to land in, and under systemd-run there need not be one -- so it did nothing,
  # rev-parse returned nothing, and the fallback below stamped the flat .kit-commit that ships INSIDE
  # the image. That value never changes, so the stamp could never match the kit, and once drop-in 25
  # existed the reconcile re-armed on EVERY klipper start -- a full optimize-boot run each time.
  _kit_commit="$(git -c safe.directory='*' -C "$KITDIR" rev-parse HEAD 2>/dev/null || true)"
  [ -n "$_kit_commit" ] || echo "  WARNING: clone present but HEAD unreadable -- .kit-commit is stale"
fi
[ -n "$_kit_commit" ] || _kit_commit="$(tr -dc '0-9a-f' < "$KITDIR/.kit-commit" 2>/dev/null | head -c 40)"
# A step that fails gets the run repeated at the next klipper start -- but not for ever: something that cannot
# work on this system (a missing directory, a read-only file) would otherwise cost a full run at every start.
# RECONCILE_TRIES runs per kit commit, counted in .arco-reconcile-tries ("<commit> <n>"); after the last one the
# setup is recorded as it is, with the failures named in this log. A new kit commit starts counting again.
RECONCILE_TRIES=3
_tries_file="$AHOME/printer_data/.arco-reconcile-tries"
_give_up=0
if [ "$FAILS" -gt 0 ] && [ -n "$_kit_commit" ] && [ -d "$AHOME/printer_data" ]; then
  _tries=0
  if [ -f "$_tries_file" ]; then
    read -r _t_commit _t_n < "$_tries_file" 2>/dev/null || true
    case "${_t_n:-}" in ""|*[!0-9]*) _t_n=0 ;; esac
    [ "${_t_commit:-}" = "$_kit_commit" ] && _tries="$_t_n"
  fi
  _tries=$((_tries + 1))
  # written by the owner, not by root followed by a chown (2026-12-14, audit 5 S5-5: see owner_write)
  printf '%s %s\n' "$_kit_commit" "$_tries" | owner_write "$_tries_file" 2>/dev/null
  [ "$_tries" -ge "$RECONCILE_TRIES" ] && _give_up=1
fi
if [ "$FAILS" -gt 0 ] && [ "$_give_up" = 0 ]; then
  echo "  kit: $FAILS step(s) failed above -- the root-side setup is NOT recorded as done;"
  echo "       the next klipper start runs it again (at most $RECONCILE_TRIES runs for this kit version)"
elif [ -n "$_kit_commit" ] && [ -d "$AHOME/printer_data" ]; then
  printf '%s' "$_kit_commit" | owner_write "$AHOME/printer_data/.arco-reconcile-done" 2>/dev/null
  rm -f "$AHOME/printer_data/.arco-reconcile-pending" 2>/dev/null
  if [ "$FAILS" -gt 0 ]; then
    echo "  kit: $FAILS step(s) still fail after $RECONCILE_TRIES runs -- recorded for ${_kit_commit:0:8} as it is;"
    echo "       it is not run again for this kit version. The FAILED lines above say what is missing."
  else
    rm -f "$_tries_file" 2>/dev/null
    echo "  kit: root-side setup recorded for ${_kit_commit:0:8}"
  fi
fi

# 🔴 SYNC BEFORE SAYING DONE. Every drop-in above was written with install(1), and / is mounted with
# commit=120 -- so ext4 may hold the contents for up to two minutes while the directory entry is
# already visible. The kit then asks the owner for a POWER-CYCLE, which is exactly the wrong moment:
# on 02.09.2026 the test printer came back with SIX guard drop-ins present and 0 bytes long, written
# 90 seconds before the boot. The file names survive, the ExecStartPre lines do not, and the guards
# silently stop running. Worse, 19 is the only root-privileged one, so its loss removes the consumer
# of the reconcile marker while 25 keeps re-arming it -- a dead end whose only exit is running this
# script by hand. One sync costs nothing and closes it. Same reason apply-reconcile-check and
# channel.sh already sync their markers.
sync 2>/dev/null || true
systemctl daemon-reload 2>/dev/null || true
echo "  done (takes effect on next boot)."
