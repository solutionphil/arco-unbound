<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="../assets/logo-docs-dark.svg"><img src="../assets/logo-docs.svg" alt="Arco Unbound" width="260"></picture></p>

# Troubleshooting

Grouped by **when** you see the problem: the same words on screen mean different things at different
stages. The two tools that fix most things are in the `unbound` menu: **`r`** (emergency repair) and
**`3`** (self-heal guards).

## While installing from the stick

> 🚪 **Escape hatch** — until the eMMC write starts (image missing, checksum wrong, flasher hangs): **pull
> the stick and power-cycle.** Without the image on the stick the flasher stands down and the old system
> boots. Once the write has begun, leave the stick in and the power on.

**The installer says its payload is damaged**
`install-unbound.sh` was changed or cut off on the way to the stick — usually by opening it in an editor.
Copy it from `Arco-Unbound-USB.zip` to the stick again. Nothing was changed on the printer.

**The installer asks for `yes`**
That is the one confirmation: it shows one summary (your risk, the target eMMC, the image, the Wi-Fi the
new system will use) and waits for `yes` typed out in full. Anything else cancels. The printer restarts
and writes as soon as you answer.

**"sha256 MISMATCH" — refusing to flash**
The image on the stick is not the image the checksum describes. Almost always the stick, not the download:

1. Plug the stick **straight into the printer**, never through a hub.
2. Copy the image again and eject the stick properly before pulling it.
3. Check the copy on your PC: `certutil -hashfile <image> SHA256` (Windows) or `sha256sum -c <image>.sha256`
   (Linux). Wrong there too → download again.
4. CRC or I/O errors in the log → that stick is failing. Use another one, preferably plain USB 2.0.

**Nothing happens on reboot — the old system just boots**
The flasher only runs when it finds the armed image on the stick. The stick must be in and the image at the
top level (not in a folder) under its original name. An arming holds for one boot: once the old system
has started again it removes the arming by itself, so the same stick cannot overwrite the printer weeks
later. Fix the stick, then start the installation again. `arco-selfflash.log` on the stick says what it
looked for.

**The display stays dark while the stick is being written**
The flasher works without the display: it only shows progress there, and a dark panel does not stop it.
⚠️ **Do not switch off.** The checksum takes a few minutes; a backup before the install takes about half
an hour more (32 GB eMMC). The write and its check together take about 5 to 10 minutes. Then the printer
restarts by itself. After that the panel can stay dark for several minutes more during the first boot
(see *First boot* below).
Afterwards `arco-selfflash.log` on the stick says what happened. Its last lines are `verify OK … rebooting`
when everything went through. A line starting with `display:` says whether the panel answered, and at
which rate:
- `answers at 115200` → the panel was reachable. If it still showed nothing, check its cable.
- `answered at …, switched to 115200` → the panel was set to another rate. The flasher handled that.
- `no answer to sendme at any rate` → the panel did not answer at all, for example because it is still
  in update mode from an interrupted display flash. The printer itself is not affected, and the first
  boot flashes the display firmware anyway.

**The display says "Write FAILED", "Write incomplete" or "Verify FAILED"**
The write had already begun, so the old system on the eMMC is overwritten: pulling the stick does not bring
it back. The printer stops on that screen. Leave the stick in and switch the printer off and on **once**.
Nothing is written by itself at that start: the arming was part of the old system.
- **Arco Unbound starts** → install again at once, so that a verified image is on the eMMC:
  `cd ~/printer_data/gcodes/USB && sudo sh install-unbound.sh`, choice 3 (Install). Do not keep using the
  system as it is: after a failed write or a failed check it can start and still carry damaged files.
- **A restore failed and a system starts** → write the image again at once: on Arco Unbound menu
  `unbound` → `i` → `r`; on any other system, in the stick's folder,
  `sudo sh install-unbound.sh --arm --image <image name>` (if `install-unbound.sh` is not on the stick, copy
  it there from `Arco-Unbound-USB.zip` first). On the guided way back to the factory system, the MCUs and the
  display already run factory firmware again; only the eMMC step is repeated.
- **Nothing starts** → the eMMC has to come out and be written on a PC.

Your backup on the stick is unaffected. `arco-selfflash.log` on the stick says which step failed.

**The printer does not see the stick**
It mounts at `~/printer_data/gcodes/USB`. If that folder is empty, find the partition with `lsblk` and
mount it at that same path — the tools look there by name:
```bash
sudo mkdir -p /home/mks/printer_data/gcodes/USB
sudo mount /dev/sda1 /home/mks/printer_data/gcodes/USB
```

**More than one image on the stick**
The tools take the first match, so an older image or a `(1)` re-download can win silently. Start from an
empty stick with only the files from the zip.

## First boot

**The display stays dark after the install**
Normal: the display installs its own firmware on the first boot, about **10 minutes** (about 15 when it had
to fall back to the slower rate), and
shows little or nothing meanwhile. The IP is in `ip.txt` on the stick.
⚠️ **Do not switch off.** If it is interrupted anyway, see the next entry.

<a id="display-first-flash"></a>

**The display stops during its first flash**

*Route 1 — normal recovery, in this order:*

1. **Power-cycle the printer.** `arcoscreen` finds the state `running` in
   `~/.arco-unbound/display-flash.state` and starts the flash again from the beginning — another
   ~10–15 minutes. Do not switch off meanwhile.
2. **After 3 failed automatic attempts it stops trying** (state `failed 3`). Flash by hand over SSH:
   `unbound` → `d` → `f` (re-flash), or
   ```bash
   bash ~/arco-unbound/scripts/display-flash.sh
   ```
   It stops the display service, flashes and starts the service again.
3. A panel left half-flashed **stays in its update mode and is harmless**: a blank or progress screen that
   waits for the next flash.

*Route 2 — fallback: microSD card in the display.* Only when the serial flash keeps failing, or you have
no SSH.

1. Get `firmware/display/arco-unbound.tft` — from the kit repository, or copy it off the printer at
   `~/arco-unbound/firmware/display/arco-unbound.tft`.
2. Format a microSD card as **FAT32** (32 GB or smaller works best) and put **only this one `.tft` file**
   in its root — no other `.tft`.
3. Power off. Insert the card into the slot **on the back of the display** — the display's own slot, not
   the printer's USB port. Getting to it may mean loosening the display cover or the printer's front panel.
4. Power on. The display finds the file, shows its own update progress and writes the firmware.
5. When it reports that it is finished: power off, **remove the card**, power on. Left in, the card
   flashes the display again on every start.

After a microSD flash, `arcoscreen` sees the matching version and does nothing more.

**I flashed a different display firmware on purpose**
A foreign firmware flashed deliberately (the factory one before going back to Buster, for example) is left
alone: no automatic flash on the next boot. `unbound` → `d` → `f` puts the Unbound firmware back.

**The display runs another firmware and Mainsail asks about it**
Outside a fresh install, `arcoscreen` never replaces a display firmware that is not the Unbound one by itself.
When the panel does not report an Unbound version, Mainsail and Fluidd show the dialog *Display firmware*:
- **Install it** — writes the Unbound display firmware (about 10 minutes; not during a print).
- **Leave this firmware alone** — no question again for this firmware.
- **Never ask again** — the display is never flashed or asked about by itself any more, not even after an
  interrupted flash and not for a newer Unbound version. `unbound` → `d` → `a` switches this back on
  (`bash ~/arco-unbound/scripts/display-menu.sh autoflash on|off|status`); `unbound` → `d` → `f` and the
  installer still flash on request.

**The printer never appears on the network**
- Pick a network on the display's **Wi-Fi page** (the first-run setup ends there). Only when the display does
  not work, the printer opens the portal **`Arco-Unbound-Setup`**: join it with a phone and choose your network.
- Or put a `wifi-seed.txt` on the stick (`SSID=` / `PSK=` / `COUNTRY=`, plain text, no quotes) and
  power-cycle. This works also on a printer that already has a network stored (moved to a new place, for
  example): the seed's network replaces the stored one. A seed with a password that cannot work (fewer than 8
  or more than 63 characters) is refused, and the stored network stays. Each seed is used once: afterwards it is `wifi-seed.txt.applied`, with the SSID kept and the
  password taken out. To use it again, rename it back to `wifi-seed.txt` and type the password in after
  `PSK=` once more.
- A network name or password that contains a double quote `"` or a backslash `\`, umlauts, accents or
  Chinese, Japanese or Korean characters works in the seed, in the portal and on the display's Wi-Fi page.
  Pick the name from the list, or write it exactly as it is.
- **2.4 GHz only** — the Arco has no 5 GHz radio.
- **A hidden network** (one that does not broadcast its name) is not in the display's list: put a
  `wifi-seed.txt` with its exact name on the stick and power-cycle. Without a working display, the portal's
  *Other / hidden network…* takes it as well.

<a id="wifi-wpa2"></a>

**The printer does not join the Wi-Fi although the password is right**
Or the display says *No address from the router*, or `unbound.local` and the IP address do not answer, or the Wi-Fi is
gone after a restart. (Before 1.2.13 the display said *connected* even without an address.)
First let the printer try by itself (since 1.2.13). There are two ways to do the Wi-Fi handshake with the router: in the
printer's Wi-Fi service or in its Wi-Fi chip. The printer uses the service and changes over when that does not connect:

- **A network is stored already:** switch the printer off and on and wait three minutes. When the router answers but
  the connection fails, the printer tries the other way and keeps it if that one connects.
- **You are choosing the network on the display:** enter the password again. After the second failure in a row the
  display says *Trying a second way*. That takes up to two minutes.

It never changes over during a print. [More about it](#wifi-handshake).

If that does not help, look at the encryption your router uses. With **WPA2 + WPA3** mixed, one owner's printer did not
get onto the network, and **WPA2 (CCMP)** alone solved it. Other routers work with the mixed setting, so change it only
when you have this problem.

1. In the router, set the security of the 2.4 GHz network to **WPA2 (CCMP)**, also called WPA2-PSK (AES). On a
   FRITZ!Box it is the WPA mode in the security settings of the wireless network. A guest network with WPA2 is enough
   to try it.
2. Switch the printer off and on.
3. Still not on the network? Choose it again on the display's Wi-Fi page and enter the password.

With a mesh, change it in the main router and check that the repeater has taken it over.

<a id="wifi-handshake"></a>

**Which way does my printer use for the Wi-Fi handshake, and how do I change it?**
Over SSH (or with a network cable, when the Wi-Fi is the problem):
```bash
sudo arco-wifi-mode status
sudo arco-wifi-mode chip
sudo arco-wifi-mode service
```
`status` answers `service` or `chip`. The other two set it for good and switch at once; the Wi-Fi is gone for about ten
seconds, and an SSH session over Wi-Fi may hang. What the check at each start found is in
`/var/lib/arco-unbound/wifi-mode.log`, which is also in the support bundle. After the update to 1.2.13 the new way
starts at the latest with the second restart of the printer. If you have `brcmfmac` options of your own in `/etc/modprobe.d`, the kit sets nothing.

<a id="ssh-host-key"></a>

**SSH says `REMOTE HOST IDENTIFICATION HAS CHANGED`**
Normal after an installation: the new system makes its own keys, and your PC still remembers those of the old one.
Remove the old entry on your PC, once for each name you use, then log in again and answer `yes`:
```bash
ssh-keygen -R unbound.local
ssh-keygen -R <printer-ip>
```
PuTTY shows a warning of its own instead: accept the new key there. If the message comes without an installation
before it, check first that the address really belongs to your printer.

**`unbound.local` is not found**
Your network does not pass mDNS (common on guest and corporate networks). Use the IP: the display shows
it, the printer writes it to `ip.txt` on the stick at every boot, and your router lists it under the name
`unbound`.

**The page opens, but stays empty or says *Unauthorized Host domain***
Newer Moonraker versions check the name in the address bar. The printer accepts `unbound`, `unbound.local`, its IP
address and the names home routers give it, such as `unbound.fritz.box` or `unbound.lan`. If yours uses another ending,
open the page with the IP address, then add the ending to `cors_domains` in `moonraker.conf`, for example
`    *.myhome.net` and `    *.myhome.net:*` (the second one is for Fluidd), and restart Moonraker.

**The status bar shows a Klipper hint pill**
Klipper is starting, stopped or in error. Tapping the pill offers the matching restart. Coming from stock
Buster, it stays until the MCUs are flashed — see [MCU-FLASH.md](MCU-FLASH.md); a restart cannot clear it.

## Flashing the MCUs

**The toolhead flash ends with "FlashError" although the output looked complete**
Tap **RESET** on the toolhead board once, then run the step again. There is no timing window: hold BOOT,
tap RESET, release BOOT.

**The flasher cannot find the toolhead at all**
The printer must be **switched on** for the flash — only the teardown happens with the power off.

**Klipper says `mcu: Unable to connect` after the flash**
Power-cycle first (a reboot is not enough). The kit writes the F407's chip id into `printer_MCU.cfg` by itself
at the next klipper start when exactly one flashed F407 is connected. Still there → see the end of
[MCU-FLASH.md](MCU-FLASH.md).

**The flasher says the printer is printing or paused**
`!! This printer is printing right now` (or `paused`): flashing stops Klipper, so it is refused while a
print runs or is paused, and nothing was changed. Let the print finish or cancel it, then start the flash
again. The display says the same.

**A flash was cut off, or Klipper cannot reach the main board or the toolhead any more**
Do not switch off first: a main board that waits in its DFU mode is written directly when you run the flash
again. Run `unbound` → `1` again. If the main board is not found at all, switch the printer off and on and
run it once more: the main board goes into DFU mode by software, it has no buttons for that (only the
toolhead board has BOOT and RESET). The steps for both boards:
[MCU-FLASH › When an MCU no longer answers](MCU-FLASH.md#when-an-mcu-no-longer-answers).

## Klipper errors

**Klipper does not start, or stops after a Klipper/Moonraker update**
Run **`unbound` → `r`** (emergency repair). You do not have to know what went wrong. It asks one question
first: Klipper is restarted at the end, continue? Answer `y`. Then it checks and repairs the kit's extras,
`[arco_mcu_timing]` and file ownership in `~/klipper` and `~/moonraker`, restarts Klipper and reports what
it repaired and whether Klipper is ready. On a healthy printer it repairs nothing, but it still restarts
Klipper.
⚠️ **Not during a print.** The restart ends a running or paused print. The menu warns you when a print is
running, but it does not stop you.

<a id="kaos"></a>

**Klipper does not start, or behaves oddly, after KAOS was installed**
KAOS is currently no longer supported and must not be installed on Arco Unbound: it is incompatible with the new scripts
and the new software. Remove its files and every `[include …]` line for them from `printer.cfg`, then run
`unbound` → `r`. If Klipper still does not start, its package has replaced files of the kit: install Arco Unbound again
from the stick, or restore your own backup of Arco Unbound (`unbound` → `i` → `r`).

**A guard is reported missing or off**
`unbound` → `3` checks every guard and repairs or switches single ones on and off. The off switches are the
**`*.conf.disabled`** files in `/etc/systemd/system/klipper.service.d/`.
⚠️ **Never delete those files** — they are how a guard stays switched off. Use the menu.

**Every command is rejected and `RESTART` does not help**
An MCU shutdown latches. `RESTART` only restarts the host side; **`FIRMWARE_RESTART`** clears it. In the log,
trust the **first** error — everything after a shutdown is a consequence of it.

**"Timer too close" during calibration or a fast print**
The real-time tuning (CPU governor, affinity, IRQ pinning, `[arco_mcu_timing]`) is incomplete.
`unbound` → `3` shows and repairs what is missing; `unbound` → `r` restores `[arco_mcu_timing]`.
Do not run anything heavy on the printer during a calibration.

**A `BlockingIOError: [Errno 11]` traceback in `klippy.log`**
Harmless. Klipper always opens a legacy G-code channel that nothing reads; when its buffer fills, the write
is refused once per Klipper start and the channel is dropped. Not the fault you are looking for.

**The first layer sits too low and the nozzle scratches the bed**
The nozzle is the probe here, and the load cells only report contact once there is some force — that bit
of pressure ends up in your first layer. Mainsail's Z slider is a **live** correction that `PRINT_END`
clears; the lasting value is `[probe] z_offset` (more **negative** = nozzle higher, more **positive** = nozzle lower; a fresh install
starts on `-0.03`, an older one may still be on `0`). Set it on the display: **Calibrate**, card **Z offset**,
two taps on **− ↑**, then **Save**, and look at the next first layer. The manual shows it
[step by step](MANUAL.md#z-offset).
**Experimental**: the AddOn macro **`UNBOUND_Z_OFFSET_TEST`** prints a row of small single-layer squares in the
middle of the bed, each a little further from the bed than the one to its left. Pick the smoothest square in
the dialog (on the display or in Mainsail) and save; the printer asks for the material first when it cannot
tell which one is loaded. On the display it starts from **Calibrate**: tap the **(i)** on the Z offset card,
then **Test print**. It takes about 15 minutes. The plate must be empty and clean, and filament must be
loaded. Take the squares off the plate afterwards: they lie where the next print starts.
The squares are printed with a flow ratio of 0.95. When your filament's slicer profile uses another one,
give the test that value: the display asks for it before it starts (in percent, 80 to 120, so 0.95 is 95),
from the console it is `UNBOUND_Z_OFFSET_TEST FLOW=0.9`. Squares that are too full look "too close" and send
the result too far from the bed. Neighbouring squares are 0.02 mm apart, a tenth of a first layer;
several squares in a row usually look alike, and the middle of those is the value to take.
Before the squares, the test cleans the nozzle. With an AMS, the nozzle heats up over the purge chute and
pushes out 30 mm of filament there (`PURGE=` sets another length). Then it is wiped, and a short line in
front of the first square starts the print. What oozes while the nozzle heats falls into the chute, not onto
the plate. Without an AMS there is no purge: the nozzle heats up over the start of that line.

**While homing, the bed keeps rising and does not stop at the nozzle**
Press the emergency stop at once (the red button on the display, or in Mainsail). The nozzle is the Z
endstop: Z stops on the load cell's signal. When that signal never comes (toolhead cable loose, the probe not
switched on), Klipper keeps searching for up to one and a half times the Z travel and the bed presses against
the nozzle. Check the toolhead cable before homing again. A homing that stopped on an error leaves Z not
homed, so the next `G28` measures Z afresh.

**Belt tension readings disagree**
Measure where both spans are equal — the AddOn macro `BELT_TENSION` parks there. Keep the steppers
energised (`M84` makes the reading worthless), and aim for equal pitch on both belts, not a frequency.

## During a print

**Heaters and motors switched off by themselves**
After one hour without any activity the printer switches the heaters and the motors off, and the console
says `Idle: heaters and motors off`. Heat up again and home before you go on. In a **paused** print only
the nozzle goes off, the bed and the motors stay on (`Paused for an hour: nozzle off, bed and motors stay
on - RESUME heats it again`). Resume heats the nozzle back to its temperature first (`heating the nozzle
back to … C before resuming`), then the print goes on. See [FAQ › idle switch-off](FAQ.md#idle-switch-off).

**`G28 refused: a print is paused`**
Homing Z runs the nozzle to the bed centre, where the part stands, so it is refused in a pause. A pause does
not need it: the motors hold the position. `G28 X Y` still works. To home Z, cancel the print first.

**A macro says `not while a print is …`**
Calibration macros move the head over the bed, heat or switch heaters off. They refuse while a print runs or
is paused and change nothing. Run them on an idle printer. `Z_TILT_ADJUST`, `Z_TILT_LEVEL` and `G30` are
refused only in a pause, because a print's start G-code may call them.

**"Check this file first" when a print starts.** The file does not fit this printer, and nothing has been heated yet.
The dialog says why:

- *Not sliced with an UNBOUND profile:* choose an UNBOUND printer profile in OrcaSlicer, slice again and upload. This
  happens when OrcaSlicer's own **Phrozen Arco 0.4 nozzle** is selected, for example after an update.
- *Unknown commands:* the file is for another printer, or a macro it calls is missing. Klipper skips such a command.
- *Moves outside the travel:* the print would stop there. Check the position and the printer profile in the slicer.

**Print anyway** starts it all the same. To switch the check off, use the switch **File Check** in Mainsail or Fluidd.

**"The end of this file is missing".** The upload or the export broke off. Slice or upload the file again.

## During a print with the AMS

**A multicolour print asks for manual filament changes although an AMS is there**
The printer did not see the AMS when the print started. Cancel the print: without the AMS nothing feeds the
filament, and the print may run empty. Then look at the AMS page on the display. If it shows no slots, check that
the AMS is switched on and its USB cable is in.

Other USB devices with a serial port, such as a probe or a sensor board, can take the number the AMS usually has
(`/dev/ttyACM1`). The printer then looks for the AMS by its USB name and says so in the console: `the AMS is on …,
not on …`. This works with one AMS set up; for two, see
[Can I connect a second AMS?](FAQ.md#second-ams). When it is still not found, switch the printer off, unplug the
other USB devices and try again with the AMS alone.

**A spool ran out or the filament broke, and the print paused**
The display names the slot. Put a new spool into **that same slot**, then tap **Resume**. When the toolhead
is empty, the printer first feeds the slot again: it heats the nozzle, feeds the filament to the head, purges
into the chute and wipes. Then the print goes on.

- The slot is still empty at the AMS: the print stays paused and the message says so.
- The printer does not know which slot the print uses: load it on the AMS page, then resume.
- This works the same from Mainsail or Fluidd (`RESUME`).

**The print paused, but filament is still in the head** (a failed colour change, a clog)
Then Resume does not feed by itself. Open the AMS page on the display: while the print is **paused**, you can
unload and load one slot there. **Unload all** stays refused. Then tap **Resume**. While the print runs,
loading and unloading are refused.

**The AMS stops on a thin tip or another very slow part** ("its buffer is full")
A part that needs hardly any filament, less than about 4 mm a minute, keeps the buffer of the AMS full, and after a
minute the AMS takes that for a clog. The printer recognises this: it lets the print go on and tells the AMS to keep
feeding. The console says so: `the AMS buffer stayed full because the print needs very little filament`. If the AMS
does not feed again, the print pauses as it does for a clog; tap **Resume**.

To avoid such parts altogether, set **Min print speed** in the filament's cooling settings in OrcaSlicer to 10 mm/s.
With 0 the slicer slows a thin tip down to 2 or 3 mm/s. If the tip gets soft, print two parts at the same time.

**`arco_ams: … refused - a print is running (pause it first)`**
Loading, unloading and the cutter check pull or cut the filament the print is using. While a print runs they
are refused from the display, from Mainsail or Fluidd (Load / Unload) and from the console. Pause the print
first; in a pause they work. What the print file itself sends is not affected.

## Updates

**A fix the changelog promises has not taken effect**
Config repairs are applied by the guards when the klipper **service** starts. Klipper's own `RESTART` and
`FIRMWARE_RESTART` do not run them:
```bash
sudo systemctl restart klipper
```

**The update asks for a power-cycle**
A kit update copies files as the printer user; new guards or system settings need root. The update then
says `>> please POWER-CYCLE the printer once`. Do that when it suits you — it is applied on the next start,
and the log is `printer_data/logs/arco-reconcile.log`. `unbound` → `3` does the same check by hand.

**`printer.cfg` changed after an update**
Once per printer, an update sets a few safety values in your `printer.cfg`, and only where the old default
still stands. The file as it was before is `printer.cfg.pre-safety.bak`, next to it. What changed and what
was left is listed in `~/.arco-unbound/printer-cfg-safety-migrated`. Details:
[FAQ › safety values](FAQ.md#safety-values). To go back, put your own value into `printer.cfg` again and
restart the klipper service; the change is not made a second time. The one exception: after you restore
a settings save, it is checked once more on the restored file.

**No network, but a kit update on a stick**
Unzip the release's `Arco-Unbound-Update-<version>.zip` onto the stick (the folder `UNBOUND-UPDATE` in its
root) and open **System → USB** on the display. The same from a shell:
```bash
bash /home/mks/printer_data/gcodes/USB/UNBOUND-UPDATE/unbound-install.sh /home/mks/printer_data/gcodes/USB/UNBOUND-UPDATE/arco-unbound-<version>.bundle
```
It refuses an older package, one for another channel, and a kit with its own commits, without changing
anything. (An old kit without git history: `bash ~/arco-unbound/scripts/update-from-usb.sh /path/to/kit.tar`.)
The installer, run by hand, refuses while a print is running. update-from-usb.sh asks before it puts in an
older kit, and runs the new kit's after-update step itself when that kit can (1.1.0 and later); for an older
kit the next start of the klipper service brings it.

**Updating the AMS firmware**
The update package has a row **AMS**, but it carries no firmware: put your own `FW_Arco-AMS_*.bin` (the file
from Phrozen's own firmware release) into the `UNBOUND-UPDATE` folder on the stick. Then **System → USB**, tick
**AMS**, **Install**. It takes about 5 minutes — do not switch the AMS off and do not unplug its USB cable while
the display says *Updating the AMS*.
- Only firmware files the kit knows are accepted (their checksums are in `firmware/ams/known.json`), and only on
  the AMS model they are for. Anything else is refused before the AMS is touched.
- If the update is interrupted (power, cable), the AMS waits in its update mode and does nothing else. The
  display offers to repeat it — at once, and again after a restart — from a copy it kept, no stick needed. If the display offers nothing (the kit was reinstalled or its settings
  reset), run `unbound` → `a` → `4` (AMS waits in its update mode): it shows the model of your firmware file
  and repeats the update after you confirm.
- `"ams_ota_ok": false` in `~/.config/arcoscreen/ownpanel.json` switches the AMS update off on a printer.

## When none of this helps

Collect a **support bundle** before you ask: switch on the AddOn feature **`UNBOUND_SUPPORT`** (`unbound` →
`4` → `c`), then run the macro from Mainsail or Fluidd. It writes **`arco-support.tar.gz`** next to `printer.cfg`,
ready to download from the config file list: log tails, your config, kit version and channel, features,
guards and host state. Anything that looks like a key or password is blanked out; the bundle's
`README.txt` says how much. It refuses while a print is running.

More: [FAQ](FAQ.md) · [MCU flash](MCU-FLASH.md) · [Quickstart](QUICKSTART.md) · [README](../README.md)
