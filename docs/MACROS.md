<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="../assets/logo-docs-dark.svg"><img src="../assets/logo-docs.svg" alt="Arco Unbound" width="260"></picture></p>

# Macro and function guide

Every macro, switch and automatic function of **Arco Unbound**: what it is for, what it does, and where you start it
or where it runs by itself. What is new compared with the factory system is in the [Feature guide](FEATURES.md); how to
install is in the [Manual](MANUAL.md).

> The pictures of the display are drawn on a PC from the display's own page code, with example values. The other
> pictures are drawings, not screenshots: buttons, switches and dialogs look a little different in Mainsail and in
> Fluidd. The guide describes kit **1.2.14**.

> 🛑 **Do not install KAOS.** It is currently no longer supported and must not be installed on Arco Unbound: it is
> incompatible with the new scripts and the new software.

**Contents:** [Where to find them](#where) · [Switches](#switches) · [What happens in a print](#print) ·
[Printing macros](#printing) · [Filament and AMS](#filament) · [Clean nozzle](#clean) · [Calibration](#calibration) ·
[Maintenance](#maintenance) · [Kit and updates](#kit) · [The unbound menu](#menu) · [AMS commands](#ams-commands) ·
[Commands the kit changes](#gcodes) · [AddOn features](#addon) · [Optional hardware](#optional) ·
[Old names and helpers](#old) · [A to Z](#index)

<a id="where"></a>

## Where to find them

| Place | What you find there |
|---|---|
| **Display** | The functions for every day have their own buttons: **Calibrate**, **Filament**, **Temperature**, **More → Maintenance**. Every other macro is under **More → Macros**; the display asks before it runs one. |
| **Mainsail, Fluidd** | Macros as buttons, sorted into five groups. On/off settings are switches next to the chamber light. |
| **Console** | Type the name, with options if you want: `NOZZLE_CLEAN TEMP=240`. Works in Mainsail, Fluidd and on the display (**More → Console**). |
| **Slicer** | The UNBOUND profiles call the macros for the start, the colour change, the pause and the end. You do nothing. |
| **`unbound` menu** | Settings of the kit itself, over SSH. |

<p>
  <img src="../assets/macros/display-more.png" alt="More page of the display with Console, Maintenance, Files, Settings, System, History, Macros and Power" width="400">
  <img src="../assets/features/macros.png" alt="Macro list on the display" width="400">
</p>

**The groups in Mainsail and Fluidd.** The dot says when a macro can be used. Mainsail draws no button for the
dark ones; for those there is a second macro with a button, or a button elsewhere in Mainsail.

<p><img src="../assets/macros/groups.png" alt="The five macro groups: Printing, Filament and AMS, Calibration, Maintenance, Kit and Updates, with every macro in them" width="800"></p>

A macro that could spoil a print refuses while one runs, and says so in the console.

<a id="switches"></a>

## Switches

In Mainsail and Fluidd, next to the chamber light. All of them keep their position after a restart, except the light.

▶️ As a video, 46 seconds: **[The switches on YouTube](https://youtube.com/shorts/Eh4HmZ6Da9g)**.

<p><img src="../assets/macros/switches.png" alt="Six switches: Chamber Light, File Check, Clean Before Mesh, Wipe After Print, Heat Soak, AMS Refill" width="800"></p>

| Switch | At first | What for | What it does | Also here |
|---|---|---|---|---|
| **Chamber Light** | off | See the print | Lamp on or off | The lamp button on every display page, `TOGGLE_LIGHT` |
| **File Check** | on | No print with the wrong profile or a broken file | Reads every file before it starts and asks when something does not fit | [What happens in a print](#print) |
| **Clean Before Mesh** | off | Residue on the nozzle shifts the Z zero and the mesh. A clean tip measures right | Hot nozzle clean before Z is homed: at the print start, and before a bed mesh or Level Z from the display | [Clean nozzle](#clean) |
| **Wipe After Print** | off | The next print starts with a clean nozzle | Wipes the nozzle after a finished print while it cools to 140 °C. Not after a cancelled one | [Clean nozzle](#clean) |
| **Heat Soak** | off | A hot bed still moves for a few minutes. Waiting gives a steadier first layer | Waits after the bed has reached its temperature, 6 minutes when switched on here | Display **Temperature**, `UNBOUND_HEAT_SOAK` |
| **AMS Refill** | off | A long one-colour print goes on when a spool is empty | Changes to the next slot that fits | Display **AMS**, menu `a`, `ARCO_AMS_REFILL` |

**`UNBOUND_HEAT_SOAK`** sets the time as well: `UNBOUND_HEAT_SOAK ENABLE=1 MINUTES=4` (1 to 10), `ENABLE=0` switches
it off, without an option it shows the setting. Cancel, Pause or switching it off ends a wait that is running.

**Two indicators** stand beside the switches: **AMS** and **USB_Stick** show whether something is plugged in. You
cannot switch them.

<a id="print"></a>

## What happens in a print

With an UNBOUND slicer profile the printer does all this by itself:

<p><img src="../assets/macros/print-start.png" alt="Steps of a print: file check, bed heats, heat soak, wipe or clean, Z home, bed mesh, nozzle heats, AMS or not, print, end" width="800"></p>

| Step | Called by | What it does |
|---|---|---|
| File check | Every start: display, Mainsail, Fluidd, slicer | Asks "print anyway or cancel" when the file was not sliced with an UNBOUND profile, uses unknown commands, or moves outside the travel. A file without its end is not started |
| Bed mesh | `G30` in the profile *UNBOUND*, a mesh under the part only in the two *adaptive* profiles | Measures the bed, so the first layer follows it |
| `UNBOUND_PRINT_START` | Start G-code | Finds out whether the AMS is there and how many colours the file uses. With the AMS: loads from it, one colour can use auto-refill. Without: one colour prints with the loaded filament, several colours ask first |
| `UNBOUND_SPOOLCHANGE` | Colour change in the file | With the AMS: tells it how much the slicer wants purged; the change follows. Without: a filament change by hand (`M600`) |
| `M601` | A pause you set in the slicer | Pauses like the Pause button |
| `UNBOUND_FILA_EMPTY` | The filament sensor in the toolhead | With the AMS: pauses and names the slot. Without: starts the filament change `M600`. With a cold nozzle: only pauses |
| `PRINT_END` | End G-code | Heaters and fans off, lifts at least 15 mm above the part, parks at the back, motors off. Remembers the print temperature for `NOZZLE_CLEAN` |
| Clean-up after an error | Klipper, when a print stops on an error | Heaters and fans off, head up and to the back |
| Idle for an hour | Klipper | Heaters and motors off. A paused print keeps the bed and the motors; only the nozzle goes off, and Resume heats it again |

<p>
  <img src="../assets/macros/dialog-filecheck.png" alt="Dialog Check this file first with the buttons Cancel and Print anyway" width="400">
  <img src="../assets/features/progress.png" alt="Display while the printer prepares a print" width="400">
</p>

**Where the head goes.** These places appear again and again in this guide:

<p><img src="../assets/macros/positions.png" alt="The printer seen from above with chute, wiper, waiting point, Z home, belt tension position, cutter lever, bed screws and the area of the bed mesh" width="800"></p>

<a id="printing"></a>

## Printing macros

| Macro | What for | What it does | Where to start it |
|---|---|---|---|
| `PAUSE` | Stop for a moment without harm to the part | Pauses, lifts, parks at the waiting point. `PAUSE PARK=0` stays over the part | Pause button on the display, in Mainsail and Fluidd |
| `RESUME` | Go on | Returns to the part and prints on; also the next step of `M600` | Resume button |
| `CANCEL_PRINT` | End a print early | Heaters and fans off, parks | Cancel button |
| `M600` | Change the filament by hand | See below | Fluidd, Mainsail (only in a print), or as your own G-code at a layer in the slicer |
| `M601` | A pause at a layer you choose | The same as `PAUSE` | Pause in the slicer's layer view |
| `UNBOUND_HOME_IF_NEEDED` | Save a homing run | Homes only the axes that are not homed | Button; most calibrations call it themselves |
| `M84` | Move the head by hand | Motors off. The printer also forgets position and mesh, so nothing moves on a wrong position | Display **Move → Motors off** |

<p><img src="../assets/macros/m600.png" alt="Filament change by hand: M600 pauses and unloads, you change the spool, Resume loads and purges, you check the colour, Resume prints on" width="800"></p>

**`M600`** works in prints without the AMS. In a print fed by the AMS it is skipped. Is the old colour still visible
after the first Resume? Press **Purge more** on the display. Lengths and speeds of your own go into `AddOn.cfg`, block
`filament_own`.

<p>
  <img src="../assets/features/printing.png" alt="Print page of the display with pause, cancel and tune" width="400">
  <img src="../assets/features/tune.png" alt="Tune page with speed, flow and Z offset" width="400">
</p>

<a id="filament"></a>

## Filament and AMS

### `LOAD_FILAMENT` and `UNLOAD_FILAMENT`

- **What for:** change the filament without pushing or pulling by hand.
- **What they do:** with the AMS, load or unload a slot, with cutting, feeding, purging and wiping. Without it, heat the
  nozzle and feed or pull the filament at the toolhead.
- **Start:** display **Filament** (the AMS page opens when an AMS is connected), or the buttons in Mainsail and Fluidd.
  Not while a print runs; in a pause it is allowed.
- **Options with the AMS:** `SLOT=1` to `4` (to `8` with a [second AMS](FAQ.md#second-ams)), `TEMP`. `UNLOAD_FILAMENT` without a slot takes the loaded one.
- **Options without it:** `TEMP`, `LENGTH` (80 mm to load, 90 mm to unload), `PURGE` (50 mm, only to load).

<p>
  <img src="../assets/features/ams.png" alt="AMS page with four slots, Load, Unload and Auto refill" width="400">
  <img src="../assets/macros/display-filament.png" alt="Filament page without the AMS: load, unload, extrude, retract" width="400">
</p>

### `FILAMENT_TEMP`

- **What for:** set how hot each material is loaded and purged. Hotter than the print means a cleaner colour change.
- **What it does:** opens a dialog with the three material buttons of the display. Every tap changes 5 °C and counts at
  once, on the display too. The print itself runs at the temperature of your slicer.
- **Start:** button in Mainsail or Fluidd, at any time.
- **Good to know:** at first 230 °C (PLA · TPU), 250 °C (PETG), 270 °C (ABS · ASA · PA). The lowest value is 10 °C above
  the preset on the temperature page of the display.

<p>
  <img src="../assets/macros/dialog-filament-temp.png" alt="Dialog Filament temperatures with buttons for minus and plus 5 °C" width="400">
  <img src="../assets/features/filtemp.png" alt="The display asks for the material when it loads" width="400">
</p>

### Auto-refill

- **What for:** a one-colour print does not stop when the spool runs out.
- **What it does:** changes to the next slot with filament and purges a little. When your slicer project lists several
  filaments, only a slot with the same colour and material counts.
- **Start:** switch **AMS Refill**, the box **Auto refill** on the AMS page, or `unbound` → `a`.
- **Good to know:** it is new. Watch the first print it acts in. The rules in full:
  [FAQ](FAQ.md), "What is auto-refill?"

### `UNBOUND_AMS_CUT`

- **What for:** check that the cutter works.
- **What it does:** drives to the lever at the right end of X and presses it once. X and Y must be homed.
- **Start:** button in Mainsail or Fluidd. In a colour change the AMS driver calls it.
- **Position:** set it on the display, **Calibrate → AMS positions → Cutter**. The chute has a button there as well.
  After saving, the head moves clear: 2 cm left of the cutter, or out of the back row at the chute.

<a id="clean"></a>

## Clean nozzle

### `NOZZLE_CLEAN`

- **What for:** the nozzle is also the probe. Plastic on its tip shifts the Z zero and can drag through the first layer.
- **What it does:** heats over the chute, then switches the heater off and the fans on, and wipes again every 25 °C until
  140 °C. At the end the heater is off.
- **Start:** button in Mainsail or Fluidd, or **More → Macros** on the display. Not in a print.
- **Option:** `TEMP=180` to `300`. Without it, the printer takes the temperature of the loaded slot, else that of the
  last print.
- **Runs by itself:** with the switches **Clean Before Mesh** and **Wipe After Print**.

<p><img src="../assets/macros/nozzle-clean.png" alt="Temperature curve with a wipe every 25 degrees down to 140, and the way of the nozzle from the chute over the wiper to the front" width="800"></p>

Without these switches the printer still wipes the nozzle briefly each time before it homes Z.

<a id="calibration"></a>

## Calibration

On the display they are under **Calibrate**. Homing is part of each macro that needs it. None of them runs in a print
that is under way, except the ones the slicer calls. **Clear the bed first.**

<p>
  <img src="../assets/features/calib.png" alt="Calibrate page: bed mesh, input shaper, bed screws, Level Z, PID, Z offset, AMS positions" width="400">
  <img src="../assets/features/mesh.png" alt="Result of a bed mesh on the display" width="400">
</p>

| Macro | What for | What it does | Where to start it |
|---|---|---|---|
| `UNBOUND_Z_OFFSET_TEST` | Height of the first layer, from a printed test. **Experimental** | Prints a row of squares at different heights; you pick the smoothest one | Display **Calibrate**, **(i)** on the Z offset card, or the button |
| `UNBOUND_Z_OFFSET_PICK` | Answer to the test | Takes field `FIELD=3`, or `3.5` for between two | The dialog and the display do it for you |
| `G30` | Bed mesh | In a print: measures the whole bed. Otherwise: loads the saved mesh, or measures when there is none | Slicer, button |
| `G31`, `START_PRINT` | Print with a mesh in any case | Use the active mesh, else the saved one, and say so when there is none | Button; start G-code of older profiles |
| `SCREWS_TILT_CALCULATE`, `bed_screw_adjust` | Level the bed with its four screws | Probe at the screws and tell how far to turn each one | Display **Bed screws**, button |
| `Z_TILT_ADJUST`, `Z_TILT_LEVEL` | Both sides of the gantry equally high | Probe left and right, move the two Z motors until both agree | Display **Level Z**, button |
| `CALIBRATE_SHAPER_NEW` | Less ringing at fast corners | Shakes X and Y from 30 to 130 Hz and finds the best filter. Loud, a few minutes | Display **Input shaper**, button |
| `SHAPER_CALIBRATE` | The same with a wider range | 30 to 150 Hz. Home the printer first | Fluidd, console |
| `PID_NOZZLE` | Steady nozzle temperature | Heats and measures over the bed centre, with bed and fan on. `TEMP=220` | Display **PID**, button |
| `PID_BED` | Steady bed temperature | The same for the bed. `TEMP=60` | Button |
| `probe_up`, `probe_off` | Look for a fault of the probe | Switch the nozzle probe on and off. Homing does this by itself | Button |

On the display, the **Z offset** card changes the height in small steps with **− ↑** (nozzle higher) and **+ ↓** (nozzle lower),
without a macro:
[how to do it](MANUAL.md#z-offset).

**Bed screws first, then Level Z.** With the two calibration blocks the frame comes before both:
[Set the frame by hand](MANUAL.md#frame-blocks). Repeat Level Z after a long print or every few prints.

After a PID or shaper run started as a macro, save with `SAVE_CONFIG`; the display offers it. Before a bed mesh, the bed
screws and Level Z the display heats the bed to 60 °C and the nozzle to 150 °C, so it measures as in a print.

<p>
  <img src="../assets/features/screws.png" alt="Result for the bed screws: how far to turn each one" width="400">
  <img src="../assets/features/shaper.png" alt="Result of the input shaper measurement" width="400">
</p>

**Options of `UNBOUND_Z_OFFSET_TEST` (experimental):** `TEMP` and `BED`, or `MATERIAL`; `FIELDS` 3, 5, 7 or 9;
`STEP` 0.005 to 0.03 mm between two squares; `CENTER` shifts the row; `FLOW` 0.8 to 1.2. Check the result with a
real first layer before you rely on it.

<p><img src="../assets/features/zpick.png" alt="Display page to pick the best square of the experimental test print" width="400"></p>

<a id="maintenance"></a>

## Maintenance

<p>
  <img src="../assets/features/maint.png" alt="Maintenance page with intervals and the buttons Tension belts and Clean idlers" width="400">
  <img src="../assets/macros/dialog-idlers.png" alt="Dialog Clean the idler pulleys with the buttons Left pulleys and Right pulleys" width="400">
</p>

| Macro | What for | What it does | Where to start it |
|---|---|---|---|
| `CLEAN_IDLERS` | Wipe dirt off the belt pulleys | Turns the pulleys back and forth with short pauses. Hold a cotton bud against the pulley **while it turns**, turn the bud in the pause. Keep your fingers away from the belt. Stops by itself after 75 passes. `SIDE=left` or `right`, `TURNS=1.5` | Display **More → Maintenance → Clean idlers**, button |
| `CLEAN_IDLERS_STOP` | End that | Stops after the current pass | Stop in the dialog, button |
| `BELT_TENSION` | Both belts equally tight | Homes and parks where both belt spans are equally long. Pluck the belts and compare the tone. Motors stay on. `Z=100` sets the height | Display **More → Maintenance → Tension belts**, button |
| `BELT_WARMUP` | Better shaper results | Drives the head around 10 times, so belts and motors are warm. Then homes again when needed. `CYCLES`, `SPEED`, `ACCEL`, `MARGIN` | Box **Belt warm-up first** in the display's shaper question, button |
| `SWITCH_THEME` | Another look for Mainsail | Next colour theme: Bright, Dark, Original | Button |
| `UNBOUND_SUPPORT` | Ask for help with everything needed | Packs logs, settings and versions into one file in the configuration folder. Passwords and keys are blanked; look through it before you share it | Button |

The display also counts the printing hours and reminds you to clean and lubricate the rails and to check the belts.

<a id="kit"></a>

## Kit and updates

| Macro | What for | What it does | Where to start it |
|---|---|---|---|
| `UNBOUND_UPDATE_CHECK` | Is there a new version? | Only looks | Button, display **System → Updates**, `unbound` → `6` |
| `UNBOUND_UPDATE` | Install it | Updates the kit. Only when no print is active. Afterwards the display offers the restart | The same |
| `UNBOUND_SCREEN_TEXTS` | Your own wording on the display | Dialog: write a template, or read your texts again. You edit `arcoscreen_texts.cfg`. Keep texts for keys short, a key does not grow: [Your own words](THEMES.md#texts) | Button |
| `UNBOUND_THEME_PAINTER` | Your own colours on the display, in all three themes | Opens the Theme Painter as a popup in the browser. `THEME=unbound`, `graphite` or `flexit` opens it with that theme, `SET=…` behind it writes a ready colour set, `SHOW=1` switches the display to the theme. The sets and how it works: [Themes](THEMES.md#sets) | Button |
| `UNBOUND_SCREEN_TEXTS_EXPORT`, `UNBOUND_SCREEN_TEXTS_RELOAD` | The two buttons of that dialog | Write the template, read the texts | The dialog |

<p>
  <img src="../assets/features/system.png" alt="System page of the display" width="400">
  <img src="../assets/features/usbupdate.png" alt="Update from a USB stick on the display" width="400">
</p>

**Runs by itself after switching on:** a short beep, a line in the console that the printer is ready, once a welcome
dialog with the first steps, and the board fan by temperature.

<a id="menu"></a>

## The unbound menu

Log in over SSH and type `unbound`.

| Key | What for |
|---|---|
| `1` | Flash the firmware of the boards. The display can do it too: **More → Power → Flash MCU firmware**. See [MCU flash](MCU-FLASH.md) |
| `2` | Save and restore your measured settings, quick |
| `i` | Save the whole system as an image. Optional, recommended before big changes |
| `3` | Self-heal guards: check them, switch single ones |
| `r` | Emergency repair after an update that broke something |
| `4` | Switch the [AddOn features](#addon) and the themes |
| `d` | Display: version, flash again, restart, key click |
| `a` | AMS: status, mode, auto-refill |
| `n` | Network: printer name and `.local` name |
| `b`, `s` | [Optional hardware](#optional) |
| `6`, `c` | Check for updates, choose stable or beta |

<a id="ams-commands"></a>

## AMS commands

These belong to the AMS driver. They are commands, not macros: no buttons, you type them in the console. The display uses
most of them for you. Normally you need none.

| Command | What for |
|---|---|
| `ARCO_AMS_STATUS`, `P114` | State of the AMS, its slots and the toolhead |
| `PRZ_ADC` | Value of the filament sensor in the toolhead |
| `ARCO_AMS_REFILL ENABLE=1` | Auto-refill on, `0` off |
| `ARCO_AMS_MAP T0=2` | Print filament 1 of the file from slot 2, for the next print. `RESET=1` puts it back. Display: the slots on the print page |
| `ARCO_AMS_SET_LOADED SLOT=2` | Tell the printer which slot is in the toolhead when it does not know. `0` = none |
| `ARCO_AMS_PARK` | Unload only into the AMS buffer. Display: **Only into the buffer** |
| `ARCO_AMS_EXTRUDE E=10` | Extrude while the AMS feeds along. Display: **Extruder** on the AMS page |
| `ARCO_AMS_PURGE LENGTH=30` | Purge into the chute |
| `ARCO_AMS_POSITIONS` | Show the positions of cutter, chute, wiper and waiting point |
| `ARCO_AMS_GOTO WHAT=cut` | Drive to `cut`, `purge`, `wipe` or `wait` (the waiting point), to check a position. Refused while a print runs |
| `ARCO_AMS_SET_CUT`, `ARCO_AMS_SET_PURGE` | Save where the head is as cutter or chute position. Display: **Calibrate → AMS positions** |
| `ARCO_AMS_PORT RELEASE=1` | Lend the connection to another program, for example an AMS firmware update. `0` takes it back, or it comes back by itself after 15 minutes |
| `ARCO_AMS_PREPARE`, `ARCO_AMS_FEED` | Used by the colour change and by the Z offset test |
| `ARCO_AMS_SEND` | Raw command for fault finding, locked at first |
| `P28`, `P29` | Open and close the connection |
| `T0` to `T3` | Colour change to slot 1 to 4, from the slicer |
| `P0`, `P1`, `P2` | Mode for the print, load and unload a slot, control the AMS. Called by the macros above |

<a id="gcodes"></a>

## Commands the kit changes

Known commands with an addition. You use them as always.

| Command | What is different | Benefit |
|---|---|---|
| `G28` | Lifts, homes Y and X, wipes the nozzle, switches the probe on, homes Z at the bed centre. Refuses a Z home in a pause | The nozzle never drives down onto a paused part |
| `M106`, `M107` | Fan numbers: `P0` and `P1` part fan, `P2` aux fan, `P3` chamber fan | Every fan of the printer from the slicer |
| `M109` | Goes on as soon as the nozzle is at its target, up to 1 °C above | No long wait for the last tenth |
| `M190` | Goes on from 2 °C below the target, then the heat soak if it is on | Quicker start, or a steadier bed: you choose |
| `M84`, `M18` | Also forget the homing and the mesh | No move on a wrong position |
| `SAVE_CONFIG` | Heaters off first; refused in a print | A restart never happens in the middle of a print |
| `ARCO_MCU_TIMING` | Shows the timing values the kit sets | For fault finding with "Timer too close" |

<a id="addon"></a>

## AddOn features

They stand in `AddOn.cfg`. Switch them with `unbound` → `4`.

| Feature | What it brings |
|---|---|
| `beeper` | Beeper and the short start-up sound |
| `banner` | "Printer is ready" in the console |
| `welcome` | Welcome dialog after the first start |
| `board_fan` | Board fan by temperature |
| `shaper130` | `CALIBRATE_SHAPER_NEW` |
| `pid_tune` | `PID_BED`, `PID_NOZZLE` |
| `belt_warmup` | `BELT_WARMUP` |
| `belt_tension` | `BELT_TENSION` |
| `clean_idlers` | `CLEAN_IDLERS`, `CLEAN_IDLERS_STOP` |
| `screws_tilt` | `SCREWS_TILT_CALCULATE`, `bed_screw_adjust` |
| `z_tilt`, `z_tilt_button` | `Z_TILT_ADJUST`, `Z_TILT_LEVEL` |
| `g30_measure` | `G30` as described above. Without it the slicer profile *UNBOUND* cannot measure, and its print stops at the start |
| `light` | `TOGGLE_LIGHT` |
| `filament` | `M600` and its steps in `RESUME` |
| `filament_loadunload` | `LOAD_FILAMENT`, `UNLOAD_FILAMENT` |
| `switches` | The switch **AMS Refill** |
| `fila_empty_action` | `UNBOUND_FILA_EMPTY` |
| `filament_own` | Your own values for `M600` and your own answer to an empty toolhead. An update never changes this block |
| `presence` | The indicators **AMS** and **USB_Stick** |
| `z_offset_test` | `UNBOUND_Z_OFFSET_TEST`, `UNBOUND_Z_OFFSET_PICK` (experimental) |
| `support_bundle` | `UNBOUND_SUPPORT` |

<a id="optional"></a>

## Optional hardware

| Function | What for | State |
|---|---|---|
| `BEACON_CAL`, `BEACON_MESH` | Calibrate a Beacon probe, measure the bed with it. Only there after `unbound` → `b` | **Experimental, not tested on hardware** |
| `SENSORLESS_STATUS` | Shows the state of homing without switches. Only there after `unbound` → `s` | Only for a broken X or Y switch |

<a id="old"></a>

## Old names and helpers

You never need to press these. They are there so that older print files and settings go on working.

| Name | Stands for |
|---|---|
| `PHROZEN_AMS_START` | `UNBOUND_PRINT_START` |
| `PHROZEN_TOOLCHANGE` | `UNBOUND_SPOOLCHANGE` |
| `ARCO_HOME_IF_NEEDED` | `UNBOUND_HOME_IF_NEEDED` |
| `PG28` | `G28` |
| `PG103`, `PG104`, `PG109` | Remember the temperature, remember the state, heat up again |
| `PRZ_WAITINGAREA`, `PRZ_CUT_WAITINGAREA`, `PRZ_WIPEMOUTH` | Drive to the back row, to the chute, wipe |
| `GLOBAL_PARAM` | No function: it holds the positions of the machine |

Names that start with `_` are parts of other macros. Mainsail, Fluidd and the display do not show them.

<a id="index"></a>

## A to Z

[`ARCO_HOME_IF_NEEDED`](#old) · [`BEACON_CAL`](#optional) · [`BEACON_MESH`](#optional) ·
[`bed_screw_adjust`](#calibration) · [`BELT_TENSION`](#maintenance) · [`BELT_WARMUP`](#maintenance) ·
[`CALIBRATE_SHAPER_NEW`](#calibration) · [`CANCEL_PRINT`](#printing) ·
[`CLEAN_IDLERS`](#maintenance) · [`CLEAN_IDLERS_STOP`](#maintenance) · [`FILAMENT_TEMP`](#filament) ·
[`G28`](#gcodes) · [`G30`](#calibration) · [`G31`](#calibration) · [`GLOBAL_PARAM`](#old) ·
[`LOAD_FILAMENT`](#filament) · [`M106`](#gcodes) · [`M107`](#gcodes) · [`M109`](#gcodes) · [`M18`](#gcodes) ·
[`M190`](#gcodes) · [`M600`](#printing) · [`M601`](#print) · [`M84`](#printing) · [`NOZZLE_CLEAN`](#clean) ·
[`PAUSE`](#printing) · [`PG103`](#old) · [`PG104`](#old) · [`PG109`](#old) · [`PG28`](#old) ·
[`PHROZEN_AMS_START`](#old) · [`PHROZEN_TOOLCHANGE`](#old) · [`PID_BED`](#calibration) ·
[`PID_NOZZLE`](#calibration) · [`PRINT_END`](#print) · [`probe_off`](#calibration) · [`probe_up`](#calibration) ·
[`PRZ_CUT_WAITINGAREA`](#old) · [`PRZ_WAITINGAREA`](#old) · [`PRZ_WIPEMOUTH`](#old) · [`RESUME`](#printing) ·
[`SAVE_CONFIG`](#gcodes) · [`SCREWS_TILT_CALCULATE`](#calibration) · [`SENSORLESS_STATUS`](#optional) ·
[`SHAPER_CALIBRATE`](#calibration) · [`START_PRINT`](#calibration) · [`SWITCH_THEME`](#maintenance) ·
[`TOGGLE_LIGHT`](#switches) · [`UNBOUND_AMS_CUT`](#filament) · [`UNBOUND_FILA_EMPTY`](#print) · [`UNBOUND_HEAT_SOAK`](#switches) ·
[`UNBOUND_HOME_IF_NEEDED`](#printing) · [`UNBOUND_PRINT_START`](#print) · [`UNBOUND_SCREEN_TEXTS`](#kit) ·
[`UNBOUND_SCREEN_TEXTS_EXPORT`](#kit) · [`UNBOUND_SCREEN_TEXTS_RELOAD`](#kit) · [`UNBOUND_SPOOLCHANGE`](#print) ·
[`UNBOUND_SUPPORT`](#maintenance) · [`UNBOUND_THEME_PAINTER`](#kit) · [`UNBOUND_UPDATE`](#kit) · [`UNBOUND_UPDATE_CHECK`](#kit) ·
[`UNBOUND_Z_OFFSET_PICK`](#calibration) · [`UNBOUND_Z_OFFSET_TEST`](#calibration) · [`UNLOAD_FILAMENT`](#filament) ·
[`Z_TILT_ADJUST`](#calibration) · [`Z_TILT_LEVEL`](#calibration)

---

*Arco Unbound is an independent community project, not developed, supported or endorsed by Phrozen Tech Co., Ltd.
"Phrozen" and "Arco" are trademarks of their owner, used only to say which printer this kit is for. At your own risk,
without any warranty; replacing the factory system will very likely void the manufacturer's warranty.*

More: [Feature guide](FEATURES.md) · [Themes](THEMES.md) · [Manual](MANUAL.md) · [Quickstart](QUICKSTART.md) · [FAQ](FAQ.md) ·
[Troubleshooting](TROUBLESHOOTING.md) · [Display interface](DISPLAY-API.md) · [README](../README.md)
