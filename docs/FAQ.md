<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="../assets/logo-docs-dark.svg"><img src="../assets/logo-docs.svg" alt="Arco Unbound" width="260"></picture></p>

# FAQ

**Why does the display flash on the first boot?**
The touch panel runs the Arco Unbound display firmware, and the host side (`arcoscreen`) only works with
that firmware. The image carries it and the first boot writes it over the panel's serial line — about
**10 minutes** at 230400 baud. If that rate fails on a printer, the flash starts again at 115200 (about
15 minutes) and stays there; faster rates hung the panel or the host. Do not switch off meanwhile.
After that, a kit update with a newer display version asks on the display before it flashes (never during
a print); `unbound` → `d` flashes on demand. A panel that runs another firmware is never overwritten by
itself after the first install: Mainsail / Fluidd ask first, and `unbound` → `d` → `a` switches every
automatic display flash off.

**The display stopped during its first flash. What now?**
Power-cycle; it starts again by itself. After three failed attempts it stops and waits for
`unbound` → `d`. There is also a microSD fallback. All of it, in order:
[Troubleshooting › The display stops during its first flash](TROUBLESHOOTING.md#display-first-flash).

**Do I have to flash the MCUs?**
Only when you come from stock Buster: `unbound` → `1`. The toolhead needs a one-time button step —
[MCU-FLASH.md](MCU-FLASH.md). From Arco Unleashed or an older Arco Unbound, the MCUs are already on v0.13 or later, which Klipper v0.14 talks to as they are.

**Can I install KAOS?**
No. KAOS, a separate add-on for the Arco, is currently no longer supported and must not be installed on Arco Unbound.
It is incompatible with the new scripts and the new software. That applies to its USB package, to copying its files by
hand, to the old command `KAOS_ON` of Arco Unleashed, and to old `kaos*.cfg` files. The installation of Arco Unbound
removes a KAOS that is on the printer. If you installed it afterwards:
[Troubleshooting](TROUBLESHOOTING.md#kaos).

**Where are my settings?**
- **Printer configuration and calibration:** `~/printer_data/config` — `printer.cfg` (your calibration is in
  its `SAVE_CONFIG` block at the end), `printer_MCU.cfg`, and `AddOn.cfg` with your feature choices.
- **Web interface settings** (theme, presets, history): Moonraker's database.
- **Display settings:** `~/.config/arcoscreen/ownpanel.json`.
- **Saving all of it:** two steps under `unbound` → `2`. First `1` saves your settings on the printer
  (`~/arco-settings-backup`): configuration, web interface, Wi-Fi and the display settings (language,
  brightness, temperature presets). Then `2` copies that save to the stick as
  `arco-user-settings-<date>.tar.gz`. Put that file somewhere safe before a reinstall. In the same menu, `5`
  reads the file off the stick, and then `3` puts the settings back or `4` only the calibration. A restore
  asks before each part (configuration, web-interface settings, display settings) and refuses while a print
  is running; the calibration restore (4) also checks afterwards that the values are in effect and puts
  everything back when one is not.

**How do I update the kit?**
In Mainsail or Fluidd's update manager, entry **arco-unbound**, next to Klipper and Moonraker. Or
`unbound` → `6`, or the macro `UNBOUND_UPDATE` (`UNBOUND_UPDATE_CHECK` only looks). Changes to the printer
configuration take effect when the klipper **service** restarts (`sudo systemctl restart klipper`);
Klipper's own `RESTART` does not run the guards. Without network: the update package of a release
(`Arco-Unbound-Update-<version>.zip`) unzipped onto a stick, then **System → USB** on the display; it
installs the kit and the display firmware one after the other and asks for one restart.
The package is not signed, so it is only as trustworthy as the place you got it from: take it from the
project's release page and compare the zip's checksum with the one given there. Before it installs anything,
the printer checks every file of the package against the checksums in the package's own list; that catches a
damaged stick or an interrupted copy, not a deliberate change.
On the display it is **System → Updates**. With more than one update on offer it shows a list: tap the parts you want,
then **Install now** in the first row or the arrow **>**. Only the kit is chosen to begin with, so Klipper is updated only when you choose it.
**After a kit update, restart the printer once.** The display asks for it, also when the update was started in the
browser or over SSH: a minute or two later, and never during a print. If you choose not to restart, its System page
keeps showing *restart pending*. The list and the question are new in 1.2.13; the question appears from the first
update after 1.2.13 on.
**If you changed files of the kit** in `~/arco-unbound`, the update manager of Mainsail and Fluidd and the update key
of the display do not install the update. Use the macro `UNBOUND_UPDATE`, `unbound` → `6` or the stick instead: they
set your edits aside first with `git stash` and keep them there, and the kit then runs without them;
nothing is deleted, and the display says so once. Over SSH, `git -C ~/arco-unbound stash list` shows them and
`git -C ~/arco-unbound stash pop` puts the newest back (remove one you no longer need with `stash drop`).

<a id="safety-values"></a>

**Why did an update change my `printer.cfg`?**
`printer.cfg` is yours, and updates leave it alone, with one exception. Once per printer, at a klipper start
after the update, the kit sets these safety values, but only where the old default still stands:

| Section | Old default | New |
|---|---|---|
| `[idle_timeout]` `timeout` | `3600000` (about 41 days) | `3600` (one hour), with `gcode: _UNBOUND_IDLE_TIMEOUT` |
| `[extruder]` `min_temp` | `-100` | `-20` |
| `[heater_bed]` `min_temp` | `-50` | `-20` |
| `[verify_heater extruder]` `check_gain_time` / `heating_gain` | `100` / `1` | `20` / `2` |

- A value you set yourself stays as it is. Nothing is added that is not there, and the `SAVE_CONFIG` block
  at the end (your calibration) is not touched.
- The one-hour idle timeout only comes together with the macro that keeps a paused print's bed and motors on
  (only the nozzle goes off, Resume heats it again). If your
  `[idle_timeout]` has its own `gcode:`, or your `printer.cfg` does not include the kit's
  `unbound_macro.cfg`, the timeout stays as it was.
- Before the first change the file is copied to `printer.cfg.pre-safety.bak`. The list of what was changed
  and what was left is in `~/.arco-unbound/printer-cfg-safety-migrated`.
- It runs once. Put an old value back by hand and it stays. The one exception: after you restore a
  settings save, the restored `printer.cfg` is checked once more at the next start of the klipper
  service, since an older save would otherwise bring the old defaults back.

<a id="kit-owned"></a>

**Does an update change my `AddOn.cfg`?**
It adds feature blocks that are new, and it keeps your on/off choices. Everything else in the file is yours,
with three exceptions while the kit is a beta. These pieces belong to the kit, and at every Klipper service
start they are replaced by the kit's current version when they differ, edits inside them included:

- the update console in `AddOn.cfg` (`UNBOUND_UPDATE`, `UNBOUND_UPDATE_CHECK`, between the lines
  `# >>> arco-update-console >>>` and `# <<< arco-update-console <<<`);
- the feature block `support_bundle` in `AddOn.cfg` (`UNBOUND_SUPPORT`); if you switched it off, it stays off;
- `unbound-theme-macros.cfg` in the config folder (`SWITCH_THEME`).

Before a change the previous file is kept next to it: `AddOn.cfg.pre-merge.bak` (the first time) or
`AddOn.cfg.pre-merge.last.bak`, and `unbound-theme-macros.cfg.pre-refresh.bak`. Put your own changes outside
these pieces: in a macro of your own, or in another file you include.

**Can I go back to stock?**
Yes — `unbound` → `i` → `b`, or by hand with
[revert-to-buster/PACKAGE-START-HERE.txt](../revert-to-buster/PACKAGE-START-HERE.txt). The order is fixed:
**MCUs first** (back to v0.11), **then the display** (the factory display firmware), **the eMMC last** -- the
MCU and display flashers need this system, and writing the eMMC removes it. The menu does all three in
that order and stops before the eMMC if the MCUs or the display fail.

What you need on the stick:
- **Your own eMMC backup of the stock system** (`arco-emmc-backup-stock.img.gz` with its `.sha256`). Only it
  brings back your previous installation with its settings and files; that is why the installer asks you to
  back up first.
- **No backup?** Phrozen's support can provide a factory image that is written directly onto the eMMC. It gives
  you a factory system, not your previous installation. The MCUs and the display go back first here as well.
- **The factory display firmware.** The kit cannot ship it. Take the `.tft` from Phrozen's official Arco
  firmware package and copy it to the stick; the menu finds it there. By hand, before arming the eMMC:
  ```bash
  touch ~/.arco-unbound/display-flash.never
  bash ~/arco-unbound/scripts/display-flash.sh /home/mks/printer_data/gcodes/USB/<file>.tft --factory
  ```
  (about 10 minutes, up to about 15 when it has to drop to the slower rate). The menu always uses the slower
  rate, so there it takes about 15 minutes. Without it the display does not work on the factory system.
  `--factory` refuses a file that is not the factory display firmware and checks the panel afterwards; when
  the command ends with *REFUSED* or an error, do not arm the eMMC.

What goes away: Klipper v0.14 and Bookworm, the guards, the AddOn macros, Fluidd, the theme and the Wi-Fi
portal. Your prints, slicer profiles and AMS hardware are not affected.

**I imaged my eMMC on a PC. Can the printer restore that file?**
Yes, if it is packaged the way the flasher expects — a **gzipped** image with two sidecars beside it, and
**exactly** this name (the restore menu looks for it, and `-stock` keeps it from being rotated away):

| File | |
|---|---|
| `arco-emmc-backup-stock.img.gz` | the image, gzipped — a raw `.img` is not read |
| `….img.gz.sha256` | checksum **of the .gz**, lowercase, LF line ending — without it the flasher refuses |
| `….img.gz.rawsize` | uncompressed byte count — lets the flasher refuse an image too big for the eMMC, and drives the progress |

On Windows, PowerShell does it with no extra software (change only the two paths; keep the file name):

```powershell
$src = "D:\path\to\your-emmc.img"
$gz  = "F:\arco-emmc-backup-stock.img.gz"

$in=[IO.File]::OpenRead($src); $out=[IO.File]::Create($gz)
$g=New-Object IO.Compression.GZipStream($out,[IO.Compression.CompressionLevel]::Optimal)
$in.CopyTo($g,16MB); $g.Dispose(); $out.Dispose(); $in.Dispose()

[IO.File]::WriteAllText("$gz.rawsize","$((Get-Item $src).Length)",[Text.Encoding]::ASCII)
$h=(Get-FileHash $gz -Algorithm SHA256).Hash.ToLower()
[IO.File]::WriteAllText("$gz.sha256","$h  $(Split-Path $gz -Leaf)`n",[Text.Encoding]::ASCII)
```

It takes a while and shows nothing until it is done. Do not use `Out-File` or `Set-Content` for the
sidecars: they write CRLF, and the check on the printer fails.

Which menu entry writes it back depends on the system in the image:

- **An image of the factory system** (`-stock`): `unbound` → `i` → `b` (*going back to Buster*). It flashes
  the MCUs back to v0.11 first, then the factory display firmware if a `.tft` is on the stick, and arms the
  eMMC write last. Do not use `r` for it: `r` writes only the eMMC, and a Buster system cannot talk to MCUs
  that still run the Unbound firmware.
- **An image of Arco Unbound or Arco Unleashed** (`-unbound`, `-unleashed`): `unbound` → `i` → `r`
  (*restore from an image*). It writes the eMMC and leaves the MCUs as they are. `b` does not offer these
  images at all.

**The image comes out over 4 GB**
FAT32 cannot hold a single file of 4 GiB or more, and exFAT/NTFS do not help: the flasher runs before Linux
is up and only reads FAT32. A printer-made backup splits itself. An image you made by hand can be split on
Linux or macOS:

```bash
split -b 3788M --numeric-suffixes=1 -a 3 arco-emmc-backup-stock.img.gz arco-emmc-backup-stock.img.gz.
printf '# arco-stream-sha256: %s\n' "$(sha256sum arco-emmc-backup-stock.img.gz | cut -d' ' -f1)" \
  > arco-emmc-backup-stock.img.gz.sha256
sha256sum arco-emmc-backup-stock.img.gz.??? >> arco-emmc-backup-stock.img.gz.sha256
```

Put the parts and that one sidecar on the stick, not the original. The restore menu lists the set under its
plain name with the part count.

**How do I check a split backup, or write it from a PC?**
- **Check** (printer or PC): `sha256sum -c arco-emmc-backup-unbound.img.gz.sha256` — it names the bad part.
- **From the printer:** nothing to join; `unbound` → `i` → `r` (restore) hands the whole set to the flasher.
- **From Linux/macOS onto an eMMC in an adapter:** identify the target first — `dd` asks nothing:
  ```bash
  lsblk -o NAME,SIZE,TRAN,MODEL      # an eMMC in an adapter is a few GB; your system disk is not
  cat arco-emmc-backup-unbound.img.gz.??? | gunzip | sudo dd of=/dev/<your-emmc> bs=4M status=progress
  ```
- **With balenaEtcher:** join the parts first, **in order** (`.001`, `.002`, …) — joined out of order the
  result still looks like an image and fails halfway through the write:
  ```bash
  cat arco-emmc-backup-unbound.img.gz.??? > arco-emmc-backup-unbound.img.gz
  ```

**Does the old `unleashed` command still work?**
Yes, it opens the `unbound` menu.

**Mainsail or Fluidd?**
Both are in the image. Mainsail answers at **http://unbound.local** (ports 80 and 81), Fluidd at
**http://unbound.local:8808**. They show the same printer; use the one you like. The menu entry for Fluidd
(`unbound` → `4`) fetches its newest release and needs the internet for that; without it the Fluidd of the
image stays.

**How do I find the printer's address?**
**http://unbound.local**, or the IP shown on the display. If mDNS is blocked on your network: the printer
writes `ip.txt` to the stick at every boot, and your router lists it as `unbound`.

**What is the pill in the display's status bar?**
The Klipper hint: Klipper is starting, stopped or in error. Tap it for the matching restart. Before the MCUs
are flashed (from stock Buster) it stays — see [MCU-FLASH.md](MCU-FLASH.md).

**Which kit version is installed?**
On the display: **More → System**. The page shows the kit version, the Klipper version, the printer's
addresses and its name. The kit version comes from the update manager (the one Mainsail shows); when that has
none to give, the page reads the kit's own `VERSION` file, so a USB update shows there too. The display firmware version:
`unbound` → `d`.

**What does the privacy mode do?**
It takes the printer off every network: Wi-Fi (the radio goes off), LAN, and any USB LAN adapter plugged in
later. It stays off after a restart. Klipper keeps running, so you print from the printer's own files or a USB
stick, and a print that is running carries on.

- **Where:** on the display, **More → System**, the privacy button. The display asks first; while the mode is
  on, the status bar says so.
- **What no longer works:** Mainsail and Fluidd, SSH, `unbound.local`, and everything that needs the internet
  (updates over the network, the clock from the network). An update from a USB stick still works. While an
  update is downloading, the mode does not switch on; try again when it is done.
- **Back:** the same button on the display. Wi-Fi and LAN come back as they were and Mainsail is reachable
  again. The mode does not change your network settings.
- **Without the display** (it broke while the mode was on): put an empty file named `arco-privacy-off.txt`
  into the top folder of a USB stick and plug the stick into the printer. The mode switches off, and the file
  is renamed to `arco-privacy-off.txt.done`, so the next plug-in does not repeat it. If the name stays
  unchanged, switching off did not work; pull the stick and plug it in again to retry.

**Which network is the printer meant for?**
Your own home network, and only that. Mainsail, Fluidd and Moonraker ask for no login, as on most Klipper
printers: whoever reaches the printer on the network can start and stop prints, change the configuration and,
through that, change the software on it. The SSH login is the same on every printer until you change it:
user `mks`, password `makerbase`.

- Do not put the printer on a shared, guest or public network.
- Do not forward ports from the internet to it. For access from outside, use a VPN into your home network.
- Change the SSH password once: log in as `mks` and run `passwd` (it asks for `makerbase`, then twice for
  the new password).
- For a printer that should not be reachable at all, use the privacy mode above.

**Can I log in as root?**
Not with a password: the kit locks root's password. The system the kit builds on came with a default root
password that is the same on every such image (`1234`), and its SSH server accepts root with a password, so
every device on your network could have logged in as root. You do not need that login. The printer's user
`mks` has `sudo` (`sudo -i` opens a root shell), and the kit's own root work does not use it.

- A new image comes with root locked. An installed printer is checked once, at the first start of Klipper
  after the update that brought this in: a root password that is still the default is locked, a password you
  set yourself is left alone. `~/printer_data/logs/arco-reconcile.log` says what was found (`root login: ...`).
- **To use root with a password again:** log in as `mks` and run `sudo passwd root`. It asks for the `mks`
  password, then twice for the new root password. That one step unlocks root for the console, for `su` and for
  SSH, so choose a password of your own and not the old default. The kit does not lock it again.
- **To lock it again:** `sudo passwd -l root`.
- While root is locked, the emergency shell that a failed boot offers on the serial console does not open.
  A system that far gone is repaired by writing the image again.

**Where is my Wi-Fi password stored?**
On the printer, in the network configuration that only root can read. Two more places hold it in clear
text, because both need it to do their job:

- `arco-wifi.txt` on the boot partition, if you set up the Wi-Fi with that file. The printer uses it once for
  each content: change the file and the next start applies it once. When the printer has no Wi-Fi network stored
  at all (also after a reset of the network settings), it uses the file again. Empty the `PSK=` line yourself if you do not want it there.
- The settings backup that the menu copies to a USB stick (`unbound` → `2`). It brings the Wi-Fi back when
  you restore it. Keep that stick like you keep the password.

**Does the system update itself?**
No, on purpose. Debian's automatic package updates are switched off in the image: a printer should not
replace system packages on its own while it prints, and a changed package can keep Klipper from starting.
System updates come with a new image. The kit, Klipper and Moonraker update when you choose it: in the
update manager of Mainsail or Fluidd, or from a USB stick. If you update packages by hand over SSH (`apt`),
do it when nothing prints. This is one more reason to keep the printer in your own home network only.

**How do I switch the key click and the signal tones?**
On the display: **More → Settings**, then the sound button. One switch per sound:

- **Start chime** — when the printer is ready after switching on. On at first.
- **Key click** — a short beep at every touch. Off at first.
- **Errors** — print error, Klipper stopped, AMS job failed. On at first.
- **Print done** — On at first.
- **Notices** — print paused, filament change, maintenance due. On at first.

Switching one on plays it once. Over SSH, `unbound` → `d` → `k` switches the key click.

**Can I change the colours of the display?**
Yes, in all three themes (display firmware 0.7.5 or newer): click the macro `UNBOUND_THEME_PAINTER` in Mainsail or Fluidd,
or open `http://unbound.local/server/theme-painter/`. There you choose the theme, click a key or an area in the picture of the display
and pick a colour. Every menu key can have a colour of its own. In Flexit you can also switch the temperature bars off and
choose one of three sizes for the text on the keys. The whole way: [Themes](THEMES.md).

**Can I go back to the colours it came with?**
Yes. In the Theme Painter take the first set at *Start from* (Blue, Colourful, Lime) and save. Or in the console:
`UNBOUND_THEME_PAINTER THEME=unbound SET=blue`.

**Can I change the words on the display?**
Yes: macro `UNBOUND_SCREEN_TEXTS` → **Write template**, then edit `arcoscreen_texts.cfg` and save. Keep texts for keys
about as long as the original. A key does not grow with its text; what does not fit is shown smaller or cut off. More:
[Your own words on the display](THEMES.md#texts).

**Does Mainsail follow the display language?**
Yes. The language you pick in the display's setup or settings is also set in Mainsail and Fluidd. Reload the
web page to see it. A language you picked in Mainsail or Fluidd yourself is left alone, and from then on that
interface no longer follows the display.

**What does Pause do?**
The print pauses first, then the nozzle goes up 5 mm and moves to the waiting point at the back, the same
place the printer parks at the end of a print. So a hot nozzle does not stand on the part. **Resume** moves
back to where the print paused and goes on.

- Only when all axes are homed is the nozzle moved. A second Pause while paused moves nothing.
- Printing object by object, a finished object can stand higher than the layer being printed. "Up" then
  means above the highest object, so the way to the waiting point does not lead through it. The end of a
  print, a cancel and the colour change of the AMS lift the same way.
- After a long pause the nozzle has been switched off (see below). Resume heats it back first. With the AMS
  driver it then purges 8 mm at the chute and wipes the nozzle, because a nozzle that heats back drips and
  would go on partly empty. `resume_purge: 0` in the `[arco_ams]` section switches that purge off.
- A print that starts with its slot already in the toolhead goes to the chute first, purges 30 mm and wipes
  before its first line. That is how the AMS is told which slot to feed for this print, and it empties what
  the nozzle oozed while it was heated over the bed. `start_purge` in the `[arco_ams]` section sets the
  length; at least 10 mm are always pushed, because the AMS needs to see filament drawn. A start that has to
  load a slot purges anyway.
- After a load or unload by hand in a pause the AMS rests, so its slot does not turn red while the print
  waits. Resume then goes to the chute, has the AMS feed the slot again with a short purge, wipes and prints on.
- `PAUSE PARK=0` from the console only pauses, without moving.
- In a pause, `G28` with Z and the calibration macros are refused: they would run the nozzle through the part.
  `G28 X Y` still works.

**What happens when I cancel a print?**
Heaters off and the print is cancelled first; then the nozzle goes up (above the highest part of the print)
and the same clean-up as at the end of a print: park, fans off, motors off. A cancel during the bed's heat
soak takes effect at once.
The print ends as *cancelled* in Mainsail and Fluidd, and the display shows its end page.

**What is the heat soak, and can I switch it off?**
After the bed reaches its temperature (`M190`) it keeps moving a little for some minutes, and a mesh measured
right away can be off by a few hundredths in the first layer. A heat soak lets the bed settle before anything is
measured. It is **off by default**: with the current probing the difference is small, and most prints do not need
the wait. Switch it on or off on the display (temperature page, bed card), with the **heat_soak** switch in
Mainsail (next to the chamber light), or from the console: `UNBOUND_HEAT_SOAK ENABLE=1` (6 minutes),
`UNBOUND_HEAT_SOAK ENABLE=1 MINUTES=4`, `UNBOUND_HEAT_SOAK ENABLE=0`; `UNBOUND_HEAT_SOAK` alone shows the setting.
It is kept across restarts and updates. When it is on, every `M190` waits -- in a print and in a calibration
alike; a bed that has been hot for a while does not wait again. The display shows the time left. Switching it
off ends a wait that is running, also outside a print; in a print, Cancel and Pause end it as well.

**What do "Clean Before Mesh" and "Wipe After Print" do?**
Two switches in Mainsail and Fluidd, next to the chamber light. Both are **off by default** and keep their position
across restarts and updates.

- **Wipe After Print**: at the end of a print the nozzle heater goes off, the part fan and the assist fan run full,
  and the nozzle is wiped every 25 °C until it has cooled to 140 °C. The printer is busy for a minute or two
  longer. A cancelled print is not followed by it.
- **Clean Before Mesh**: at the start of a print the nozzle is heated over the chute to the temperature of the
  material in it (when the printer does not know it yet, to the temperature of the file that starts) and then wiped in
  the same way while it cools to 140 °C; homing and the mesh follow. That adds a
  few minutes to every print. The bed mesh and the Z tilt you start on the display get the same cleaning (down to
  150 °C, the temperature they measure at) and always home again first. The mesh buttons of Mainsail and Fluidd
  measure right away, without it. Try it when residue on the nozzle spoils your first layers, and compare the first
  layer with the switch on and off: a hot wipe can also leave a thin film on the tip.

<a id="idle-switch-off"></a>

**Does the printer switch itself off when nothing happens?**
After one hour without activity the heaters and the motors go off. A paused print is the exception: the bed
and the motors stay on, so the part stays on the bed and Resume can go back to it. Only the nozzle goes off
(filament standing hot for hours chars and clogs it), and Resume heats it back to the temperature it had
before it goes on. On a printer that was set up
before this came in, an update sets it once in `printer.cfg` (see
[Why did an update change my printer.cfg?](#safety-values)).

**Which commands are refused during a print?**
- **Loading, unloading, the cutter check** (AMS): refused while a print runs, from the display, Mainsail,
  Fluidd and the console. In a pause they work. What the print file itself sends is not affected.
- **`G28` with Z:** refused in a pause.
- **Calibration macros** (input shaper, PID, belt warm-up and tension, screw tilt, Z offset, idler cleaning):
  refused while a print runs or is paused. `Z_TILT_ADJUST`, `Z_TILT_LEVEL` and `G30` only in a pause. The
  macros in your `AddOn.cfg` are the copies it got when it was created: an update adds new blocks but does
  not rewrite the ones you have, so an `AddOn.cfg` from before may not refuse yet.
- **`UNBOUND_UPDATE_CHECK`, `UNBOUND_UPDATE`, `UNBOUND_SUPPORT`, `SWITCH_THEME`** (they run a shell command):
  refused while a print runs or is paused. These are refreshed at every Klipper service start, so an older
  printer gets the refusal too (see [Does an update change my AddOn.cfg?](#kit-owned)).
- **Flashing the MCUs or the display:** refused while a print runs or is paused.

**How do I load or unload an AMS slot?**
On the display: **Filament** opens the AMS page when an AMS is connected. Load or unload the slot there.

- When a spool goes into a slot, the display asks once which material it is. A slot it knows asks nothing.
  A slot that stays empty for a few seconds forgets its material.
- A spool changed during a print (running or paused) keeps the material that slot had before: no question.
  If the slot is still empty when the print is over, it forgets its material then.
- The material buttons set the temperature: 230 °C (PLA · TPU), 250 °C (PETG), 270 °C (ABS · ASA · PA). To
  change them, press the macro **FILAMENT_TEMP** in Mainsail or Fluidd: a dialog with every material opens. Set
  about 10 °C more than you print with, the printer always loads hotter than it prints. The lowest value is 10 °C
  above the preset on the temperature page of the display; to go lower, change the preset there first. A slot that
  holds the material loads at the new temperature next time. The names of the materials stand in
  `arcoscreen_filament.cfg` next to `printer.cfg` (one line per button, `<temperature> = <materials>`).
- TPU and other soft filaments do not feed through the AMS, so the question for a slot leaves TPU out. The
  filament page of a printer without an AMS offers it (see
  [How do I print without the AMS, and go back to it?](#without-ams)).
- **Another slot without unloading first:** load the new slot while the old one is still in the head. The
  printer then does the same change as in a print: it cuts the old filament, pulls it back into the AMS buffer
  only (not onto the spool), feeds the new one and purges into the chute. It heats for the hotter of the two
  materials. `LOAD_FILAMENT SLOT=<n>` in Mainsail does the same. This change outside a print is new: watch
  the first one.
- Unloading the slot that is in the head asks first. Tick **Only into the buffer** to pull the filament back
  only as far as the AMS buffer, as in a colour change during a print.
- While a print **runs**, loading and unloading are refused. While it is **paused**, one slot can be loaded or
  unloaded; **Unload all** stays refused. After that, Resume: the AMS feeds the print as before.

<a id="without-ams"></a>

**How do I print without the AMS, and go back to it?**
For TPU and other soft filament, or a spool that does not fit the AMS:

1. Unload on the AMS page first.
2. Unplug the AMS cable from the printer, or switch the AMS off. Before you print, check Home: with the cable
   out it says **No AMS – single-colour printing**; with the AMS switched off, after about half a minute,
   **AMS not answering – switched off? Printing works without it.**
3. Load on the filament page (**Filament** on Home) and print. A file that uses one colour prints with the loaded
   filament, also when your slicer project lists several: no other profile, no need to remove the others. A file
   that uses several colours asks at its start, before the first layer, whether to print with a filament change by
   hand at every colour (the print pauses each time) or to cancel.
4. To go back: unload on the filament page, plug the AMS cable in or switch the AMS on (Home shows the slots
   again), and load a slot on the AMS page.

If filament you fed by hand is still in the toolhead when the AMS is back, the printer does not know which slot
it came from and refuses to load or change anything until it does: the display asks whether it is from the slot
you are loading. It is not, so answer No, unplug or switch off the AMS again, unload on the filament page, and
bring the AMS back.

<a id="second-ams"></a>

**Can I connect a second AMS?**
Yes, but this is **experimental**: the driver supports two units and is checked with simulated ones, not yet on a
printer with two real ones. Watch the first prints. The spools of the second unit are slots 5 to 8.

1. Connect the first AMS alone, switch it on and enter `ls /dev/serial/by-id/` over SSH. Note the name that
   contains `STM32_Virtual_ComPort`. Connect the second AMS too, enter the command again and note the new name. The
   two differ in the serial number at the end.
2. In `printer.cfg`, set both names in the section `[arco_ams]`, the first AMS as `dev_port`:

   ```
   [arco_ams]
   dev_port: /dev/serial/by-id/usb-STMicroelectronics_STM32_Virtual_ComPort_<serial 1>-if00
   dev_port2: /dev/serial/by-id/usb-STMicroelectronics_STM32_Virtual_ComPort_<serial 2>-if00
   ```

   `/dev/ttyACM1` and `/dev/ttyACM2` work as well. But those numbers follow the order in which the devices appear, so
   the two units can swap, and with `dev_port2` set the printer does not look for an AMS on another port by itself.
3. Save and restart Klipper. `ARCO_AMS_STATUS` in the console shows both units.

- **The display shows slots 1 to 4 only.** Load and unload the others in Mainsail or Fluidd, for example with
  `LOAD_FILAMENT SLOT=5 TEMP=230` and `UNLOAD_FILAMENT SLOT=5 TEMP=230`.
- **Slicer:** filament 5 of the project comes from slot 5, and so on up to 8. The display can assign the first four
  filaments to other slots, but only to slots 1 to 4.
- **Auto-refill** stays within one unit: a spool in slots 1 to 4 is never followed by one in slots 5 to 8.
- **Slots 5 to 8 do not feed, or the wrong one does:** the second unit may count its slots differently. Add
  `second_unit_channels: global` to the same section, restart Klipper and try again with one slot. Please report
  which setting works for you.

**How do I clean the nozzle by hand?**
Press the macro **NOZZLE_CLEAN** in Mainsail or Fluidd. The printer heats the nozzle for the loaded material over the
chute, then wipes it again and again while it cools to 140 °C, and leaves the heater off. That takes a few minutes. If
the printer does not know the material yet, enter the print temperature as `TEMP`. It does not run during a print.

**What is auto-refill?**
For a single-colour print with the AMS. When the loaded spool runs out at the AMS, the printer changes to the
next slot that has filament and prints on. Use the same material and colour in that slot: the change purges only a
little.

- Switch it on the AMS page of the display (**Auto refill**), with `unbound` → `a` → `3`, or with the switch
  `AMS_Refill` in Mainsail (AddOn feature `switches`). It is off at first and stays as you set it after a
  restart.
- It acts in a print that uses one colour, also when your slicer project lists several filaments. It does not act
  when the print uses several.
- Several filaments in the project: it only changes to a slot that has the same colour and material in the slicer.
  Filament 1 of the project is slot 1, filament 2 is slot 2, and so on. For a spare spool, list it as a filament of
  its own with exactly the same colour.
- One filament in the project: the printer does not know the colours of the other slots. It takes the next slot with
  filament that was loaded at the same temperature.
- No slot that fits: the print goes on until the toolhead runs empty, then it pauses.
- It is new. Watch the first print it acts in.

**What is the File Check?**
A look at every print file before it starts, wherever you start it from. The printer asks "print anyway or cancel"
when the file

- was not sliced with an UNBOUND profile,
- uses commands the printer does not know (they would be skipped), or
- moves outside the travel (the print would stop there).

An OrcaSlicer file whose end is missing is not started at all. Nothing heats or moves before you have answered. A file
you printed anyway is not asked about again until Klipper restarts or the file changes. Of a very large file only
the beginning, the end and a part in between are read.

To print without the check, switch **File Check** off in Mainsail or Fluidd, next to the chamber light. It stays as
you set it after a restart.

More: [Macro guide](MACROS.md) · [Troubleshooting](TROUBLESHOOTING.md) · [Quickstart](QUICKSTART.md) ·
[Display interface](DISPLAY-API.md) · [README](../README.md)
