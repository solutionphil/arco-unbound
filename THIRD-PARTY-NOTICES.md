# Third-party notices

**Arco Unbound** (the scripts, configs, Klipper extras, the display host `arcoscreen`, docs and the Wi-Fi
portal) is licensed under **AGPL-3.0** — see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). The compiled display
firmware has its own licence, see [`firmware/display/LICENSE.md`](firmware/display/LICENSE.md).

This repository and the release image also contain or rely on third-party components that keep **their own**
licences:

| Component | What | Licence / source |
|---|---|---|
| `klippy-extras/gcode_shell_command.py` — **in this repo** | lets a Klipper macro run a shell command; several kit macros depend on it | **GPL-3.0**, © 2019 Eric Callahan (Arksine). Vendored verbatim with its header intact, from <https://github.com/dw-0/kiauh>. Full licence text: [`licenses/GPL-3.0.txt`](licenses/GPL-3.0.txt). |
| `revert-to-buster/arco-f407-buster-v0.11.bin` and `arco-f103-buster-v0.11.bin` — **in this repo** | prebuilt Klipper **v0.11** MCU firmware, so a printer can be put back on the factory Buster system (a v0.13 host cannot build v0.11) | **GPL-3.0.** Klipper at commit `e6ef48cd` (`git describe`: v0.11.0-122-ge6ef48cd). That commit is part of Klipper itself, <https://github.com/Klipper3d/klipper>, and of the printer maker's public fork <https://github.com/phrozen3d/klipper>; either repository is the corresponding source. The toolhead file was built with the four-line linker script change beside it ([`arco-f103-build.patch`](revert-to-buster/arco-f103-build.patch)), which the current ARM compiler needs, and the settings in [`arco-f103-build.config`](revert-to-buster/arco-f103-build.config). Licence text beside the binaries ([`revert-to-buster/COPYING-GPL-3.0.txt`](revert-to-buster/COPYING-GPL-3.0.txt)). |
| `theme/mainsail/variants/*/custom.css` — **in this repo** | one icon path (the `usb` glyph) embedded as a `data:` URI for the AMS / USB-stick indicators | **Apache-2.0**, © [Pictogrammers](https://pictogrammers.com) (Material Design Icons), <https://github.com/Templarian/MaterialDesign-SVG>. Full licence text: [`licenses/Apache-2.0.txt`](licenses/Apache-2.0.txt). |
| Display fonts — **inside the display firmware** | Barlow and Noto Sans CJK, compiled into the panel firmware | **SIL Open Font License 1.1**, see [`firmware/display/THIRD-PARTY-NOTICES.md`](firmware/display/THIRD-PARTY-NOTICES.md) |
| Klipper, Moonraker, Mainsail, Fluidd, Crowsnest — **image only**, not in this repo | the printer stack, installed in the release image from their upstream projects | **GPL-3.0** / their upstream licences, redistributed unmodified with this notice; versions and source: [below](#source-of-the-release-image) |
| Katapult — its code is **not in this repo** | the toolhead bootloader; `scripts/install-katapult.sh` clones <https://github.com/Arksine/katapult> onto the printer when the owner flashes the MCUs. `config/templates/katapult-f103.config` in this repo holds only our answers to Katapult's build menu for the toolhead board | **GPL-3.0** |
| Beacon `beacon.py` — **not in this repo, not in the image** | the eddy-current probe's Klipper module for the optional Beacon mode; `scripts/beacon_toggle.sh` asks first, then clones <https://github.com/beacon3d/beacon_klipper> onto the printer and copies only `beacon.py` into `klippy/extras/` | **GPL-3.0**. Our `config/templates/beacon.cfg.template` is our own text and starting values, written from the writeup **Philippe Humeau (unPhrozen)** shared with this project, with thanks. |
| Armbian / Debian system — **image only** | the operating system of the release image, including the device tree and the Wi-Fi firmware (`linux-firmware`) | the respective package licences (GPL-2.0, MIT, the Broadcom/Cypress firmware redistribution licence and others), as shipped by Debian / Armbian; kernel, U-Boot and device tree: [below](#source-of-the-release-image) |

**Not included and not downloaded:** no proprietary Phrozen software or firmware is part of this repository or
the release image. The AMS firmware is not distributed; the kit only knows checksums of known versions
(`firmware/ams/known.json`) to tell them apart.

## Source of the release image

The release image contains these GPL-licensed programs as binaries. The versions below are those of release
**1.2.15**; the notes of each release name its own.

| Part | Version in the image | Licence | Source |
|---|---|---|---|
| Linux kernel | `6.18.30-current-rockchip64`, Armbian build (`#1 SMP PREEMPT Thu May 14 13:30:26 UTC 2026`) | GPL-2.0 | Linux 6.18.30 with Armbian's rockchip64 patches, from the Armbian build framework, <https://github.com/armbian/build> |
| Device tree blobs | those shipped with that kernel | GPL-2.0 (some dual-licensed) | the same kernel source |
| U-Boot | `2022.07_armbian-2022.07-Se092-P66a8-Hd9fb-Vfc88-Bd0d2-R448a` (built May 09 2026) | GPL-2.0+ | U-Boot 2022.07 with Armbian's patches, from the Armbian build framework, <https://github.com/armbian/build> |
| Klipper | commit `e6c3e65f` | GPL-3.0 | <https://github.com/Klipper3d/klipper/tree/e6c3e65f> |
| Moonraker | commit `43264ce` | GPL-3.0 | <https://github.com/Arksine/moonraker/tree/43264ce> |
| Crowsnest | commit `13d772b` (v5.0.12) | GPL-3.0 | <https://github.com/mainsail-crew/crowsnest/tree/13d772b> |
| Mainsail | the version in `~/mainsail/release_info.json` of the image | GPL-3.0 | <https://github.com/mainsail-crew/mainsail> |
| Fluidd | the version in `~/fluidd/release_info.json` of the image | GPL-3.0 | <https://github.com/fluidd-core/fluidd> |

**Written offer.** The Arco Unbound project provides the complete corresponding source of each of these parts,
in the version shipped, to anyone who asks, for at least three years after it last distributed the image that
contains it: open an issue on the project's GitHub page. Source archives are not part of the release itself.

## Trademarks

"Phrozen" and "Arco" are trademarks of Phrozen Tech Co., Ltd. "Beacon" is a trademark of Beacon3D. All product
names, logos and brands are the property of their respective owners and are used here only to identify
compatible hardware (nominative use). Their use does not imply any affiliation with, sponsorship by or
endorsement from their owners.

Arco Unbound is an independent, community-made project. It is not developed, supported, sponsored or endorsed
by, or affiliated with, Phrozen Tech Co., Ltd. or ThroughTek Co., Ltd.

## Notes

- The printer configuration templates in `config/templates/` started from Phrozen's public Arco configuration
  ([phrozen3d/Phrozen_ARCO](https://github.com/phrozen3d/Phrozen_ARCO), AGPL-3.0) and remain AGPL-3.0.
- The first-party Klipper extras in `klippy-extras/` (`arco_ams/`, `arco_mcu_timing.py`, `arco_presence_sensor.py`,
  `arco_virtual_pins.py`, `unbound_soak.py`, `unbound_zsave.py`,
  `unbound_filecheck.py`, `unbound_switches.py`) are AGPL-3.0 and are loaded into Klipper, which is GPL-3.0. **GPL-3.0 section 13**
  expressly permits combining a covered work with an AGPL-3.0 work; the AGPL's network clause then applies to
  the combination.
