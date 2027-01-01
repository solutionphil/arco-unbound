<p align="center"><picture><source media="(prefers-color-scheme: dark)" srcset="../assets/logo-docs-dark.svg"><img src="../assets/logo-docs.svg" alt="Arco Unbound" width="260"></picture></p>

# Display interface: run your own display software

For developers who want to run their own display program on a printer with Arco Unbound: a program for the built-in
panel, another layout on that panel, or a second screen, a phone or a computer in the network. It says what talks to
what, which data you can read, which commands you can send, and which rules keep the printer safe.

> The document describes kit **1.2.15**. There is no promise yet that any of it stays the same in later versions, see
> [Stability](#stability).

> 🛑 **Do not install KAOS.** It is currently no longer supported and must not be installed on Arco Unbound: it is
> incompatible with the new scripts and the new software.

**Contents:** [Overview](#overview) · [Switch the kit's program off](#switch-off) · [The panel's serial line](#serial) ·
[Connection to Moonraker](#connection) · [What you can read](#objects) · [Console lines](#console) ·
[Commands](#commands) · [Root helpers](#helpers) · [Files](#files) · [Rules for safe behaviour](#rules) ·
[Stability](#stability) · [Example](#example) · [Licences](#licences)

<a id="overview"></a>

## Overview

```
  panel firmware            the touch panel: pages, buttons, pictures
        |  serial line /dev/ttyS1, 115200 baud
  arcoscreen                the kit's display program, a Python service of the user mks
        |  Moonraker's local socket, JSON-RPC
  Moonraker  --------------- Mainsail, Fluidd, your program in the network
        |
  Klipper + arco_ams        the printer, and the kit's driver for the AMS
```

arcoscreen has no private way into Klipper. Every command and every status goes through Moonraker, so another
program can do the same.

| Your plan | What you need | arcoscreen |
|---|---|---|
| **A. Own program, the panel stays as it is** | The serial line, the page and component names ([Serial line](#serial)), Moonraker | Must be off |
| **B. Own panel project, arcoscreen drives it** | A `.tft` for 800 x 480 with the names arcoscreen writes to and the events it understands | Stays on |
| **C. Second screen, phone, other computer** | Only Moonraker | Stays on |

**C is the simplest.** Nothing on the printer changes, and the built-in display goes on working beside it. Read
[Connection](#connection) to [Commands](#commands), then the [rules](#rules).

**For B:** the names are in [`display-interface/interface.json`](../display-interface/interface.json). After a change
there, `python3 tools/gen_own_hmi.py` writes the table arcoscreen uses (`arcoscreen/own_hmi.py`). Flash your file with
`bash ~/arco-unbound/scripts/display-flash.sh <file>.tft`. The panel then counts as "another firmware" and is not
overwritten by itself. The component `boot.va_ver` must hold a version text like `0.7.0`: arcoscreen uses newer pages
only from the version on that brought them.

<a id="switch-off"></a>

## Switch the kit's program off and on

The service is `arcoscreen.service`, a systemd **user** service of `mks`. Only one program may use the panel's serial
line at a time.

```bash
systemctl --user stop arcoscreen        # off until the next start, see the table
systemctl --user start arcoscreen       # on
systemctl --user status arcoscreen
```

Run them as `mks`, without `sudo`. A stop is not answered by a restart. A crash is: after 5 seconds, without a limit.
Finish the first start and the setup on the display before you switch it off.

**What starts it again:**

| When | What happens |
|---|---|
| Printer switched on | The service is enabled and starts without a login |
| After a kit update | The root part of the update (`scripts/optimize-boot.sh`) compares the service file with the kit's, enables it again and starts it. **`systemctl --user disable` is undone here** |
| Display flash with the kit's script | Stops it before, starts it after, also when it was off before |
| Restoring a settings backup, MCU flash over SSH | Start it again afterwards only if it was running |
| Menu `unbound` → `d` | Has a restart of the display service |

**To stay in its place for good**, let the service start your program. A systemd drop-in keeps the kit's file as it is,
and no script of the kit writes to this folder:

```ini
# ~/.config/systemd/user/arcoscreen.service.d/own.conf
[Service]
WorkingDirectory=/home/mks/my-display
ExecStart=
ExecStart=/usr/bin/python3 /home/mks/my-display/main.py
```

Then `systemctl --user daemon-reload` and `systemctl --user restart arcoscreen`. The kit's scripts now stop and start
your program where they would stop and start arcoscreen, which is what a display flash needs. Remove the file to go
back. This uses a normal systemd function. The kit has no test for it.

**The panel lock.** arcoscreen and the flash script hold an exclusive `flock` on `/run/lock/arco-panel.lock` for as
long as they use the panel. Take the same lock **before** you open the serial line, and wait while somebody else has
it.

### What you lose without arcoscreen

| Duty | Without it |
|---|---|
| Display firmware: check at the start, continue an interrupted flash, offer a newer version | Only by hand: `unbound` → `d` |
| First setup: language, country, Wi-Fi, time zone, name | By hand |
| Slot map before a multi-colour print, and its reset | Your program sends it ([Print](#cmd-print)) |
| Refusal when two colours use the same slot | Your program checks it; Klipper does not |
| Questions: file check, colours without an AMS | Still answered in Mainsail and Fluidd |
| Dialogs: filament ran out, failed AMS step, AMS too warm, steps of `M600` | Only console lines and status fields |
| Klipper stopped: message and restart button | Mainsail and Fluidd show it |
| Material of each slot, asked when a spool goes in | The driver only knows the temperature of the last load |
| MCU flash with instructions, USB updates | Over SSH: `unbound` |
| Privacy mode | The helper stays ([Root helpers](#helpers)); the button is gone |
| Maintenance counters, screensaver, sounds, input shaper offer | Gone |
| Light back on after a Klipper restart | The light stays off after a restart |
| `unbound.local` and `<printer name>.local` | arcoscreen announces these names. Use the printer's address |
| Macros `UNBOUND_SCREEN_TEXTS_…` and `UNBOUND_THEME_PAINTER` | They only write a line that arcoscreen or the browser reads |

Printing, the AMS, auto-refill, the runout watch and the heat soak run in Klipper. They do not need a display.

<a id="serial"></a>

## The panel's serial line

[`display-interface/README.md`](../display-interface/README.md) describes the line, the instructions and the events,
and [`interface.json`](../display-interface/interface.json) names every page and component. **These two files are the
contract**, and a test keeps arcoscreen in line with them. Here is what you need besides.

| | |
|---|---|
| Panel | USART HMI of the TJC / Nextion family, 800 x 480 pixels |
| Device | `/dev/ttyS1`, 115200 baud, 8N1 |
| End of every message, both ways | `FF FF FF` |
| Text | UTF-8. In a text value `\` becomes `\\`, `"` becomes `\"`, a line break becomes `\r` |
| Display firmware flash | 230400 baud, 115200 when that fails. Leave it to `scripts/display-flash.sh` |

The instruction set is the panel maker's own and is documented by them. arcoscreen uses `page`, `get`, `sendme`, `vis`,
`tsw`, `dim`, `sleep`, `beep`, `sendxy`, `bkcmd`, the drawing instructions and plain assignments.

**What the panel sends:**

| First byte | Meaning |
|---|---|
| `40` (`@`) | Event text: `@ams:load 1`, `@nav:back` |
| `66 pp` | Page `pp` opens; also the answer to `sendme`. The pages in the kit send it before they paint: what the host sends right away waits in the panel's buffer (4 KB) and appears together with the page. The number is the position in `pages` |
| `67` / `68` + x, y, pressed | Touch position (x and y two bytes each, high byte first), after `sendxy=1` |
| `70` + text, `71` + 4 bytes | Answer to `get`: a text, or a number (int32, low byte first) |
| `1A` | The name in the last instruction does not exist |
| `86`, `87` | The panel went to sleep, woke up |
| `88`, or `00 00 00` | The panel has started |

**How to work with the pages:**

- **Global or local.** A component marked `global` in `interface.json` can be written at any time. All others exist
  only while their page is shown, and the page starts empty each time. Keep the values in your program and send them
  again whenever `66 pp` reports the page.
- **The panel changes many pages by itself** (back, home, the tiles) and tells you afterwards. Follow the `66` frames
  instead of assuming a page.
- **The question page `confirm`** has one Yes button for two uses. Write `boot.va_act.val=2` before you open it, then
  Yes sends `@confirm:yes`. Otherwise the same button can send `@system:factory_reset`.
- **One question at a time.** The answer to `get` does not say what was asked. arcoscreen waits for one answer, at most
  1.5 seconds, before it asks the next.
- **Do not flood the line.** 115200 baud are about 11 KB per second. arcoscreen never sends a value twice and pauses 2
  ms between instructions.

**At the start** arcoscreen sends `sleep=0`, `bkcmd=0`, `sendxy=1`, the brightness as `dim=<n>` (its lowest is 20),
asks `get boot.va_theme.val` and `get boot.va_lang.val`, then sends `sendme`. The language comes from the panel: the
page code writes its own labels, your program writes the rest.

**When the panel restarts** (`88` or `00 00 00`), everything you sent is lost. arcoscreen forgets what it had sent and
goes through the start again. It does the same when the serial line was gone and could be opened again.

**When your program ends**, leave the panel awake: `sleep=0`, `sendxy=0`, `dim=100`.

<a id="connection"></a>

## Connection to Moonraker

| Way | Address | Used in the kit by |
|---|---|---|
| Local socket | `/home/mks/printer_data/comms/moonraker.sock` | arcoscreen. JSON-RPC 2.0, every message ends with the byte `03` |
| HTTP | `http://<printer>:7125` | The kit's scripts, on the printer itself |
| Websocket | `ws://<printer>:7125/websocket` | The web interfaces. Same JSON-RPC, one message per frame |

The methods and the HTTP paths are Moonraker's own, see the [Moonraker
documentation](https://moonraker.readthedocs.io/). There is no login on the printer's network ([FAQ](FAQ.md)): use
your program only there, and do not open the port to the internet. Which addresses Moonraker accepts is set in its
`moonraker.conf`.

**What arcoscreen does, and you should too:**

1. Connect. If it fails, try again after 1 to 2 seconds. Moonraker starts later than your program.
2. Introduce yourself with `server.connection.identify`. arcoscreen uses the type `display`.
3. Ask `server.info`. Continue only when `klippy_state` is `ready`.
4. `printer.objects.list`, then `printer.objects.subscribe` with the objects **that are in the list**. The answer holds
   the first state, `notify_status_update` brings only what changed: merge it into your copy.
5. After every `notify_klippy_ready`, do step 4 again. Subscriptions end when Klipper restarts.
6. Throw your print state away on `notify_klippy_disconnected` and `notify_klippy_ready`. A new Klipper has no print.

| Notification | What it tells you |
|---|---|
| `notify_status_update` | Changed fields of the objects you subscribed to |
| `notify_gcode_response` | One console line, see [Console lines](#console) |
| `notify_klippy_ready` | Klipper is ready |
| `notify_klippy_shutdown` | Klipper has stopped. Ask `printer.info` for the reason (`state_message`) |
| `notify_klippy_disconnected` | Klipper is restarting or gone |
| `notify_update_response` | Progress of an update |

**Commands** go through `printer.gcode.script` with `{"script": "…"}`. The answer comes **when Klipper has finished**,
so a load keeps the call open for minutes. If your call runs out of time, the command goes on: do not send it again.
What a command writes to the console does not come back in the answer but as `notify_gcode_response`; over HTTP it is
in `/server/gcode_store`.

| Call | arcoscreen waits |
|---|---|
| AMS load, unload | 420 s |
| Pause, resume, cancel | 360 s |
| Start a print | 45 s |
| Calibration | 1800 s |

<a id="objects"></a>

## What you can read

<a id="arco-ams"></a>

### `arco_ams`

The object is there on every printer with the kit's `printer.cfg`, also **without** an AMS. An AMS is usable when
`connected` **and** `responsive` are true.

**Connection**

| Field | Type | Meaning |
|---|---|---|
| `stage` | text | `motion`: filament commands work (the kit's setting). `status`: the driver only reads |
| `port` | text | Device the driver uses: `dev_port` from the configuration, or the port the AMS was found on |
| `connected` | bool | The port of the AMS is open. An AMS that is switched off with its cable plugged in still counts |
| `responsive` | bool | The AMS answers. False after about three questions without an answer (16 s with the kit's setting) |
| `port_released`, `release_left` | bool, int | Port lent to another program, and the seconds left |
| `version` | text or null | What the AMS says about its version |
| `units` | int | Number of AMS units that are set up |

**Slots and toolhead**

| Field | Type | Meaning |
|---|---|---|
| `slots` | 4 x bool | Filament in slot 1 to 4 of the **first** unit. All false when no state is known, so check `responsive` first |
| `entry_state`, `park_state` | int | The two sensors behind `slots`, bit 0 = slot 1. `-1`: not known |
| `loaded` | int or null | Slot whose filament is in the toolhead, from 1. `null`: none, or not known |
| `loaded_unknown` | bool | Filament is in the toolhead, but nobody knows from which slot. Loading is refused until that is settled |
| `filament_present` | bool or null | Sensor in the toolhead. `null`: no reading yet |
| `filament_adc` | number or null | Its raw value. **High means empty** |
| `active_dev_id`, `dev_mode` | int, text or null | What the AMS reports as active and as its mode (`MC`, `MA`, `RUNOUT`, `unknown`) |

**In a print**

| Field | Type | Meaning |
|---|---|---|
| `tool_map` | object | Slot map in use, `{"0": 2}` = filament 1 of the file comes from slot 2. A tool that is missing uses its own number + 1 |
| `refill` | bool | Auto-refill is switched on |
| `filament_watch` | object | See below |
| `change_owed` | int | Slot of a change that failed; the next `RESUME` runs it again, which takes minutes. `0`: none |
| `feeding`, `feed_lost` | int, text | Slot that feeds for a macro (`0`: none), and the AMS code if it stopped meanwhile |
| `hot`, `hot_since` | bool, int | The AMS is too warm to print, and for how many seconds. The driver resumes by itself: show a note, no Resume button |
| `print_max_z` | number | Greatest height of this print so far, in mm |
| `resume_reheat` | bool | `RESUME` heats the nozzle again after a long pause |

`filament_watch` holds `mode` (`0` no print mode, `1` AMS with several colours, `2` AMS with one colour, `3` without
AMS), `enabled`, `armed`, `tripped` (`null`, `runout` or `empty start`), `refill` and `refills` (slot changes by
auto-refill in this print).

**The last failure**

| Field | Type | Meaning |
|---|---|---|
| `fail_seq` | int | Goes up by one with every failure, starts at 0 with Klipper |
| `fail_key` | text | Reason, see below |
| `fail_slot` | int | Slot, `0`: none |
| `fail_code` | text | Code the AMS sent, else empty |
| `fail_cmd` | text | Command that failed, for example `P1` or `T2` |

Remember `fail_seq` before you send a command and compare it afterwards. **In a print, also a paused one, a failed `P1`
or `P2` does not return an error**: the driver pauses the print, and only `fail_seq` tells. A refusal does return one.

| `fail_key` | Reason |
|---|---|
| `no_answer` | The AMS did not answer |
| `port` | Not connected, or the port is lent |
| `ams_pause` | The AMS stopped by itself, see `fail_code`: `7` buffer full, `8` the cutter did not cut, `e` / `f` too warm |
| `no_feed` | The filament did not reach the toolhead |
| `cut` | Filament still in the toolhead after the cut |
| `unknown_slot` | Filament in the toolhead, slot not known |
| `no_filament` | No filament in the toolhead |
| `slot_empty` | The slot is empty |
| `cold` | Nozzle too cold |
| `not_homed` | Axes not homed |
| `back` | The AMS was gone during the print and has come back |
| `gcode` | A G-code error in between; the console has the text |
| `other` | Anything else; the console has the text |

<a id="other-objects"></a>

### Other objects of the kit

| Object | Fields for a display |
|---|---|
| `unbound_filecheck` | `pending`: number of the open question, `0` = none. `file`: its name. `reasons`: list of `[key, detail]` with the keys `standard`, `other`, `unknown`, `outside`. `enabled`, `checking`, `active`. For the running print: `colours` (used by the file, `0` = not known), `nozzle` (°C of its first layer, `0` = not known) and `filaments` |
| `unbound_soak` | Heat soak: `waiting` (bool), `goal` and `counted` (seconds), `waited`, `stopped_by`, `held`, `held_target`, `stop_requested` |
| `unbound_switches` | `wipe_after_print`, `clean_before_mesh`: 0 or 1 |
| `gcode_macro M600` | `filament_change` 1 = a change is running. `stage` 0 = waits for the new filament, 1 = loaded, waits for the second Resume |
| `gcode_macro _ARCO_MANUAL_MULTI` | `pending` 1 = the question "several colours, no AMS" is open |
| `gcode_macro CLEAN_IDLERS` | `running`, `pass`, `side` |
| `save_variables` | `variables`: kept values, see [Files](#files) |
| `output_pin chamber_light` | `value` 0 or 1 |
| `output_pin file_check`, `heat_soak`, `wipe_after_print`, `clean_before_mesh`, `AMS_Refill` | `value` 0 or 1, the [switches](MACROS.md#switches) of the web interfaces |

Objects of `AddOn.cfg` (`M600`, `CLEAN_IDLERS`, `AMS_Refill`) are missing when the owner has switched that function
off. Look into `printer.objects.list` first.

### Klipper's own objects

arcoscreen subscribes to `extruder`, `heater_bed` (`temperature`, `target`), `print_stats` (`state`, `filename`,
`print_duration`, `filament_used`, `info`, `message`), `display_status` and `virtual_sdcard` (`progress`),
`idle_timeout` (`state`), `toolhead` (`homed_axes`, `position`, `axis_minimum`, `axis_maximum`, `max_accel`),
`motion_report` (`live_velocity`), `gcode_move` (`gcode_position`, `homing_origin`, `speed_factor`, `extrude_factor`),
`fan` and other fans (`speed`). It asks `configfile` when needed and does not subscribe to it, because it is large.

**Is a print running?** Yes when `print_stats.state` is `printing` or `paused` **and** Klipper is not starting,
stopped or gone. **Is the printer free?** Klipper ready, no print, no AMS command of your own, and
`idle_timeout.state` is not `Printing`. That state also covers homing, heating and commands from the web interface.

<a id="console"></a>

## Console lines

They come as `notify_gcode_response`, each with a prefix that depends on the sender: `// ` from Klipper and dialogs,
`echo: ` from most macros, `!! ` for errors. Many lines of the AMS driver have none. Search for the text behind the
prefix.

### Questions

The kit uses the dialog lines Mainsail and Fluidd understand:

```
// action:prompt_begin <title>
// action:prompt_text <text>
// action:prompt_button <label>|<G-code>|<style>
// action:prompt_footer_button <label>|<G-code>|<style>
// action:prompt_button_group_start          … and prompt_button_group_end
// action:prompt_show
// action:prompt_end                         the question is over, also when somebody else answered
```

A program that shows these lines and sends the G-code of the tapped button can answer every question of the kit.
arcoscreen does not read them: it has pages of its own, which open from the fields and lines below. Use the fields
where there are any. They still show a question when your program connects later.

| Question | How to notice it | Answer |
|---|---|---|
| **File check** before a print | `unbound_filecheck.pending` > 0 | `_UNBOUND_FILECHECK ANSWER=GO ID=<pending>` or `ANSWER=CANCEL` |
| **Several colours, no AMS** | `gcode_macro _ARCO_MANUAL_MULTI` `pending`, or the line `arcoscreen-manual ask`; the print is paused | `_ARCO_MANUAL_MULTI ANSWER=GO` or `ANSWER=CANCEL` |
| **Change by hand** (`M600`) | `gcode_macro M600`, print paused | `RESUME` loads, a second `RESUME` prints on |
| **Install the display firmware?** | Sent by arcoscreen itself | Only arcoscreen reads the answer |

An answer to a question that is already over does nothing and says so. A file whose end is missing gets no question:
the start returns an error that begins with `File check: the end of this file is missing`.

### Lines for the display

| Line | Meaning |
|---|---|
| `arcoscreen-manual ask`, `done` | The question about several colours opens, is over |
| `arcoscreen-manual change <n>` | The next change by hand needs filament `n` of the file |
| `arcoscreen-texts export`, `reload` | From the macros `UNBOUND_SCREEN_TEXTS_…` |
| `arcoscreen-theme open`, `open <theme>` | From `UNBOUND_THEME_PAINTER`: Mainsail and Fluidd open the Theme Painter as a popup. Not for the display |
| `arcoscreen-theme <theme> <set>` | From `UNBOUND_THEME_PAINTER THEME=… SET=…`: write that colour set into the theme's colour file |
| `arcoscreen-theme <theme> show` | From `SHOW=1` and from the Theme Painter: switch the display to that theme |
| `arcoscreen-display flash`, `keep`, `never` | Answer to the question about the display firmware |
| `arcoscreen-zoffset …` | Steps of the Z offset test print, which is experimental |

### Progress and errors

| Line | Meaning |
|---|---|
| `+Zero:0,<slot>`, `+Zero:1,<slot>` | Homing for a load or unload starts, is done; heating follows |
| `+P1Tn:0,<slot>`, `+P1Tn:1,<slot>` | The AMS feeds, the filament has arrived |
| `+Cut:0,<slot>`, `+Cut:1,<slot>` | Cutting starts, is done |
| `arco_ams: purge …` | Purging into the chute |
| `arco_ams: change to channel <slot>` | A colour change begins |
| `+T:1,<slot>` | The slot is loaded |
| `+PAUSE:<code>,…` | The AMS stopped, codes as in `fail_code`. The numbers behind the code differ |
| `+AMSCONNECT:<unit>`, `+AMSERROR:2` | AMS connected (the first unit is `0`), connection lost |
| `!! arco_ams: <command>: <reason>` | An AMS command failed |
| `probe: at <x>,<y> …` or `probe at …` | One measurement. arcoscreen counts them for its progress bar |
| `ARCO_PRINT_END_OK` | The print's end macro is through |

The text of these lines can change. Decide by status fields, and use the lines only to show progress.

<a id="commands"></a>

## Commands

**Public** macros are described in the [Macro guide](MACROS.md), the links lead there. **Internal** ones are parts of
the kit: names that begin with `_`, and most of the driver's commands. They are listed here because a display needs
them.

A refused command returns an error (`error` in JSON-RPC, an error status over HTTP) with the reason as text. The
exceptions are named.

<a id="cmd-print"></a>

### Print

| Task | Command | Notes |
|---|---|---|
| Map the slots | `ARCO_AMS_MAP RESET=1 T0=2 T1=1` | `T0` is filament 1 of the file. Slots 1 to 4 with one unit. Without a map, filament 1 comes from slot 1 and so on |
| Start | `printer.print.start` with `filename` | The path below the G-code folder. Returns without a print when the file check asks: look at `pending` |
| Pause, resume, cancel | `printer.print.pause`, `.resume`, `.cancel` | They run the macros [`PAUSE`, `RESUME`, `CANCEL_PRINT`](MACROS.md#printing). `PAUSE` without a print writes an error line and does nothing |
| More of the new colour (`M600`) | `_ARCO_M600_PURGE` | Internal. Only while `stage` is 1. `LENGTH` in mm, default 30 |
| Speed, flow, part fan | `M220 S<%>`, `M221 S<%>`, `M106 S<0-255>` | |
| Move the nozzle a little | `SET_GCODE_OFFSET Z_ADJUST=+0.010 MOVE=1` | Plus is higher |

**The slot map, step by step:**

1. Only with a usable AMS and a file with more than one colour. Otherwise send `ARCO_AMS_MAP RESET=1` alone.
2. Refuse a map that uses one slot for two colours. The driver does not check it.
3. Send the map in **one** line, right before the start. It is dropped after 120 seconds without a print; an open file
   check stops that clock.
4. If the start returns an error, send `ARCO_AMS_MAP RESET=1`. Not after a timeout: the print may have started.
5. The driver drops the map at the end of the print.

A print with one colour uses the slot that is loaded.

<a id="cmd-filament"></a>

### Filament and AMS

| Task | Command | Notes |
|---|---|---|
| Load, unload with or without an AMS | [`LOAD_FILAMENT`, `UNLOAD_FILAMENT`](MACROS.md#filament) | Public. `SLOT=<1-4> TEMP=<°C>`. A missing slot gives an error line, no error |
| Load a slot | `P1 T<slot> S<°C>` | Internal, as on the AMS page. Homes, heats, feeds, purges. With another slot in the toolhead it changes over |
| Unload a slot | `P1 B<slot> S<°C>` | Cuts and rolls back |
| Unload, whatever is loaded | `P2 A2 S<°C>` | Also the way out when `loaded_unknown` is true |
| Unload only into the buffer | [`ARCO_AMS_PARK S=<°C>`](MACROS.md#ams-commands) | |
| Name the slot in the toolhead | [`ARCO_AMS_SET_LOADED SLOT=<n>`](MACROS.md#ams-commands) | `0` = none. Moves nothing. Ask the owner, never guess: a wrong slot jams the path |
| Auto-refill | [`ARCO_AMS_REFILL ENABLE=0`](MACROS.md#ams-commands) or `1` | Kept after a restart |
| Extrude, purge | [`ARCO_AMS_EXTRUDE E=<1-200> F=<60-600>`, `ARCO_AMS_PURGE LENGTH=<1-150>`](MACROS.md#ams-commands) | Not in a print, not in a paused one either |
| Load temperatures of the materials | [`FILAMENT_TEMP`](MACROS.md#filament) | Opens a dialog. `_UNBOUND_FILAMENT_TEMP BUTTON=<1-3> TEMP=<170-300>` or `RESET=1` sets them, internal |

- **Write the space and the equals sign as shown:** `P1 T2 S230`, but `ARCO_AMS_PARK S=230`.
- `S` is the load temperature itself, at least 150. arcoscreen uses 230 for PLA, 250 for PETG and 270 for ABS, ASA and
  PA. Without `S` the driver takes the temperature of the last load from this slot.
- **Refused:** while a print runs (`… refused - a print is running (pause it first)`), while another AMS command runs
  (`… refused - an AMS sequence is still running`), with an empty slot, and with an unknown slot in the toolhead. In a
  **paused** print, loading and unloading one slot is allowed.
- TPU does not go through the AMS. arcoscreen does not offer it there.
- `T0` to `T15`, `P0`, `P10`, `P11`, `P28`, `P29`, `ARCO_AMS_PREPARE` and `ARCO_AMS_FEED` belong to the print file and
  the macros. A display does not need them.

### Temperatures, fans, light

| Task | Command |
|---|---|
| Nozzle, bed | `SET_HEATER_TEMPERATURE HEATER=extruder TARGET=<°C>`, `HEATER=heater_bed` |
| Everything off | `TURN_OFF_HEATERS`. Klipper does not refuse it in a print: check first |
| Heat soak | [`UNBOUND_HEAT_SOAK ENABLE=1 MINUTES=<1-10>`](MACROS.md#switches), `ENABLE=0` |
| Fans | `M106 S<0-255>`, `M107`, `SET_FAN_SPEED FAN=<name> SPEED=<0-1>`, or `SET_PIN` for a fan on an output pin |
| Light | `SET_PIN PIN=chamber_light VALUE=0` or `1` |
| Other switches | `SET_PIN PIN=<name> VALUE=0` or `1` with `file_check`, `heat_soak`, `wipe_after_print`, `clean_before_mesh`, `AMS_Refill` |

### Moving and stage positions

| Task | Command | Notes |
|---|---|---|
| Home | `G28`, `G28 X Y`, [`UNBOUND_HOME_IF_NEEDED`](MACROS.md#printing) | After a start no axis counts as homed. `G28` with Z is refused while a print is paused |
| Jog | `G91`, `G1 X10 F6000`, `G90` in one script | Refused by Klipper when the axis is not homed |
| Motors off | [`M84`](MACROS.md#printing) | Forgets homing and mesh |
| Drive to the cutter or chute | [`ARCO_AMS_GOTO WHAT=cut`](MACROS.md#ams-commands), `purge`, `wipe`, `wait` | Refused when not homed and while a print runs. Allowed in a paused print: check for that yourself |
| Save the position | [`ARCO_AMS_SET_CUT X=<mm>`, `ARCO_AMS_SET_PURGE X=<mm>`](MACROS.md#ams-commands) | Cutter X 250 to 325, chute Y at least 280. Then move the head clear: 20 mm left of the cutter, `ARCO_AMS_GOTO WHAT=wait` from the chute |

### Calibration

| Task | Command |
|---|---|
| Bed mesh | `BED_MESH_CALIBRATE` |
| Level the gantry | [`Z_TILT_ADJUST`](MACROS.md#calibration) |
| Bed screws | [`SCREWS_TILT_CALCULATE`](MACROS.md#calibration) |
| Input shaper | [`SHAPER_CALIBRATE`](MACROS.md#calibration) |
| Nozzle PID | [`PID_NOZZLE TEMP=220`](MACROS.md#calibration) |
| Save | `Z_OFFSET_APPLY_PROBE` for the Z offset, then `SAVE_CONFIG`. **Restarts Klipper**, refused in a print |

For mesh, screws and gantry arcoscreen heats the bed to 60 °C and the nozzle to 150 °C, homes, waits for both,
measures and switches the heaters off. Homing for mesh and gantry is `_UNBOUND_HOME_CALIB` (internal), which also
cleans the nozzle when that switch is on. The heaters stay on when a calibration fails: send `TURN_OFF_HEATERS`
yourself.

### Maintenance, updates, power

| Task | Command |
|---|---|
| Belts, idler pulleys | [`BELT_TENSION`, `CLEAN_IDLERS SIDE=left` or `right`, `CLEAN_IDLERS_STOP`](MACROS.md#maintenance) |
| Clean the nozzle | [`NOZZLE_CLEAN`](MACROS.md#clean) |
| Updates | `machine.update.status`, `machine.update.upgrade`, one part at a time |
| Klipper stopped | `printer.firmware_restart` after a shutdown, `printer.restart` after an error in the configuration |
| Restart, switch off | `machine.reboot`, `machine.shutdown` |
| **Emergency stop** | `printer.emergency_stop` |

<a id="helpers"></a>

## Root helpers

arcoscreen runs as `mks` without root. Three root-owned programs do what needs more, all installed by the kit from
`scripts/`. The kit's rules let `mks` call exactly these three without a password and nothing else, so your program
cannot run other commands as root this way.

**`sudo -n /usr/local/sbin/arco-privacy <word>`** switches the network. The rule names these four calls:

| Word | Does | Prints |
|---|---|---|
| `on` | Wi-Fi, LAN and USB network adapters off, also after a restart. Your connection from outside ends here | Text for the log |
| `off` | Back to what was there before | Text for the log |
| `status` | Nothing. Works without `sudo` too | `on` or `off` |
| `wifi-reset` | **Deletes every stored Wi-Fi network**, part of the factory reset | Text for the log |

Exit codes: `0` done, `1` failed, `2` wrong call, `3` refused because a network update is running. Decide by the exit
code. The mode can also be switched off with a USB stick, so ask `status` before you show it.

**`sudo -n /usr/local/sbin/arco-mcuflash <word>`** is the root part of the MCU flash: `klipper-stop`, `klipper-start`,
`host-mcu-install`, no other word. Exit codes: `1` or `2` when something failed. Do not build a flash on it. The whole
job is `scripts/flash_mcus.sh`:

```bash
bash ~/arco-unbound/scripts/flash_mcus.sh --ui display f407 f103 host
```

It writes lines that begin with `::` to its output and waits for `yes` or another word on its input:

| Line | Meaning |
|---|---|
| `::start <mcu>`, `::step <mcu> <step>` | Where it is |
| `::result <mcu> ok`, `fail <reason>`, `needs-open` | Result for `f407`, `f103` or `host` |
| `::katapult yes`, `no` | The toolhead has its boot loader, or not |
| `::ask <question>` | `katapult-open`, `katapult-buttons`, `reset-once`, `reset-twice`: the owner must do something at the toolhead |
| `::powercycle` | The printer must be switched off and on |
| `::finished`, `::fail <reason>` | The end |

The script refuses during a print and holds the lock `/run/lock/arco-mcuflash.lock`. **Never** stop it, restart the
printer or flash the display while it runs. A broken write can leave the toolhead without firmware, see
[Flashing the MCUs](MCU-FLASH.md).

**`sudo -n /usr/local/sbin/arco-wifi-mode <word>`** chooses who does the Wi-Fi handshake, the Wi-Fi service or the chip.
For a second attempt when joining a network fails; each switch takes the Wi-Fi away for about ten seconds. Exit code 3:
refused for now (a print, the privacy mode, the setup portal). The rule names these four calls:

| Word | Effect |
|---|---|
| `status` | prints `service` or `chip` |
| `other` | switches to the other way, until the next restart. Networks not saved yet are gone: add yours again |
| `keep` | keeps the way that is running now |
| `back` | back to the stored way |

**Without `sudo`:** `timedatectl set-timezone <zone>` is allowed to `mks` by a rule of its own. Wi-Fi goes through
`wpa_cli`, which works for `mks` as a member of the group `netdev`.

<a id="files"></a>

## Files

| File | Holds | Written by |
|---|---|---|
| `~/printer_data/config/variables.cfg` | Kept values of the macros and the driver | Only Klipper. Read `save_variables`, write with `SAVE_VARIABLE` |
| `~/.config/arcoscreen/ownpanel.json` | Settings of the display: language, theme, brightness, temperature presets, materials | arcoscreen |
| `~/printer_data/config/arcoscreen_filament.cfg` | Load temperatures: below `[buttons]` three lines `230 = PLA · TPU` | The owner, `FILAMENT_TEMP`, arcoscreen when it is missing |
| `~/printer_data/config/arcoscreen_texts.cfg` | Own texts: sections `[de]`, `[en]`, `[zh_hans]`, `[zh_hant]`, `[fr]`, `[es]`, lines `key = text` | The owner; arcoscreen exports it |
| `~/printer_data/config/arcoscreen_unbound.cfg`, `arcoscreen_graphite.cfg`, `arcoscreen_flexit.cfg` | Colours of the display's themes, see the [guide to the themes](THEMES.md#file) | The owner, the Theme Painter, arcoscreen when it is missing |
| `~/.arco-unbound/display-flash.state` | State of the display flash: `running`, `done`, `failed`, `foreign`, and the attempts | arcoscreen, `display-flash.sh` |
| `~/.arco-unbound/display-flash.never` | When it exists, the display is never flashed or asked about by itself | The owner, menu `unbound` → `d` |
| `~/.config/arcoscreen/display.version` | Version of the display firmware on the panel | arcoscreen |
| `~/arcoscreen.log` | Log | arcoscreen |

- **`ownpanel.json` belongs to arcoscreen.** It keeps the settings in memory and writes the whole file, so a change
  from outside is lost while it runs. Keep your own settings in a file of your own. One value is also read by Klipper:
  `FILAMENT_TEMP` takes the nozzle presets (`presets_n`) from there.
- **Kept values that help a display:** `arco_ams_temp<slot>` (temperature of the last load), `arco_ams_refill`,
  `unbound_heat_soak_s` (seconds, `0` = off).
- **The slot map is not a file.** It lives in `arco_ams.tool_map` and ends with the print.
- **G-code files** are in `~/printer_data/gcodes`, a USB stick is the folder `USB` in there. Use Moonraker's file
  calls.

<a id="rules"></a>

## Rules for safe behaviour

Klipper and the kit refuse much, but not everything. arcoscreen follows these rules, and your program should too:

1. **Emergency stop always reachable**, on every page and while another command is running. Send
   `printer.emergency_stop` directly and never put it behind a queue.
2. **No move, heating change, load or calibration while a print runs.** In a paused print only: load or unload one
   slot, extrude without the AMS, heat the nozzle.
3. **Check again when the command goes out.** A question can stay open for minutes, and somebody may have resumed the
   print from the web interface meanwhile.
4. **Do not move an axis that is not homed.** Offer homing. Ask first, because the head and the bed move.
5. **One long command at a time.** Klipper runs scripts one after the other. A jog tapped during a calibration would
   wait and run minutes later. Refuse it, do not queue it.
6. **Send nothing while Klipper is not ready**, and do not keep commands for later when the connection is gone.
7. **A timeout is not a failure.** Look at the state before you do anything again.
8. **One pause or resume at a time.** After a pause by the AMS, a resume can take over a minute before the state
   changes.
9. **Loading and extruding need a hot nozzle.** arcoscreen extrudes from 170 °C on.
10. **Do not guess the slot in the toolhead.** Ask the owner when `loaded_unknown` is true, or when `filament_present`
    is true and `loaded` is `null`.
11. **`SAVE_CONFIG`, updates, restart and switching off** never in a print or in a paused print. Never during an MCU
    flash.
12. **Heaters off** when a calibration of yours stops with an error.
13. **One owner of the serial line.** Take the panel lock before you open `/dev/ttyS1`.
14. **Somebody else may act too.** Mainsail, Fluidd and the built-in display work at the same time. Draw what the
    status says, not what you sent last, and close a question when it was answered elsewhere.

What the printer does by itself is in the [Feature guide](FEATURES.md#safety).

<a id="stability"></a>

## Stability

**There is no promise yet.** The kit is a beta, and any part of this document can change with any version. This is how
the parts compare today:

| Part | What to expect |
|---|---|
| Moonraker's methods, Klipper's own objects and commands | Not made by the kit. Their projects document changes |
| Macros in the [Macro guide](MACROS.md) without `_` | Meant for owners and for print files. Old names were kept as aliases so far |
| Fields of `arco_ams` and the other objects | Used by arcoscreen, the macros and the web interfaces. New ones are added; do not fail on a field you do not know |
| Page, component and event names of the panel | Change with the display firmware. `interface.json` in the same version of the kit fits |
| Names with `_`, the driver's `P` commands, console lines, `::` lines, files of arcoscreen | Internal |

**Which version is it?**

- Kit: the file `VERSION` in `~/arco-unbound`, or the entry `arco-unbound` in `machine.update.status`.
- Display firmware on the panel: `get boot.va_ver.txt`. The one in the kit: `firmware/display/VERSION`.
- AMS: `arco_ams.version`.

Check for the object, the field or the macro you need instead of the version where you can, and test your program again
after a kit update.

<a id="example"></a>

## Example

Python 3, standard library only, over HTTP. It shows the slots. With `--load 2 --temp 230` it checks the state, asks
and then loads slot 2. **An example, not run on a printer.** Loading homes, heats and moves the machine: stay beside
it.

```python
#!/usr/bin/env python3
"""ams_example.py - show the AMS slots, load one after a check (Arco Unbound 1.2.15)"""
import argparse
import json
import urllib.error
import urllib.request


def call(base, path, body=None, timeout=10):
    data = None if body is None else json.dumps(body).encode()
    head = {'Content-Type': 'application/json'} if data else {}
    request = urllib.request.Request(base + path, data=data, headers=head)
    with urllib.request.urlopen(request, timeout=timeout) as answer:
        return json.load(answer)['result']


def read_state(base):
    """the objects this example needs; stops when Klipper is not ready"""
    state = call(base, '/server/info').get('klippy_state')
    if state != 'ready':
        raise SystemExit('Klipper is not ready (%s)' % state)
    return call(base, '/printer/objects/query?arco_ams&print_stats&idle_timeout')['status']


def show(ams):
    if not ams.get('connected'):
        print('No AMS connected')
    elif not ams.get('responsive'):
        print('The AMS does not answer')
    else:
        for slot, filled in enumerate(ams['slots'], 1):
            print('Slot %d: %s%s' % (slot, 'filament' if filled else 'empty',
                                     ', in the toolhead' if ams.get('loaded') == slot else ''))


def why_not(status, slot):
    """the reason not to load this slot now, None when it may be loaded"""
    ams = status.get('arco_ams') or {}
    if not (ams.get('connected') and ams.get('responsive')):
        return 'the AMS is not connected or does not answer'
    if ams.get('stage') != 'motion':
        return 'the AMS driver only reads'
    if status['print_stats']['state'] in ('printing', 'paused'):
        return 'a print is running or paused'
    if status['idle_timeout']['state'] == 'Printing':
        return 'the printer is busy'
    if ams.get('filament_present') and not ams.get('loaded'):
        return 'filament of an unknown slot is in the toolhead'
    if not ams['slots'][slot - 1]:
        return 'slot %d is empty' % slot
    return None


def load(base, slot, temp):
    if input('Load slot %d at %d C? The printer homes, heats and moves. (yes/no) ' % (slot, temp)) != 'yes':
        return
    status = read_state(base)                      # again: the question may have stood for a while
    reason = why_not(status, slot)
    if reason:
        raise SystemExit('Not loaded: ' + reason)
    before = status['arco_ams']['fail_seq']
    try:
        call(base, '/printer/gcode/script', {'script': 'P1 T%d S%d' % (slot, temp)}, timeout=420)
    except urllib.error.HTTPError as error:        # refused or failed: Moonraker sends the reason
        print('Failed:', json.load(error).get('error', {}).get('message'))
    except OSError as error:                       # no answer: the load may still be running, do not repeat it
        raise SystemExit('No answer (%s). Look at the printer.' % error)
    ams = read_state(base)['arco_ams']
    if ams['fail_seq'] != before:
        print('Reason: %s, slot %d %s' % (ams['fail_key'], ams['fail_slot'], ams['fail_code']))
    show(ams)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://unbound.local:7125')
    parser.add_argument('--load', type=int, choices=(1, 2, 3, 4), metavar='SLOT')
    parser.add_argument('--temp', type=int, default=230, choices=range(170, 301), metavar='C')
    args = parser.parse_args()
    show(read_state(args.url).get('arco_ams') or {})
    if args.load:
        load(args.url, args.load, args.temp)
```

For a real display use the websocket or the local socket with a subscription instead of asking again and again.

<a id="licences"></a>

## Licences

| Part | Licence |
|---|---|
| Everything in this repository, with arcoscreen, `arco_ams`, `display-interface/` and this document | GNU AGPL-3.0: [LICENSE](../LICENSE), with the attribution term in [NOTICE](../NOTICE) |
| The compiled display firmware (`*.tft`) | Its own licence: [firmware/display/LICENSE.md](../firmware/display/LICENSE.md). Among other things it does not permit changed copies, or reusing its pictures and pages elsewhere |
| Name, logo and bookworm of Arco Unbound | Not under the AGPL, all rights reserved: [NOTICE](../NOTICE) |
| Fonts and other parts by third parties | Their own: [THIRD-PARTY-NOTICES.md](../THIRD-PARTY-NOTICES.md), [display fonts](../firmware/display/THIRD-PARTY-NOTICES.md) |

The project of the display firmware (page code and picture sources) is not in this repository. Its licence says that it
does not restrict an independently created replacement firmware or host program. The licence texts decide, not this
summary.

---

*Arco Unbound is an independent community project, not developed, supported or endorsed by Phrozen Tech Co., Ltd.
"Phrozen" and "Arco" are trademarks of their owner, used only to say which printer this kit is for. At your own risk,
without any warranty; replacing the factory system will very likely void the manufacturer's warranty.*

More: [Macro guide](MACROS.md) · [Feature guide](FEATURES.md) · [Flashing the MCUs](MCU-FLASH.md) · [FAQ](FAQ.md) ·
[Troubleshooting](TROUBLESHOOTING.md) · [README](../README.md)
