<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="../assets/logo-docs-dark.svg"><img src="../assets/logo-docs.svg" alt="Arco Unbound" width="260"></picture></p>

# Arco Unbound — Quickstart

Install Arco Unbound from the running printer with one USB stick. Works from **stock Buster**, **Arco
Unleashed** and an older **Arco Unbound**. Plan about an hour; the display firmware alone takes about 10 minutes on the first boot.
Every step with pictures: **[Manual](MANUAL.md)**. As a video, 8 minutes: **[Installation Guide on YouTube](https://youtu.be/B7Yz22078B0)**.
In short, a minute and a half: **[Install Arco Unbound on YouTube](https://youtube.com/shorts/Yfqpbc8tELo)**.

> ⚠️ **Your risk.** This replaces the factory system and will very likely void your warranty. Once the eMMC
> write has begun, a failure can only be repaired by taking the eMMC out and flashing it on a PC.
>
> 🚪 **Escape hatch** — until the write starts (image missing, checksum wrong, flasher hangs): **pull the
> stick and power-cycle.** Without the image on the stick the flasher stands down and the old system boots.

> 🔧 **Coming from stock Buster: once, the MCUs have to be flashed, and for that the extruder's covers come off.**
> Without it Klipper does not connect and the printer cannot print. The display guides you through it at the end
> of the installation. On the toolhead board you press two buttons, and they sit under the front and the back
> cover. Have a hex key ready (2.0 mm / 2.5 mm). With pictures: **[Flashing the MCUs](MCU-FLASH.md)**.
> Easiest: take the covers off before you start, with the printer switched off and unplugged. Later tap **Already
> open** on the display. Until the covers are back on, do not heat the nozzle and do not print.
>
> ✅ **Coming from Arco Unleashed or an older Arco Unbound: no covers, no buttons.** That step was done back
> then and stays on the board. New firmware goes onto the boards by itself when you start the flash.

> 🛑 **Do not install KAOS.** It is currently no longer supported and must not be installed on Arco Unbound: it is
> incompatible with the new scripts and the new software. That includes its USB package and old
> `kaos*.cfg` files. The installation removes a KAOS that is on the printer now.

## 1. Prepare the stick

**Which stick?** FAT32. The package itself needs 1.5 GB, but the **backup** (step 2, optional, recommended)
goes onto the same stick, and it is a copy of the printer's **whole eMMC — print files and timelapses
included**:

| Your printer | Stick |
|---|---|
| few print files, no timelapses | **16 GB** (recommended for everyone; the backup is about 2–3 GB) |
| many print files or timelapses, eMMC close to full | **32 GB** — print files shrink only partly, timelapse videos hardly at all |

8 GB works only for a printer that holds almost nothing. Before it starts, the backup measures how much room
it needs; when the stick is too small it says so and stops — nothing is changed. Large backups are written
in parts of 3.7 GB (`….img.gz.001`, `.002`, …, the FAT32 file limit): keep all parts together.
Windows formats FAT32 only up to 32 GB, so 32 GB is also the largest stick that works without extra tools.

1. Download **`Arco-Unbound-USB.zip`** from the release.
2. Extract it to the **top level** of a **FAT32** stick. Afterwards the stick holds:

   | File | Purpose |
   |---|---|
   | `Arco-Unbound_bookworm_6.18.30.img.gz` | the image (system, kit, display firmware) |
   | `….img.gz.sha256` | checked before anything is written |
   | `….img.gz.rawsize` | drives the progress % on the display |
   | `….img.gz.display-version` | the display firmware version in the image; the installer compares it with the panel's |
   | `install-unbound.sh` | the installer (one file, the flasher is inside) |
   | `MANUAL.html`, `QUICKSTART.html`, `MCU-FLASH.html` | the manual with pictures, this guide, and the MCU flash |
   | `SELF-FLASH-GUIDE.md`, `LICENSE`, `NOTICE` | guide and licences |
   | `DISPLAY-LICENSE.md`, `DISPLAY-THIRD-PARTY-NOTICES.md` | licence of the display firmware (read it before installing) |

3. **Wi-Fi (optional).** Without anything, the installer takes over the network the printer uses right
   now — the recommended way. Alternatives:
   - `wifi-seed.txt`, plain text, exactly:
     ```
     SSID=YourNetworkName
     PSK=YourWiFiPassword
     COUNTRY=DE
     ```
     a **2.4 GHz** network; `COUNTRY` is your two-letter Wi-Fi region.
   - `no_wifi.txt` (empty file) — no network is taken over. You set up Wi-Fi on the display at the first
     boot. Only without a working display, a phone portal comes up instead (see "4. First boot" below).
     A `wifi-seed.txt` beside it stays on the stick but is not used at the first boot either.

Do not open `install-unbound.sh` in an editor. If it gets damaged anyway, it refuses to run and tells you
to copy it again — nothing is changed in that case.

## 2. Run the installer

Plug the stick into the printer and log in via SSH as `mks` (the stick mounts at
`~/printer_data/gcodes/USB`). The login is user **`mks`**, password **`makerbase`**, unless you changed it;
the address is the printer's IP, which your router lists (`ssh mks@<printer-ip>`). Change the password
afterwards with `passwd` (the FAQ in the kit, under *Which network is the printer meant for?*, says more).

```bash
cd ~/printer_data/gcodes/USB && sudo sh install-unbound.sh
```

It checks its built-in flasher, unpacks it to `~/selfflash` and shows a menu:

1. **Check** — finds the image, verifies it, shows the target eMMC; changes nothing.
2. **Back up** *(optional, recommended)* — copies this printer's eMMC onto the stick (reboots, runs before the system starts, reboots
   back; your SSH connection ends with that, log in again afterwards). The next start of the installer says whether it is
   complete. Do it before you install, and keep it: only this backup brings back your printer as it is
   now. Without it you can only ask Phrozen's support for a factory image, which knows nothing of your settings.
3. **Install** — shows one summary: at your own risk and without warranty, the target (the internal eMMC the
   printer runs from — it is found automatically, nothing to type), the image and the Wi-Fi it will use. Type
   `yes` and it arms the flash and restarts at once.
4. **Cancel** — undoes a flash or backup that is already armed.

If the stick does not mount by itself: `lsblk`, then mount the FAT32 partition at
`~/printer_data/gcodes/USB` and run the command again.

## 3. The write

After the reboot the flasher runs before the old system starts. It checks the image against its checksum,
writes it to the eMMC and shows the progress on the display. **Leave the stick in and the power on.** The
printer reboots into Arco Unbound by itself.

## 4. First boot

1. **Wi-Fi first**, when the old network was taken over or a `wifi-seed.txt` is on the stick.
2. **Display firmware, about 10 minutes. Do not switch off.** The display installs its own firmware when it
   does not carry this version yet. Should the fast transfer fail, it starts again at the slower, proven rate
   (about 15 minutes) and keeps that rate on this printer. Before it starts, about 3 minutes pass: the logo and a
   moving bar stay on the display, first "System written", then "Preparing the
   display update", while the first start sets the system up and, when a network is known, joins the Wi-Fi first:
   usually a few minutes, at most 20 minutes, then the flash starts in any case.
   - Interrupted anyway? Power-cycle — it starts again by itself.
   - Three failed attempts in a row: it stops trying. Flash it later with `unbound` → `d`.
3. **Setup on the display:** language, country, time zone, theme, Wi-Fi. Only without a working display the
   portal **`Arco-Unbound-Setup`** appears instead: join it with a phone, choose your 2.4 GHz network, enter
   the password; the printer reboots and joins.
4. **Flash the MCUs — required once when coming from stock Buster.** The boards still run the old firmware and
   Klipper cannot connect to them. After the setup the display offers the flash and guides you through it; over
   SSH it is `unbound`, then `1`.
   - **The extruder's front and back cover have to come off for it:** the toolhead's two buttons (BOOT and RESET)
     are underneath. Switch the printer off and unplug it to open the toolhead, then switch it on again for the
     flash. The screws, the fan plug and the buttons with pictures: **[Flashing the MCUs](MCU-FLASH.md)**.
   - Power-cycle and close the covers when the display says so.
   - **This is needed only once.** Every later MCU flash runs without covers and buttons.
   - **Coming from Arco Unleashed or an older Arco Unbound?** The buttons were already pressed back then. The
     covers stay on, and the flash runs by itself; it is recommended, not required.
5. **Input shaper — needed before the first print.** A fresh install has none, so the printer moves undamped.
   Once Klipper runs, the display offers the measurement (loud, a few minutes; the result page has Save).
   Skipped? Do it before printing: **Calibrate → Input shaper**.
6. **Level the printer, in this order:** the frame by hand with the two calibration blocks, then **Bed screws**, then
   **Level Z**, both on the page **Calibrate**. The [manual](MANUAL.md#frame-blocks) shows the blocks step by step.

Then open **http://unbound.local** (or the IP shown on the display). SSH: `ssh mks@unbound.local`.

## 5. Check (optional)

The display shows the home page without a Klipper warning? Then you are done; go on with the slicer profiles.
Only when something looks wrong:

- Mainsail/Fluidd do not show Klipper **ready**: read the message there; the
  troubleshooting guide in the kit explains it.
- `unbound` → `3` → check shows whether a guard is missing or off.
- With AMS: `unbound` → `a` → status shows the slots.

## 6. Slicer profiles (OrcaSlicer)

Three printer profiles. They build on OrcaSlicer's own **Phrozen Arco 0.4 nozzle** printer, so add that printer in
Orca first. Then take one of two ways:

- **OrcaCloud** (OrcaSlicer 2.4 or newer, free account): open the bundle
  [**Arco Unbound Profiles**](https://cloud.orcaslicer.com/app/bundles/shared-bundles/311402fe-8cfc-46c0-a164-f0e53a69e193),
  click **Subscribe**, then **File → Sync Presets** in Orca. That brings all three, and Orca tells you about new versions.
- **File**, without an account: download it from the release, then **File → Import → Import Configs…** and choose it.

| Download | Use |
|---|---|
| [`Arco-Unbound-Orca-0.4.json`](https://github.com/solutionphil/arco-unbound/releases/latest/download/Arco-Unbound-Orca-0.4.json) | the standard profile, shown in Orca as **UNBOUND** |
| [`Arco-Unbound-Orca-0.4-adaptive-mesh.json`](https://github.com/solutionphil/arco-unbound/releases/latest/download/Arco-Unbound-Orca-0.4-adaptive-mesh.json) | probes a bed mesh around the printed parts before every print, shown as **UNBOUND (adaptive)** |
| [`Arco-Unbound-Orca-0.4-adaptive-tower.json`](https://github.com/solutionphil/arco-unbound/releases/latest/download/Arco-Unbound-Orca-0.4-adaptive-tower.json) | like adaptive, but the mesh also covers the prime tower, skirt and brim, shown as **UNBOUND (adaptive + tower)** |

**UNBOUND (adaptive)** leaves the area to Klipper, which only knows the printed parts. A multicolour print's
prime tower then stands outside the mesh and gets the correction of the mesh's nearest edge. **UNBOUND
(adaptive + tower)** takes the area from OrcaSlicer instead (the whole first layer, tower included). Klipper's
mesh is always one rectangle, so a tower far from the parts makes it larger, with more points to probe.
Both adaptive profiles keep their mesh as the profile `adaptive`; the full mesh measured on the display stays
`default`.

All three work with and without AMS.

After an OrcaSlicer update, check that an **UNBOUND** profile is still the selected printer and not
**Phrozen Arco 0.4 nozzle**. If a file was sliced with the wrong profile, the printer asks before it heats
(*Check this file first*; the troubleshooting guide in the kit says more).

## 7. Later updates

- **With a network:** in Mainsail or Fluidd, the macro **UNBOUND_UPDATE** or the update manager, entry
  **arco-unbound**. Or **System → Updates** on the display, or `unbound` → `6`. Then restart the printer once; the
  display offers the restart. When the update brings a new display
  firmware, the display asks after the restart whether to install it (about 10 minutes, do not switch off).
- **Without a network, from a USB stick:** download `Arco-Unbound-Update-<version>.zip` from the release.
  Unzip it onto a FAT32 stick, so that the folder `UNBOUND-UPDATE` is in the top level. Plug the stick in and
  open **System → USB** on the display. What has an update is ticked already. Tap **Install**. The parts are
  installed one after the other; for the kit, the display asks for one restart. This also works while the
  privacy mode is on. The package carries no AMS firmware: to update the AMS too, copy your own
  `FW_Arco-AMS_*.bin` into the `UNBOUND-UPDATE` folder on the stick.

## Something went wrong

| Symptom | What to do |
|---|---|
| Installer says the payload is damaged | copy `install-unbound.sh` from the zip to the stick again |
| Flash armed, but you changed your mind | `sudo sh install-unbound.sh` → cancel, or pull the stick and power-cycle before the write starts |
| Display stays on the boot screen for > 30 min | power-cycle once; then `unbound` → `d` |
| Printer moved, no network | use the Wi-Fi page on the display |
| Wi-Fi password right, still no network | enter it a second time: the display then tries another way, up to two minutes. Still nothing: set the 2.4 GHz network in the router to **WPA2 (CCMP)** instead of WPA2 + WPA3, then switch the printer off and on |
| SSH: `REMOTE HOST IDENTIFICATION HAS CHANGED` | normal after an installation: `ssh-keygen -R <printer-ip>` on your PC, then log in again |
| Klipper error after an update | `unbound` → `r` (emergency repair) |

More: [README](../README.md) · flow diagrams: [INSTALL-FLOW.md](INSTALL-FLOW.md) · flasher details:
[selfflash/README.md](../selfflash/README.md).

---

Arco Unbound is an independent, community-made project — not developed, supported, sponsored, endorsed by,
or affiliated with Phrozen Tech Co., Ltd. *Phrozen* and *Arco* are trademarks of their owners, named here
only to say which printer this kit is for. At your own risk, without any warranty; replacing the factory
system very likely voids the manufacturer's warranty.
