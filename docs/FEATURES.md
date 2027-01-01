<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="../assets/logo-docs-dark.svg"><img src="../assets/logo-docs.svg" alt="Arco Unbound" width="260"></picture></p>

# Feature guide

What Arco Unbound brings to the **Phrozen Arco**, compared with the system the printer comes with. How to
install it is in the [Manual](MANUAL.md) and, in short, in the [Quickstart](QUICKSTART.md); how to set things is in the [FAQ](FAQ.md).

> The pictures show the pages of the Arco Unbound display, drawn on a PC from the display's own page code, with
> example values. They are not photos of a printer. The guide describes kit **1.2.15** with display firmware **0.7.9**.

> 🛑 **Do not install KAOS.** It is currently no longer supported and must not be installed on Arco Unbound: it is
> incompatible with the new scripts and the new software.

**Contents:** [At a glance](#at-a-glance) · [The display](#display) · [Printing](#printing) ·
[AMS and filament](#ams) · [Calibration](#calibration) · [Clean nozzle, clean first layer](#first-layer) ·
[Maintenance](#maintenance) · [Mainsail and Fluidd](#web) · [Slicer profiles](#slicer) ·
[Network and privacy](#network) · [Updates, backup and the way back](#updates) · [Safety](#safety)

<a id="at-a-glance"></a>

## At a glance

The factory column names only what can be read in the configuration files of the factory firmware package V199,
seen on the factory system, or found on its display. Many things the factory system does as well: files, fans, temperatures, print
history, a choice of languages and an input shaper calibration are not new. They are easier to reach here, or
do more.

| | Factory system | Arco Unbound |
|---|---|---|
| Operating system | Debian Buster | Debian Bookworm, kernel 6.18 |
| Klipper | v0.11 on the boards | v0.14, mainline |
| Display | Phrozen's firmware | own firmware and own program, three themes, all in your own colours if you like, six languages, screensavers |
| AMS driver | Phrozen's module | `arco_ams`, open source, part of this kit |
| Bed mesh at the start of a print | `START_PRINT` loads the saved mesh | measured for every print, on request only under the part (depends on the slicer profile) |
| Left and right Z motor levelled by probing | no `[z_tilt]` in the configuration | **Level Z** on the display |
| Bed screws measured, with turns to make | no `[screws_tilt_adjust]` in the configuration | **Bed screws** on the display |
| Cancel a single object of a print | no `[exclude_object]` in the configuration | yes, from Mainsail and Fluidd |
| Heaters off when nothing happens | after about 41 days (`timeout: 3600000`) | after one hour; a paused print keeps its bed warm |
| Check of a print file before it starts | – | yes, with a question before anything heats up |
| Update without a network | – | from a USB stick, on the display |

"–" means: not compared, so no claim about the factory system.

<a id="display"></a>

## The display

▶️ Every page as a video, 8 minutes: **[Display Tutorial on YouTube](https://youtu.be/iD4MC_00mw0)**.

The touch panel runs a firmware written for this project. Every page has the same bar on the left: back, home,
**emergency stop** and the chamber light. So the emergency stop is one tap away wherever you are.

<p>
  <img src="../assets/features/home.png" alt="Home page in the theme Unbound: four spools, the tube from spool 2 to the print head, nozzle and bed with their temperatures, and keys for Move, Fans, Filament, Calibrate, More and Print" width="400">
  <img src="../assets/features/home-graphite.png" alt="The same page in the theme Graphite" width="400">
</p>

- **Home** shows nozzle, bed, chamber and the four AMS slots. While a print runs, the print tile shows the progress.
- **The theme Unbound shows the printer itself:** the four spools, the head and the bed. The loaded spool is bright and its
  tube lights up as far as the head, an empty slot is only a ring. Nozzle and bed turn orange while they are heated. Without
  an AMS there is one spool. During a print your part stands on a large print bed and grows with the layers.
  The page **Move** shows the bed and all the way the head can go around it, one field is 50 mm. Yellow means: next to
  or behind the bed, for example at the purge chute.
- **Three themes:** Unbound, Graphite and Flexit, each with its own layout and in the colours you like.
- **The theme Flexit is for reading from a distance:** the temperatures in large figures on fields that fill up, the four
  spools with their state below. While it prints, a wall grows layer by layer, with the nozzle on top and the percentage
  in front of it.
- **Six languages:** German, English, French, Spanish, Simplified and Traditional Chinese. Mainsail and Fluidd
  take over the language you pick here, unless you chose one there yourself.
- **First-run setup:** language, country and time zone, theme and Wi-Fi, all on the display.
- **Klipper state in the status bar:** when Klipper is starting, stopped or in error, a tap offers the matching restart.

**Your own colours.** The **Theme Painter** opens as a popup in Mainsail and Fluidd or on a page of its own, also on a phone.
Choose the theme, click a key or an area in the picture of the display and pick its colour: every menu key, the texts, in
Unbound also the spools, the head and the print bed. Ready colour sets are there to start from. In Flexit the temperature bars can be
switched off, and the text on the keys comes in three sizes. The display shows it within seconds, without flashing. How it
works: [Themes](THEMES.md).

<p>
  <img src="../assets/themes/page.png" alt="Theme Painter in the browser: the picture of the display on the left, the colours of the main key on the right" width="400">
  <img src="../assets/features/home-flexit.png" alt="Home page in the theme Flexit: large temperatures on fields that fill up, four spools, a lime green Print key" width="400">
</p>

**Temperatures and fans.** Presets for PLA, PETG and ABS that you can change, and the part, aux and chamber fan
one by one.

<p>
  <img src="../assets/features/temps.png" alt="Temperature page with presets for nozzle and bed and the heat soak switch" width="400">
  <img src="../assets/features/fans.png" alt="Fan page with part fan, aux fan and chamber fan" width="400">
</p>

**Console and macros.** Send a G-code command or start a macro without a PC.

<p>
  <img src="../assets/features/console.png" alt="Console page with the last answers and an input line" width="400">
  <img src="../assets/features/macros.png" alt="List of macros on the display" width="400">
</p>

**Settings.** Brightness, light at start, screensaver time, standby, a lock while printing, and one switch for each
sound: start chime, key click, errors, print done, notices. A new installation shows the screensaver after 5 minutes and
leaves the display on; a tap on **Standby** there chooses when it switches off.

<p>
  <img src="../assets/features/settings.png" alt="Settings page with brightness, sound, screensaver and tiles for language, Wi-Fi, theme, setup and system" width="400">
  <img src="../assets/features/sound.png" alt="Sound settings with one switch per sound" width="400">
</p>

**Four screensavers:** the bookworm, a clock, the logo, and a drifting worm. During a print the screensaver shows the
progress and the time left. When nothing prints, the worm goes to sleep and with a standby time set, the backlight goes off later.

<p>
  <img src="../assets/features/saver-work.png" alt="Screensaver during a print: the bookworm feeds filament to a printer, with clock, progress and time left" width="400">
  <img src="../assets/features/saver-sleep.png" alt="Screensaver when idle: the bookworm sleeps on a book, next to the clock" width="400">
</p>

<a id="printing"></a>

## Printing

**Files and print page.** Files on the printer and on a USB stick, sorted by date, name or size; several can be
deleted at once. Before the start you see the preview, the time, the filament and the layer height.
With an AMS, a tap on a colour moves it to another slot. Two colours on the same slot are not started.

**The model in its colours.** Parts and painted models come in colour from your slicer. When the filament changes at a
height, the slicer's picture has only the first colour; the display reads the heights from the file and colours the model
itself. It shows one colour first and the others a moment later, with a large file after some seconds.

<p>
  <img src="../assets/features/files.png" alt="File list with sorting, local and USB files" width="400">
  <img src="../assets/features/job.png" alt="Page before the start: preview, time, filament and the slot of every colour" width="400">
</p>

**You see what the printer is doing.** While the print starts, the display names the step: heating, homing, the
mesh with its points, the loading of the slot. During the print the page also shows how fast the head moves and the
acceleration limit that applies at the moment, new once a second.

<p>
  <img src="../assets/features/progress.png" alt="Start of a print: bed mesh, point 14 of 25, with a progress bar" width="400">
  <img src="../assets/features/printing.png" alt="Print page: the part on the print bed, finished up to the current layer, the head above it, with progress, time left, expected end, temperatures, speed and acceleration" width="400">
</p>

**Tune while printing.** Speed, flow, Z in steps of 0.01 mm, fan and temperatures. The **history** lists the earlier
prints with their time and result.

<p>
  <img src="../assets/features/tune.png" alt="Tune page with speed, flow, Z, fan and temperatures" width="400">
  <img src="../assets/features/history.png" alt="History page with earlier prints" width="400">
</p>

**File check.** Every file is looked at before it starts, wherever you start it from. When it was not sliced with an
UNBOUND profile, uses commands the printer does not know, or moves outside the travel, the printer asks first:
print anyway, or cancel. An OrcaSlicer file whose end is missing is not started. Nothing heats or moves before you
have answered. The switch **File Check** in Mainsail and Fluidd turns it off.

**Pause that keeps the part safe.** The nozzle lifts and waits at the back, not on the part. After a long pause only the
nozzle has cooled; the bed stays warm. Resume heats the nozzle again and, with an AMS, purges and wipes before it goes on.

**Filament change by hand (`M600`).** For prints without an AMS: the printer parks and unloads, you change the spool,
the first Resume loads and purges so that you can check the colour, the second one prints on.

<a id="ams"></a>

## AMS and filament

The driver `arco_ams` was written for this kit and talks to the AMS directly.

<p>
  <img src="../assets/features/ams.png" alt="AMS page with four slots, load and unload buttons and the auto-refill switch" width="400">
  <img src="../assets/features/filtemp.png" alt="Question for the material in a slot, with the loading temperature of each material" width="400">
</p>

- **Load and unload every slot** on the display. When a spool goes in, the display asks for the material once and
  uses the right temperature for loading.
- **Set those temperatures yourself:** the macro `FILAMENT_TEMP` opens a dialog in Mainsail and Fluidd. *(new in 1.1.2)*
- **Another slot without unloading first:** the printer cuts, pulls back, feeds and purges as in a colour change.
- **Spool empty in a print?** The print pauses and the display names the slot. Put a new spool into that slot and
  tap Resume; the printer loads, purges, wipes and prints on.
- **Auto-refill** (off by default): in a one-colour print the printer changes to the next slot that fits when a spool
  runs out. Since 1.1.2 this also works when the slicer project lists several filaments; then only a slot with the
  same colour and material is used. It is new: watch the first print it acts in.
- **Without the AMS:** a file that uses one colour just prints with the loaded filament, even when the slicer project
  lists several. A file with several colours asks: change by hand at every colour, or cancel.
- **Found by its USB name:** another USB device with a serial port, such as a probe or a sensor board, may take the port
  number the AMS usually has. The printer then looks for the AMS by name. *(new in 1.2.13)*
- **A second AMS** can be set up by hand; experimental, see [FAQ](FAQ.md#second-ams).
- **Cutter and chute positions** are set on the display.
- **AMS firmware from a USB stick:** with your own copy of Phrozen's file, checked against known checksums
  and the AMS model before anything is written.

More: [FAQ › How do I load or unload an AMS slot?](FAQ.md)

<a id="calibration"></a>

## Calibration

Everything starts from one page, and the results are shown instead of hidden in a log.

<p>
  <img src="../assets/features/calib.png" alt="Calibration page: bed mesh, input shaper, bed screws, level Z, PID, Z offset and AMS positions" width="400">
  <img src="../assets/features/mesh.png" alt="Bed mesh as coloured fields with the height in millimetres" width="400">
</p>

- **Bed mesh** as a colour map with range, lowest and highest point.
- **Input shaper** with the measured curves of both axes, the chosen shaper and the acceleration it allows.
- **Bed screws:** for each corner the direction and how far to turn, green when it is fine.
- **Level Z:** probes left and right and levels the two Z motors.
- **PID** for nozzle and bed, with the values before you save them.

<p>
  <img src="../assets/features/shaper.png" alt="Input shaper result with resonance curves for X and Y" width="400">
  <img src="../assets/features/screws.png" alt="Bed screws with the direction and turns for each corner" width="400">
</p>

**Z offset from a test print** 🧪 *(experimental)*. The printer prints a row of small squares, each a little further from the bed. You pick
the smoothest one on the display, the printer works out the value and saves it when you confirm. It takes about 15 minutes.
Watch the next first layer afterwards and correct the value if needed.

<p>
  <img src="../assets/features/zpick.png" alt="Experimental test print: choice of the smoothest square, fields 1 to 7" width="400">
</p>

<a id="first-layer"></a>

## Clean nozzle, clean first layer

On this printer the nozzle itself is the probe, so residue on its tip ends up in the measurement. Four helpers, all
optional:

- **Clean Before Mesh:** the nozzle heats up over the chute and is wiped every 25 °C while it cools to 140 °C. Then the
  printer homes and measures. The bed mesh and Level Z started on the display do the same, down to 150 °C.
- **Wipe After Print:** the same wiping at the end of a print, with the fans at full speed.
- **`NOZZLE_CLEAN`:** the cleaning as a macro, whenever you want it. *(new in 1.1.2)*
- **Heat soak:** a wait after heating the bed, so that it stops moving before it is measured. The display shows the
  time left, and it can be ended at any time.

The first two are switches in Mainsail and Fluidd. Heat soak is there and on the temperature page of the display. All
three are off by default and keep their position after a restart.

<a id="maintenance"></a>

## Maintenance

<p>
  <img src="../assets/features/maint.png" alt="Maintenance page with intervals for cleaning and lubricating the rails and checking the belts" width="400">
  <img src="../assets/features/system.png" alt="System page with the versions of display, kit and Klipper, the network name and the printer name" width="400">
</p>

- **Reminders by printing hours** for cleaning the rails, lubricating them and checking the belts. You choose the
  interval; **Done** starts the counter again.
- **Helpers:** warm up the belts, move to the position for belt tensioning, turn the idlers while you hold a cotton bud against them.
- **System page:** versions, address and name of the printer at a glance.
- **Support bundle:** one file with logs, configuration and versions for a question in the community (`UNBOUND_SUPPORT`).

<a id="web"></a>

## Mainsail and Fluidd

- **Both are in the image:** Mainsail at **http://unbound.local**, Fluidd at **http://unbound.local:8808**.
- **A theme of its own** for both, with macros sorted into groups. What each one does: [Macro and function guide](MACROS.md).
- **Real switches** next to the chamber light: File Check, Clean Before Mesh, Wipe After Print, heat soak and AMS
  auto-refill. They keep their position after a restart.
- **Questions where you are:** the file check and the (experimental) Z offset test ask in the web interface and on the display; you
  answer in one of them.
- **AddOn features** are switched on and off in the menu `unbound` → `4`; your choices survive updates.

<a id="slicer"></a>

## Slicer profiles

Three OrcaSlicer printer profiles come with the kit, in the folder [`orca/`](../orca/):

| Profile | Mesh at the start of a print |
|---|---|
| `UNBOUND` | the whole bed |
| `UNBOUND (adaptive)` | only under the part |
| `UNBOUND (adaptive + tower)` | under the part and the prime tower |

You can also subscribe to them in OrcaCloud, as the bundle
[**Arco Unbound Profiles**](https://cloud.orcaslicer.com/app/bundles/shared-bundles/311402fe-8cfc-46c0-a164-f0e53a69e193).
Orca then tells you about new versions. It needs a free OrcaCloud account; the files work without one.

The acceleration limits are the same as in Orca's own Arco profile: 10,000 mm/s² for X and Y. Orca lowers a higher
value in your process profile to 10,000. This is only the upper limit: Orca prints with the acceleration of
your process profile. After the input shaper calibration the display shows how much makes sense for clean walls. Homing
always stays at 10,000 or below.

Files sliced with earlier profiles keep working.

<a id="network"></a>

## Network and privacy

- **Wi-Fi on the display**, with a scan and an on-screen keyboard. Without a working display the printer opens its own
  setup network, **`Arco-Unbound-Setup`**, for a phone.
- **`unbound.local`** instead of looking for an IP address.
- **No account and no remote service** is needed to print.
- **Wi-Fi with a way back:** there are two ways to do the handshake with the router. If the printer does not get online
  one way, it tries the other and keeps the one that connects ([how](TROUBLESHOOTING.md#wifi-wpa2)).
- **Privacy mode:** one button takes the printer off every network, Wi-Fi and LAN. It stays off after a restart.
  Printing from the printer's files and a USB stick goes on, and so do updates from a stick.
  Should the display ever fail meanwhile, an empty file `arco-privacy-off.txt` on a USB stick switches the mode off
  ([FAQ](FAQ.md)).

The web interface asks for no login, so the printer belongs in your own home network only
([FAQ](FAQ.md)).

<a id="updates"></a>

## Updates, backup and the way back

<p>
  <img src="../assets/features/usbupdate.png" alt="Update from a USB stick: kit and display firmware with the installed and the new version" width="400">
  <img src="../assets/features/mcuflash.png" alt="Flashing the three MCUs from the display" width="400">
</p>

- **Choose what is updated:** the update key of the display lists the kit, Klipper, Moonraker and the rest. Only the kit
  is chosen to begin with. *(new in 1.2.13)*
- **Restart offered:** after a kit update started in the browser or over SSH, the display offers the restart that puts it
  to work, never during a print. *(new in 1.2.13)*
- **Update with or without a network:** in the update manager of Mainsail and Fluidd, or from a USB stick on the
  display. Kit and display firmware are installed one after the other.
- **Boards flashed with a guide on the display:** main board, toolhead and host. Needed once when you come from the
  factory system ([MCU-FLASH](MCU-FLASH.md)).
- **Self-healing:** small guards put the kit's parts back in place when a Klipper or Moonraker update removes them.
- **Backups:** settings, calibration, or the whole eMMC as an image on a stick.
- **Installed from the running printer** with one USB stick, without opening the housing for the eMMC. The boards need
  a button step once.
- **The way back to the factory system** is part of the menu. With the backup you made before the installation you get
  your previous installation back; without one, Phrozen's support can provide a factory image for the eMMC.

<a id="safety"></a>

## Safety

- **Heaters and motors go off after an hour** without activity. A paused print keeps its bed warm, only the nozzle goes
  off.
- **Commands that could harm a print are refused while it runs:** loading and unloading, calibration, flashing. Homing
  Z is refused in a pause.
- **Cancel also ends the bed's heat soak at once.** During a colour change of the AMS it takes effect when the change is
  done; the emergency stop always works at once.
- **The root login with the known default password is locked.** Change the password of `mks` yourself, once.
- **System packages do not update by themselves** while you print.

---

*Arco Unbound is an independent community project, not developed, supported or endorsed by Phrozen Tech Co., Ltd.
"Phrozen" and "Arco" are trademarks of their owner, used only to say which printer this kit is for. At your own risk,
without any warranty; replacing the factory system will very likely void the manufacturer's warranty.*

More: [Macro guide](MACROS.md) · [Themes](THEMES.md) · [Quickstart](QUICKSTART.md) · [FAQ](FAQ.md) ·
[Troubleshooting](TROUBLESHOOTING.md) · [Display interface](DISPLAY-API.md) · [README](../README.md)
