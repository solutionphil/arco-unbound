<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="../assets/logo-docs-dark.svg"><img src="../assets/logo-docs.svg" alt="Arco Unbound" width="260"></picture></p>

# Arco Unbound — Manual

The complete, illustrated way from a **Phrozen Arco** with its current system to a calibrated printer running
**Arco Unbound**. If you have done this before, the [Quickstart](QUICKSTART.md) is the short version.
▶️ The whole installation as a video, 8 minutes: **[Installation Guide on YouTube](https://youtu.be/B7Yz22078B0)**.
In short, a minute and a half: **[Install Arco Unbound on YouTube](https://youtube.com/shorts/Yfqpbc8tELo)**.
Every page of the display, also 8 minutes: **[Display Tutorial on YouTube](https://youtu.be/iD4MC_00mw0)**.

**Work through Steps 1 to 8 in order.** The printer installs **itself** from a USB stick: no PC flashing, and the
housing stays closed. Only the extruder has to be opened once, and only when you come from the factory system
([Step 7](#step-7)).

> ⚠️ **Your risk.** This replaces the factory system and will very likely void the manufacturer's warranty. Once the
> write has begun, a failure can only be repaired by taking the eMMC out and writing it on a PC
> ([Appendix A](#appendix-a)).
>
> ℹ️ **Independent project.** Arco Unbound is made by the community. It is not developed, supported or endorsed by
> Phrozen, so please do not ask Phrozen for help with a printer that runs it.

<a id="kaos"></a>

> 🛑 **Do not install KAOS.** KAOS, a separate add-on for the Arco, is currently **no longer supported** and must not
> be installed on Arco Unbound: it is incompatible with the new scripts and the new software. That applies to its USB
> package, to copying its files by hand, and to old `kaos*.cfg` files from Arco Unleashed. Does your printer have it
> now? The installation replaces the whole system, KAOS included. Do not put it back afterwards.

## Contents

| Step | | |
|---|---|---|
| [Before you begin](#before) | which steps you need, tools, time | |
| [Step 1](#step-1) | Prepare the USB stick | at the PC |
| [Step 2](#step-2) | Connect to the printer | SSH |
| [Step 3](#step-3) | Back up your system | optional, recommended |
| [Step 4](#step-4) | Install | one `yes`, then the printer works alone |
| [Step 5](#step-5) | First start | Wi-Fi, display firmware |
| [Step 6](#step-6) | Setup on the display | language, country, theme, Wi-Fi |
| [Step 7](#step-7) | **Flash the MCUs** | **once, only from the factory system: extruder covers off** |
| [Step 8](#step-8) | Calibrate | the input shaper is required |
| [Step 9](#step-9) | Slicer | OrcaSlicer profiles |
| [Step 10](#step-10) | First print | |
| [Step 11](#step-11) | Everyday use | menu, AMS, updates, saving settings |
| [Appendix A](#appendix-a) | Write the eMMC on a PC | recovery, spare module |
| [Appendix B](#appendix-b) | Back to the factory system | |
| [Appendix C](#appendix-c) | When something goes wrong | |

<a id="before"></a>

## Before you begin

### Which steps you need

| You come from | Extruder covers off, press buttons | MCU flash |
|---|---|---|
| **the factory system** (stock Buster) | **yes, once** | **required, once** |
| **Arco Unleashed** | no | recommended, runs by itself |
| **an older Arco Unbound** | no | recommended when the display offers it, runs by itself |

Why the difference: the toolhead board needs a small bootloader once, and only its two buttons can start that. Arco
Unleashed has already put it there. It stays on the board, so every later firmware goes on without covers and buttons.

### What you need

- a **USB stick, FAT32, 16 GB** (32 GB when the printer holds many print files or timelapses, see [Step 3](#step-3))
- a **PC** with an SSH program (PuTTY on Windows; Windows, macOS and Linux also have `ssh` built in)
- from the factory system: **hex keys 2.0 mm and 2.5 mm** for the extruder covers
- about **an hour**, plus about half an hour for the optional backup

<p align="center"><img src="../assets/manual/tools.jpg" alt="Two hex keys 2.5 and 2.0 mm, a USB stick, an eMMC adapter and a small Phillips screwdriver" width="720"></p>

The white eMMC adapter and the Phillips screwdriver in the picture are only for [Appendix A](#appendix-a). You do not
need them for a normal installation.

> 💡 **From the factory system: take the extruder's covers off before you start.** Switch the printer off, unplug it and
> [open the extruder](#open-the-extruder), then go on with the stick. In [Step 7](#step-7) you tap **Already open** and
> save switching off once more. Until the covers are back on, do not heat the nozzle and do not print.

**Space:** when the extruder has to be opened, put the printer where you can reach its back. Add-on panels
(PentaShield and similar): take at least the rear one off first.

**No print may be running or paused.** The printer restarts several times.

<a id="step-1"></a>

## Step 1 — Prepare the USB stick

1. Format the stick with **FAT32**. Start with an empty stick: a second image or a `(1)` copy from an earlier
   download can be picked by mistake.
2. Download **`Arco-Unbound-USB.zip`** from the project's release page.
3. Extract it to the **top level** of the stick, not into a folder. Afterwards the stick holds, among others:

   | File | Purpose |
   |---|---|
   | `Arco-Unbound_bookworm_6.18.30.img.gz` | the image: system, kit, display firmware |
   | `….sha256`, `….rawsize`, `….display-version` | checksum, size and display version of the image |
   | `install-unbound.sh` | the installer |
   | `MANUAL.html`, `QUICKSTART.html`, `MCU-FLASH.html` | the guides |

4. Eject the stick properly before you pull it out.

Do not open `install-unbound.sh` in an editor. If it gets damaged, it refuses to run and tells you to copy it again.

### Wi-Fi: usually nothing to do

The installer takes over the network the printer uses now. Only if you want something else, put one of these files on
the stick:

- **`wifi-seed.txt`** for another network, plain text, exactly these three lines (a **2.4 GHz** network, your
  two-letter country):

  ```
  SSID=YourNetworkName
  PSK=YourWiFiPassword
  COUNTRY=DE
  ```

- **`no_wifi.txt`**, an empty file: no network is taken over, you choose it on the display in [Step 6](#step-6).

<a id="step-2"></a>

## Step 2 — Connect to the printer

1. Plug the stick **straight into the printer**, not through a hub.
2. Find the printer's IP address: on its display or in your router's device list.
3. Open the SSH program. In PuTTY: *Host Name* = the IP address, *Port* 22, **Open**. In a terminal:

   ```bash
   ssh mks@<printer-ip>
   ```

4. Log in as **`mks`**, password **`makerbase`**, unless you changed it. While you type the password, nothing is
   shown; that is normal.
5. Start the installer:

   ```bash
   cd ~/printer_data/gcodes/USB && sudo sh install-unbound.sh
   ```

   `sudo` may ask for the same password once more.

It checks itself, unpacks its tool and shows this menu:

```
  What would you like to do?

    1) Check      Find the image, verify it, show the target.
                  Changes nothing.
    2) Back up    Optional, recommended: copy THIS printer's eMMC onto
                  the stick first. It brings back what you have today.
    3) Install    Flash the image. Asks again before it writes.
                  IRREVERSIBLE once the write has started.
    4) Cancel     Undo a flash or backup that is already armed.
    5) Quit
```

**The folder is empty?** Then the stick did not mount by itself. Find its partition with `lsblk`, mount it at the same
place, and run the command of point 5 again:

```bash
sudo mount /dev/sda1 /home/mks/printer_data/gcodes/USB
```

<a id="step-3"></a>

## Step 3 — Back up your system *(optional, recommended)*

You can skip this step and go on with [Step 4](#step-4). We recommend it. Enter **`2`**. The backup is a copy of the printer's **whole eMMC**: system, settings, calibration, print files.

- **What it is for:** it is the only way back to **your own installation**, exactly as it is today, and it can only
  be made now. Without it you can still get back to a factory system: Phrozen's support can provide an image that is
  written directly onto the eMMC. Your settings, files and calibration are not in that image.
- **Size:** about 2 to 3 GB for a printer with few print files. Print files shrink only partly, timelapse videos hardly
  at all. The tool measures first; when the stick is too small, it says so and changes nothing.
- **What happens:** type `yes`, then `y` for the restart. The printer copies its eMMC before the system starts (about
  half an hour for 32 GB) and then starts your old system again. Nothing on the printer is changed. Your SSH
  connection ends with the restart; that is normal. The display shows the progress.
- **Large backups** are written in parts (`.001`, `.002`, …). All parts belong together.

Afterwards copy the backup from the stick to your PC and keep it. The file is called `arco-emmc-backup-stock.img.gz`
(from Arco Unleashed `-unleashed`), with its `.sha256` next to it. Keep it to yourself: it holds your Wi-Fi password
and the factory software.

Then log in again as in [Step 2](#step-2) and start the installer once more. Above the menu it says whether the backup on
the stick is **complete**. Right after the restart the printer still tidies up for a minute or two; the installer waits for
that and goes on by itself.

<a id="step-4"></a>

## Step 4 — Install

1. Enter **`3`**.
2. The installer checks the image, which takes a few minutes, and shows **one summary**: the risk, the target (the
   printer's internal eMMC, found automatically), the image, the Wi-Fi and the display firmware. Read it.
3. Type **`yes`** in full. Anything else cancels.

The printer now restarts and writes the image by itself. The display shows the progress:

<p align="center"><img src="../assets/manual/install-writing.jpg" alt="Display during the installation: step 2 of 3, writing the image to the internal eMMC, 35 percent" width="620"></p>

> ⚠️ **Do not switch off and do not pull the stick** until the printer has restarted by itself. Writing and checking
> take about 5 to 10 minutes, the checksum before that a few minutes more. A dark display does not stop the write.
>
> 🚪 **Changed your mind?** Until the write begins you can pull the stick and switch the printer off and on: the old
> system starts again.

<a id="step-5"></a>

## Step 5 — First start

The printer does this alone. Leave it switched on.

1. **Wi-Fi first**, when the network was taken over or a `wifi-seed.txt` is on the stick.
2. **Then the display firmware**, about 10 minutes, or about 15 at the slower rate. Between the end of the
   installer and the start of this update lie about 3 minutes: the printer restarts and joins your Wi-Fi. The logo and
   a moving bar stay on the display, first with *System written*, then with *Preparing the display update*. That can
   take longer, at most 20 minutes. During the update the display looks like this:

<p align="center"><img src="../assets/manual/display-update.jpg" alt="Display while it receives its firmware: writing data, 76 percent" width="520"></p>

> ⚠️ **Do not switch off during the display update.** Did it happen anyway? Switch the printer on again; the update
> starts from the beginning by itself. After three failed attempts it stops; then start it with `unbound` → `d`.

<a id="step-6"></a>

## Step 6 — Setup on the display

Tap **Let's go**:

<p align="center"><img src="../assets/manual/setup-welcome.jpg" alt="Welcome page: language, country, theme, Wi-Fi, done" width="520"></p>

*Klipper error* at the top is normal at this point when you come from the factory system. It goes away in
[Step 7](#step-7).

<p>
  <img src="../assets/manual/setup-language.png" alt="Choice of six languages" width="400">
  <img src="../assets/manual/setup-country.png" alt="Country and time zone" width="400">
</p>
<p>
  <img src="../assets/manual/setup-theme.png" alt="The page Theme with the three themes Unbound, Graphite and Flexit, and the screensaver" width="400">
  <img src="../assets/manual/setup-wifi.png" alt="List of Wi-Fi networks" width="400">
</p>

1. **Language.** Mainsail and Fluidd follow it.
2. **Country and time zone.** The country sets the allowed Wi-Fi channels.
3. **Theme** and screensaver. You can change the colours of every theme later, in the browser with the Theme Painter: see
   [Themes](THEMES.md).
4. **Wi-Fi.** When the network was taken over, it is already connected; tap **Done**. Otherwise tap your network
   (2.4 GHz) and enter the password.

**The display does not work?** Then the printer opens its own Wi-Fi **`Arco-Unbound-Setup`**. Join it with a phone,
choose your network and enter its password; the printer restarts and joins.

From now on you reach the printer at **http://unbound.local** (Mainsail), **http://unbound.local:8808** (Fluidd) and
with `ssh mks@unbound.local`. If the name is not found, use the IP address on the display. If SSH says
`REMOTE HOST IDENTIFICATION HAS CHANGED`, that is normal after an installation:
[remove the old key on your PC](TROUBLESHOOTING.md#ssh-host-key).

**Change the password once.** Log in with SSH and enter `passwd`.

<a id="step-7"></a>

## Step 7 — Flash the MCUs

> 🔧 **Coming from the factory system, this is required, once.** The printer's boards still carry the old firmware;
> without the flash Klipper does not connect and the printer cannot print. **The extruder's front and back cover have
> to come off for it**, because the two buttons of the toolhead board are underneath.
>
> ✅ **Coming from Arco Unleashed or an older Arco Unbound:** the covers stay on and you press no button. That was done
> once back then. When the display offers new firmware, tap **Flash**, and it goes onto the boards by itself.
> Continue with [Step 8](#step-8).

After the setup the display asks by itself. Tap **Go to flashing**:

<p align="center"><img src="../assets/manual/mcu-question.jpg" alt="Question on the display: MCU firmware does not match, flash it from the display now?" width="520"></p>

Tap **Flash**. The display checks the toolhead and tells you to open it:

<p align="center"><img src="../assets/manual/mcu-open-toolhead.jpg" alt="Display: open the toolhead, with four steps and the buttons Later and Already open" width="520"></p>

Nothing has been written at this point, so you can simply switch the printer off (tapping **Later** first does the
same). Open the extruder as described below and switch the printer on again. After the start the flash page opens by
itself: tap **Flash** there, then **Confirm**. If the covers are off already, tap **Already open**.

<a id="open-the-extruder"></a>

### Open the extruder

> ⚠️ **Switch the printer off and unplug it first.**

**1. Front cover.** Take it off. It is still wired: **unplug the fan** before you put it aside.

<p align="center"><img src="../assets/manual/toolhead-front-cover.jpg" alt="Front cover taken off, the fan's plug is marked" width="480"></p>

**2. Back cover, four screws.** Two on top, seen from behind:

<p align="center"><img src="../assets/manual/toolhead-back-cover-top-screws.jpg" alt="The two screws on top of the back cover" width="480"></p>

and one low on each side:

<p align="center">
  <img src="../assets/manual/toolhead-back-cover-left-screw.jpg" alt="Left screw at the bottom of the back cover" width="380">
  <img src="../assets/manual/toolhead-back-cover-right-screw.jpg" alt="Right screw at the bottom of the back cover" width="380">
</p>

> ⚠️ **The two top screws fall backwards into the purge chute.** Hold a finger behind each one as you loosen it, or lay
> a cloth over the opening.
>
> ⚠️ **On the left, a microswitch sits behind the edge.** Press the cover slightly sideways as you lift it off.
>
> ⚠️ **On the right runs a flat ribbon cable.** Take the cover off gently and do not pull on the cable.

### Press the buttons

Plug the printer in and switch it on. It **stays on** for this. The display starts with the main board and then shows
the buttons:

<p align="center"><img src="../assets/manual/mcu-buttons.jpg" alt="Display: hold BOOT, tap RESET, let go of BOOT, then Done" width="520"></p>

They are on the board at the back of the toolhead, **RESET** on the left and **BOOT** on the right:

<p align="center"><img src="../assets/manual/toolhead-f103-buttons.jpg" alt="Toolhead board with the buttons RESET, left, and BOOT, right" width="560"></p>

1. **Hold BOOT.**
2. **Tap RESET** while you hold BOOT.
3. **Let go of BOOT.**
4. Tap **Done** on the display.

There is no hurry, the chip waits. If the display then asks for one tap on RESET **without** BOOT, do just that. The
rest runs by itself, including the third part, the host MCU.

### Close and switch off once

When the display says so: switch the printer off, unplug it, connect the fans again, fit the back cover with its four
screws (mind the chute, the microswitch and the ribbon cable) and then the front cover. Wait 10 seconds and switch the
printer on. A restart alone is not enough.

The display then checks every board. *Klipper error* is gone. **That was it, once and for all:** later firmware goes
onto the boards without the buttons.

Over SSH the same works with `unbound` → `1`. Details, and what to do when a board does not answer:
[Flashing the MCUs](MCU-FLASH.md).

<a id="step-8"></a>

## Step 8 — Calibrate

The build plate must be on the printer, **empty and clean**, for everything here.

### Input shaper — required

A fresh installation has no values for it, so the printer would move undamped. The display offers it as soon as
Klipper runs:

<p align="center"><img src="../assets/manual/shaper-question.jpg" alt="Question on the display: calibrate the input shaper now?" width="520"></p>

Tap **Calibrate now**. The printer shakes in X and Y; it is loud and takes a few minutes. The result page shows both
curves; tap **Save**. Skipped it? **Calibrate → Input shaper**, before the first print.

<p align="center"><img src="../assets/features/shaper.png" alt="Input shaper result with the curves of X and Y" width="480"></p>

### The other calibrations

All on the page **Calibrate**. This order makes sense, because each one builds on the one before:

<p align="center"><img src="../assets/features/calib.png" alt="Calibrate page with bed mesh, input shaper, bed screws, level Z, PID, Z offset and AMS positions" width="480"></p>

1. **Frame, by hand**: sets both sides of the gantry to the same height with two calibration blocks. Needed once, and again
   after a repair or a hard knock: [how to do it](#frame-blocks). Without the blocks, start with the bed screws.
2. **Bed screws**: measures at the screws and shows for each one the direction and how far to turn. Repeat until all
   are green. The bed is about 60 °C warm: mind your fingers.
3. **Level Z**: probes left and right and evens out the two Z motors. Do it again now and then, after a long print or
   every few prints.
4. **PID** for nozzle and bed: only when the temperature swings, or after a change of hotend parts.
5. **Bed mesh**: the UNBOUND slicer profiles measure it at the start of a print anyway. Here you can look at it.
6. **Z offset**: not before the first print. Change it only when the first layer tells you to:
   [how to set it](#z-offset).

Why this order: the blocks make the gantry parallel to the frame, the bed screws then fit the bed to the gantry, and
Level Z only takes out what is left. The other way round, Level Z would tilt the gantry to match a crooked bed.

<p align="center"><img src="../assets/features/screws.png" alt="Bed screws with direction and turns" width="480"></p>

The nozzle is the probe on this printer. Residue on its tip ends up in every measurement, so clean it first; the macro
`NOZZLE_CLEAN` in Mainsail helps.

<a id="z-offset"></a>

### Set the Z offset

The printer finds the bed by itself. The Z offset is only a small correction for the first layer, and 0.02 mm already
shows. A new installation starts at −0.03 mm, which suits most printers. Change it only when the first layer tells you to.

1. Clean the nozzle and the plate.
2. Print something flat with your usual filament and look at the first layer.
3. Compare:

   | First layer | The nozzle is | Tap |
   |---|---|---|
   | rough, with ridges or grooves; the nozzle scratches | too close | **− ↑** (nozzle higher) |
   | closed and even | right | nothing |
   | gaps between the lines, or lines that do not stick | too far away | **+ ↓** (nozzle lower) |

4. When the print is over, open **Calibrate**. After a restart, tap **Move → Home all** first. One tap on
   **− ↑** or **+ ↓** on the **Z offset** card is 0.01 mm. The arrow shows which way the nozzle goes. Change it by two
   taps at a time.
5. Tap **Save** and confirm. Klipper restarts, which takes about half a minute.
6. Print again and look at the first layer once more.

**In `printer.cfg`** the same value is `z_offset` in the section `[probe]`, and the sign means the same: a more negative
number (− direction) puts the nozzle **higher**, a more positive number (+ direction) puts it **lower**.

| `z_offset` | Compared with -0.03 |
|---|---|
| `-0.05` | nozzle 0.02 mm higher |
| `-0.03` | the value of a new installation |
| `-0.01` | nozzle 0.02 mm lower |

If you have saved a value before, it stands at the end of the file, in the block `SAVE_CONFIG`, as `#*# z_offset = …`.
That one counts, so change it there. Then save and restart Klipper.

The live Z offset in Mainsail and Fluidd counts the other way round: there **+** moves the nozzle away from the bed.

While a print runs you can try a value under **Tune**. It is gone after the print, so set it on the card as well.
If the nozzle scratches the plate, stop the print first.

> 🧪 **Experimental: Z offset from a test print.** Tap **(i)** on the Z offset card, then **Test print**. The printer
> prints a row of small squares, you pick the smoothest one, and the printer saves the value. It takes about 15 minutes
> and needs filament loaded. Treat the result as a suggestion: watch the next first layer and correct it if needed.

<p align="center"><img src="../assets/features/zpick.png" alt="Experimental test print: choice of the smoothest square" width="480"></p>

<a id="frame-blocks"></a>

### Set the frame by hand with two calibration blocks

▶️ As a video, one minute: **[The ideal mesh on YouTube](https://youtube.com/shorts/gsV82wkrgBQ)**.

For a gantry that stands lower on one side: the first layer stays uneven although the bed mesh is measured, or the
printer was repaired or moved roughly. You need the two calibration blocks ("height gauges" in
the maker's guide), their four M3×16 screws and a 2.5 mm hex key. **Best use the blocks that came with the
printer.** Lost them? There are printable ones from the community:
[Z-axis alignment blocks on Printables](https://www.printables.com/model/1531539-phrozen-arco-z-axis-alignment-blocks).

<p align="center"><img src="../assets/manual/frame-blocks.png" alt="Four steps: gantry up and blocks in, down with 10 mm free, motors off and turn down by hand, up without homing and blocks out" width="640"></p>

> 🛑 **Do not home while the blocks are in the printer.** The gantry would press onto them. If it happens, switch the
> printer off at once.

All buttons are on the page **Move** of the display. The heaters stay off.

1. Take everything off the bed. Tap **Home all**, then raise the gantry with **Z+** to about 200 mm.
2. Lay one block flat on each side of the printer, the arrows pointing to the centre of the bed. Fix each one with two
   screws.
3. Lower the gantry with **Z−** in steps of 10 mm. Stop while there are still **at least 10 mm** between the gantry and
   the blocks.
4. Tap **Motors off**. Turn the four lead screws by hand, counter-clockwise, evenly on both sides, until the gantry
   sits on both blocks and the screws do not turn any further. A tiny gap that stays is normal.
5. Tick **Move without homing** and confirm. Raise the gantry with **Z+** in steps of 10 mm until you can reach the
   blocks. Do not move X or Y.
6. Take out the four screws and both blocks, and look that nothing is left inside. Then take the tick away again and
   tap **Home all**.
7. Go on with **Bed screws** and then **Level Z**, as in the list above.

<a id="step-9"></a>

## Step 9 — Slicer

1. Install **OrcaSlicer** and add the printer **Phrozen Arco 0.4 nozzle** once. The profiles build on it.
2. Get the printer profiles, in one of two ways:

   - **From OrcaCloud** (OrcaSlicer 2.4 or newer, free OrcaCloud account): sign in on Orca's home page, open the bundle
     [**Arco Unbound Profiles**](https://cloud.orcaslicer.com/app/bundles/shared-bundles/311402fe-8cfc-46c0-a164-f0e53a69e193)
     and click **Subscribe**. Then choose **File → Sync Presets** in Orca. All three profiles are there, and Orca tells
     you when there is a new version. Go on with point 4.
   - **As a file**, without an account. Download it from the release page:

   | Download | In Orca | Bed mesh before each print |
   |---|---|---|
   | [`Arco-Unbound-Orca-0.4.json`](https://github.com/solutionphil/arco-unbound/releases/latest/download/Arco-Unbound-Orca-0.4.json) | **UNBOUND** | the whole bed |
   | [`Arco-Unbound-Orca-0.4-adaptive-mesh.json`](https://github.com/solutionphil/arco-unbound/releases/latest/download/Arco-Unbound-Orca-0.4-adaptive-mesh.json) | **UNBOUND (adaptive)** | only under the part |
   | [`Arco-Unbound-Orca-0.4-adaptive-tower.json`](https://github.com/solutionphil/arco-unbound/releases/latest/download/Arco-Unbound-Orca-0.4-adaptive-tower.json) | **UNBOUND (adaptive + tower)** | under the part and the prime tower |

3. Only for the file: in Orca, **File → Import → Import Configs…** and choose it.
4. Select the **UNBOUND** printer. All three work with and without AMS.

After an OrcaSlicer update, check that UNBOUND is still selected. A file sliced with another profile is not started
silently: the printer asks before it heats.

<a id="step-10"></a>

## Step 10 — First print

1. **Load filament.** With an AMS: put the spool into a slot, answer the question for the material, and load the slot
   on the AMS page (**Filament**). Without: load on the filament page.
2. **Send the file** from OrcaSlicer, upload it in Mainsail or Fluidd, or bring it on a USB stick.
3. Open **Print** on the display and choose the file. With an AMS you see which colour comes from which slot; a tap on a
   colour moves it to another slot.
4. Tap **Print**, and watch the first layer.

<p>
  <img src="../assets/features/ams.png" alt="AMS page with four slots" width="400">
  <img src="../assets/features/job.png" alt="Page before the start with preview, time and slots" width="400">
</p>

First layer too low or too high? Correct it during the print under **Tune**, and set the lasting value afterwards on
the Z offset card, see [Set the Z offset](#z-offset).

<a id="step-11"></a>

## Step 11 — Everyday use

Everything the printer can do, with pictures: [Feature guide](FEATURES.md). Every macro and switch, and where to start it:
[Macro and function guide](MACROS.md). Settings and questions: [FAQ](FAQ.md).

### The menu `unbound`

Log in with SSH and enter `unbound`:

| Key | |
|---|---|
| `1` | Flash the MCUs |
| `2` | Save and restore your settings |
| `i` | Whole system: save an image, restore one, go back to Buster |
| `3` | Self-heal guards: check, repair, switch single ones |
| `r` | Emergency repair, when something broke after an update |
| `4` | Features: AddOn macros, theme, Fluidd |
| `d` | Display: version, flash again, restart |
| `a` | AMS: status, auto-refill |
| `n` | Network name of the printer |
| `6` | Check for updates |
| `c` | Update channel |

`b` (Beacon) and `s` (sensorless homing) are for special hardware and repairs.

### Updates

- **With a network:** the macro **UNBOUND_UPDATE** in Mainsail or Fluidd, the entry **arco-unbound** in their update
  manager, **System → Updates** on the display, or `unbound` → `6`. Then restart the printer once; the display offers
  the restart. After it, the display asks when there is a new display firmware.
- **From a USB stick:** unzip `Arco-Unbound-Update-<version>.zip` onto a FAT32 stick so that the folder
  `UNBOUND-UPDATE` is in the top level, plug it in, open **System → USB** on the display and tap **Install**.
- **Take updates only from this project's release page.** Packages made for the factory system, and KAOS, do not belong
  on this printer.

### Save your settings

`unbound` → `2`: first `1` saves them on the printer, then `2` copies that to the stick. Do this before you install
again.

<a id="appendix-a"></a>

## Appendix A — Write the eMMC on a PC

**Not needed for a normal installation.** Only when a write failed and nothing starts any more, or when you want to
prepare a **spare eMMC module** (MKS eMMC V1.0) and keep the original untouched.

You also need a **USB-to-eMMC adapter**, a small **Phillips screwdriver** and
**[balenaEtcher](https://etcher.balena.io/)** on the PC.

> ⚠️ **Switch the printer off and unplug it** before you open the housing.

**1. Open the bottom.** Loosen the marked screws:

<p align="center"><img src="../assets/manual/printer-bottom-screws.jpg" alt="The screws of the bottom cover, marked with circles" width="460"></p>

**2. Take the module out.** It sits on the main board and is held by two Phillips screws:

<p align="center">
  <img src="../assets/manual/mainboard-emmc.jpg" alt="Position of the eMMC module on the main board" width="360">
  <img src="../assets/manual/emmc-slot-closeup.jpg" alt="The eMMC module with its two screws" width="360">
</p>

**3. Put it into the adapter** and plug that into the PC:

<p align="center"><img src="../assets/manual/emmc-usb-adapter.jpg" alt="The eMMC module in the USB adapter" width="360"></p>

**4. Do you want to keep what is on it?** Then read it out first, for example with Win32DiskImager (**Read**).
How to turn such a file into one the printer can restore: [FAQ](FAQ.md).

**5. Write the image.** In balenaEtcher: **Flash from file**, choose `Arco-Unbound_bookworm_6.18.30.img.gz`, then
**Select target**. Choose the eMMC, about 31 GB. **Etcher erases what you select**, so look twice:

<p align="center"><img src="../assets/manual/balena-3-pick-drive.png" alt="balenaEtcher: the 31.3 GB eMMC is selected, not the large drive" width="600"></p>

<p align="center"><img src="../assets/manual/balena-4-flash.png" alt="balenaEtcher with file and target, button Flash" width="600"></p>

**6. Windows asks whether to format the drive? Cancel.** It cannot read Linux partitions. (The picture shows the
German Windows; *Abbrechen* is Cancel.)

<p align="center"><img src="../assets/manual/balena-5-cancel-format.png" alt="Windows question to format the drive: choose Cancel" width="380"></p>

**7. Put the module back**, fit the two screws, close the bottom, switch on, and go on with [Step 5](#step-5). The
installer did not run, so no Wi-Fi was taken over: choose it on the display.

<a id="appendix-b"></a>

## Appendix B — Back to the factory system

There are two ways, depending on what you have:

| You have | You get |
|---|---|
| **your backup** from [Step 3](#step-3) (`arco-emmc-backup-stock…`) | your previous installation with settings, files and calibration |
| **no backup** | a plain factory system: Phrozen's support can provide an image that is written directly onto the eMMC |

**The eMMC alone is not enough.** The factory system cannot talk to the new firmware on the boards and the display. So
the order is always the same, and the first two parts need the running Arco Unbound:

1. the **MCUs** back to v0.11 (the firmware for it is in the kit),
2. the **display** back to the factory firmware (the `.tft` from Phrozen's official firmware package; the kit cannot
   ship it),
3. the **eMMC** last.

**With your backup** the menu does all of it: put the backup and the `.tft` on a FAT32 stick, plug it in, then
`unbound` → `i` → `b`. It checks everything first, asks once, and stops before the eMMC when one of the first two
parts fails.

**With an image from the support** do parts 1 and 2 by hand
([PACKAGE-START-HERE.txt](../revert-to-buster/PACKAGE-START-HERE.txt), Steps 1 to 2), then write the image onto the eMMC
the way the support describes, or as in [Appendix A](#appendix-a).

More: [FAQ, *Can I go back to stock?*](FAQ.md)

<a id="appendix-c"></a>

## Appendix C — When something goes wrong

▶️ Who helps with what, as a video, 44 seconds: **[Support on YouTube](https://youtube.com/shorts/HzyKKhq4NqI)**.

| What you see | What to do |
|---|---|
| The installer says its payload is damaged | copy `install-unbound.sh` from the zip to the stick again |
| `sha256 MISMATCH` | copy the image again, no USB hub, try another stick |
| After the restart the old system starts | the stick was not found: leave it in, image on the top level, install again |
| Display shows *Write FAILED* or *Verify FAILED* | leave the stick in, switch off and on **once**, then install again; if nothing starts: [Appendix A](#appendix-a) |
| Display dark for more than 30 minutes at the first start | switch off and on once, then `unbound` → `d` |
| No network after the first start | Wi-Fi page on the display. The password is right and it still does not join: enter it a second time, the display then tries another way. Still nothing: [set the router to WPA2](TROUBLESHOOTING.md#wifi-wpa2) |
| SSH: `REMOTE HOST IDENTIFICATION HAS CHANGED` | [remove the old key on your PC](TROUBLESHOOTING.md#ssh-host-key) |
| `mcu: Unable to connect`, *Klipper error* | from the factory system: [Step 7](#step-7). Otherwise `unbound` → `r` |
| Klipper does not start after an update | `unbound` → `r` (emergency repair) |
| Klipper does not start after KAOS was installed | KAOS is not supported here: remove its files and its `[include …]` lines from `printer.cfg`, then `unbound` → `r`. If that does not help, install Arco Unbound again from the stick |
| The nozzle scratches the first layer | raise the nozzle with the Z offset, [Step 8](#step-8) |
| **The bed keeps rising while homing** | **emergency stop at once**, then check the toolhead's cable |

Everything else, with the reasons: [Troubleshooting](TROUBLESHOOTING.md). When you ask for help, the macro
`UNBOUND_SUPPORT` collects logs and versions in one file.

---

*Arco Unbound is an independent community project, not developed, supported or endorsed by Phrozen Tech Co., Ltd.
"Phrozen" and "Arco" are trademarks of their owner, used only to say which printer this kit is for. At your own risk,
without any warranty; replacing the factory system will very likely void the manufacturer's warranty.*

More: [Quickstart](QUICKSTART.md) · [Feature guide](FEATURES.md) · [Macro guide](MACROS.md) · [FAQ](FAQ.md) ·
[Troubleshooting](TROUBLESHOOTING.md) · [Flashing the MCUs](MCU-FLASH.md)
