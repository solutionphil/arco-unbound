# scripts/ — what each script is for

The paths of these files are part of the kit's interface: systemd drop-ins written by `optimize-boot.sh`,
`gcode_shell_command` entries in the owner's `AddOn.cfg`, the `unbound` menu wrapper and the commands in the docs
all call them as `/home/mks/arco-unbound/scripts/<name>`. A script that moves breaks printers that already have
those paths, so the folder stays flat and the groups below are the map. systemd units live in `../system/`.

## The `unbound` menu
| Script | Does |
|---|---|
| `unbound_setup.sh` | the menu itself (`/usr/local/bin/unbound` runs it) |
| `_arco-lib.sh` | shared helpers and the menu actions; sourced, never run |
| `ams-menu.sh`, `display-menu.sh`, `net-menu.sh` | the AMS, display and network sub-menus |
| `klipper-gcode.sh` | send one G-code line to Klipper through Moonraker and print the answer |

## Guards (run before Klipper / Moonraker start, wired by `optimize-boot.sh`)
| Script | Drop-in | Does |
|---|---|---|
| `apply-arco-extras.sh` | klipper 16 | install the kit's Klipper extras into `klippy/extras/` |
| `root-hook.sh` | klipper 19 (root) | after a kit update: arm and run the reconcile (`optimize-boot.sh`); `/etc/timezone` via `sync-timezone.sh` |
| `apply-update-manager.sh` | moonraker 22 | keep the kit in Moonraker's update manager |
| `apply-addon-merge.sh` | klipper 24 | bring new `#@FEAT` blocks into `AddOn.cfg` (`addon_merge.py`) and the kit-owned pieces (`KIT_OWNED`: update console, `support_bundle`) to the kit's version; before that, once per printer, the `printer.cfg` safety values (`migrate-printer-cfg.py`); at every start, printer.cfg's plain `[output_pin board_fan]` follows the real state of PA2 (`addon_features.py --sync`, backup `printer.cfg.boardfan.bak`) |
| `apply-reconcile-check.sh` | klipper 25 | notice that the kit moved since the last root-side run |
| `apply-theme-variants.sh` | klipper 26 | carry Mainsail theme changes into the installed theme; put `unbound-theme-macros.cfg` in place or bring it to the kit's version |
| `repair-guards.sh` | `arco-guard-repair.service` | re-run `optimize-boot.sh` when guards are damaged |
| `check-guards.sh` | — | are all guards wired? `--fix` installs missing ones |
| `guards-toggle.sh` | — | switch single guards off and on (`.conf` ↔ `.conf.disabled`) |

## System set-up (root)
| Script | Does |
|---|---|
| `optimize-boot.sh` | the one idempotent set-up: guards, units, hostname, system settings, leftovers of old kits |
| `arco-firstrun.sh` | first boot of the image: SSH keys, resize, USB automount, set-up, Wi-Fi (`../system/arco-firstrun.service`) |
| `arco-firstwifi` | bring up Wi-Fi from `/boot/arco-wifi.txt` |
| `wifi-portal/` | the phone set-up portal (`Arco-Unbound-Setup` access point) |
| `arco-wifi-rearm.sh` | put the set-up portal back within reach when the network is lost |
| `arco-wifi-mode.sh` | who does the Wi-Fi handshake, the Wi-Fi service or the chip (`status` / `other` / `keep` / `back` / `service` / `chip`), and the check at every boot that tries the other way when the Wi-Fi does not connect; installed root-owned as `/usr/local/sbin/arco-wifi-mode` by `optimize-boot.sh` |
| `arco-write-ip.sh` | leave a "how to reach me" note on the USB stick |
| `arco-update-refresh.sh` | clear the update manager's "INVALID" after a fresh flash |
| `apply-web-seeds.sh` | the web-interface seeds in order (`arco-web-seeds.service`), incl. `apply-macro-groups.py` |
| `apply-selfflash-seed.sh` | headless onboarding for the eMMC self-flash path |
| `resize-emmc.sh` | grow the root filesystem to the whole eMMC and check the sizes; a failure leaves `/var/lib/arco-unbound/resize-pending`, and `--if-pending` (run at every boot by `arco-wifi-rearm.sh`) tries again |
| `setup-nginx-ports.sh` | Mainsail on port 80 as well as 81 |
| `setup-theme-painter.sh` | the Theme Painter for the colours of the display (`../web/theme-painter/`): its address `/server/theme-painter/` and the popup in Mainsail and Fluidd; `remove` takes both out of the nginx sites again |
| `arco-privacy.sh` | the root helper behind the display's privacy mode (`on` / `off` / `status`); installed root-owned as `/usr/local/sbin/arco-privacy` by `optimize-boot.sh`; `arco-privacy-off.txt` on a USB stick calls `off` through `../system/arco-usb-mount` |
| `apt-hold.sh`, `optimize-fs.sh`, `patch-crowsnest.sh` | package holds, `noatime`, a correct `crowsnest.conf` (by hand) |

## Updates and backups
| Script | Does |
|---|---|
| `selfupdate.sh` | check for and apply kit updates from GitHub (also `UNBOUND_UPDATE` in the web interface) |
| `channel.sh` | switch between stable, beta and alpha |
| `unbound-install.sh` | host step of an update package (UNBOUND-UPDATE on a stick): fast-forward from a git bundle |
| `update-from-usb.sh` | update an old flat-copy kit from a tarball on a USB stick, without network |
| `settings-backup.sh` | save and restore what an owner configured and measured |
| `support-bundle.sh` | collect logs and state for a bug report |
| `emergency-repair.sh` | one action for "something broke" |

## Printer configuration
| Script | Does |
|---|---|
| `install-addon-cfg.sh`, `addon-toggle.sh` | create `AddOn.cfg` from the template; switch its include on or off |
| `addon-features.sh`, `addon_features.py` | switch single `#@FEAT` blocks in `AddOn.cfg` |
| `addon_merge.py` | the merge behind guard 24 (`check` / `apply`) |
| `beacon_toggle.sh` | experimental: Beacon probe instead of the stock piezo probe |
| `migrate-printer-cfg.py` | once per printer: the safety values of the current `printer.cfg` template (idle timeout, `min_temp`, `verify_heater`) where the old template value still stands; backup `printer.cfg.pre-safety.bak`, marker `~/.arco-unbound/printer-cfg-safety-migrated`, `--dry-run` shows what it would do |
| `sensorless_toggle.sh` | XY homing with microswitches or StallGuard |

## MCUs and display
| Script | Does |
|---|---|
| `flash_mcus.sh` | build and flash the printer's MCUs, selectable; `--ui display` is the mode the display drives. Refuses while a print is running or paused; when it is cut short it starts Klipper and the display again |
| `_print-guard.sh` | "is a print running?" for the scripts that stop Klipper or take the panel (asked through Moonraker; no answer is no refusal); sourced, never run |
| `arco-mcuflash-root.sh` | the root half of the display's MCU flash; installed root-owned as `/usr/local/sbin/arco-mcuflash` (sudoers rule for exactly that file) |
| `ams-update.py` | AMS firmware update over its USB port, run by the display's update page; installed root-owned and read-only as `/usr/local/lib/arco-unbound/ams-update.py`, run only when its checksum matches and the firmware file is listed in `firmware/ams/known.json` (the kit ships no AMS firmware) |
| `install-katapult.sh` | flash the Katapult bootloader onto the toolhead MCU once (same print guard and restart as `flash_mcus.sh`) |
| `set-mcu-serial.sh` | write this printer's F407 serial into `printer_MCU.cfg` (also automatic in guard 16 when the port is missing) |
| `display-flash.sh` | write the display firmware to the panel over `/dev/ttyS1`; refuses while a print is running or paused, and starts the display service again however it ends |
| `install-fluidd.sh` | install Fluidd next to Mainsail |
