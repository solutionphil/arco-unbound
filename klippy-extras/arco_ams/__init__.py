# arco_ams -- Arco Unbound
#
# Copyright (C) 2026  Arco Unbound contributors
#
# This file may be distributed under the terms of the GNU AGPLv3 license (see LICENSE). It is a
# Klipper extra and therefore runs inside Klipper (GPL-3.0); GPL-3.0 section 13 expressly permits
# that combination. No Klipper code and no vendor code is copied here.
#
# Own driver for the Arco Chroma Kit (AMS) and the toolhead filament sensor.
# Own driver, built up section by section.
#
# STAGE "status": the port is held open without blocking, status frames are decoded, P28 / P29 / P114 /
# PRZ_ADC answer in the established format. Nothing that moves filament is sent: the motion commands are
# registered so a caller gets a clear error instead of "unknown command".
# STAGE "motion" (arco_ams/motion.py): additionally P0 M1/M2, P1 T/B/J, P2 A1/A2, P10 S, P11 and T0..T15, in
# the order the AMS expects (measured 2026-11-06). The cutter move is a macro of our own (cut_macro, default
# UNBOUND_AMS_CUT); without it every sequence that cuts refuses.
#
#   [arco_ams]
#   dev_port: /dev/ttyACM1          # the usual keys, so an existing section copies over. Not there, or no AMS
#                                   #      answers on it: the AMS is found by its USB name (link.find_ams)
#   fila_sensor_pin: MKS_THR:PA2
#   fila_exist_value: 0.476252      # NB: high = EMPTY; threshold = midpoint
#   fila_empty_value: 0.249695
#   ...                             # the remaining usual keys are accepted and kept (unused in "status")
#   stage: status                   # own: "status" (default) or "motion", see STAGES
#   dev_port2: /dev/ttyACM2         # own: second unit (optional); its slots count on as 5..8
#   second_unit_channels: local     # own: channel numbers the second unit gets on its port: local = 1..4,
#                                   #      global = 5..8 (see route(); not confirmed on a printer with two units)
#   allow_raw: False               # own: ARCO_AMS_SEND for wire experiments (P4), off by default
#   runout_watch: True              # own: runout / empty-start check during a print (watch.py, P6)
#   runout_delay: 1.5               # own: s the sensor must read empty before a runout counts
#   empty_start_delay: 90           # own: s of printing without filament ever seen -> empty start
#
# ARCO_AMS_PORT RELEASE=1 [TIMEOUT=900] hands the AMS ports to another program (an AMS firmware update): every
# port is closed and nothing in this module opens it again -- not P28, P114, a tool change or the status poll --
# until ARCO_AMS_PORT RELEASE=0 or the timeout, which brings the ports back by itself in case the other program
# dies. Refused while a print or a filament sequence runs. A release outlives a Klipper restart (RELEASE_FILE,
# in /tmp, so a reboot ends it): an update must not get the port taken from it by a restart from the web page.
import collections
import copy
import logging
import os
import time

from . import link, motion, state, watch

log = logging.getLogger('arco_ams')

STAGES = ('status', 'motion')
ADC_REPORT_TIME = 0.300
ADC_SAMPLE_TIME = 0.001
ADC_SAMPLE_COUNT = 8
RELEASE_TIMEOUT = 900.             # s a port release lasts unless ended earlier (ARCO_AMS_PORT TIMEOUT=)
RELEASE_TIMEOUT_MAX = 3600.
RESPONSIVE_ASKS = 3                 # status polls without an answer before the AMS counts as not answering
RELEASE_FILE = '/tmp/arco-ams-port.release'
# The AMS does not print while its chamber is above 45 °C -- the dryer's heat (test printer, 2026-11-19: the dryer had run
# before the print; MC at the print start got no answer, then the AMS pushed +PAUSE:f,0). +PAUSE:e is the same
# without the dryer running, +PAUSE:f with it. Waiting is the cure: arco_ams tries the work mode again until the
# AMS takes it, then the print goes on by itself.
HOT_CODES = motion.HOT_CODES      # ('e', 'f'); kept in motion.py, whose feed filter needs them too
HOT_FIRST = 60.                    # s after the pause before the first try
HOT_RETRY = 30.                    # s between tries   # wall-clock end of a release, read again after a Klipper restart
# ARCO_AMS_FEED: a macro that stops with an error never reaches its ENABLE=0, and an AMS left feeding reports
# +PAUSE:7 about a minute later and turns the slot red. So the feeding is watched: two looks in a row at a printer
# that is no longer busy end it.
FEED_CHECK = 5.                    # s between two looks
FEED_IDLE_LOOKS = 2
# the kit macro (unbound_macro.cfg) in which _UNBOUND_IDLE_TIMEOUT keeps the nozzle target it switched off in a pause
PAUSE_NOZZLE_MACRO = '_UNBOUND_PAUSE_NOZZLE'
PARK_CLEAR = 5.                    # mm above the highest point of the print the head travels at in a pause
Z_SAMPLE = 1.                      # s between two looks at the height of a running print (_z_tick)
RETURN_XY_SPEED = 4000             # mm/min back over the part on RESUME, the speed _UNBOUND_PARK leaves at
RETURN_Z_SPEED = 1000              # mm/min up to the travel height, the speed of _UNBOUND_LIFT
REHEAT_BAND = 5.                   # K below a set nozzle target that RESUME waits for (M109) before going on
MAP_STALE = 120.                   # s an ARCO_AMS_MAP waits for its print to start before it is dropped (_z_tick)
RESTORE_STEP = 0.5                 # s between two looks at the toolhead sensor after the start (_restore_tick)
RESTORE_LOOKS = 60                 # looks before giving up (30 s)
# (2026-12-14) s the toolhead must read empty while no AMS is usable before the slot on record ends (_forget_lost_slot);
# looked at once a second by _z_tick: a reading that flickers back to "filament" starts it again. Longer than two
# status polls: an AMS whose first answers after a Klipper start are lost must not count as gone
HEAD_EMPTY_FORGET = 12.
# (2026-12-30) A print that needs next to no filament -- the thin tip of a part, slowed down for its layer time -- was
# stopped by the AMS: its buffer stays full for 60 s and it reports +PAUSE:7, meant for a clog. Test printer,
# 2026-12-29: stopped at 3.7 mm a minute and again a minute after RESUME, while 4.1 to 6.7 mm a minute ran through. So
# code 7 is held against what the print asked for in the last minute: up to SLOW_DRAW mm is a slow print, which goes
# on (_slow_draw); more is a clog, which pauses as before.
SLOW_WINDOW = 60.                  # s looked back
SLOW_SPAN = 45.                    # s of undisturbed printing at least, or nothing can be said about the draw
SLOW_DRAW = 8.                     # mm in that window
# mm the print may draw afterwards until the AMS has shown that it feeds again; less than the about 10 mm of slack an
# unfed extruder has (Motion.extrude_fed). Without that sign the print is paused as before.
SLOW_SLACK = 8.
# back to the state the AMS was in before it stopped, by work mode (MC / MA); not answered. From the printer maker's
# published Klipper plugin (github.com/phrozen3d/klipper, AGPL-3.0), which sends it after a code 7 it ignores.
SLOW_TOKENS = {1: 'AT+MCRS=F', 2: 'AT+MARS=F'}

# The "status" stage puts exactly two tokens on the wire: AT+SB=0 when a port opens, SD for P114.
# ARCO_AMS_SEND is the only other way out, and it is off unless allow_raw is set.

# The established command names, so existing files keep working. Stage "status": all refuse.
# Stage "motion": the ones in MOTION_HANDLED run, the rest (meaning not known yet) still refuse.
MOTION_COMMANDS = ['P0', 'P1', 'P2', 'P3', 'P8', 'P10', 'P11', 'P12', 'P25', 'P30', 'P50', 'P100', 'P200',
                   'P500'] + ['T%d' % i for i in range(16)]
MOTION_HANDLED = ['P0', 'P1', 'P2', 'P10', 'P11'] + ['T%d' % i for i in range(16)]
# Host-side hooks existing configs call. With no filament moving there is nothing for them to do.
# (PRINT_END is NOT registered: the macro file printer_gcode_macro.cfg defines it as a macro, a second
# registration would stop Klipper at start-up -- checked on the printer 2026-11-06.)
HOOK_COMMANDS = ['PRZ_PAUSE', 'PRZ_RESUME', 'PRZ_CANCEL', 'PRZ_RESTORE', 'PRZ_IDLE', 'PRZ_PRINT_START',
                 'HOMING_OVERRIDE_END']
ADC_QUERY_NAME = 'prz_adc'   # the established name, so QUERY_ADC and the kit's arco_fila_status keep working
# Config keys we accept so an existing section can be copied over unchanged (float keys / int keys).
VENDOR_FLOAT_KEYS = ('fila_cut_x_pos', 'fila_cut_y_pos', 'wait_max_velocity', 'wait_line_width', 'wait_timeout')
VENDOR_INT_KEYS = ('fila_cut_x_pos_up', 'switch_fila_zup_by_gcode')


def _wraps(func, obj, name, depth=6):
    """func is obj.<name>, or a wrapper around it: Klipper keeps an extended command (RESUME) as
    `lambda params: origfunc(...)`, and a macro's rename_existing wraps that once more. The bound method sits in the
    closure cells (found on the test printer, 2026-11-25: matching the bare method alone missed it)."""
    if func is None or depth < 0:
        return False
    if getattr(func, '__self__', None) is obj and getattr(func, '__name__', '') == name:
        return True
    for cell in getattr(func, '__closure__', None) or ():
        try:
            inner = cell.cell_contents
        except ValueError:                           # an empty cell
            continue
        if callable(inner) and _wraps(inner, obj, name, depth - 1):
            return True
    return False


class ArcoAms(object):
    def __init__(self, config, link_factory=link.SerialLink):
        self.printer = config.get_printer()
        self.reactor = self.printer.get_reactor()
        self.gcode = self.printer.lookup_object('gcode')
        # Without a `stage` line the AMS is only read. That is the careful default, but nothing said so: a
        # printer.cfg that lost the line (or never had it) showed slots and versions and simply did not load.
        # _handle_ready says it once per start.
        self.stage_given = config.get('stage', None) is not None
        self.stage = config.getchoice('stage', {s: s for s in STAGES}, 'status')
        self.auto_connect = config.getboolean('auto_connect', False)
        self.status_timeout = config.getfloat('status_timeout', 0.5, minval=0.05, maxval=5.)
        # At idle the AMS sends nothing unprompted. Nothing asks with P114 by itself;
        # without a poll the slots stayed unknown and the AMS showed "not answering" (2026-11-09). So the
        # module asks itself: one SD (2 bytes, answer ~110 ms) every status_interval s; 0 = never
        self.status_interval = config.getfloat('status_interval', 5., minval=0., maxval=600.)
        self._poll_timer = None
        self.released_until = None        # reactor time a port release ends (ARCO_AMS_PORT); None: not released
        self._release_timer = None
        self.allow_raw = config.getboolean('allow_raw', False)
        self.vendor = {}
        for key in VENDOR_FLOAT_KEYS:
            self.vendor[key] = config.getfloat(key, None)
        for key in VENDOR_INT_KEYS:
            self.vendor[key] = config.getint(key, None)

        ports = [config.get('dev_port', '/dev/ttyACM1')]
        port2 = config.get('dev_port2', None)
        if port2:
            ports.append(port2)
        self.units = [state.UnitState(i) for i in range(len(ports))]
        # Slots count through all units on the host side (P1 T<n>, T<tool>, ARCO_AMS_MAP, save_variables): unit 1
        # holds slots 1..4, unit 2 slots 5..8. What number unit 2 expects on ITS port for its first slot has not
        # been seen on a printer: 'local' sends 1..4 (the numbering its frames are read with, bit 0 = its first slot,
        # state.UnitState.slots), 'global' sends 5..8. route() is the one place that decides.
        self.second_unit_channels = config.getchoice('second_unit_channels',
                                                     {'local': 'local', 'global': 'global'}, 'local')
        self.ams_pause = None             # (code, slot) of the last +PAUSE an AMS unit pushed; slot as in route()
        # every +PAUSE pushed, numbered: the look after a sequence takes only those that came after its start
        self.pause_seq = 0
        self.pauses = collections.deque(maxlen=64)   # (number, code, slot)
        # the highest Z this print job has put material at (gcode_move's position, as in printer.gcode_move.position):
        # a pause parks above it and RESUME comes back above it. 0 outside a job.
        self.print_max_z = 0.
        self._z_fil = None
        self._drawn = collections.deque()    # (time, filament_used) of undisturbed printing, SLOW_WINDOW s (_draw_tick)
        # after a +PAUSE:7 of a slow print: {'unit', 'slot', 'time', 'used', 'low'} until the AMS feeds again (_slow_draw)
        self.slow = None
        # slot -> slot, for the running job only: after an auto-refill, what pointed at the slot that ran empty
        # points at the slot that took over (_note_refill). The slicer's next T<n> would otherwise change back to
        # the empty slot, fail and pause the print. Empty outside a job.
        self.refilled = {}
        # (old, new) of an auto-refill whose change failed and is owed (motion.pending_change, 2026-11-30): when
        # RESUME completes it, slot `new` took over from `old` all the same (_change_again records it). Any other
        # change (_motion) settles the owed one by hand and drops this. None: no refill owed.
        self.refill_owed = None
        self.hot = None                  # +PAUSE:e / +PAUSE:f in a print: the AMS waits to cool below 45 °C
        self.hot_since = 0.
        self.fail_seq, self.fail = 0, ('', 0, '', '')    # the last failure of a sequence (_failed)
        self.mode_pending = None          # the work-mode token (MC / MA) the AMS did not take at the print start
        self.links = [link_factory(self.reactor, p, unit=i, on_report=self._on_report, on_state=self._on_link)
                      for i, p in enumerate(ports)]
        # (2027-01-01) The AMS was looked for on dev_port only. Another USB device with a serial port moves it to the
        # next ttyACM number, and the printer had no AMS. Not with a second unit: both carry the same name, and which
        # one is unit 1 would be a guess. Not for a dev_port that names one device (/dev/serial/by-id/...).
        if len(ports) == 1 and ports[0].startswith('/dev/ttyACM'):
            self.links[0].find = link.find_ams

        # toolhead filament sensor (optional)
        self.sensor = None
        self.sensor_time = 0.            # reactor time of the last ADC sample
        self.mcu_adc = None
        pin = config.get('fila_sensor_pin', None)
        exist = config.getfloat('fila_exist_value', 0.476252, minval=0., maxval=1.)
        empty = config.getfloat('fila_empty_value', 0.249695, minval=0., maxval=1.)
        if empty >= exist:
            raise config.error('arco_ams: fila_empty_value must be below fila_exist_value')
        self.sensor = state.FilamentSensor(exist, empty)
        if pin:
            ppins = self.printer.lookup_object('pins')
            self.mcu_adc = ppins.setup_pin('adc', pin)
            setup_adc(self.mcu_adc, self._on_adc)
            query_adc = self.printer.load_object(config, 'query_adc')
            query_adc.register_adc(ADC_QUERY_NAME, self.mcu_adc)

        self.hot_timer = self.reactor.register_timer(self._hot_tick)
        self.feed_timer = self.reactor.register_timer(self._feed_tick)
        self.feed_idle = 0                # looks in a row at an idle printer while feeding for a macro
        self.printer.register_event_handler('klippy:ready', self._handle_ready)
        self.printer.register_event_handler('klippy:disconnect', self._handle_disconnect)
        self.printer.register_event_handler('klippy:shutdown', self._handle_disconnect)

        # built in every stage so its options are always read (Klipper rejects options nobody reads)
        self.motion = motion.Motion(self, config)
        self.watch = watch.FilamentWatch(self, config)
        self.tool_map = {}                     # tool -> channel (1-based) set by ARCO_AMS_MAP; empty: Tn -> n + 1
        self._map_time = 0.                    # reactor time of the last ARCO_AMS_MAP (_z_tick: the job's end)
        self._job_seen = None                  # reactor time _z_tick last saw a job (printing / paused); None: none
        self._mode_idle = False                # the work mode on record came from a P0 outside a job (_z_tick)
        self._head_empty_since = None          # _forget_lost_slot: since when the head reads empty without an AMS
        self._opened = set()                   # units (0-based) whose port has been open since Klipper started
        self._reopen_pause = False             # a PAUSE for a unit back during the print is on its way (_on_link)

        g = self.gcode
        g.register_command('P28', self.cmd_P28, desc='AMS: open the serial link (arco_ams)')
        g.register_command('P29', self.cmd_P29, desc='AMS: close the serial link (arco_ams)')
        g.register_command('P114', self.cmd_P114, desc='AMS: print the unit status line (arco_ams)')
        g.register_command('PRZ_ADC', self.cmd_PRZ_ADC, desc='Toolhead filament sensor state (arco_ams)')
        g.register_command('ARCO_AMS_STATUS', self.cmd_ARCO_AMS_STATUS, desc='arco_ams diagnostics')
        g.register_command('ARCO_AMS_PORT', self.cmd_ARCO_AMS_PORT,
                           desc='arco_ams: RELEASE=1 [TIMEOUT=s] hands the AMS ports to an update, RELEASE=0 '
                                'takes them back')
        g.register_command('ARCO_AMS_SEND', self.cmd_ARCO_AMS_SEND,
                           desc='arco_ams: put one token on the wire (needs allow_raw)')
        g.register_command('ARCO_AMS_PREPARE', self.cmd_ARCO_AMS_PREPARE,
                           desc='arco_ams: flush length and temperature for the next tool change (FLUSH= TEMP=)')
        g.register_command('ARCO_AMS_POSITIONS', self.cmd_ARCO_AMS_POSITIONS,
                           desc='arco_ams: cutter, chute and wiper positions and where they come from')
        g.register_command('ARCO_AMS_SET_CUT', self.cmd_ARCO_AMS_SET_CUT,
                           desc='arco_ams: store the cutter lever X (X=, default: the head\'s X now)')
        g.register_command('ARCO_AMS_SET_PURGE', self.cmd_ARCO_AMS_SET_PURGE,
                           desc='arco_ams: store the chute position (X= Y=, default: the head now)')
        g.register_command('ARCO_AMS_REFILL', self.cmd_ARCO_AMS_REFILL,
                           desc='arco_ams: auto-refill for single-colour prints (ENABLE=0|1, kept in save_variables)')
        g.register_command('ARCO_AMS_MAP', self.cmd_ARCO_AMS_MAP,
                           desc='arco_ams: tool -> slot for the next print (T0=2 T1=1 ..., RESET=1: Tn -> slot n+1)')
        g.register_command('_UNBOUND_AMS_COOL_CHECK', self.cmd_cool_check,
                           desc='arco_ams: (internal) try the work mode again while the AMS is too warm to print')
        g.register_command('ARCO_AMS_GOTO', self.cmd_ARCO_AMS_GOTO,
                           desc='arco_ams: move to WHAT=cut|purge|wipe to check or fine-tune a position')
        g.register_command('ARCO_AMS_EXTRUDE', self.cmd_ARCO_AMS_EXTRUDE,
                           desc='arco_ams: extrude E=<mm> [F=<mm/min>] at the head while the AMS feeds the loaded slot')
        g.register_command('ARCO_AMS_PARK', self.cmd_ARCO_AMS_PARK,
                           desc='arco_ams: [S=<C>] [PUSH=<mm>] cut, pull the loaded slot back into the AMS buffer '
                                'only, push the cut piece into the chute (the first half of a colour change)')
        g.register_command('ARCO_AMS_PURGE', self.cmd_ARCO_AMS_PURGE,
                           desc='arco_ams: inside ARCO_AMS_FEED, LENGTH=<mm> [TEMP=<C>] to the chute, heat, purge, wipe')
        g.register_command('ARCO_AMS_SET_LOADED', self.cmd_ARCO_AMS_SET_LOADED,
                           desc='arco_ams: SLOT=<n> names the slot whose filament is in the toolhead (0 = none); '
                                'moves nothing')
        g.register_command('ARCO_AMS_FEED', self.cmd_ARCO_AMS_FEED,
                           desc='arco_ams: ENABLE=1 the AMS feeds the loaded slot while a macro prints outside a '
                                'print job, ENABLE=0 ends it (PRIMED=1: the first filament has been drawn)')
        for name in MOTION_COMMANDS:
            if self.stage == 'motion' and name in MOTION_HANDLED:
                g.register_command(name, self._motion_handler(name))
            else:
                g.register_command(name, self._refuse(name))
        g.register_command('_ARCO_AMS_REFILL',
                           self.cmd_refill_slot if self.stage == 'motion' else self._refuse('_ARCO_AMS_REFILL'),
                           desc='arco_ams: (internal) the auto-refill\'s change to SLOT=<n>, past ARCO_AMS_MAP')
        for name in HOOK_COMMANDS:
            g.register_command(name, self._hook(name))

    # -- events ------------------------------------------------------------------------------------------------
    def _handle_ready(self):
        if not self.stage_given and self.stage == 'status':
            log.warning('arco_ams: no stage in [arco_ams] - reading the AMS only (stage: status)')
            self.gcode.respond_info("arco_ams: [arco_ams] has no 'stage' line, so the AMS is only read: it shows "
                                    "its slots but does not load or change filament. To let it work, set "
                                    "'stage: motion' in [arco_ams] of printer.cfg (menu: unbound, then a) and "
                                    "restart Klipper.")
        self.motion.restore_loaded()
        if self.motion.restore_pending and self.mcu_adc is not None:
            # (2026-12-01) the sensor has no reading yet at ready: look again until it has one
            self._restore_left = RESTORE_LOOKS
            self.reactor.register_timer(self._restore_tick, self.reactor.monotonic() + RESTORE_STEP)
        # in every stage: the nozzle heats back on RESUME after a long pause on any printer with [pause_resume];
        # the refeed inside the hook stays a "motion" thing
        self._hook_resume()
        self.reactor.register_timer(self._z_tick, self.reactor.monotonic() + Z_SAMPLE)
        saved = self.motion.saved().get('arco_ams_refill')
        if saved is not None:
            self.watch.refill = bool(int(saved))
        self.watch.start()
        left = self._release_left_on_disk()
        if left > 0. and not self.released:
            self.release_ports(left)
            log.info('arco_ams: port release taken over from before the restart (%.0f s left)', left)
        elif left <= 0.:
            self._release_to_disk(None)            # an old, expired release
        if self.auto_connect and not self.released:
            for ln in self.links:
                ln.enable()
        if self.status_interval > 0.:
            if self._poll_timer is None:
                self._poll_timer = self.reactor.register_timer(self._poll)
            self.reactor.update_timer(self._poll_timer, self.reactor.monotonic() + 1.)

    def _restore_tick(self, eventtime):
        """restore_loaded's look at the sensor once it has a reading (motion.restore_check); gives up after
        RESTORE_LOOKS tries -- a sensor that never reads leaves "nothing loaded", as before (2026-12-01)"""
        self._restore_left -= 1
        try:
            waiting = self.motion.restore_check()
        except Exception:                # noqa: BLE001 -- a timer must never raise into the reactor
            log.exception('arco_ams: the loaded slot at the start')
            waiting = False
        if waiting and self._restore_left > 0:
            return eventtime + RESTORE_STEP
        return self.reactor.NEVER

    # -- RESUME with an empty toolhead (field report, 2026-11-25) ------------------------------------------
    # A spool ran out at the AMS (or the filament broke), the filament watch paused the print, the owner put a new
    # spool into the slot -- and RESUME printed on with nothing in the head: under the AMS nothing fed it. The fix
    # sits in front of Klipper's own resume (pause_resume's RESUME, renamed by the RESUME macros to
    # BASE_RESUMEPRINT), not in a macro: every RESUME ends there (display, Mainsail, the M600 stages), and the
    # driver reaches printers whose AddOn.cfg an update never rewrites. Only in the AMS work modes (1, 2) and only
    # when the toolhead sensor reads empty; then the loaded slot feeds again (motion.refeed) and the print resumes.
    def _hook_resume(self):
        pr = self.printer.lookup_object('pause_resume', None)
        if pr is None or getattr(self, '_resume_hooked', False):
            return
        handlers = dict(getattr(self.gcode, 'base_gcode_handlers', {}))
        handlers.update(getattr(self.gcode, 'ready_gcode_handlers', {}))
        name = next((n for n, f in handlers.items() if _wraps(f, pr, 'cmd_RESUME')), None)
        if name is None:
            log.warning('arco_ams: Klipper\'s RESUME not found - no reheat and no refeed on resume')
            return
        old = self.gcode.register_command(name, None)

        def resume(gcmd):
            if self.stage == 'motion' and self._empty_without_feed(pr):
                raise gcmd.error('arco_ams: RESUME: the toolhead is empty and %s - connect the AMS, or load '
                                 'filament by hand (filament page), then resume'
                                 % ('the AMS port is released for an update' if self.released
                                    else 'the AMS is not connected'))
            reheated = self._reheat_for_resume(pr, gcmd)   # first: the refeed and the print both need a hot nozzle
            refed = primed = False
            if self.stage == 'motion' and self.motion.pending_change is not None:
                refed = self._change_again(pr, gcmd)      # before the refeed: the change decides what is in the head
            if self.stage == 'motion' and self._refeed_due(pr):
                m = self.motion
                if m.busy:
                    raise gcmd.error('arco_ams: RESUME refused - an AMS sequence is still running')
                m.busy = True
                since = self.pause_seq
                try:
                    m.refeed('MA' if self.watch.mode == 2 else 'MC')
                except motion.MotionError as e:
                    self._failed('RESUME', e.key, e.slot, e.code)
                    raise gcmd.error('arco_ams: RESUME: %s' % e)
                finally:
                    m.busy = False
                hits = self.pauses_since(since, m.loaded)
                if hits:
                    # pushed while the refeed purged (nothing looks at it after the feed): the AMS has stopped,
                    # so the print stays paused instead of going on without feed. One about another slot is not
                    # this slot's problem (motion.pause_concerns, the filter of the feed itself).
                    raise gcmd.error('arco_ams: RESUME: the AMS reported +PAUSE:%s during the refeed - '
                                     'still paused' % (hits[-1][0],))
                refed = True
                self.motion.work_mode_due = False        # the refeed has put the AMS into its work mode itself
            if self.stage == 'motion' and self.motion.work_mode_due:
                refed = self._work_mode_again(gcmd) or refed     # it purges at the chute itself
            if reheated and not refed and self.stage == 'motion':
                primed = self._prime_after_reheat(gcmd)
            self._return_above(pr)
            if primed:
                self.motion.unretract()
            # (2026-12-14) the filament watch may trip again: it reset only once it saw filament, so a print resumed
            # with an empty head (a runout, RESUME without loading) ran to its end printing nothing. Here, after the
            # refeed and every purge: those ran with the print paused, where the watch does not look.
            self.watch.resumed()
            old(gcmd)
            self.motion.pause_temp = None                # used up: a later pause of this print keeps its own
        self.gcode.register_command(name, resume, desc=getattr(pr, 'cmd_RESUME_help', 'Resume the print'))
        self._resume_hooked = True

    def _change_again(self, pr, gcmd):
        """
        RESUME after a colour change of the print failed (2026-11-30). The change paused the print, and a plain
        RESUME went on printing with the slot that was in the head before -- the wrong material, the change was never
        tried again. So the change is owed (motion.pending_change) until it has run: RESUME runs it first, and while
        it fails the print stays paused with the reason. True when it ran (it purged at the chute). A slot that is in
        the head already (loaded by hand in the pause, or the change failed after its feed) is not changed to again;
        the AMS gets that slot fed with a short purge instead (_work_mode_again), which also closes a feed phase the
        failed change left open. The way out without the slot: a slot loaded or changed by hand in the pause (console
        T<n> or the display's AMS page) settles it.
        """
        m = self.motion
        if not pr.get_status(self.reactor.monotonic()).get('is_paused'):
            return False
        slot = m.pending_change[0]
        owed, self.refill_owed = self.refill_owed, None
        if owed is not None and owed[1] != slot:
            owed = None                             # not this change's refill
        if m.loaded == slot and self.sensor.present:
            m.pending_change = None
            m.work_mode_due = True
            if owed is not None:
                self._note_refill(*owed)            # the refill's slot is in the head: it took over
            return False
        if m.busy:
            raise gcmd.error('arco_ams: RESUME refused - an AMS sequence is still running')
        token = {1: 'MC', 2: 'MA'}.get(self.watch.mode) if m.work_mode_due else None
        self.gcode.respond_info('arco_ams: the change to slot %d failed before the pause - it runs again before the '
                                'print resumes' % slot)
        m.busy = True
        since = self.pause_seq
        try:
            m.change_again(token)
        except motion.MotionError as e:
            self.refill_owed = owed                 # still owed: the next RESUME may complete it
            self._failed('RESUME', e.key, e.slot if e.slot is not None else slot, e.code)
            raise gcmd.error('arco_ams: RESUME: the change to slot %d failed again (%s) - still paused. %s'
                             % (slot, e, self._again_advice(e.key, str(e), slot)))
        except gcmd.error as e:
            self.refill_owed = owed
            self._failed('RESUME', 'gcode', slot)
            raise gcmd.error('arco_ams: RESUME: the change to slot %d failed again (%s) - still paused' % (slot, e))
        finally:
            m.busy = False
            m.failed_state = None                   # paused already: the pause keeps the position it holds
        if owed is not None and m.loaded == slot:
            # (2026-11-30) the refill's change ran only now: record the takeover as cmd_refill_slot does after a
            # change that ran at once, or the job's next T<n> of the empty slot changed back to it and paused
            self._note_refill(*owed)
        if token is not None:
            m.work_mode_due = False                 # the change has fed the slot in the job's work mode
        hits = self.pauses_since(since, slot)
        if hits:
            raise gcmd.error('arco_ams: RESUME: the AMS reported +PAUSE:%s during the change - still paused'
                             % (hits[-1][0],))
        return True

    @staticmethod
    def _again_advice(key, reason, slot):
        """
        What to do after the owed change failed again on RESUME, by MotionError.key (2026-12-14). It always said "put
        filament into slot N", also for a cut that failed (the cutter) or a silent AMS (cable, power), and named T<n>,
        a console command an owner at the display does not have. Every variant ends with the way out without that
        slot in words of both surfaces -- except where loading another slot is refused for the same reason
        (2026-12-14): the port released for an update (guard), an unknown slot in the head (known_head), axes that
        lost their home (a Z home is refused while paused). The released port also said "check the AMS cable".
        """
        tail = ', or load another slot first (AMS page on the display, or T<n>)'
        if key == 'port' and 'released' in reason:
            return 'Wait until the AMS update has finished, then resume'
        if key == 'unknown_slot':
            return 'Then resume'                    # the reason says what to do (unload it, or ARCO_AMS_SET_LOADED)
        if key == 'not_homed':
            return ('A Z home is refused while paused: cancel the print (G28 X Y and resume if only X or Y lost its '
                    'home)')
        if key == 'cut':
            what = 'Check the cutter, then resume'
        elif key in ('no_answer', 'port'):
            what = 'Check the AMS cable and that the AMS is switched on, then resume'
        elif key == 'no_feed' and 'still be in the tube' in reason:
            what = 'Pull the old filament out of the tube to the head, then resume'
        elif key in ('no_feed', 'slot_empty'):
            what = 'Put filament into slot %d and resume' % slot
        elif key == 'cold':
            what = 'Heat the nozzle, then resume'
        elif ' - ' in reason:
            what = 'Then resume'                    # the reason says what to do ("... - home first (G28)")
        else:
            what = 'Remove the cause and resume'
        return what + tail

    # -- RESUME after a long pause: the nozzle heats back first ------------------------------------------------
    # A print paused for an hour has its nozzle switched off by the kit's _UNBOUND_IDLE_TIMEOUT (filament standing
    # hot for hours chars and clogs the nozzle); bed and motors stay on. That macro keeps the target it switched
    # off in _UNBOUND_PAUSE_NOZZLE (variable target). Klipper's resume does not heat, so it would move back and
    # extrude cold. Here, in front of it: paused and the nozzle target below MIN_EXTRUDE_TEMP -> M109 to the kept
    # target (else to the one the filament watch noted at its pause, motion.pause_temp), and only then the refeed and
    # the resume. Nothing kept: the resume goes on as before, without heating -- a guessed temperature could be the
    # wrong material's, and a pause before the file ever heated (the manual multi-colour start: UNBOUND_PRINT_START
    # MULTI=1 ends with PAUSE) must resume into the file's own heating. A target of MIN_EXTRUDE_TEMP or more that is
    # set (by hand, or by a macro in front of this) is waited for with M109 when the nozzle is more than REHEAT_BAND K
    # below it, or below MIN_EXTRUDE_TEMP: a nozzle still on its way from 190 to 240 C must not print at 190.
    def _work_mode_again(self, gcmd):
        """
        RESUME after a load or unload by hand in the pause left the AMS at rest (Motion.end_manual). The work mode
        alone does not make it feed again -- it wants T<n> for the slot, inside a feed phase that draws something
        (Motion.start_prime has the measurements). So this is the refeed with a short purge: the work mode of the
        job, T<n> (the head holds the filament, it returns at once), EBLOCKCHECK, resume_purge mm at the chute (at
        least FEED_PHASE_MIN), the wipe, EBLOCKEND. True when it ran. A silent AMS keeps the print paused.
        Also after the AMS itself paused the print (+PAUSE, 2026-12-03): a +PAUSE pushed during this purge -- the spool
        still does not unwind -- keeps the print paused, and the next RESUME tries again.
        """
        m = self.motion
        token = {1: 'MC', 2: 'MA'}.get(self.watch.mode)
        if token is None or not m.loaded:                # a job without the AMS, or nothing known to feed
            m.work_mode_due = False
            return False
        if m.busy:
            raise gcmd.error('arco_ams: RESUME refused - an AMS sequence is still running')
        m.busy = True
        since = self.pause_seq
        try:
            m.refeed(token, length=max(m.resume_purge, motion.FEED_PHASE_MIN))
        except motion.MotionError as e:
            self._failed('RESUME', e.key, e.slot, e.code)
            raise gcmd.error('arco_ams: RESUME: %s - still paused' % e)
        finally:
            m.busy = False
        hits = self.pauses_since(since, m.loaded)
        if hits:
            self._failed('RESUME', 'ams_pause', m.loaded, hits[-1][0])
            raise gcmd.error('arco_ams: RESUME: the AMS reported +PAUSE:%s while slot %d was fed again - still '
                             'paused. Check that the spool in slot %d unwinds freely, then resume'
                             % (hits[-1][0], m.loaded, m.loaded))
        m.work_mode_due = False
        return True

    def _prime_after_reheat(self, gcmd):
        """the short purge and wipe after a reheat (Motion.resume_prime). A purge that cannot be set up -- no chute
        position, another AMS sequence running -- is said and skipped: the print resumes as it did before."""
        m = self.motion
        if m.busy:
            return False
        m.busy = True
        try:
            return bool(m.resume_prime())
        except motion.MotionError as e:
            self.gcode.respond_info('arco_ams: no purge before resuming (%s)' % e)
            return False
        finally:
            m.busy = False

    def _reheat_for_resume(self, pr, gcmd):
        """True when the nozzle was waited for (M109): it stood cold or cooler, so it has oozed on the way back"""
        if not pr.get_status(self.reactor.monotonic()).get('is_paused'):
            return False
        m = self.motion
        kept = float(m.status('gcode_macro ' + PAUSE_NOZZLE_MACRO).get('target') or 0.)
        ex = m.status('extruder')
        target = float(ex.get('target') or 0.)
        temp = ex.get('temperature')
        floor = m.hot_floor()           # (2026-12-14) the configured min_extrude_temp when it is above 170
        if target >= floor:
            if temp is not None and temp < max(floor, target - REHEAT_BAND):
                self.gcode.respond_info('arco_ams: waiting for the nozzle to reach %d C before resuming' % target)
                m.run('M109 S%d' % round(target))
                reheated = True
            else:
                reheated = False
            if kept > 0.:
                self._forget_pause_nozzle()              # heated by hand: the kept value is stale now
            return reheated
        want = next((t for t in (kept, m.pause_temp or 0.) if t >= floor), None)
        if want is None:
            self.gcode.respond_info('arco_ams: the nozzle is off and no temperature was kept for this pause - '
                                    'resuming without heating')
            if kept > 0.:
                self._forget_pause_nozzle()
            return False
        self.gcode.respond_info('arco_ams: heating the nozzle back to %d C before resuming' % round(want))
        m.run('M109 S%d' % round(want))
        if kept > 0.:
            self._forget_pause_nozzle()
        return True

    # -- a pause above the highest part ----------------------------------------------------------------------
    # Printing object by object, objects that are finished stand higher than the layer being printed. A pause that
    # lifts 5 mm and travels to the waiting point can run the nozzle into one of them, and so can the straight
    # line Klipper's resume takes back down to the part. So the height the print has reached is kept here:
    # _UNBOUND_PARK lifts above it before it travels (printer.arco_ams.print_max_z), and RESUME first goes back
    # over the paused position at that height and only then lets Klipper lower the nozzle. Printing layer by
    # layer the highest point is the current layer, and both are what they were: 5 mm.
    def _z_tick(self, eventtime):
        """once a second: the highest Z of this job. Only while material is laid (the filament count of
        print_stats moved): a head that starts the job high up, parks or hops does not count. Paused: kept as it
        is (the head stands lifted then). No job: 0."""
        try:
            st = self.motion.status('print_stats')
            state = st.get('state')
            if self._mode_idle and self._job_seen is None:
                # (2026-12-14) a work mode set outside a job (P0 at idle) is dropped at the next look -- at idle, or
                # at the first look at a job whose own P0 has not come yet (that P0 clears _mode_idle). It used to
                # stay: the next print from a profile without the kit's start G-code ran in that mode, and in mode 2
                # each of its T<n> printed with the loaded slot.
                self.watch.mode = 0
                self._mode_idle = False
            if state == 'printing':
                used = float(st.get('filament_used') or 0.)
                if self.motion.busy:
                    # An AMS sequence runs (2026-11-27): what it pushes out is purged at the chute, with the head
                    # lifted -- no layer. Counted, it raised this height with every colour change (each change
                    # then lifted higher than the one before) and made a print start at "3 mm" after its purge.
                    # The count is kept current, so the first look afterwards sees only what the print laid.
                    pass
                elif self._z_fil is not None and used > self._z_fil:
                    pos = self.motion.status('gcode_move').get('position')
                    if pos is not None and float(pos[2]) > self.print_max_z:
                        self.print_max_z = float(pos[2])
                self._z_fil = used
                self._draw_tick(eventtime, used)
            elif state == 'paused':
                # what is pushed out in a pause (a load by hand, the refeed's purge) is no layer: keep the count
                # current, or the first look after RESUME took the lifted head for the height of the print
                self._z_fil = float(st.get('filament_used') or 0.)
            if state != 'printing':
                self._drawn.clear()
                if self.slow is not None and state == 'paused':
                    self.motion.work_mode_due = True     # paused before the AMS showed that it feeds: RESUME sees to it
                self.slow = None
            if state in ('printing', 'paused'):
                self._job_seen = eventtime
            else:
                if self._job_seen is not None:
                    # (2026-12-14) the end of a job, once: the flush and temperature a change was prepared with are
                    # the job's. A change that never took them (refused at the end of the job, the slot already in
                    # the head, failed and then cancelled) left them for the next print's first change.
                    self.motion.next_flush = self.motion.next_temp = None
                    # (2026-12-14) and the work mode was the job's: the filament watch resets it only when its own
                    # timer runs (runout_watch on, a sensor pin), so without it mode 2 stayed for good and every
                    # later T<n> of a file without P0 printed with the loaded slot
                    self.watch.mode = 0
                if self._job_seen is not None and self._map_time <= self._job_seen:
                    # (2026-12-14) the end of a job, once (this branch runs every second while nothing prints): the
                    # tool map was the job's. Only the display reset it, at the ends it saw; a print started from the
                    # web page after a multi-colour job whose end it missed changed to the old map's slots. The
                    # display sends the map BEFORE it starts the print, so a map that came after the last look at the
                    # running job (the next job's, sent between its end and this look) stays.
                    self.tool_map = {}
                elif (self.tool_map and eventtime - self._map_time > MAP_STALE
                      and not self._start_question()):
                    # (2026-12-14) a map no job has used: the display sends it right before printer.print.start,
                    # and a start that never happened (refused, a timeout, the connection lost) left it for the
                    # next print started from the web page, which then changed to this map's slots. A start that
                    # went through is a job within seconds; the display resets the map itself after a refusal.
                    self.tool_map = {}
                    self.gcode.respond_info('arco_ams: the tool map sent %d s ago was not used by a print - dropped '
                                            '(Tn -> slot n+1)' % (eventtime - self._map_time))
                self._job_seen = None
                self.print_max_z, self._z_fil = 0., None
                self.refilled = {}                   # the job is over: the tools point where they did
                self.motion.start_primed = False     # the next job gets its purge before the start again
                self.motion.work_mode_due = False    # the job is over: P2 A7 has sent the AMS to rest for good
                self.motion.pending_change = None    # ... and a change it still owed is owed to nobody
                self.refill_owed = None              # ... nor the takeover of a refill among them
        except Exception:                # noqa: BLE001 -- a timer must never raise into the reactor
            log.exception('arco_ams: reading the print height')
        try:
            self._forget_lost_slot(eventtime)
        except Exception:                # noqa: BLE001
            log.exception('arco_ams: the slot on record without an AMS')
        return eventtime + Z_SAMPLE

    def _draw_tick(self, eventtime, used):
        """once a second in a running print: note the filament it has used, and look after a slow print that went on
        past a +PAUSE:7 (_slow_draw)"""
        if self.motion.busy:                             # a change or a purge: no printing, and the AMS feeds anew
            self._drawn.clear()
            self.slow = None
            return
        self._drawn.append((eventtime, used))
        while len(self._drawn) > 1 and eventtime - self._drawn[1][0] >= SLOW_WINDOW:
            self._drawn.popleft()
        slow = self.slow
        if slow is None:
            return
        if used - slow['used'] > SLOW_SLACK:
            self.slow = None
            log.warning('arco_ams: %.1f mm drawn since the +PAUSE:7 and no sign that the AMS feeds - pausing',
                        used - slow['used'])
            self.gcode.respond_raw('+PAUSE:7,-1,%s' % slow['slot'])
            self._ams_stopped(7, slow['slot'])
        elif eventtime - slow['time'] > 0.5:             # not on the heels of the token: neither has a terminator
            self.links[slow['unit']].send('SD')          # a fresh frame every second: does it feed (_slow_frame)?

    def _slow_draw(self, unit, code, slot):
        """
        (2026-12-30) A +PAUSE:7 ("buffer full for 60 s") in a print that has asked for hardly any filament in that time
        is no clog. True: handled here, the print goes on -- the AMS gets one token that takes it back to feeding,
        without G-code, so the print does not wait. Until a frame shows that it feeds again the print may use
        SLOW_SLACK mm (_draw_tick). While the print stays that slow the AMS reports again every minute, and each time
        this runs again. False: not such a case, the caller pauses as before.
        """
        m = self.motion
        token = SLOW_TOKENS.get(self.watch.mode)
        if (str(code) != '7' or token is None or self.stage != 'motion' or m.busy or not m.running()
                or m.slot is None or not motion.pause_concerns((code, slot), m.slot)
                or m.unit_of(m.slot) != unit or self.sensor.present is not True or len(self._drawn) < 2):
            return False
        (start, before), (end, used) = self._drawn[0], self._drawn[-1]
        if end - start < SLOW_SPAN or used - before > SLOW_DRAW:
            return False
        if not self.links[unit].send(token):
            return False
        log.info('arco_ams: +PAUSE:7 with %.1f mm drawn in %.0f s: a slow print, not a clog - %s sent, going on',
                 used - before, end - start, token)
        self.gcode.respond_info('arco_ams: the AMS buffer stayed full because the print needs very little filament '
                                '(%.1f mm in the last minute) - printing on' % (used - before))
        self.slow = {'unit': unit, 'slot': m.slot, 'time': self.reactor.monotonic(), 'used': used, 'low': False}
        return True

    def _slow_frame(self, unit, report):
        """a status frame after _slow_draw: the AMS feeds again when its motor turns, or its buffer was no longer full
        and is full again"""
        if self.slow is None or self.slow['unit'] != unit:
            return
        state_now = (report['mc_state'], report['ma_state'], report['motor_running'], report['cache_empty'],
                     report['cache_full'])
        if state_now != self.slow.get('state'):          # only what changed, so the log shows how the AMS reacts
            self.slow['state'] = state_now
            log.info('arco_ams: after the +PAUSE:7: mc=%d ma=%d motor=%s buffer empty=%s full=%s', *state_now)
        if report['motor_running'] or (self.slow['low'] and report['cache_full']):
            log.info('arco_ams: the AMS feeds slot %s again', self.slow['slot'])
            self.slow = None
        elif not report['cache_full']:
            self.slow['low'] = True

    def _ams_usable(self, eventtime):
        """a unit's port is open and the unit answers the status poll (_responsive)"""
        return any(u.open and self._responsive(u, eventtime) for u in self.units)

    def _forget_lost_slot(self, eventtime):
        """
        (2026-12-14) The slot on record outlived everything: the AMS unplugged without unloading, the strand pulled
        out, another spool fed by hand, prints without the AMS -- back on the AMS the hand-fed strand counted as the
        old slot (a single-colour print let the AMS push that slot in behind it, a multi-colour one cut twice and
        said "check the cutter"). So while no AMS is usable, an empty toolhead (HEAD_EMPTY_FORGET s in a row, a fresh
        reading) ends the record: nothing loaded, saved. A strand fed by hand afterwards is filament of an unknown
        slot (known_head, restore_check), refused before anything moves. With a usable AMS the empty head with a slot
        on record is the spool that ran out, loaded again by the next print. Not while a sequence runs, nor in an AMS
        job (work mode 1 or 2), nor while the ports are released for an update or were never enabled (no AMS asked
        for yet: auto_connect off).
        """
        m = self.motion
        if (m.slot is None or m.busy or self.released or not any(ln.enabled for ln in self.links)
                or (self.watch.mode in (1, 2) and m.printing()) or self._ams_usable(eventtime)
                or self.sensor.present is not False or eventtime - self.sensor_time > watch.SENSOR_STALE):
            self._head_empty_since = None
            return
        if self._head_empty_since is None:
            self._head_empty_since = eventtime
        if eventtime - self._head_empty_since < HEAD_EMPTY_FORGET:
            return
        self._head_empty_since = None
        slot = m.slot
        m.forget_loaded()
        self.gcode.respond_info('arco_ams: the toolhead is empty and no AMS is connected - slot %d no longer counts '
                                'as loaded (saved). Filament fed by hand now counts as from an unknown slot' % slot)

    def _return_above(self, pr):
        """RESUME, in front of Klipper's own: up to the travel height (above the paused position and above the
        highest part, never down), then over the paused position. Klipper's resume then only lowers the nozzle.
        Nothing when the head stands over the paused position already, when the axes are not homed, or when
        there is no paused position (then Klipper's resume does what it always did)."""
        now = self.reactor.monotonic()
        if not pr.get_status(now).get('is_paused'):
            return
        gm = self.printer.lookup_object('gcode_move', None)
        saved = (getattr(gm, 'saved_states', None) or {}).get('PAUSE_STATE')
        if not saved or not self.motion.homed():
            return
        try:
            sx, sy, sz = [float(v) for v in saved['last_position'][:3]]
            cx, cy, cz = [float(v) for v in gm.last_position[:3]]
            bx, by, bz = [float(v) for v in gm.base_position[:3]]
        except (AttributeError, KeyError, TypeError, ValueError):
            return
        if abs(cx - sx) < 0.5 and abs(cy - sy) < 0.5:
            return                                   # not parked: nothing to cross
        travel = max(cz, sz + PARK_CLEAR, self.print_max_z + PARK_CLEAR)
        zmax = self.motion.status('toolhead').get('axis_maximum')
        if zmax is not None:
            travel = min(travel, float(zmax[2]) - 0.5)
        lines = ['SAVE_GCODE_STATE NAME=arco_ams_return', 'G90']
        if travel > cz + 0.01:
            lines.append('G1 Z%.3f F%d' % (travel - bz, RETURN_Z_SPEED))
        lines.append('G1 X%.3f Y%.3f F%d' % (sx - bx, sy - by, RETURN_XY_SPEED))
        lines.append('RESTORE_GCODE_STATE NAME=arco_ams_return')
        self.motion.run('\n'.join(lines))

    def _forget_pause_nozzle(self, later=False):
        """
        The nozzle target _UNBOUND_IDLE_TIMEOUT kept for a pause back to 0. later=False: inside a G-code command.
        later=True: from a timer (the filament watch at the end of a job) -- there no G-code may run directly, so it
        goes through a reactor callback, and only when something is kept at all.
        """
        macro = self.printer.lookup_object('gcode_macro ' + PAUSE_NOZZLE_MACRO, None)
        if macro is None:
            return
        script = 'SET_GCODE_VARIABLE MACRO=%s VARIABLE=target VALUE=0' % PAUSE_NOZZLE_MACRO
        if not later:
            self.motion.run(script)
        elif float(macro.get_status(self.reactor.monotonic()).get('target') or 0.):
            self._run_later(script)

    def _run_later(self, script):
        """G-code from a timer or a port event: through a reactor callback (run_script takes the G-code lock)"""
        self.reactor.register_callback(lambda e: self._run_script_safe(script))

    def _run_script_safe(self, script):
        """
        run_script inside a reactor callback. An exception that leaves a callback or a timer is "Unhandled exception
        during run" in Klipper: it shuts down, heaters and motors off, a paused print is lost. The command's own error
        is on the console already (Klipper answers every failed command with "!! ..."); here it is only kept from
        the reactor.
        """
        try:
            self.gcode.run_script(script)
        except Exception:
            log.exception('arco_ams: %s failed', script)
            self.gcode.respond_raw('!! arco_ams: %s failed (see klippy.log)' % script.replace('\n', ' / '))

    def _feed_port_open(self):
        """the port of the unit that would refeed the loaded slot is open (unit 1 for none or UNKNOWN), and not
        released for an update"""
        if self.released or not self.units:
            return False
        try:
            unit = self.route(self.motion.slot)[0] if self.motion.slot else 0     # UNKNOWN: unit 1
        except motion.MotionError:
            unit = 0                     # a slot no configured unit has: refeed() refuses it with the reason
        return self.units[unit].open

    def _refeed_due(self, pr):
        if self.watch.mode not in (1, 2) or not self._feed_port_open():
            return False
        if not pr.get_status(self.reactor.monotonic()).get('is_paused'):
            return False
        return self.sensor.present is False

    def _empty_without_feed(self, pr):
        """
        (2026-12-14) RESUME of a paused AMS job (work mode 1 or 2) whose toolhead is empty while nothing can feed it:
        the port is closed (the AMS is gone) or released. _refeed_due said no and nothing refused, so the print went
        on with an empty head -- and the filament watch, tripped since the runout, stayed quiet to the end.
        """
        if self.watch.mode not in (1, 2) or self.sensor.present is not False or self._feed_port_open():
            return False
        return bool(pr.get_status(self.reactor.monotonic()).get('is_paused'))

    def _handle_disconnect(self):
        self.watch.stop()
        if self._poll_timer is not None:
            self.reactor.update_timer(self._poll_timer, self.reactor.NEVER)
        for ln in self.links:
            ln.disable()

    def _poll(self, eventtime):
        """ask every open unit for a status frame -- not while a sequence runs: then the AMS pushes frames on its
        own and the sequence reads them"""
        if not self.motion.busy:
            for ln in self.links:
                if ln.is_open:
                    ln.send('SD')
        return eventtime + self.status_interval

    def _on_link(self, ln, is_open, reason):
        unit = self.units[ln.unit]
        if is_open:
            unit.open = True
            ln.send('AT+SB=0')                   # version query (the same as P28)
            m = self.motion
            again = ln.unit in self._opened
            self._opened.add(ln.unit)
            if again and self.stage == 'motion' and self.watch.mode in (1, 2) and m.printing():
                # (2026-12-14) the port opened again inside an AMS job: the unit lost power or its cable, and it
                # presumably starts at rest. Nothing told it the work mode again, and the next change sent H / G / T
                # without it. Owed now: the next change (mode_for) or RESUME sends it first. Not at start-up -- no
                # job -- and not for the first open since Klipper started: the job's P0 sends the work mode after it.
                m.work_units.discard(ln.unit)
                if m.running() and not m.busy:
                    # (2026-12-14) a running print may see no change for hours (single-colour: none at all), and an
                    # AMS at rest does not feed -- the print drew the tube empty and printed air with filament still
                    # at the head sensor. So it pauses now; RESUME sends the work mode and feeds the slot again
                    # (_work_mode_again). Paused already: RESUME does that anyway. A sequence running: it sends the
                    # mode itself (mode_for) or fails and pauses.
                    m.work_mode_due = True
                    self._pause_for_reopen(ln.unit)
                    return
                if not m.work_mode_due:
                    self.gcode.respond_info('arco_ams: %s is back during the print - it gets the work mode of the '
                                            'print again before the next change or RESUME' % self.unit_name(ln.unit))
                m.work_mode_due = True
        else:
            was = unit.status is not None
            unit.on_closed()
            if was and reason != 'disabled':
                self.gcode.respond_raw('+AMSERROR:2')     # AMS gone

    def _pause_for_reopen(self, unit):
        """PAUSE the running print for a unit that came back (_on_link), once: a port that opens and closes a few
        times queues one PAUSE, and a print that is paused or over by the time it runs is left as it is"""
        if self._reopen_pause:
            return
        self._reopen_pause = True

        def pause(eventtime):
            self._reopen_pause = False
            m = self.motion
            if not m.running() or m.busy:
                return
            self._failed('reconnect', 'back')
            self.gcode.respond_raw('!! arco_ams: reconnect: %s was gone during the print - check that the filament '
                                   'still reaches the toolhead, then RESUME (it feeds the slot again first)'
                                   % self.unit_name(unit))
            self._run_script_safe('PAUSE')
        self.reactor.register_callback(pause)

    def _on_report(self, ln, report, eventtime):
        unit = self.units[ln.unit]
        first = unit.version is None and unit.status is None
        unit.on_report(report, eventtime)
        if first and report['type'] in ('version', 'status'):
            self.gcode.respond_raw('+AMSCONNECT:%d' % ln.unit)
            if ln.device != ln.path:
                self.gcode.respond_info('arco_ams: the AMS is on %s, not on %s (dev_port) - it is used from '
                                        'there' % (ln.device, ln.path))
        if report['type'] == 'reply':
            log.info('arco_ams: unit %d reply %s', ln.unit + 1, report['raw'])   # survives a restart in klippy.log
        elif report['type'] == 'status' and not self.motion.busy:
            self._slow_frame(ln.unit, report)
        elif report['type'] == 'status':
            log.info('arco_ams: unit %d frame mode=%s entry=%s park=%s motor=%s mc=%d', ln.unit + 1,
                     report['dev_mode_name'], report['entry_channels'], report['park_channels'],
                     report['motor_running'], report['mc_state'])
        if report['type'] == 'reply' and report['name'] == '+PAUSE':
            # Pushed by the AMS on its own. Relayed to the console; a sequence that is
            # running sees ams_pause and stops, a print outside a sequence is paused.
            vals = report['values'] + [-1, -1]
            slot = self.slot_of(ln.unit, vals[1])          # the host's slot number (unit 1: unchanged)
            if self._slow_draw(ln.unit, vals[0], slot):    # not relayed either: the display would show it as a fault
                return
            self.ams_pause = (vals[0], slot)
            self.pause_seq += 1
            self.pauses.append((self.pause_seq, vals[0], slot))
            self.gcode.respond_raw('+PAUSE:%s,-1,%s' % (vals[0], slot))
            if self.stage == 'motion' and str(vals[0]) in HOT_CODES and self.motion.printing():
                self._hot_begin(str(vals[0]))
            if self.stage == 'motion' and self.motion.feeding is not None and not self.motion.running():
                # feeding for a macro (ARCO_AMS_FEED): nothing can stop the macro from here, so it is said and
                # recorded -- what the macro prints from now on may come out of the slack alone (2026-11-27)
                self.motion.feed_lost = str(vals[0])
                self._failed('ARCO_AMS_FEED', 'ams_pause', slot, vals[0])
                self.gcode.respond_raw('arco_ams: the AMS reports +PAUSE:%s while it feeds slot %s for a macro - '
                                       'it may have stopped feeding' % (vals[0], self.motion.feeding))
            if self.stage == 'motion' and not self.motion.busy and self.motion.running():
                # paused already: no 2nd PAUSE. While a sequence runs it is only relayed here; the sequence looks
                # at ams_pause while it feeds, and _motion_handler looks once more when the sequence is over.
                self._ams_stopped(vals[0], slot)
            elif (self.stage == 'motion' and not self.motion.busy and self.motion.printing()
                  and str(vals[0]) not in HOT_CODES and self.motion.slot is not None
                  and motion.pause_concerns((vals[0], slot), self.motion.slot)):
                # (2026-12-14) the print is paused already (printing() covers the pause, running() does not). The AMS
                # reports +PAUSE:7 about a minute after it last fed a slot nothing draws from, so a pause longer
                # than that gets it -- and RESUME with filament in the head printed on without the AMS feeding, as
                # on 2026-12-03 above. The resume owes the slot its feed again (_work_mode_again). No second PAUSE,
                # and no failure for the display: the print is waiting anyway and may well resume fine.
                if self.watch.mode in (1, 2):
                    if not self.motion.work_mode_due:
                        self.gcode.respond_info('arco_ams: the AMS reported +PAUSE:%s for slot %d while the print is '
                                                'paused - RESUME will feed the slot again first'
                                                % (vals[0], self.motion.slot))
                    self.motion.work_mode_due = True
                elif self.watch.mode == 0:
                    # (2026-12-14) a job without an AMS work mode (a file without the kit's start G-code, no P0 M1/M2):
                    # RESUME has no work mode to feed the slot with (_work_mode_again), and the line above promised
                    # it. Said as it is. Mode 3 (standalone) leaves the AMS out on purpose: the relay above is enough.
                    self.gcode.respond_info('arco_ams: the AMS reported +PAUSE:%s for slot %d while the print is '
                                            'paused - this print set no AMS work mode (P0 M1 / M2), so RESUME does '
                                            'not feed the slot again. Check that the filament still reaches the '
                                            'toolhead before resuming' % (vals[0], self.motion.slot))

    def _ams_stopped(self, code, slot):
        """the AMS stopped by itself in a running print: the print pauses, and RESUME owes the slot its feed"""
        self._failed('+PAUSE', 'ams_pause', slot, code)
        if (str(code) not in HOT_CODES and self.motion.loaded
                and motion.pause_concerns((code, slot), self.motion.loaded)):
            # (2026-12-03) the AMS has stopped feeding the print's slot (+PAUSE:4 on the test printer, the spool would
            # not unwind). With filament still in the head RESUME did nothing for the AMS, and the print went on
            # drawing from a spool nobody fed -- it printed empty. The resume owes the slot its feed again: the work
            # mode, T<n>, a short purge and the wipe (_work_mode_again).
            self.motion.work_mode_due = True
        self._run_later('PAUSE')

    def _failed(self, cmd, key, slot=None, code=None):
        """
        The last failure, for the display (audit 2026-11-27): it showed only "the print is waiting", the reason stood
        in English in the console. fail_seq counts up with every failure, so a display tells a new one from the one
        it has shown; key, slot and code are motion.MotionError's ('gcode': a G-code error inside the sequence).
        """
        try:
            slot = int(slot)
        except (TypeError, ValueError):
            slot = 0
        self.fail_seq += 1
        self.fail = (str(key or 'other'), slot if slot > 0 else 0, '' if code is None else str(code), str(cmd))

    def pauses_since(self, seq, chan):
        """the +PAUSE pushes numbered after `seq` (pause_seq at the start of a sequence) that concern slot `chan`, as
        (code, slot), oldest first -- the filter of the feed itself (motion.pause_concerns)"""
        return [(code, slot) for n, code, slot in self.pauses
                if n > seq and motion.pause_concerns((code, slot), chan)]

    # -- too warm to print ---------------------------------------------------------------------------------------
    def _hot_begin(self, code):
        now = self.reactor.monotonic()
        if self.hot is None:
            self.hot_since = now
            self.gcode.respond_info('arco_ams: the AMS is above 45 °C (the dryer was on) - waiting until it has '
                                    'cooled down, then the print goes on by itself')
            log.warning('arco_ams: +PAUSE:%s - the AMS is too warm to print, waiting', code)
        self.hot = code
        self.reactor.update_timer(self.hot_timer, now + HOT_FIRST)   # a new push starts the wait again

    def _hot_end(self):
        self.hot = None
        self.reactor.update_timer(self.hot_timer, self.reactor.NEVER)

    def _hot_tick(self, eventtime):
        if self.hot is None:
            return self.reactor.NEVER
        self._run_later('_UNBOUND_AMS_COOL_CHECK')
        return eventtime + HOT_RETRY

    def cmd_cool_check(self, gcmd):
        """one try: the work mode again (MC / MA); taken -> the AMS has cooled down, the paused print goes on"""
        if self.hot is None:
            return
        m = self.motion
        st = m.status('print_stats').get('state')
        if st != 'paused':
            # ended, cancelled -- or resumed by hand: the owner took over, nothing to wait for any more
            self._hot_end()
            self.mode_pending = None
            gcmd.respond_info('arco_ams: no longer waiting for the AMS to cool down (print %s)' % st)
            return
        token = self.mode_pending or {1: 'MC', 2: 'MA'}.get(self.watch.mode)
        if token is None or m.busy:
            return
        m.busy = True
        try:
            m.guard()
            m.token(token)
            if self.mode_pending == 'MC':
                m.token('AP')                # the print start sends P2 A1 after P0 M1; it went before the MC
        except motion.MotionError as e:
            log.info('arco_ams: still too warm? %s', e)
            return
        finally:
            m.busy = False
        waited = self.reactor.monotonic() - self.hot_since
        self._hot_end()
        self.mode_pending = None
        gcmd.respond_info('arco_ams: the AMS has cooled down (%.0f min) - the print goes on' % (waited / 60.))
        try:
            self.gcode.run_script_from_command('RESUME')
        except self.gcode.error as e:
            # RESUME refused (the refeed failed, a sequence still runs, ...): the print stays paused. The wait is
            # over already (_hot_end above: no new try fires), so RESUME by hand works as after any other pause.
            log.warning('arco_ams: RESUME after the cool-down refused: %s', e)
            gcmd.respond_raw('!! arco_ams: the AMS has cooled down, but RESUME was refused (%s) - the print stays '
                             'paused, resume it by hand' % (e,))

    def _on_adc(self, *args):
        # Klipper >= 2024: callback(samples) with [(time, value), ...]; older: callback(time, value)
        if len(args) == 1:
            samples = args[0]
            if not samples:
                return
            value = samples[-1][1]
        else:
            value = args[1]
        self.sensor_time = self.reactor.monotonic()
        self.sensor.update(value)

    # -- helpers -----------------------------------------------------------------------------------------------
    def _refuse(self, name):
        def handler(gcmd):
            raise gcmd.error('arco_ams: %s is not available yet (stage "%s" moves no filament)'
                             % (name, self.stage))
        return handler

    def _hook(self, name):
        def handler(gcmd):
            log.info('arco_ams: %s (no-op in stage "%s")', name, self.stage)
        return handler

    def _wait_status(self, unit, seq, timeout):
        """wait for a frame newer than seq without blocking the reactor (G-code greenlet pauses)"""
        now = self.reactor.monotonic()
        deadline = now + timeout
        while self.units[unit].status_seq == seq and now < deadline:
            now = self.reactor.pause(now + 0.02)
        return self.units[unit].status_seq != seq

    @property
    def released(self):
        return self.released_until is not None

    @staticmethod
    def _release_left_on_disk():
        try:
            with open(RELEASE_FILE) as f:
                return float(f.read().strip()) - time.time()
        except (OSError, ValueError):
            return 0.

    @staticmethod
    def _release_to_disk(timeout):
        try:
            if timeout is None:
                os.remove(RELEASE_FILE)
            else:
                with open(RELEASE_FILE, 'w') as f:
                    f.write('%.0f\n' % (time.time() + timeout))
        except OSError:
            pass

    def release_ports(self, timeout):
        self._release_to_disk(timeout)
        self.released_until = self.reactor.monotonic() + timeout
        for ln in self.links:
            ln.disable()
        if self._release_timer is None:
            self._release_timer = self.reactor.register_timer(self._release_over)
        self.reactor.update_timer(self._release_timer, self.released_until)
        log.info('arco_ams: ports released for %.0f s', timeout)

    def take_back(self, why):
        if not self.released:
            self._release_to_disk(None)
            return
        self.released_until = None
        self._release_to_disk(None)
        if self._release_timer is not None:
            self.reactor.update_timer(self._release_timer, self.reactor.NEVER)
        for ln in self.links:
            ln.enable()
        log.info('arco_ams: ports taken back (%s)', why)

    def _release_over(self, eventtime):
        self.take_back('timeout')
        return self.reactor.NEVER

    def ensure_open(self, unit=0):
        """enable every port; True when the port of `unit` (0-based) is open"""
        if self.released:                 # handed to an update (ARCO_AMS_PORT): nothing opens the port
            return False
        for ln in self.links:
            if not ln.enabled:
                ln.enable()
        # the enable timer fires on the next reactor turn; give it that turn
        if not self.links[unit].is_open:
            self.reactor.pause(self.reactor.monotonic() + 0.05)
        return self.links[unit].is_open

    # -- slots and units -----------------------------------------------------------------------------------------
    def route(self, slot):
        """
        The host's slot number -> (unit index, 0-based; the channel number that goes on that unit's port). The one
        place that decides how slots map to units. Slots 1..4 are unit 1's and keep their number. Slots 5..8 belong
        to unit 2 (dev_port2) and go out as 1..4 ('local', the default) or as 5..8 ('global'), after
        second_unit_channels. A slot no configured unit holds is refused before anything moves.
        """
        count = len(self.units) * state.CHANNELS
        if not isinstance(slot, int) or isinstance(slot, bool) or not 1 <= slot <= count:
            if len(self.units) == 1:
                raise motion.MotionError('slot %s does not exist - one AMS unit is configured (slots 1..%d)'
                                         % (slot, count))
            raise motion.MotionError('slot %s does not exist - %d AMS units are configured (slots 1..%d)'
                                     % (slot, len(self.units), count))
        unit = (slot - 1) // state.CHANNELS
        if unit == 0 or self.second_unit_channels == 'global':
            return unit, slot
        return unit, slot - unit * state.CHANNELS

    def slot_of(self, unit, chan):
        """the reverse of route(): a channel number a unit reported -> the host's slot number. Unit 1, and anything
        that is no channel of the unit (-1, 0, a letter code), stays as it is."""
        if unit == 0 or self.second_unit_channels == 'global' or not isinstance(chan, int) \
                or isinstance(chan, bool) or not 1 <= chan <= state.CHANNELS:
            return chan
        return chan + unit * state.CHANNELS

    def unit_name(self, unit, slot=None):
        """how messages name a unit: 'the AMS' while only one is configured, else 'AMS unit <n> (slot <s>)'"""
        if len(self.units) == 1 and unit == 0:
            return 'the AMS'
        return 'AMS unit %d%s' % (unit + 1, ' (slot %d)' % slot if slot else '')

    def send_wait(self, token, timeout, unit=0):
        """send a token and wait for the AMS's reply line naming it; None on timeout"""
        u = self.units[unit]
        seq = u.reply_seq
        if not self.links[unit].send(token):
            return None
        now = self.reactor.monotonic()
        deadline = now + timeout
        while now < deadline:
            for s, rep in list(u.replies):
                if s > seq and token in rep['name']:
                    return rep
            now = self.reactor.pause(now + 0.02)
        return None

    def _motion_handler(self, name):
        # slot: only cmd_refill_slot passes it -- a change T<n> to that slot as given, past tool_map (_motion)
        def handler(gcmd, slot=None):
            m = self.motion
            if self._by_hand(name, gcmd) and self._print_runs_without_it():
                raise gcmd.error('arco_ams: %s refused - a print is running (pause it first)' % name)
            if m.busy:
                raise gcmd.error('arco_ams: %s refused - an AMS sequence is still running' % name)
            m.busy = True
            failed = False
            changed = None                     # the slot a colour change ran for (_motion), None: no change ran
            since = self.pause_seq
            try:
                changed = self._motion(name, gcmd, slot)
            except motion.MotionError as e:
                failed = True
                self._failed(name, e.key, e.slot, e.code)
                gcmd.respond_raw('!! arco_ams: %s: %s' % (name, e))
                if m.printing():
                    self.pause_after_failure()                    # pause, not abort
                else:
                    raise gcmd.error('arco_ams: %s: %s' % (name, e))
            except gcmd.error as e:
                # A G-code error inside a colour change of a print (the cut macro raises, a move is out of range)
                # is no MotionError: it went up into the print file and the print was aborted in the middle of the
                # change (audit 2026-11-27). The change has put its settings back (motion.change); paused like any
                # other failed change. Everything else keeps its error: a sequence by hand reports it as it is.
                self._failed(name, 'gcode')
                if name[0] != 'T' or not m.printing():
                    raise
                failed = True
                gcmd.respond_raw('!! arco_ams: %s: %s' % (name, e))
                self.pause_after_failure()
            finally:
                m.busy = False
                m.failed_state = None
            if name[0] == 'T' and not failed and changed:   # a change ran; P2 A7 must never pause a finished print
                self._pause_missed(name, since, changed)
        return handler

    # -- a load, unload or cutter check by hand in a RUNNING print --------------------------------------------------
    # They cut or pull the filament the print is using. The display asks first, but the answer can come minutes
    # later, after the print was resumed; Mainsail's Load / Unload buttons do not ask at all (audit 2026-11-26).
    # In a PAUSED print they are the way out and stay allowed. What the print file itself sends is the print's own
    # business (cmd_from_sd), and P2 A1 / A7 are only words to the AMS that the start and the end of a print send.
    @staticmethod
    def _by_hand(name, gcmd):
        return name in ('P1', 'P11') or (name == 'P2' and gcmd.get_int('A', None) == 2)

    def _print_runs_without_it(self):
        if not self.motion.running():
            return False
        sd = self.printer.lookup_object('virtual_sdcard', None)
        return not getattr(sd, 'cmd_from_sd', False)

    def _from_the_file(self):
        """
        (2026-12-14) The command is the print file's own: the print runs (not paused -- the file sends nothing while
        it is paused, so a T<n> in a pause is typed or sent by a macro), and Klipper's virtual_sdcard says the line
        comes from the file (cmd_from_sd; the G-code lock keeps a console command out while a file line runs). A
        Klipper without that flag, or no virtual_sdcard, leaves the print state to decide.
        """
        if not self.motion.running():
            return False
        sd = self.printer.lookup_object('virtual_sdcard', None)
        return sd is None or bool(getattr(sd, 'cmd_from_sd', True))

    def _slot_on_record_fits(self, slot):
        """
        (2026-12-14) The slot on record has filament for a single-colour print: the toolhead sensor sees filament (or
        has no reading), or the head is empty and the slot holds filament at the AMS (or the unit has sent no status
        frame yet: not known, taken as filament). A spool that ran out in the last print, with the print cancelled,
        left the slot on record and both empty: its T0 fed that slot for 2 x 60 s and paused with "check for a jam".
        """
        if self.sensor.present is not False:
            return True
        try:
            return self.motion.slot_filament(slot) is not False
        except motion.MotionError:                 # a slot no configured unit has: change() refuses it
            return True

    def pause_after_failure(self):
        """
        PAUSE after a sequence failed in a print. A colour change that failed leaves the head at the back; Klipper's
        pause remembers the position it is called at, so RESUME went on from there -- a hop above the layer -- until
        the next Z move of the file. motion.failed_state names the state the change saved at the part: it becomes
        the pause's state (gcode_move keeps saved states by name). Not when the print was paused already: then the
        older pause holds the right position.
        """
        m = self.motion
        pr = self.printer.lookup_object('pause_resume', None)
        was_paused = pr is not None and pr.get_status(self.reactor.monotonic()).get('is_paused')
        self.gcode.run_script_from_command('PAUSE')
        name, m.failed_state = m.failed_state, None
        if name is None or was_paused:
            return
        states = getattr(self.printer.lookup_object('gcode_move', None), 'saved_states', None)
        if isinstance(states, dict) and name in states and 'PAUSE_STATE' in states:
            states['PAUSE_STATE'] = copy.deepcopy(states[name])
            log.info('arco_ams: the pause resumes at the position the change started from')
        else:
            log.warning('arco_ams: the pause keeps the position where the change stopped (no saved state %s)', name)

    def _pause_missed(self, name, since, chan):
        """
        A +PAUSE the AMS pushed while a sequence ran was only relayed (_on_report); the sequence looks at it while it
        feeds, not afterwards. One that arrived during the purge of a change was lost: the change finished, the print
        went on, and the AMS had stopped feeding (audit 2026-11-26). So: look once more when the sequence is over --
        only at pushes that came after the change began (`since`, pause_seq then) and that concern slot `chan`, the
        filter of the feed itself: a +PAUSE left from before, or one about another slot, does not pause the print.
        """
        hits = self.pauses_since(since, chan)
        if not hits or not self.motion.running():
            return
        code = hits[-1][0]
        log.warning('arco_ams: +PAUSE:%s arrived during %s - pausing now', code, name)
        self._failed(name, 'ams_pause', hits[-1][1], code)
        self.gcode.respond_raw('!! arco_ams: the AMS reported +PAUSE:%s during %s - the print is paused'
                               % (code, name))
        self.gcode.run_script_from_command('PAUSE')

    def _motion(self, name, gcmd, slot=None):
        """
        runs one motion command; for T<n> it returns the slot the change ran for (None: ignored, nothing ran).
        slot (T<n> only): the slot to change to as given, not looked up in tool_map (the auto-refill, cmd_refill_slot)
        """
        m = self.motion
        if name[0] == 'T':
            tool = int(name[1:])
            if self.watch.mode == 3:
                # Standalone job (UNBOUND_PRINT_START sent P0 M3: no AMS, or it was left out). Orca still emits T0
                # after the start G-code; there is nothing to change, the loaded filament prints. Without this the
                # T0 met "the AMS is not connected" and paused every single-colour print on a printer without AMS.
                gcmd.respond_info('arco_ams: standalone print (P0 M3) - %s ignored, the loaded filament prints' % name)
                return None
            if slot is not None:
                chan = slot
            elif (tool not in self.tool_map and self.watch.mode == 2 and m.slot is not None
                  and self._from_the_file() and self._slot_on_record_fits(m.slot)):
                # (2026-12-14) single colour with the AMS (P0 M2): the display starts such a print "with the loaded
                # filament" and sends no map, yet the start G-code's T0 meant slot 1 -- with slot 3 loaded the print
                # cut slot 3 and loaded slot 1: paused after 2 x 60 s when slot 1 was empty, the wrong material when
                # it held another. The loaded slot is what the job prints with. No refilled lookup: after an
                # auto-refill the slot that took over is the loaded one already, and a slot loaded by hand in a pause
                # is the owner's choice. An UNKNOWN head is no slot (m.slot is None): T0 goes on to slot 1 and
                # change() refuses it there (known_head), as before.
                # (2026-12-14) Only the file's own T<n> in a running print, and only while the slot on record has
                # filament for it (_slot_on_record_fits). A T<n> typed in a pause was bent to the loaded slot too:
                # no other slot could be chosen by console, although the advice after a failed change names T<n>,
                # and a change the pause owed was replaced without a word.
                chan = m.slot
                if chan != tool + 1:
                    gcmd.respond_info('arco_ams: single-colour print - %s uses the loaded slot %d' % (name, chan))
                self.refill_owed = None
            else:
                chan = self.tool_map.get(tool, tool + 1)      # tools count from 0, channels from 1
                chan = self.refilled.get(chan, chan)          # ... and a slot refilled from another in this job
                if (tool not in self.tool_map and self.watch.mode == 2 and m.slot is not None
                        and m.slot != chan and self._from_the_file()):
                    gcmd.respond_info('arco_ams: single-colour print - slot %d is on record, but the toolhead and '
                                      'slot %d at the AMS are empty - %s loads slot %d' % (m.slot, m.slot, name, chan))
                # (2026-11-30) a change of its own settles or replaces a refill that is owed: the owner (or the
                # file) chose the slot, so the refill took nothing over
                self.refill_owed = None
            m.change(chan)
            return chan
        elif name == 'P0':
            mode = gcmd.get_int('M', None)
            if mode in (1, 2, 3):
                self.watch.mode = mode                       # what UNBOUND_FILA_EMPTY gets on a runout (watch.py)
                # (2026-12-14) a P0 outside a job (UNBOUND_PRINT_START or P0 M2 typed at idle) belongs to no job:
                # _z_tick drops it before the next job, or a file without the kit's start G-code printed with it
                self._mode_idle = not m.printing()
            if mode in (1, 2):
                token = 'MC' if mode == 1 else 'MA'
                due = m.work_mode_due
                m.guard()
                try:
                    m.token(token)
                except motion.MotionError:
                    self.mode_pending = token        # too warm (+PAUSE:e/f follows): cmd_cool_check tries again
                    raise
                self.mode_pending = None
                m.to_other_units(token)              # a second unit: the same work mode (motion.to_other_units)
                # (2026-12-14) a port that guard() opened just now in this job noted the work mode as owed
                # (_on_link); this P0 has sent it
                m.work_mode_due = due
            # M3 (runout, no AMS) and P0 LED_SetState=... put nothing on the wire
        elif name == 'P1':
            if gcmd.get_int('T', None) is not None:
                m.load_manual(gcmd.get_int('T', minval=1, maxval=16), gcmd.get_float('S', None, minval=150.))
            elif gcmd.get_int('B', None) is not None:
                m.unload_manual(gcmd.get_int('B', minval=1, maxval=16), temp=gcmd.get_float('S', None, minval=150.))
            elif gcmd.get_int('J', None) is not None:
                slot = gcmd.get_int('J', minval=1, maxval=16)
                m.guard(slot)
                m.slot_token('J', slot)
            else:
                raise motion.MotionError('P1 needs T<n>, B<n> or J<n>')
        elif name == 'P2':
            a = gcmd.get_int('A', None)
            if a == 1:
                m.guard()
                m.token('AP')
                m.to_other_units('AP')               # sent with the work mode at the print start
            elif a == 2:
                # m.slot: an UNKNOWN head unloads too (2026-12-01), its markers name slot 1, never -1
                m.unload_manual(m.slot or 1, all_out=True, temp=gcmd.get_float('S', None, minval=150.))
            elif a == 7:
                # End of print (PRINT_END sends it).
                # Here only the AMS side: RD, then M0 (idle) -- so it stops watching a buffer nothing
                # draws from (+PAUSE:7 a minute after the print, test printer 2026-11-08). No cut: the loaded channel is
                # kept (save_variables), the next change cuts anyway; parking is PRINT_END's job.
                # PRINT_END sends it while the print is still running: a silent AMS must not PAUSE a finished print.
                try:
                    m.guard()
                    m.token('RD')
                    m.token('M0')
                except motion.MotionError as e:
                    gcmd.respond_raw('!! arco_ams: end of print not acknowledged by the AMS (%s) - ignored' % e)
                    log.warning('arco_ams: P2 A7: %s', e)
                m.to_other_units('RD', 'M0')         # every unit to rest; a silent one is reported, never raised
            else:
                # Unknown here must not stop a print: P2 A7 used to land here and paused a finished print
                # (test printer, 2026-11-08). Visible, logged, ignored.
                what = 'P2 A%s' % a if a is not None else 'this P2 form'
                gcmd.respond_raw('!! arco_ams: %s is not known yet - ignored' % what)
                log.warning('arco_ams: %s ignored', what)
        elif name == 'P10':
            # purge size bucket (kit macro maps Orca's flush to S1..S6). Used only when no ARCO_AMS_PREPARE
            # handed over the real flush length. No travel here: the change goes straight to the back itself.
            m.bucket = gcmd.get_int('S', 1, minval=1, maxval=9)
        elif name == 'P11':
            m.cutter_check(gcmd.get_int('T', None) or m.slot or 1)     # default: P11 T1

    # -- G-code ------------------------------------------------------------------------------------------------
    def cmd_P28(self, gcmd):
        if self.released:
            raise gcmd.error('arco_ams: the AMS port is released for an update (ARCO_AMS_PORT RELEASE=0 ends it)')
        self.ensure_open()

    def cmd_P29(self, gcmd):
        for ln in self.links:
            ln.disable()

    def cmd_P114(self, gcmd):
        """answers '+P114:0', the status line, '+P114:1'. Never re-opens a port that is already open."""
        self.gcode.respond_raw('+P114:0')
        if self.ensure_open():
            seq = self.units[0].status_seq
            if self.links[0].send('SD'):
                self._wait_status(0, seq, self.status_timeout)
        self.gcode.respond_raw(self.units[0].p114_line())
        self.gcode.respond_raw('+P114:1')

    def cmd_PRZ_ADC(self, gcmd):
        s = self.sensor
        if s.value is None:
            raise gcmd.error('arco_ams: no filament sensor reading (fila_sensor_pin set?)')
        present = s.present if s.present is not None else s.instant()
        # This line is our own addition (2026-11-06); arcoscreen reads it.
        gcmd.respond_raw('fila_exist:%s' % present)
        gcmd.respond_info('arco_ams: filament sensor %.4f (below %.4f = filament)' % (s.value, s.threshold))

    def cmd_ARCO_AMS_STATUS(self, gcmd):
        lines = ['arco_ams stage=%s' % self.stage]
        for ln, u in zip(self.links, self.units):
            st = ln.stats()
            lines.append('unit %d %s open=%s rx=%d tx=%d dropped=%d' % (
                u.unit + 1, st['path'], st['open'], st['rx'], st['tx'], st['dropped']))
            if u.version:
                lines.append('  version %s' % u.version['raw'])
            if u.status:
                s = u.status
                lines.append('  mode=%s entry=%s park=%s active=%d motor=%s' % (
                    s['dev_mode_name'], s['entry_channels'], s['park_channels'], s['active_dev_id'],
                    s['motor_running']))
            for ev in list(u.events)[-3:]:
                lines.append('  event %s' % ev['raw'])
            now = self.reactor.monotonic()
            for seq, rep in list(u.replies)[-8:]:
                lines.append('  reply #%d %s' % (seq, rep['raw']))
        if self.sensor.value is not None:
            lines.append('filament sensor %.4f present=%s' % (self.sensor.value, self.sensor.present))
        loaded = self.motion.loaded
        lines.append('loaded slot: %s' % ('unknown' if loaded == motion.UNKNOWN else loaded or 'none'))
        w = self.watch.get_status()
        lines.append('filament watch enabled=%s mode=%d armed=%s tripped=%s'
                     % (w['enabled'], w['mode'], w['armed'], w['tripped']))
        gcmd.respond_info('\n'.join(lines))

    def cmd_ARCO_AMS_PORT(self, gcmd):
        release = gcmd.get_int('RELEASE', 1, minval=0, maxval=1)
        if not release:
            self.take_back('ARCO_AMS_PORT RELEASE=0')
            gcmd.respond_info('arco_ams: AMS port taken back')
            return
        if self.motion.busy:
            raise gcmd.error('arco_ams: a filament sequence is running -- the port stays')
        if self.motion.printing():
            raise gcmd.error('arco_ams: a print is running -- the port stays')
        timeout = gcmd.get_float('TIMEOUT', RELEASE_TIMEOUT, minval=10., maxval=RELEASE_TIMEOUT_MAX)
        self.release_ports(timeout)
        gcmd.respond_info('arco_ams: AMS port released for %.0f s (ARCO_AMS_PORT RELEASE=0 takes it back)'
                          % timeout)

    def cmd_ARCO_AMS_SEND(self, gcmd):
        if not self.allow_raw:
            raise gcmd.error('arco_ams: ARCO_AMS_SEND needs allow_raw: True in [arco_ams]')
        token = gcmd.get('TOKEN')
        unit = gcmd.get_int('UNIT', 1, minval=1, maxval=len(self.links)) - 1
        if not token.isascii() or not token.isprintable():
            raise gcmd.error('arco_ams: TOKEN must be printable ASCII')
        if not self.links[unit].send(token):
            raise gcmd.error('arco_ams: unit %d is not open' % (unit + 1))
        gcmd.respond_info('arco_ams: sent %r to unit %d' % (token, unit + 1))

    # -- positions (motion.Motion.positions) ---------------------------------------------------------------------
    def cmd_ARCO_AMS_PREPARE(self, gcmd):
        flush = gcmd.get_float('FLUSH', None, minval=0.)
        temp = gcmd.get_float('TEMP', None, minval=0.)
        self.motion.next_flush = flush
        self.motion.next_temp = temp if temp else None

    def cmd_ARCO_AMS_POSITIONS(self, gcmd):
        pos, src = self.motion.positions()
        gcmd.respond_info('\n'.join('%-8s %8.2f  (%s)' % (k, pos[k], src[k])
                                    for k in ('cut_x', 'cut_y', 'purge_x', 'purge_y', 'wipe_x', 'wait_x', 'wait_y')))

    def _head(self):
        return self.printer.lookup_object('toolhead').get_position()

    def _save(self, name, value):
        self.gcode.run_script_from_command('SAVE_VARIABLE VARIABLE=%s VALUE=%.2f' % (name, value))

    def cmd_ARCO_AMS_REFILL(self, gcmd):
        enable = gcmd.get_int('ENABLE', None, minval=0, maxval=1)
        if enable is not None:
            self.watch.refill = bool(enable)
            if self.printer.lookup_object('save_variables', None) is not None:
                self.gcode.run_script_from_command('SAVE_VARIABLE VARIABLE=arco_ams_refill VALUE=%d' % enable)
            pins = self.printer.lookup_object('arco_virtual_pins', None)
            if hasattr(pins, 'follow'):
                pins.follow('AMS_Refill', enable)       # the switch in Mainsail and Fluidd shows it at once
        gcmd.respond_info('arco_ams: auto-refill %s (acts in prints with the AMS that use one colour)'
                          % ('on' if self.watch.refill else 'off'))

    def cmd_refill_slot(self, gcmd):
        """
        _ARCO_AMS_REFILL SLOT=<n>: the change the auto-refill starts (watch.check_refill). It runs the T<n> handler
        itself -- busy lock, the print check, guard, pause after a failure in a print, the +PAUSE look afterwards,
        the same console lines -- under the name T<n-1>, but with the slot as given: the refill picks a slot, and a
        T<n-1> went through tool_map, which maps the slicer's tools, and loaded the slot mapped to that tool. Only
        inside a print job (printing or paused): the refill acts in one, outside one it has nothing to change.
        """
        slot = gcmd.get_int('SLOT', minval=1, maxval=16)
        if not self.motion.printing():
            # (2026-12-14) the refill's ARCO_AMS_PREPARE FLUSH=0 came just before: it belongs to this change alone,
            # left standing it made the next print's first change purge only the prime
            self.motion.next_flush = self.motion.next_temp = None
            raise gcmd.error('arco_ams: _ARCO_AMS_REFILL refused - it is the auto-refill\'s change inside a print')
        before = self.motion.slot              # UNKNOWN is no slot a refill could take over from (2026-12-01)
        self._motion_handler('T%d' % (slot - 1))(gcmd, slot)
        if before and before != slot and self.motion.loaded == slot:      # it took over: the job goes on with it
            self._note_refill(before, slot)
        elif before and before != slot and (self.motion.pending_change or (None,))[0] == slot:
            # (2026-11-30) failed and owed: the print paused, and RESUME runs the change again (_change_again). The
            # takeover is recorded there once it has run; a change by hand in the pause drops it (_motion).
            self.refill_owed = (before, slot)

    def cmd_ARCO_AMS_SET_LOADED(self, gcmd):
        """
        ARCO_AMS_SET_LOADED SLOT=<n> (2026-12-01): the slot whose filament is in the toolhead, from the owner -- the
        way out of UNKNOWN (motion.known_head) besides unloading. Only sets and saves it; nothing moves and nothing
        goes to the AMS. SLOT=0: nothing loaded. Refused in a running print by hand, as P1 is (_by_hand): the
        print's next change would cut and retract the slot named here.
        """
        m = self.motion
        count = len(self.units) * state.CHANNELS
        slot = gcmd.get_int('SLOT', minval=0, maxval=count)
        if not 0 <= slot <= count:
            raise gcmd.error('arco_ams: SLOT must be 0..%d (0 = nothing loaded)' % count)
        if self._print_runs_without_it():
            raise gcmd.error('arco_ams: ARCO_AMS_SET_LOADED refused - a print is running (pause it first)')
        if m.busy:
            raise gcmd.error('arco_ams: ARCO_AMS_SET_LOADED refused - an AMS sequence is still running')
        m.loaded = slot or None
        owed = m.pending_change
        if (slot and owed is not None and owed[0] != slot and self.watch.mode == 2 and not self.tool_map
                and m.printing() and not m.running()):
            # (2026-12-14) a single-colour print (no map) prints with the slot in the head: naming it settles the
            # change the pause owes, as a load by hand on the display does (settle_by_hand). With the unknown head
            # named slot 3, RESUME cut slot 3 and loaded slot 1 -- the T0 the print had refused. The AMS rested
            # meanwhile or never fed this slot: RESUME gives it the work mode and feeds the slot first
            # (_work_mode_again, or the refeed when the head is empty). A multi-colour print (mode 1) or a mapped
            # tool wants its slot: the change stays owed.
            m.pending_change = None
            self.refill_owed = None
            m.work_mode_due = True
            gcmd.respond_info('arco_ams: slot %d is in the toolhead - this single-colour print goes on with it, the '
                              'change to slot %d is no longer owed (RESUME feeds slot %d first)'
                              % (slot, owed[0], slot))
        elif slot:
            gcmd.respond_info('arco_ams: slot %d counts as loaded in the toolhead (saved)' % slot)
        elif self.sensor.present:
            gcmd.respond_info('arco_ams: nothing counts as loaded - but the toolhead sensor sees filament: the next '
                              'load or change refuses until the head is empty or its slot is named')
        else:
            gcmd.respond_info('arco_ams: nothing counts as loaded in the toolhead (saved)')

    def _note_refill(self, old, new):
        """slot `new` took over from slot `old` in this job. One step, never a chain or a ring: what pointed at
        `old` points at `new` now, and `new` itself is redirected nowhere (it may have been refilled by hand
        after it ran empty earlier in the same job)."""
        for k in list(self.refilled):
            if self.refilled[k] == old:
                self.refilled[k] = new
        self.refilled[old] = new
        self.refilled.pop(new, None)
        self.gcode.respond_info('arco_ams: slot %d took over from slot %d - for the rest of this print, changes '
                                'to slot %d go to slot %d' % (new, old, old, new))

    def cmd_ARCO_AMS_SET_CUT(self, gcmd):
        head = self._head()
        x = gcmd.get_float('X', None)
        if x is None:
            x = head[0]
        if not 250. <= x <= 325.:
            raise gcmd.error('arco_ams: cutter X %.2f is not at the right end of the axis (250..325)' % x)
        y = gcmd.get_float('Y', None)
        if y is not None and not 200. <= y <= 300.:
            raise gcmd.error('arco_ams: cutter Y %.2f outside 200..300 (the back-right corner has no room)' % y)
        self._save('arco_cut_x', x)
        if y is not None:
            self._save('arco_cut_y', y)
        gcmd.respond_info('arco_ams: cutter lever at X %.2f%s (saved)' % (x, '' if y is None else ' Y %.2f' % y))

    def cmd_ARCO_AMS_SET_PURGE(self, gcmd):
        head = self._head()
        x = gcmd.get_float('X', head[0])
        y = gcmd.get_float('Y', head[1])
        if y < 280.:
            raise gcmd.error('arco_ams: chute Y %.2f is not at the back (>= 280)' % y)
        # 2026-11-27: X was never checked and Y only downwards. The purge kicks CHUTE_STROKE to the right of the
        # chute; a position saved where that leaves the travel made every colour change fail with a move out of range.
        th = self.motion.status('toolhead')
        lo, hi = th.get('axis_minimum'), th.get('axis_maximum')
        if lo is not None and hi is not None:
            if not lo[0] <= x <= hi[0] - motion.CHUTE_STROKE:
                raise gcmd.error('arco_ams: chute X %.2f outside %.0f..%.0f (the purge kicks %.0f mm to the right)'
                                 % (x, lo[0], hi[0] - motion.CHUTE_STROKE, motion.CHUTE_STROKE))
            if y > hi[1]:
                raise gcmd.error('arco_ams: chute Y %.2f is beyond the end of the Y travel (%.0f)' % (y, hi[1]))
        self._save('arco_purge_x', x)
        self._save('arco_purge_y', y)
        gcmd.respond_info('arco_ams: chute at X %.2f Y %.2f (saved)' % (x, y))

    def cmd_ARCO_AMS_MAP(self, gcmd):
        """the display's job page maps the slicer's tools to the slots that hold those filaments"""
        self._map_time = self.reactor.monotonic()
        if gcmd.get_int('RESET', 0, minval=0, maxval=1):
            self.tool_map = {}
        slots = sum(len(u.slots()) for u in self.units) or 4
        for tool in range(16):
            ch = gcmd.get_int('T%d' % tool, None, minval=1, maxval=max(slots, 1))
            if ch is not None:
                self.tool_map[tool] = ch
        gcmd.respond_info('arco_ams: tools -> slots %s' % (
            ', '.join('T%d -> %d' % kv for kv in sorted(self.tool_map.items())) or 'Tn -> n+1'))

    # The file check (unbound_filecheck.py) may hold a start back with a question, for as long as it takes to answer.
    # The map sent for that start waits with it (2026-12-22): dropped after MAP_STALE, "print anyway" would have
    # printed with the default slots instead of the ones chosen on the display.
    def _start_question(self):
        check = self.printer.lookup_object('unbound_filecheck', None)
        return bool(getattr(check, 'question', None))

    def keep_map(self):
        """the start this map was sent for goes out now: MAP_STALE counts from here"""
        if self.tool_map:
            self._map_time = self.reactor.monotonic()

    def drop_map(self, before):
        """the start asked about at `before` does not happen: a map sent for it is dropped, a newer one stays"""
        if self.tool_map and self._map_time <= before:
            self.tool_map = {}

    def cmd_ARCO_AMS_GOTO(self, gcmd):
        what = gcmd.get('WHAT', 'purge').lower()
        pos, _ = self.motion.positions()
        target = {'cut': (pos['cut_x'] - 7., pos['cut_y']), 'purge': (pos['purge_x'], pos['purge_y']),
                  'wipe': (pos['wipe_x'], pos['purge_y']), 'wait': (pos['wait_x'], pos['wait_y'])}.get(what)
        if target is None:
            raise gcmd.error('arco_ams: WHAT must be cut, purge, wipe or wait')
        if self._print_runs_without_it():  # (2026-12-25) typed in a print it drove the head away from the part
            raise gcmd.error('arco_ams: ARCO_AMS_GOTO refused - a print is running (pause it first)')
        if not self.motion.homed():
            raise gcmd.error('arco_ams: home first (G28)')
        # slowly, and to the back row only via the waiting point (the back-right corner has no room)
        pos_now = self._head()
        script = ['G91', 'G1 Z2 F600', 'G90']
        if what in ('purge', 'wipe') and pos_now[1] < pos['wait_y']:
            script.append('G1 X%.2f Y%.2f F3000' % (pos['wait_x'], pos['wait_y']))
            # purge: into the back row 15 mm right of the chute, the last stroke left moves the block (motion.to_chute)
            entry_x = pos['purge_x'] + motion.CHUTE_STROKE if what == 'purge' else pos['wait_x']
            script.append('G1 X%.2f Y%.2f F3000' % (entry_x, pos['purge_y']))
        elif what in ('cut', 'wait') and pos_now[1] > pos['wait_y']:
            # (2026-12-26) from the chute first the stroke right, off the scraper, as motion.from_chute: straight to
            # the waiting point ran diagonally past the wiper. 10 mm left of it: jogged there on the position card.
            off_x = pos['purge_x'] + motion.CHUTE_STROKE
            if pos['purge_x'] - 10. <= pos_now[0] < off_x:
                script.append('G1 X%.2f F3000' % off_x)
            script.append('G1 X%.2f Y%.2f F3000' % (pos['wait_x'], pos['wait_y']))
        script.append('G1 X%.2f Y%.2f F3000' % target)
        self.gcode.run_script_from_command('\n'.join(script))
        gcmd.respond_info('arco_ams: at %s (X %.2f Y %.2f)%s' % (
            what, target[0], target[1], ' -- 7 mm short of the lever' if what == 'cut' else ''))

    def cmd_ARCO_AMS_EXTRUDE(self, gcmd):
        length = gcmd.get_float('E', 10., minval=1., maxval=200.)
        speed = gcmd.get_float('F', 300., minval=60., maxval=600.)
        m = self.motion
        if self.stage != 'motion':
            raise gcmd.error('arco_ams: ARCO_AMS_EXTRUDE needs stage: motion')
        if m.printing():
            raise gcmd.error('arco_ams: ARCO_AMS_EXTRUDE is not for a running print')
        if m.busy:
            raise gcmd.error('arco_ams: ARCO_AMS_EXTRUDE refused - an AMS sequence is still running')
        m.busy = True
        try:
            m.extrude_fed(length, speed)
        except motion.MotionError as e:
            self._failed('ARCO_AMS_EXTRUDE', e.key, e.slot, e.code)
            raise gcmd.error('arco_ams: ARCO_AMS_EXTRUDE: %s' % e)
        finally:
            m.busy = False

    def cmd_ARCO_AMS_PARK(self, gcmd):
        temp = gcmd.get_float('S', None, minval=150.)
        push = gcmd.get_float('PUSH', None, minval=0., maxval=100.)
        m = self.motion
        if self.stage != 'motion':
            raise gcmd.error('arco_ams: ARCO_AMS_PARK needs stage: motion')
        if m.running():                     # in a PAUSED print it is the display's "only into the buffer"
            raise gcmd.error('arco_ams: ARCO_AMS_PARK is not for a running print (pause it first)')
        if m.busy:
            raise gcmd.error('arco_ams: ARCO_AMS_PARK refused - an AMS sequence is still running')
        m.busy = True
        try:
            m.park_manual(temp, push)
        except motion.MotionError as e:
            self._failed('ARCO_AMS_PARK', e.key, e.slot, e.code)
            raise gcmd.error('arco_ams: ARCO_AMS_PARK: %s' % e)
        finally:
            m.busy = False

    def cmd_ARCO_AMS_PURGE(self, gcmd):
        length = gcmd.get_float('LENGTH', 30., minval=1., maxval=150.)
        temp = gcmd.get_int('TEMP', 0, minval=0, maxval=300)
        m = self.motion
        if self.stage != 'motion':
            raise gcmd.error('arco_ams: ARCO_AMS_PURGE needs stage: motion')
        if m.printing():
            raise gcmd.error('arco_ams: ARCO_AMS_PURGE is not for a running print')
        if m.busy:
            raise gcmd.error('arco_ams: ARCO_AMS_PURGE refused - an AMS sequence is still running')
        m.busy = True
        try:
            m.purge_fed(length, temp or None)
        except motion.MotionError as e:
            self._failed('ARCO_AMS_PURGE', e.key, e.slot, e.code)
            raise gcmd.error('arco_ams: ARCO_AMS_PURGE: %s' % e)
        finally:
            m.busy = False

    def cmd_ARCO_AMS_FEED(self, gcmd):
        """ENABLE=1 ... the macro prints ... ENABLE=0 (motion.feed_begin / feed_end). For macros that print outside
        a print job; a print job is fed by its start G-code and its tool changes."""
        m = self.motion
        if self.stage != 'motion':
            raise gcmd.error('arco_ams: ARCO_AMS_FEED needs stage: motion')
        primed = gcmd.get_int('PRIMED', 0, minval=0, maxval=1)
        enable = gcmd.get_int('ENABLE', None, minval=0, maxval=1)
        temp = gcmd.get_int('TEMP', 0, minval=0, maxval=350)       # ENABLE=1: wait for it at the chute first
        if enable is None and not primed:
            raise gcmd.error('arco_ams: ARCO_AMS_FEED needs ENABLE=1, ENABLE=0 or PRIMED=1')
        if m.busy:
            raise gcmd.error('arco_ams: ARCO_AMS_FEED refused - an AMS sequence is still running')
        m.busy = True
        try:
            if primed:
                if not m.feed_primed():
                    gcmd.respond_info('arco_ams: PRIMED=1 ignored - no feeding phase is open')
            elif enable:
                if m.printing():
                    raise gcmd.error('arco_ams: ARCO_AMS_FEED is not for a running print - the print is fed already')
                if m.feeding is not None:
                    gcmd.respond_info('arco_ams: slot %d is feeding already' % m.feeding)
                    return
                m.feed_begin(temp or None)
                self.feed_idle = 0
                self.reactor.update_timer(self.feed_timer, self.reactor.monotonic() + FEED_CHECK)
            elif m.feed_end():
                gcmd.respond_info('arco_ams: feeding ended, the AMS is at rest')
            else:
                gcmd.respond_info('arco_ams: nothing to end - the AMS was not feeding for a macro')
        except motion.MotionError as e:
            self._failed('ARCO_AMS_FEED', e.key, e.slot, e.code)
            raise gcmd.error('arco_ams: ARCO_AMS_FEED: %s' % e)
        finally:
            m.busy = False

    def _feed_tick(self, eventtime):
        """while the AMS feeds for a macro: end it when the macro is gone without having ended it itself"""
        m = self.motion
        if m.feeding is None:
            return self.reactor.NEVER
        if m.printing():
            # a print job has started in between; its start G-code sets the work mode itself
            m.feeding, m.feed_phase = None, False
            return self.reactor.NEVER
        # busy: a G-code command is running (a macro waiting for a temperature moves nothing, but it is not gone),
        # or the toolhead still works off queued moves
        busy = (m.busy or self.gcode.get_mutex().test()
                or m.status('idle_timeout').get('state') == 'Printing')
        self.feed_idle = 0 if busy else self.feed_idle + 1
        if self.feed_idle >= FEED_IDLE_LOOKS:
            self.feed_idle = 0
            log.warning('arco_ams: slot %s still feeding for a macro and the printer is idle - ending it', m.feeding)
            self.gcode.respond_raw('arco_ams: the macro ended without ARCO_AMS_FEED ENABLE=0 - ending the feeding')
            self._run_later('ARCO_AMS_FEED ENABLE=0')
        return eventtime + FEED_CHECK

    # -- Moonraker ---------------------------------------------------------------------------------------------
    def _responsive(self, unit, eventtime):
        """a status frame came, and lately: the poll asks every status_interval s, so three unanswered asks mean the
        AMS went quiet with its port still open (no power on the AMS side). LOAD_FILAMENT / UNLOAD_FILAMENT then go
        straight to the extruder, the display says "not answering" (2026-11-17)"""
        if unit.status is None:
            return False
        if self.status_interval <= 0. or self.motion.busy or unit.status_time is None:
            return True                          # nobody asks / a sequence runs: no age to judge by
        return eventtime - unit.status_time < RESPONSIVE_ASKS * self.status_interval + 1.

    def get_status(self, eventtime):
        u = self.units[0]
        st = u.status
        return {
            'stage': self.stage,
            'port': self.links[0].device,            # where the AMS is: dev_port, or the port it was found on
            'port_released': self.released,
            # whole seconds, and the sensor value in steps of 0.01 (2026-11-27): as raw floats the two counters and
            # the sensor's noise changed this status on every poll, and every web client got a diff four times a second
            'release_left': int(max(0., self.released_until - eventtime)) if self.released else 0,
            'connected': u.open,
            'responsive': self._responsive(u, eventtime),
            'version': u.version['raw'] if u.version else None,
            'entry_state': st['entry_state'] if st else -1,
            'park_state': st['park_state'] if st else -1,
            'active_dev_id': st['active_dev_id'] if st else -1,
            'dev_mode': st['dev_mode_name'] if st else None,
            'slots': u.slots(),
            'units': len(self.units),
            'filament_present': self.sensor.present,
            # a slot number or None as before; loaded_unknown (2026-12-01): filament in the head from a slot not
            # known -- kept out of `loaded`, whose readers take any number for a slot
            'loaded': self.motion.slot,
            'loaded_unknown': self.motion.loaded == motion.UNKNOWN,
            'feeding': self.motion.feeding or 0,     # the slot fed for a macro (ARCO_AMS_FEED), 0 = none
            # the slot of a change that failed and is owed to RESUME, 0 = none (2026-12-14): the display says a
            # resume that runs it takes minutes, not seconds
            'change_owed': (self.motion.pending_change or (0,))[0] or 0,
            'feed_lost': self.motion.feed_lost or '',  # code of a +PAUSE during that feeding, '' = none
            'filament_adc': None if self.sensor.value is None else round(self.sensor.value, 2),
            'filament_watch': self.watch.get_status(),
            'refill': self.watch.refill,
            'tool_map': dict((str(k), v) for k, v in self.tool_map.items()),
            'hot': self.hot is not None,
            'hot_since': int(max(0., eventtime - self.hot_since)) if self.hot is not None else 0,
            # RESUME heats the nozzle back after a long pause (the hook in front of Klipper's resume is in
            # place): _UNBOUND_IDLE_TIMEOUT switches the nozzle off in a pause only when this says so
            'resume_reheat': bool(getattr(self, '_resume_hooked', False)),
            # the highest Z this print job has put material at; _UNBOUND_PARK lifts above it in a pause
            'print_max_z': self.print_max_z,
            # the last failure of a sequence (_failed): the display shows its own sentence for fail_key
            'fail_seq': self.fail_seq,
            'fail_key': self.fail[0],
            'fail_slot': self.fail[1],
            'fail_code': self.fail[2],
            'fail_cmd': self.fail[3],
        }


def setup_adc(mcu_adc, callback):
    """both ADC APIs: Klipper >= 2024 setup_adc_sample(report_time, sample_time, sample_count) +
    setup_adc_callback(callback); older setup_adc_sample(sample_time, sample_count) +
    setup_adc_callback(report_time, callback)"""
    import inspect
    params = inspect.signature(mcu_adc.setup_adc_sample).parameters
    if 'report_time' in params:
        mcu_adc.setup_adc_sample(ADC_REPORT_TIME, ADC_SAMPLE_TIME, ADC_SAMPLE_COUNT)
        mcu_adc.setup_adc_callback(callback)
    else:
        mcu_adc.setup_adc_sample(ADC_SAMPLE_TIME, ADC_SAMPLE_COUNT)
        mcu_adc.setup_adc_callback(ADC_REPORT_TIME, callback)


def load_config(config):
    return ArcoAms(config)
