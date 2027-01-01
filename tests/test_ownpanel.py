"""Offline tests for the host side of our own panel (arcoscreen/ownpanel.py).   py tests/test_ownpanel.py"""
import asyncio
import os
import struct
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from arcoscreen import countries, filebrowser, maint, own_hmi, tftflash, tjc   # noqa: E402
from arcoscreen import settings as settings_mod   # noqa: E402
from arcoscreen import ownmcu, ownpanel, ownsaver                 # noqa: E402
from arcoscreen.ownpanel import OwnScreen                        # noqa: E402
from arcoscreen.panel import Panel                                # noqa: E402


def drain(panel):
    out = []
    while not panel.queue.empty():
        out.append(panel.queue.get_nowait())
    return out


class FakeMoonraker(object):
    def __init__(self, on_notify, on_connect):
        self.calls = []
        self.dirs = {}                       # server.files.get_directory results by path
        self.printer_info = {'state': 'ready', 'state_message': 'Printer is ready'}
        self.klippy_state = 'ready'
        self.fail = set()                    # methods that raise
        self.version_info = {'arco-unleashed': {'version': 'v1.2.0', 'remote_version': 'v1.3.0'},
                             'klipper': {'version': 'v0.12.0-100', 'remote_version': 'v0.12.0-100'},
                             'system': {'package_count': 0}}

    async def call(self, method, params=None, timeout=10):
        self.calls.append((method, params))
        if method in self.fail:
            raise RuntimeError('%s failed' % method)
        if method == 'server.files.get_directory':
            if params['path'] not in self.dirs:
                raise RuntimeError('no such folder')
            return self.dirs[params['path']]
        if method == 'printer.info':
            return dict(self.printer_info)
        if method == 'server.info':
            return {'klippy_state': self.klippy_state}
        if method == 'server.files.metadata':
            return {'estimated_time': 8100, 'filament_total': 12345.0}
        if method == 'machine.update.status':
            return {'version_info': self.version_info}
        if method == 'server.database.get_item':
            return {'value': 'Arco Werkstatt'}
        return {}

    async def run(self):
        pass


class FakeRunner(object):
    """wpa_cli / timedatectl / hostname stand-in; records every argument list"""

    def __init__(self):
        self.cmds = []
        self.scan = ('bssid / frequency / signal level / flags / ssid\n' +
                     ''.join('aa:bb:cc:dd:ee:%02x\t2412\t-%d\t[WPA2-PSK-CCMP][ESS]\tNet%d\n' % (i, 40 + i * 5, i)
                             for i in range(7)))

    async def __call__(self, args, timeout=45):
        self.cmds.append(list(args))
        joined = ' '.join(args)
        if 'scan_results' in joined:
            return 0, self.scan, ''
        if args[-1] == 'status':
            return 0, 'wpa_state=COMPLETED\nssid=Net0\nip_address=192.168.1.50\n', ''
        if 'list_networks' in joined:
            return 0, 'network id / ssid / bssid / flags\n0\tNet0\tany\t[CURRENT]\n1\tOld\tany\t\n', ''
        if args[0] == 'hostname':
            return 0, 'arco\n', ''
        return 0, 'OK\n', ''


async def no_sleep(_):
    return None


class Gate(asyncio.Event):
    """holds a Moonraker call open until set; `fail` makes the call raise"""
    fail = None


class Uart(object):
    def __init__(self):
        self.events = []

    def close(self):
        self.events.append('close')

    def open(self):
        self.events.append('open')


# the real lock file in /tmp belongs to the whole computer: while a flash-script test in another process held it, the
# display took that for an MCU flash and showed no trouble dialog (2026-12-27). A test that names its own file is not
# touched, and one that plays a flash replaces the function anyway.
_lock_held = ownmcu.mcu_lock_held
ownmcu.mcu_lock_held = lambda paths=None: bool(paths) and _lock_held(paths)


def make_screen(tmp, flasher=None):
    panel = Panel(lambda b: None, own_hmi.OBJECTS, own_hmi.PAGES, pace=0)
    panel.coming_max = 0                # this panel never reports a page the host opened (test_stale_page.py does)
    runner = FakeRunner()
    uart = Uart()
    settings = settings_mod.Settings(os.path.join(tmp, 'settings.json'))
    s = OwnScreen(panel, FakeMoonraker, runner=runner, sleep=no_sleep, settings=settings,
                  gcodes=os.path.join(tmp, 'gcodes'), uart=uart, port='/dev/null',
                  flasher=flasher or (lambda port, path, progress: progress(100)),
                  texts_file=os.path.join(tmp, 'arcoscreen_texts.cfg'), look_dir=tmp)      # colour files: never ~
    # not the uptime of the computer the tests run on: within three minutes of its start (WSL) it counted as a
    # printer starting, and the boot bar's loop spun for ever with the tests' sleep (2026-12-23)
    s.fresh_boot = lambda: False
    s.FW_STATE = os.path.join(tmp, 'state', 'display-flash.state')     # and its markers beside it: never ~
    s.FW_MARKER = os.path.join(tmp, 'display.version')
    s.temp_file = os.path.join(tmp, 'arcoscreen_filament.cfg')         # the owner's temperatures: never ~
    s.mounts_file = os.path.join(tmp, 'no-mount-table')               # the stick folders as on a PC, on any OS
    return s, panel, runner, uart


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


def settle():
    run(asyncio.sleep(0.05))


def fake_tft(path, size=4096, w=800, h=480):
    head = bytearray(64)
    head[0:4] = b'\x00\x01CT'
    struct.pack_into('<HH', head, 0x0C, w, h)
    struct.pack_into('<I', head, 0x3C, size)
    with open(path, 'wb') as f:
        f.write(bytes(head) + b'\x00' * (size - 64))


class Protocol(unittest.TestCase):
    def test_event_frame(self):
        p = tjc.FrameParser()
        frames = p.feed(b'@lang:de\xff\xff\xff\x66\x05\xff\xff\xff')
        self.assertEqual([(f.kind, f.value if f.kind == 'event' else f.page) for f in frames],
                         [('event', 'lang:de'), ('page', 5)])

    def test_utf8_event(self):
        frames = tjc.FrameParser().feed('@country:Österreich (AT)'.encode('utf-8') + b'\xff\xff\xff')
        self.assertEqual(frames[0].value, 'country:Österreich (AT)')


class Countries(unittest.TestCase):
    def test_tables(self):
        for lang in countries.LANGS:
            items = countries.dropdown_path(lang).split('\r')
            popular = countries.POPULAR[lang]
            # popular first, a divider without a code, then all countries (2026-11-09)
            self.assertEqual(len(items), len(popular) + 1 + len(countries.COUNTRIES))
            self.assertEqual([countries.code_from_item(i) for i in items[:len(popular)]], list(popular))
            self.assertIsNone(countries.code_from_item(items[len(popular)]))
            self.assertEqual(len(countries.dropdown_path(lang).encode('utf-8')) < 1100, True)   # cb_country path_m
            self.assertEqual(countries.code_from_item(items[countries.default_index(lang)]),
                             countries.DEFAULT_FOR_LANG[lang])
        self.assertEqual(countries.code_from_item('臺灣 (TW)'), 'TW')
        self.assertIsNone(countries.code_from_item('Nowhere'))

    def test_default_zone_first(self):
        self.assertEqual(countries.zones_for('DE', tab_paths=())[0], 'Europe/Berlin')

    def test_no_foreign_zone_from_a_shared_line(self):
        tab = os.path.join(tempfile.mkdtemp(), 'zone1970.tab')
        with open(tab, 'w', encoding='utf-8') as f:
            f.write('# comment\n'
                    'DE\t+5230+01322\tEurope/Berlin\tmost of Germany\n'
                    'CH,DE,LI\t+4723+00832\tEurope/Zurich\tBusingen\n'
                    'US\t+404251-0740023\tAmerica/New_York\tEastern\n'
                    'US\t+415100-0873900\tAmerica/Chicago\tCentral\n')
        self.assertEqual(countries.zones_for('DE', tab_paths=(tab,)), ['Europe/Berlin'])    # Zurich only by Busingen
        self.assertEqual(countries.zones_for('CH', tab_paths=(tab,)), ['Europe/Zurich'])
        self.assertEqual(countries.zones_for('LI', tab_paths=(tab,)), ['Europe/Zurich'])    # no zone of its own
        self.assertEqual(countries.zones_for('US', tab_paths=(tab,))[:2], ['America/New_York', 'America/Chicago'])


class Flow(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()

    def test_lang_country_tz(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.handle('lang:de')
        self.assertEqual(s.lang, 'de')
        panel.page_detected(own_hmi.PAGES['country'])
        drain(panel)
        s.handle('country:open')
        self.assertIn('b_country.txt="  Deutschland (DE)"', drain(panel))     # preselected for German
        # the country button opens the list page: five popular countries, the divider, then all of them
        s.handle('country:pick')
        settle()
        cmds = drain(panel)
        self.assertIn('page list', cmds)
        self.assertIn('b_row1.txt="● Deutschland (DE)"', cmds)
        self.assertIn('b_row2.txt="   Österreich (AT)"', cmds)
        self.assertIn('b_row6.txt="— alle Länder —"', cmds)
        s.handle('list:row 6')                                    # the divider: on to the full list
        settle()
        self.assertEqual(s.lst_page, 1)
        s.lst_page = 0
        s.handle('list:row 2')                                    # Austria
        settle()
        self.assertIn(['/usr/sbin/wpa_cli', '-i', 'wlan0', 'set', 'country', 'AT'], runner.cmds)
        self.assertEqual(s.settings.get('country'), 'AT')
        self.assertEqual(s.settings.get('tz'), 'Europe/Vienna')   # a new country: its main zone
        cmds = drain(panel)
        self.assertIn('page country', cmds)                       # back, with the new texts after the preinit
        self.assertLess(cmds.index('page country'), cmds.index('b_country.txt="  Österreich (AT)"'))
        self.assertIn('b_tz.txt="  Europe/Vienna"', cmds)
        s.handle('tz:Europe/Berlin')                              # an older HMI sends the zone itself
        settle()
        self.assertIn(['sudo', '-n', 'timedatectl', 'set-timezone', 'Europe/Berlin'], runner.cmds)
        self.assertEqual(s.settings.get('tz'), 'Europe/Berlin')

    def test_wifi_list_scroll_and_row(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['wifi'])
        drain(panel)
        s.handle('wifi:list')
        settle()
        cmds = drain(panel)
        self.assertIn('b_row1.txt="● Net0"', cmds)          # the connected network, marked
        self.assertIn('h_scroll.maxval=1', cmds)             # 7 networks -> 2 pages
        self.assertIn('h_scroll.val=1', cmds)                # top end = first page
        self.assertIn('vis p_lock1,1', cmds)
        s.handle('wifi:next')
        cmds = drain(panel)
        self.assertIn('b_row1.txt="  Net5"', cmds)
        self.assertIn('h_scroll.val=0', cmds)
        s.wifi.scroll_to(1)
        self.assertIn('b_row1.txt="● Net0"', drain(panel))
        s.handle('wifi:row 2')
        settle()
        cmds = drain(panel)
        self.assertIn('page wifipw', cmds)
        self.assertIn('wifipw.t_ssid.txt="Net1"', cmds)

    def test_usb_update(self):
        flashed = []
        s, panel, runner, uart = make_screen(self.tmp, flasher=lambda port, path, prog: flashed.append(path))
        panel.page_detected(own_hmi.PAGES['system'])
        s.handle('system:usb')
        settle()
        self.assertIn('t_body.txt="Auf dem USB-Stick liegt keine .tft-Datei."' if s.lang == 'de' else
                      't_body.txt="There is no .tft file on the USB stick."', drain(panel))
        os.makedirs(os.path.join(self.tmp, 'gcodes', 'USB'))
        tft = os.path.join(self.tmp, 'gcodes', 'USB', 'arco-unbound-0.3.1.tft')
        fake_tft(tft)
        s.handle('system:usb')
        settle()
        cmds = drain(panel)
        self.assertTrue(any('arco-unbound-0.3.1.tft' in c for c in cmds), cmds)
        s.handle('confirm:yes')
        settle()
        self.assertEqual(flashed, [tft])
        self.assertEqual(uart.events, ['close', 'open'])

    def test_bad_tft_refused(self):
        s, panel, runner, _ = make_screen(self.tmp)
        os.makedirs(os.path.join(self.tmp, 'gcodes', 'USB'))
        fake_tft(os.path.join(self.tmp, 'gcodes', 'USB', 'other.tft'), w=480, h=272)
        panel.page_detected(own_hmi.PAGES['system'])
        s.handle('system:usb')
        settle()
        # the owner's sentence for tftflash's "wrong resolution" (update.FLASH_WHY, 2026-11-27)
        self.assertTrue(any('800x480' in c and 'resolution' not in c for c in drain(panel)))
        self.assertIsNone(s.pending)

    def test_system_update_and_info(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['system'])
        s.handle('system:info')
        settle()
        cmds = drain(panel)
        self.assertIn('t_v2.txt="v1.2.0"', cmds)
        self.assertIn('system.t_v5.txt="Arco Werkstatt"', cmds)       # global: the keyboard writes into it
        self.assertIn('t_v4.txt="192.168.1.50   arco.local"', cmds)     # where Mainsail answers
        s.handle('system:update')
        settle()
        self.assertTrue(any('Unbound kit: v1.2.0 → v1.3.0' in c for c in drain(panel)))    # owner names (U11)
        s.handle('confirm:yes')
        settle()
        self.assertIn(('machine.update.upgrade', {'name': 'arco-unleashed'}), s.mr.calls)
        self.assertNotIn(('machine.update.full', None), s.mr.calls)

    def update_run(self, s, panel):
        """start the update with one gate per component; returns (gates, body())"""
        gates = {}
        real = s.mr.call

        async def call(method, params=None, timeout=10):
            if method == 'machine.update.upgrade':
                s.mr.calls.append((method, params))
                gates[params['name']] = g = Gate()
                await g.wait()
                if g.fail:
                    raise RuntimeError(g.fail)
                return 'ok'
            return await real(method, params, timeout)
        s.mr.call = call
        panel.page_detected(own_hmi.PAGES['system'])
        s.handle('system:update')
        settle()
        if len([1 for v in s.mr.version_info.values() if v.get('package_count') or v.get('remote_version')]) > 1:
            panel.page_detected(own_hmi.PAGES['list'])           # more than one: the list (2027-01-01), all of them
            for n in range(2, len(s.lst_items) + 1):
                s.handle('list:row %d' % n)
                settle()
            s.handle('list:row 1')
            settle()
        s.handle('confirm:yes')
        settle()
        return gates, lambda: s.panel.desired.get(('confirm', 't_body', 'txt')).replace('\\r', '\r')

    def test_system_update_shows_step_percent_and_warning(self):
        """one component at a time, in Moonraker's order: Update x of y, the whole run in percent, 'do not switch off'"""
        s, panel, runner, _ = make_screen(self.tmp)
        s.mr.version_info = {'moonraker': {'version': 'v1', 'remote_version': 'v2'},
                             'Spoolman': {'version': 'v1', 'remote_version': 'v2'},
                             'klipper': {'version': 'v1', 'remote_version': 'v2'},
                             'system': {'package_count': 27}}
        gates, body = self.update_run(s, panel)
        self.assertEqual(s.upd_prog['names'], ['system', 'Spoolman', 'klipper', 'moonraker'])
        self.assertEqual(list(gates), ['system'])                             # one at a time
        self.assertIn('Update 1 of 4: System', body())
        self.assertIn('\r0 %\r', body())
        self.assertIn('do not switch off', body())
        s.on_notify('notify_update_response', [{'application': 'system', 'message': 'Downloading 50%'}])
        self.assertIn('\r12 %\r', body())                                     # half of the first of four
        s.on_notify('notify_update_response', [{'application': 'system', 'message': 'Installing 10%'}])
        self.assertIn('\r12 %\r', body())                                     # never backwards
        gates['system'].set()
        settle()
        self.assertEqual(list(gates), ['system', 'Spoolman'])
        self.assertIn('Update 2 of 4: Spoolman', body())
        self.assertIn('\r25 %\r', body())
        gates['Spoolman'].set()
        settle()
        gates['klipper'].set()
        settle()
        s.on_notify('notify_update_response', [{'application': 'moonraker', 'message': 'done 100%'}])
        self.assertIn('Update 4 of 4: Moonraker', body())
        self.assertIn('\r99 %\r', body())                                     # 100 only at the end
        gates['moonraker'].set()
        settle()
        self.assertIsNone(s.upd_prog)
        self.assertNotIn('do not switch off', body())                         # the finished page
        s.on_notify('notify_update_response', [{'application': 'x', 'message': 'late line'}])    # no crash after

    def test_system_update_stops_at_a_failed_step_but_not_at_moonrakers_restart(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.mr.version_info = {'moonraker': {'version': 'v1', 'remote_version': 'v2'},
                             'Spoolman': {'version': 'v1', 'remote_version': 'v2'}}
        gates, body = self.update_run(s, panel)
        gates['Spoolman'].fail = 'pip failed'
        gates['Spoolman'].set()
        settle()
        self.assertEqual(list(gates), ['Spoolman'])                           # nothing after a failure
        self.assertIn('pip failed', body())
        s.mr.version_info = {'moonraker': {'version': 'v1', 'remote_version': 'v2'}}
        gates, body = self.update_run(s, panel)
        s.mr.version_info = {'moonraker': {'version': 'v2', 'remote_version': 'v2'}}    # it came back updated
        gates['moonraker'].fail = 'connection lost'
        gates['moonraker'].set()
        settle()
        self.assertIsNone(s.upd_prog)
        self.assertNotIn('connection lost', body())

    def test_printer_name_typed(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['system'])
        s.handle('system:info')
        settle()
        s.handle('num:system name')
        s.handle('system:info')                       # back from the keyboard: the system preinit asks for info
        s._getters.pop(0).callback('Arco Keller ')
        settle()
        self.assertIn(('server.database.post_item', {'namespace': 'mainsail', 'key': 'general.printername',
                                                     'value': 'Arco Keller'}), s.mr.calls)

    def test_printer_name_offered_at_the_end_of_setup(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['wifi'])
        drain(panel)
        s.handle('setup:done')
        cmds = drain(panel)
        self.assertIn('page confirm', cmds)
        self.assertIn('t_title.txt="Name your printer"', cmds)
        self.assertIn('b_no.txt="Later"', cmds)
        s.handle('confirm:yes')
        settle()
        cmds = drain(panel)
        self.assertIn('kbd.va_cmp.val=system.t_v5.id', cmds)
        self.assertIn('page kbd', cmds)
        panel.page_detected(own_hmi.PAGES['system'])
        s.handle('system:info')                       # OK on the keyboard lands on the System page
        s._getters.pop(0).callback('Arco Werkstatt')
        settle()
        self.assertIn(('server.database.post_item', {'namespace': 'mainsail', 'key': 'general.printername',
                                                     'value': 'Arco Werkstatt'}), s.mr.calls)

    def test_printer_name_unchanged_not_saved(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['system'])
        s.handle('system:info')
        settle()
        s.handle('num:system name')
        s.handle('system:info')
        s._getters.pop(0).callback('Arco Werkstatt')        # keyboard closed or OK without a change
        settle()
        self.assertFalse(any(m == 'server.database.post_item' for m, _ in s.mr.calls))

    def test_update_refused_while_printing(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.state['print_stats'] = {'state': 'printing'}
        panel.page_detected(own_hmi.PAGES['system'])
        s.handle('system:update')
        settle()
        self.assertFalse(any(m == 'machine.update.status' for m, _ in s.mr.calls))

    def test_confirm_no_goes_back(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['system'])
        s.confirm('t', 'b', action=None)
        drain(panel)
        s.handle('confirm:no')
        self.assertIn('page system', drain(panel))

    def test_hidden_confirm_buttons_are_painted_over(self):
        """the button shapes are in the page picture: a notice with one button (or none) covers the others"""
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['system'])
        card = s.colour('card')
        no, yes = 'fill 156,314,238,76,%d' % card, 'fill 406,314,238,76,%d' % card     # box + its outline
        s.confirm('t', 'b', action=None)                  # a question: both buttons stay
        out = drain(panel)
        self.assertFalse([c for c in out if c.startswith('fill ')])
        s.confirm('t', 'b', yes=False)                    # a notice: only "Close"
        out = drain(panel)
        self.assertIn(yes, out)
        self.assertNotIn(no, out)
        self.assertGreater(out.index(yes), out.index('vis b_yes,0'))      # after the panel redrew that area
        s.confirm('t', 'b', buttons=False)                # something is running: no button at all
        out = drain(panel)
        self.assertIn(no, out)
        self.assertIn(yes, out)
        panel.page_detected(own_hmi.PAGES['home'])        # the page comes back by itself, e.g. after the saver
        drain(panel)
        panel.page_detected(own_hmi.PAGES['confirm'])
        out = drain(panel)
        self.assertGreater(out.index(no), out.index('vis b_no,0'))
        self.assertGreater(out.index(yes), out.index('vis b_yes,0'))
        s.confirm('t', 'b', action=None)                  # a question again: the buttons are drawn from the picture
        out = drain(panel)
        self.assertIn('vis b_yes,1', out)
        self.assertFalse([c for c in out if c.startswith('fill ')])

    def test_factory_reset(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.settings.set('lang', 'de')
        s.handle('system:factory_reset')
        settle()
        wpa = [' '.join(c[3:]) for c in runner.cmds if c[0].endswith('wpa_cli')]
        self.assertIn('remove_network 0', wpa)
        self.assertIn('remove_network 1', wpa)
        self.assertIn('set country 00', wpa)
        self.assertFalse(os.path.exists(s.settings.path))
        self.assertIn(('server.database.delete_item', {'namespace': 'mainsail', 'key': 'general.printername'}),
                      s.mr.calls)

    def test_home_temps(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['home'])
        drain(panel)
        s.merge({'extruder': {'temperature': 214.6, 'target': 240}, 'heater_bed': {'temperature': 60.2, 'target': 60}})
        cmds = drain(panel)
        self.assertIn('t_noz.txt="215 / 240°"', cmds)
        self.assertIn('t_bed.txt="60 / 60°"', cmds)


class ThemeConsoleSaver(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()

    def test_theme_offsets_icons(self):
        s, panel, runner, _ = make_screen(self.tmp)
        block = own_hmi.PICTURES['block']
        panel.page_detected(own_hmi.PAGES['home'])
        drain(panel)
        self.assertEqual(own_hmi.PICTURES['themes'], ['unleashed', 'graphit', 'flexit'])
        s.handle('theme:1')
        self.assertEqual(s.theme, 1)
        wifi_off = own_hmi.PICTURES['icons']['wifi_off']
        self.assertIn('p_wifi.pic=%d' % (wifi_off + block), drain(panel))
        s.handle('theme:3')                                  # there is no fourth one -> default theme
        self.assertEqual(s.theme, 0)
        s.handle('theme:9')                                  # out of range -> default theme
        self.assertEqual(s.theme, 0)

    def test_light_button_lit(self):
        from arcoscreen.light import Light
        s, panel, runner, _ = make_screen(self.tmp)
        s.light = Light(dry_run=True)
        s.light.on = False
        s.handle('theme:1')
        panel.page_detected(own_hmi.PAGES['home'])
        drain(panel)
        lit = own_hmi.PICTURES['light_on_base'] + 1
        s.handle('nav:light')
        settle()
        self.assertTrue(s.light.on)
        self.assertIn('b_light.picc=%d' % lit, drain(panel))
        panel.page_detected(own_hmi.PAGES['settings'])        # every page change: the preinit drew it unlit
        self.assertIn('b_light.picc=%d' % lit, drain(panel))
        s.handle('nav:light')
        settle()
        self.assertFalse(s.light.on)
        self.assertIn('b_light.picc=settings.pic', drain(panel))
        panel.page_detected(own_hmi.PAGES['system'])
        self.assertFalse(any(c.startswith('b_light.picc') for c in drain(panel)))

    def test_light_is_klippers_pin(self):
        """no light given: the button sends SET_PIN, and the bulb follows Klipper's pin (Mainsail's switch too)"""
        from arcoscreen.light import KlipperLight
        s, panel, runner, _ = make_screen(self.tmp)
        self.assertIsInstance(s.light, KlipperLight)
        s.handle('theme:1')
        panel.page_detected(own_hmi.PAGES['home'])
        drain(panel)
        lit = own_hmi.PICTURES['light_on_base'] + 1
        s.merge({'output_pin chamber_light': {'value': 0.0}})
        s.handle('nav:light')
        settle()
        scripts = [p['script'] for m, p in s.mr.calls if m == 'printer.gcode.script']
        self.assertIn('SET_PIN PIN=chamber_light VALUE=1', scripts)
        self.assertIn('b_light.picc=%d' % lit, drain(panel))
        s.merge({'output_pin chamber_light': {'value': 0.0}})       # switched off in Mainsail
        self.assertIn('b_light.picc=home.pic', drain(panel))
        s.merge({'output_pin chamber_light': {'value': 1.0}})       # and on again
        self.assertIn('b_light.picc=%d' % lit, drain(panel))

    def light_screen(self, boot='boot-1'):
        s, panel, runner, _ = make_screen(self.tmp)
        s.BOOT_ID = os.path.join(self.tmp, 'boot_id')
        with open(s.BOOT_ID, 'w') as f:
            f.write(boot + '\n')
        s.merge({'output_pin chamber_light': {'value': 0.0}})
        return s, panel

    def light_scripts(self, s):
        return [p['script'] for m, p in s.mr.calls if m == 'printer.gcode.script' and 'chamber_light' in p['script']]

    def test_light_stays_off_at_start_by_default(self):
        s, panel = self.light_screen()
        run(s.light_at_boot())
        self.assertEqual(self.light_scripts(s), [])

    def test_light_on_once_per_system_start(self):
        s, panel = self.light_screen()
        s.settings.set('light_boot', True)
        run(s.light_at_boot())
        self.assertEqual(self.light_scripts(s), ['SET_PIN PIN=chamber_light VALUE=1'])
        s.merge({'output_pin chamber_light': {'value': 0.0}})       # switched off later; then a Klipper restart
        run(s.light_at_boot())
        self.assertEqual(len(self.light_scripts(s)), 1)            # same boot: not again
        with open(s.BOOT_ID, 'w') as f:
            f.write('boot-2\n')                                    # the next system start
        run(s.light_at_boot())
        self.assertEqual(len(self.light_scripts(s)), 2)

    def test_light_comes_back_after_a_klipper_restart(self):
        """2026-11-20: on before the restart, off after it (output_pin starts at 0) -- now on again"""
        s, panel = self.light_screen()
        s.settings.set('light_boot_id', 'boot-1')                 # this start is handled already
        s.merge({'output_pin chamber_light': {'value': 1.0}})
        s.on_notify('notify_klippy_disconnected', [])
        s.merge({'output_pin chamber_light': {'value': 0.0}})       # Klipper back, the pin at its start value
        run(s.light_back())
        self.assertEqual(self.light_scripts(s), ['SET_PIN PIN=chamber_light VALUE=1'])
        run(s.light_back())                                         # once only
        self.assertEqual(len(self.light_scripts(s)), 1)

    def test_light_off_before_the_restart_stays_off(self):
        s, panel = self.light_screen()
        s.on_notify('notify_klippy_disconnected', [])
        run(s.light_back())
        self.assertEqual(self.light_scripts(s), [])

    def test_firmware_restart_keeps_the_state_before_the_shutdown(self):
        s, panel = self.light_screen()
        s.merge({'output_pin chamber_light': {'value': 1.0}})
        s.on_notify('notify_klippy_shutdown', [])
        s.merge({'output_pin chamber_light': {'value': 0.0}})       # shutdown_value
        s.on_notify('notify_klippy_disconnected', [])
        run(s.light_back())
        self.assertEqual(self.light_scripts(s), ['SET_PIN PIN=chamber_light VALUE=1'])

    def test_switching_it_on_waits_for_the_next_start(self):
        s, panel = self.light_screen()
        run(s.light_at_boot())                                     # this start is handled with the switch off
        s.settings.set('light_boot', True)
        run(s.light_at_boot())                                     # a Klipper restart in the same boot
        self.assertEqual(self.light_scripts(s), [])

    def test_light_boot_switch_on_the_settings_page(self):
        s, panel = self.light_screen()
        panel.page_detected(own_hmi.PAGES['settings'])
        cmds = drain(panel)
        self.assertTrue(any('"Light on"' in c for c in cmds), cmds)
        self.assertTrue(any('"at start"' in c for c in cmds))
        x, y, w, h = s.LIGHT_BOOT
        s.on_frame(tjc.Frame('xy', b'', x=x + w // 2, y=y + h // 2, pressed=False))
        self.assertTrue(s.settings.get('light_boot'))
        self.assertTrue(any(c.startswith('line ') for c in drain(panel)))     # the tick
        s.on_frame(tjc.Frame('xy', b'', x=x + w // 2, y=y + h // 2, pressed=False))
        self.assertFalse(s.settings.get('light_boot'))
        s.on_frame(tjc.Frame('xy', b'', x=x + w // 2, y=y + h + 40, pressed=False))   # the slider below: nothing
        self.assertFalse(s.settings.get('light_boot'))

    def test_console(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['console'])
        drain(panel)
        s.handle('console:open')
        self.assertTrue(any(c.startswith('t_out.txt=') and 'G28' in c for c in drain(panel)))
        s.handle('console:send G28 X')
        settle()
        self.assertIn(('printer.gcode.script', {'script': 'G28 X'}), s.mr.calls)
        s.on_notify('notify_gcode_response', ['// homing done'])
        cmds = drain(panel)
        self.assertIn('console.t_cmd.txt=""', cmds)
        self.assertTrue(any('$ G28 X' in c and '// homing done' in c for c in cmds), cmds)
        s.handle('console:hist')
        self.assertIn('console.t_cmd.txt="G28 X"', drain(panel))

    def test_restart_buttons(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['console'])
        drain(panel)
        s.handle('console:open')
        cmds = drain(panel)
        self.assertIn('b_krst.txt="Restart Klipper"', cmds)
        self.assertIn('b_frst.txt="Restart firmware"', cmds)
        s.handle('console:fwrestart')
        cmds = drain(panel)
        self.assertIn('t_title.txt="Restart the firmware?"', cmds)
        self.assertIn('p_worm.pic=%d' % own_hmi.PICTURES['think_base'], cmds)
        s.handle('confirm:yes')
        settle()
        self.assertIn(('printer.firmware_restart', None), s.mr.calls)
        s.handle('console:restart')
        s.handle('confirm:no')                                # cancelled: nothing sent, back to the console
        self.assertNotIn(('printer.restart', None), s.mr.calls)
        self.assertIn('page console', drain(panel))
        s.state['print_stats'] = {'state': 'paused'}
        s.handle('console:restart')
        self.assertIn('t_title.txt="Print paused"', drain(panel))     # the paused wording (2026-11-27)
        s.handle('confirm:yes')
        settle()
        self.assertNotIn(('printer.restart', None), s.mr.calls)

    def test_host_page_change_wakes_the_saver(self):
        """audit 2026-11-09: a dialog or the printing page opened by the host restores brightness and sleep"""
        s, panel, runner, _ = make_screen(self.tmp)
        s.settings.set('sleep', 60)
        panel.page_detected(own_hmi.PAGES['home'])
        s.last_touch = time.monotonic() - 61
        s.saver_tick(time.monotonic())
        self.assertTrue(s.saver)
        s.asleep = True
        drain(panel)
        s.confirm('Done', 'body', yes=False)              # e.g. the end-of-print dialog
        panel.page_detected(own_hmi.PAGES['confirm'])
        cmds = drain(panel)
        self.assertIn('sleep=0', cmds)
        self.assertIn('dim=boot.va_dim.val', cmds)
        self.assertFalse(s.saver or s.asleep)
        self.assertEqual(s.confirm_back, 'home')          # not back to the saver

    def test_setup_done_asks_for_the_name_only_once(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.handle('setup:done')
        self.assertIn('page confirm', drain(panel))
        panel.page_detected(own_hmi.PAGES['wifi'])
        drain(panel)
        s.handle('setup:done')                            # Settings -> Wi-Fi -> Done later on
        self.assertNotIn('page confirm', drain(panel))

    def test_ams_page_before_klipper_is_ready(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.handle('ams:open')                              # no subscribe() yet: no AttributeError
        s.handle('wifi:row x')                            # malformed arguments are ignored
        s.handle('settings:sleep x')
        s.handle('move:step x')

    def test_wifi_page_always_scans(self):
        """2026-11-09: wpa_supplicant's cache often lists only the own network; opening the page scans"""
        s, panel, runner, _ = make_screen(self.tmp)
        s.handle('wifi:list')
        settle()
        self.assertIn('scan', [c[-1] for c in runner.cmds])

    def test_saver_adopted_after_a_host_restart(self):
        """a panel already on the saver page (host restarted) keeps getting its clock"""
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['saver'])
        self.assertTrue(s.saver)
        self.assertTrue(any(c.startswith('t_clock.txt=') for c in drain(panel)))

    def test_saver_kind_pill_cycles(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['theme'])
        self.assertTrue(any('Saver: Bookworm' in c for c in drain(panel)))
        x, y, w, h = s.SAVER_PICK
        for kind in ('clock', 'logo', 'bounce', 'worm'):
            s.on_frame(tjc.Frame('xy', b'', x=x + w // 2, y=y + h // 2, pressed=False))
            self.assertEqual(s.saver_kind(), kind)
        self.assertTrue(any('Saver: Bookworm' in c for c in drain(panel)))

    def test_bouncing_saver_draws_and_fills(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.settings.set('saver_kind', 'logo')
        panel.page_detected(own_hmi.PAGES['home'])
        s.enter_saver()
        panel.page_detected(own_hmi.PAGES['saver'])
        for _ in range(4):
            settle()
        cmds = drain(panel)
        self.assertIn('vis p_worm,0', cmds)
        pics = [c for c in cmds if c.startswith('pic ') and c.endswith(',468')]
        self.assertTrue(pics)
        s.wake_saver()
        settle()
        self.assertFalse(s.saver)

    def test_the_logo_saver_knows_the_size_of_the_picture_in_the_display(self):
        """display 0.7.1 holds a new logo, 270 x 130; up to 0.7.0 the picture was 320 x 92"""
        for version, size in (('0.7.1', (270, 130)), ('0.7.0', (320, 92)), ('', (320, 92))):
            s, panel, runner, _ = make_screen(self.tmp)
            s.panel_fw = version
            s.settings.set('saver_kind', 'logo')
            panel.page_detected(own_hmi.PAGES['home'])
            s.enter_saver()
            panel.page_detected(own_hmi.PAGES['saver'])
            for _ in range(4):
                settle()
            self.assertTrue(any(c.startswith('pic ') and c.endswith(',468') for c in drain(panel)))
            self.assertEqual(s._sprite_box[2:], size, version)
            s.wake_saver()
            settle()

    def test_drifting_saver_shows_the_clock_clear_of_the_sprite(self):
        """2026-11-14: the clock on the drifting savers too, at a random spot, the sprite never over it"""
        s, panel, runner, _ = make_screen(self.tmp)
        s.settings.set('saver_kind', 'bounce')
        panel.page_detected(own_hmi.PAGES['home'])
        s.enter_saver()
        panel.page_detected(own_hmi.PAGES['saver'])
        for _ in range(4):
            settle()
        cmds = drain(panel)
        self.assertIn('vis t_clock,1', cmds)
        self.assertTrue(any(c.startswith('t_clock.txt=') for c in cmds))
        self.assertTrue(any(c.startswith('t_clock.x=') for c in cmds))
        box = s._clock_box
        pid, w, h = ownsaver.SAVER_SPRITES['bounce']
        for c in cmds:
            if c.startswith('pic ') and c.endswith(',%d' % pid):
                x, y = (int(v) for v in c[4:].split(',')[:2])
                self.assertFalse(ownsaver.overlap((x, y, w, h), box), (c, box))
        before = box
        s.render_saver(move=True)                    # a minute on: the clock jumps somewhere else
        self.assertEqual(len(s._clock_box), 4)
        self.assertTrue(0 <= s._clock_box[0] <= ownsaver.SCREEN_W - s._clock_box[2])
        self.assertIsNotNone(before)
        s.wake_saver()
        settle()

    def test_drift_is_slow_and_bounces_off_edges_and_the_clock(self):
        import math
        import random
        random.seed(7)
        w, h = 138, 170
        clock = (300, 150, 500, 170)
        for trial in range(20):
            a = random.uniform(0, 2 * math.pi)
            step = ownsaver.BOUNCE_SPEED / ownsaver.BOUNCE_FPS
            self.assertLessEqual(step * ownsaver.BOUNCE_FPS, 24.0)     # slow: px per second
            self.assertLessEqual(step, 5.0)                            # and no jumps at 4 frames per second
            vx, vy = step * math.cos(a), step * math.sin(a)
            fx, fy = 0.0, 0.0
            for _ in range(4000):
                vx, vy = ownsaver.bounce_step(fx, fy, vx, vy, w, h, clock)
                fx, fy = fx + vx, fy + vy
                box = (round(fx), round(fy), w, h)
                self.assertTrue(0 <= box[0] <= ownsaver.SCREEN_W - w and 0 <= box[1] <= ownsaver.SCREEN_H - h, box)
                self.assertFalse(ownsaver.overlap(box, clock), (trial, box))

    def test_clock_saver_hides_the_worm(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.settings.set('saver_kind', 'clock')
        panel.page_detected(own_hmi.PAGES['home'])
        s.enter_saver()
        panel.page_detected(own_hmi.PAGES['saver'])
        s.render_saver()
        cmds = drain(panel)
        self.assertIn('vis p_worm,0', cmds)
        self.assertTrue(any(c.startswith('t_clock.txt=') for c in cmds))

    def test_first_setup_ends_with_calibrate_tip(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['setup'])
        s.handle('setup:done')
        self.assertIn('t_title.txt="Name your printer"', drain(panel))
        s.handle('confirm:no')                                   # Later
        settle()
        cmds = drain(panel)
        self.assertIn('t_title.txt="All set!"', cmds)
        self.assertIn('b_yes.txt="Calibrate"', cmds)
        s.handle('confirm:yes')
        settle()
        self.assertIn('page calib', drain(panel))
        s.handle('setup:done')                                   # not the first setup any more: nothing
        self.assertFalse(any('Name your printer' in c for c in drain(panel)))

    def test_display_off_modes(self):
        """settings 'screen_off': idle (not while printing), never (a new installation), always"""
        def off_after(mode, printing):
            s, panel, runner, _ = make_screen(self.tmp)
            if mode:
                s.settings.set('screen_off', mode)
            panel.page_detected(own_hmi.PAGES['home'])
            s.state['print_stats'] = {'state': 'printing' if printing else 'standby'}
            s.enter_saver()
            s.saver_since -= ownsaver.SAVER_OFF_AFTER + 1
            drain(panel)
            s.saver_tick(time.monotonic())
            return 'sleep=1' in drain(panel)
        self.assertFalse(off_after(None, False))
        self.assertTrue(off_after('idle', False))
        self.assertFalse(off_after(None, True))
        self.assertFalse(off_after('never', False))
        self.assertTrue(off_after('always', True))
        s, panel, runner, _ = make_screen(self.tmp)
        s.settings.set('screen_off', 'never')                     # the screens above share one settings file
        seen = []
        for _ in ownpanel.SCREEN_OFF_CHOICES:                     # the button cycles through the standby choices
            s.handle('settings:off')
            seen.append(s.standby_choice())
        self.assertEqual(seen, list(ownpanel.SCREEN_OFF_CHOICES[1:]) + [ownpanel.SCREEN_OFF_CHOICES[0]])

    def test_a_new_installation_has_the_screensaver_but_no_standby(self):
        path = os.path.join(self.tmp, 'new', 'settings.json')
        fresh = settings_mod.Settings(path)
        self.assertEqual(fresh.get('screen_off'), 'never')
        self.assertIsNone(fresh.get('sleep'))                     # the code's default: the screensaver after 5 minutes
        fresh.set('lang', 'de')
        self.assertEqual(settings_mod.Settings(path).get('screen_off'), 'never')    # kept after the restart
        with open(path, 'w') as f:
            f.write('{"lang": "de"}')                             # a printer from before: as it was
        self.assertIsNone(settings_mod.Settings(path).get('screen_off'))

    def test_standby_time_is_used(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.settings.set('screen_off', 'idle')
        s.settings.set('off_after', 1800)
        panel.page_detected(own_hmi.PAGES['home'])
        s.enter_saver()
        s.saver_since -= 700                                      # past the old fixed 600 s, before 1800 s
        drain(panel)
        s.saver_tick(time.monotonic())
        self.assertNotIn('sleep=1', drain(panel))
        s.saver_since -= 1200
        s.saver_tick(time.monotonic())
        self.assertIn('sleep=1', drain(panel))

    def test_saver_enters_moves_and_wakes(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.settings.set('sleep', 60)
        panel.page_detected(own_hmi.PAGES['home'])
        drain(panel)
        now = time.monotonic()
        s.last_touch = now - 30
        s.saver_tick(now)
        self.assertFalse(s.saver)
        s.last_touch = now - 61
        s.saver_tick(now)
        cmds = drain(panel)
        self.assertTrue(s.saver)
        for c in ('boot.va_back.val=dp', 'boot.va_dim.val=dim', 'page saver', 'dim=12'):
            self.assertIn(c, cmds)
        sp = own_hmi.PICTURES['saver']
        self.assertTrue(any(c in ('p_worm.pic=%d' % sp['read'], 'p_worm.pic=%d' % sp['sleep']) for c in cmds), cmds)
        s.settings.set('theme', 1)                            # Graphit: the saver worm is theme 0's (display 0.6.3)
        s.saver_moved -= 61                                   # a minute later the parts move
        s.saver_tick(time.monotonic())
        cmds = drain(panel)
        self.assertTrue(any(c.startswith('p_worm.x=') for c in cmds))
        # no picture of the Graphit block (the panel sends nothing at all for an unchanged picture)
        self.assertEqual([c for c in cmds if c.startswith('p_worm.pic=')
                          and c not in ('p_worm.pic=%d' % sp['read'], 'p_worm.pic=%d' % sp['sleep'])], [])
        s.settings.set('theme', 0)
        s.state['print_stats'] = {'state': 'printing'}
        s.merge({'print_stats': {'state': 'paused'}})         # a pause wakes the panel
        cmds = drain(panel)
        self.assertIn('page boot.va_back.val', cmds)
        self.assertIn('dim=boot.va_dim.val', cmds)
        self.assertFalse(s.saver)

    def test_saver_backlight_off_and_wake_frame(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.settings.set('screen_off', 'idle')
        panel.page_detected(own_hmi.PAGES['settings'])
        s.last_touch = time.monotonic() - 1000
        s.saver_tick(time.monotonic())
        s.saver_since -= 700
        drain(panel)
        s.saver_tick(time.monotonic())
        self.assertIn('sleep=1', drain(panel))
        s.on_frame(tjc.parse_frame(b'\x87'))                 # the panel woke itself on the touch
        cmds = drain(panel)
        self.assertNotIn('sleep=0', cmds)
        self.assertIn('page boot.va_back.val', cmds)
        self.assertFalse(s.saver or s.asleep)

    def test_saver_tap_on_component_wakes(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['home'])
        s.last_touch = time.monotonic() - 1000
        s.saver_tick(time.monotonic())
        drain(panel)
        s.on_frame(tjc.parse_frame(bytes.fromhex('68019000c800')))   # touch released at 400,200
        self.assertIn('page boot.va_back.val', drain(panel))
        self.assertFalse(s.saver)

    def test_saver_never_over_keyboard(self):
        s, panel, runner, _ = make_screen(self.tmp)
        panel.page_detected(own_hmi.PAGES['kbd'])
        s.last_touch = time.monotonic() - 10000
        s.saver_tick(time.monotonic())
        self.assertFalse(s.saver)


class Maintenance(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()
        self.now = [1000000.0]
        self.m = maint.Maintenance(settings_mod.Settings(os.path.join(self.tmp, 's.json')), clock=lambda: self.now[0])

    def test_counts_from_first_sight_not_from_the_past(self):
        self.m.update_total(5000 * 3600)                     # a printer with 5000 h history: nothing due yet
        self.assertEqual(self.m.due(), [])
        self.m.update_total(5199 * 3600)
        self.assertEqual(self.m.due(), [])
        self.m.update_total(5200 * 3600)                     # 200 h: rails cleaning and belts
        self.assertEqual(self.m.due(), [0, 2])

    def test_done_toggle_interval_snooze_days(self):
        self.m.update_total(0)
        self.m.update_total(600 * 3600)
        self.assertEqual(self.m.due(), [0, 1, 2])
        self.m.done([0])
        self.m.toggle(2)                                     # belts switched off
        self.assertEqual(self.m.due(), [1])
        self.m.snooze([1])
        self.assertEqual(self.m.due(), [])
        self.m.update_total(611 * 3600)                      # 10 more hours -> back
        self.assertEqual(self.m.due(), [1])
        self.m.cycle_interval(1)                             # 500 -> 1000 h
        self.assertEqual(self.m.task(1)[1]['hours'], 1000)
        self.m.done([1])
        self.now[0] += 181 * 86400                           # grease ages: 6 months without printing
        self.assertEqual(self.m.due(), [1])


class MaintenancePanel(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()

    def test_page_and_reminder(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.klippy = 'ready'
        totals = {'v': 100 * 3600}

        async def call(method, params=None, timeout=10):
            s.mr.calls.append((method, params))
            if method == 'server.history.totals':
                return {'job_totals': {'total_print_time': totals['v']}}
            return {}
        s.mr.call = call
        run(s.refresh_print_total())
        panel.page_detected(own_hmi.PAGES['maint'])
        drain(panel)
        s.handle('maint:open')
        cmds = drain(panel)
        base = own_hmi.PICTURES['maint_base']
        self.assertIn('b_iv1.txt="200 h"', cmds)
        self.assertIn('p_chk1.pic=%d' % (base + 9), cmds)
        self.assertIn('t_st2.txt="%s"' % s.msg('m_left_days', 500, 180), cmds)
        s.handle('maint:toggle 3')
        self.assertIn('p_chk3.pic=%d' % (base + 8), drain(panel))
        s.handle('maint:interval 1')
        self.assertIn('b_iv1.txt="300 h"', drain(panel))
        # 500 h later on home, not printing: the reminder with the worker worm
        totals['v'] = 600 * 3600
        run(s.refresh_print_total())
        panel.page_detected(own_hmi.PAGES['home'])
        drain(panel)
        self.assertTrue(s.maint_reminder())
        cmds = drain(panel)
        self.assertIn('page confirm', cmds)
        self.assertIn('vis p_worm,1', cmds)
        self.assertIn('p_worm.pic=%d' % own_hmi.PICTURES['worker_base'], cmds)
        self.assertEqual(s.maint.due(), [0, 1])               # belts are off
        s.handle('confirm:no')                                # put off
        self.assertEqual(s.maint.due(), [])
        totals['v'] = 611 * 3600
        run(s.refresh_print_total())
        panel.page_detected(own_hmi.PAGES['home'])
        self.assertTrue(s.maint_reminder())
        s.handle('confirm:yes')                               # done: counters restart
        settle()
        self.assertEqual(s.maint.due(), [])
        self.assertEqual(round(s.maint.used_hours(0)), 0)

    def test_no_reminder_while_printing_or_on_keyboard(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.maint.update_total(0)
        s.maint.update_total(900 * 3600)
        panel.page_detected(own_hmi.PAGES['home'])
        s.state['print_stats'] = {'state': 'printing'}
        self.assertFalse(s.maint_reminder())
        s.state['print_stats'] = {'state': 'standby'}
        panel.page_detected(own_hmi.PAGES['kbd'])
        self.assertFalse(s.maint_reminder())

    def test_reminder_only_when_idle(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.maint.update_total(0)
        s.maint.update_total(900 * 3600)
        panel.page_detected(own_hmi.PAGES['home'])
        s.state['print_stats'] = {'state': 'standby'}
        s.klippy = 'startup'                                  # Klipper not ready
        self.assertFalse(s.maint_reminder())
        s.klippy = 'ready'
        s.state['idle_timeout'] = {'state': 'Printing'}       # homing / heating / console moves
        self.assertFalse(s.maint_reminder())
        s.state['idle_timeout'] = {'state': 'Ready'}
        s.ams_job = 'Loading slot 1'                          # AMS job running
        self.assertFalse(s.maint_reminder())
        s.ams_job = None
        s.state['print_stats'] = {'state': 'paused'}
        self.assertFalse(s.maint_reminder())
        s.state['print_stats'] = {'state': 'complete'}
        self.assertTrue(s.maint_reminder())

    def test_error_shows_worker_worm(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.state['print_stats'] = {'state': 'printing'}
        panel.page_detected(own_hmi.PAGES['system'])
        s.handle('system:usb')
        settle()
        self.assertIn('vis p_worm,1', drain(panel))

    def scripts(self, s):
        return [p['script'] for m, p in s.mr.calls if m == 'printer.gcode.script']

    def test_belt_tension_from_the_maint_page(self):
        """display 0.6.7 (2026-11-18): belt tension started from the maintenance page"""
        s, panel, runner, _ = make_screen(self.tmp)
        s.panel_fw, s.klippy = '0.6.7', 'ready'
        panel.page_detected(own_hmi.PAGES['maint'])
        drain(panel)
        s.handle('maint:open')
        cmds = drain(panel)
        self.assertIn('b_belt.txt="Tension belts"', cmds)
        self.assertIn('b_idler.txt="Clean idlers"', cmds)
        s.handle('maint:run belt')
        self.assertIn('t_title.txt="Tension the belts"', drain(panel))
        s.handle('confirm:yes')
        settle()
        self.assertIn('BELT_TENSION', self.scripts(s))
        self.assertEqual(panel.desired.get(('confirm', 't_title', 'txt')), '"Tension now"')

    def test_idler_cleaning_counts_passes_and_stops(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.panel_fw, s.klippy = '0.6.7', 'ready'
        panel.page_detected(own_hmi.PAGES['maint'])
        s.handle('maint:run idlers')
        self.assertEqual(len(s.confirm_choices[0]), 2)                     # left / right
        s.spawn(s.confirm_choices[1](0))                                  # as the tap runs it (on_choice -> task)
        settle()
        self.assertIn('CLEAN_IDLERS SIDE=left', self.scripts(s))
        body = lambda: panel.desired.get(('confirm', 't_body', 'txt'), '')  # noqa: E731
        self.assertIn('Side: Left · pass 0', body())
        panel.page_detected(own_hmi.PAGES['confirm'])
        s.merge({'gcode_macro CLEAN_IDLERS': {'running': 1, 'pass': 2, 'side': 'left'}})
        self.assertIn('pass 2', body())
        s.handle('confirm:no')                                             # Stop
        settle()
        self.assertIn('CLEAN_IDLERS_STOP', self.scripts(s))
        drain(panel)
        s.merge({'gcode_macro CLEAN_IDLERS': {'running': 1, 'pass': 3}})   # the pass ends: no dialog again
        self.assertNotIn('page confirm', drain(panel))
        s.merge({'gcode_macro CLEAN_IDLERS': {'running': 0}})
        self.assertIsNone(s.idler_job)

    def test_confirm_check_box_as_components_on_067(self):
        s, panel, runner, _ = make_screen(self.tmp)
        s.panel_fw = '0.6.7'
        base = own_hmi.PICTURES['maint_base']
        s.confirm('T', 'B', option=('c_bw', 'belt_warmup', False))
        cmds = drain(panel)
        self.assertIn('vis p_opt,1', cmds)
        self.assertIn('p_opt.pic=%d' % (base + 8), cmds)
        self.assertIn('t_opt.txt="Belt warm-up first"', cmds)
        self.assertIn('ref p_opt', cmds)
        self.assertFalse([c for c in cmds if c.startswith('fill 160,250')])     # nothing drawn by the host
        s.handle('confirm:opt')
        self.assertTrue(s.settings.get('belt_warmup'))
        self.assertIn('p_opt.pic=%d' % (base + 9), drain(panel))
        s.confirm('T2', 'B2')
        self.assertIn('vis p_opt,0', drain(panel))

ROOT_LIST = {'dirs': [{'dirname': 'USB', 'modified': 5, 'size': 0}, {'dirname': '.thumbs', 'modified': 1, 'size': 0}],
             'files': [{'filename': 'benchy.gcode', 'modified': 300, 'size': 2400000},
                       {'filename': 'Adapter.gcode', 'modified': 100, 'size': 900000},
                       {'filename': 'cube.gcode', 'modified': 200, 'size': 5000000},
                       {'filename': 'notes.txt', 'modified': 400, 'size': 10},
                       {'filename': 'd.gcode', 'modified': 10, 'size': 1},
                       {'filename': 'e.gcode', 'modified': 20, 'size': 2},
                       {'filename': 'f.gcode', 'modified': 30, 'size': 3}]}
USB_LIST = {'dirs': [], 'files': [{'filename': 'stick.gcode', 'modified': 50, 'size': 1000}]}


class FileBrowserModel(unittest.TestCase):
    def test_sort_folders_first_and_filters(self):
        fb = filebrowser.FileBrowser()
        fb.load(ROOT_LIST)
        self.assertEqual([e.name for e in fb.entries][:4], ['USB', 'benchy.gcode', 'cube.gcode', 'Adapter.gcode'])
        self.assertNotIn('notes.txt', [e.name for e in fb.entries])
        self.assertNotIn('.thumbs', [e.name for e in fb.entries])
        fb.set_sort('name')                                       # A-Z, case-insensitive
        self.assertEqual([e.name for e in fb.entries][1:3], ['Adapter.gcode', 'benchy.gcode'])
        fb.set_sort('name')                                       # same sort again: Z-A
        self.assertEqual(fb.entries[1].name, 'f.gcode')
        fb.set_sort('size')                                       # biggest first
        self.assertEqual(fb.entries[1].name, 'cube.gcode')

    def test_paging_folders_and_selection(self):
        fb = filebrowser.FileBrowser()
        fb.load(ROOT_LIST)
        self.assertEqual(fb.pages, 2)                             # 1 folder + 6 files
        fb.flip(1)
        self.assertEqual(fb.entry(0).name, 'e.gcode')
        fb.flip(5)
        self.assertEqual(fb.page, 1)
        fb.scroll_to(1)                                           # slider top = first page
        self.assertEqual(fb.page, 0)
        self.assertIsNone(fb.tap(1))                              # a file: checked
        self.assertEqual(fb.chosen(), ['benchy.gcode'])
        fb.toggle(1)
        self.assertEqual(fb.chosen(), [])
        fb.select_all()
        self.assertEqual(len(fb.chosen()), 6)
        fb.select_all()                                           # all checked -> none
        self.assertEqual(fb.chosen(), [])
        self.assertEqual(fb.tap(0), 'USB')                        # a folder: the path to list next
        fb.load(USB_LIST)
        self.assertEqual(fb.entries[0].parent, True)
        fb.tap(1)
        self.assertEqual(fb.chosen(), ['USB/stick.gcode'])
        self.assertEqual(fb.tap(0), '')                           # '..' back to the root, selection cleared
        self.assertEqual(fb.chosen(), [])

    def test_human_texts(self):
        self.assertEqual(filebrowser.human_size(2400000), '2.4 MB')
        self.assertEqual(filebrowser.human_size(1000000), '1 MB')
        self.assertEqual(filebrowser.human_size(512), '512 B')
        self.assertEqual(filebrowser.human_duration(8100), '2 h 15 min')
        now = time.mktime((2026, 11, 8, 15, 0, 0, 0, 0, -1))
        self.assertEqual(filebrowser.human_date(now - 3600, now), '14:00')
        self.assertEqual(filebrowser.human_date(time.mktime((2026, 3, 1, 9, 5, 0, 0, 0, -1)), now), '01.03. 09:05')
        self.assertEqual(filebrowser.human_date(time.mktime((2025, 3, 1, 9, 5, 0, 0, 0, -1)), now), '01.03.2025')


class FilesPanel(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()
        self.s, self.panel, _, _ = make_screen(self.tmp)
        self.s.mr.dirs = {'gcodes': ROOT_LIST, 'gcodes/USB': USB_LIST}
        self.s.handle('home:print')
        self.panel.page_detected(own_hmi.PAGES['files'])
        drain(self.panel)
        self.s.handle('files:open')
        settle()

    def test_list_renders(self):
        cmds = drain(self.panel)
        self.assertIn('b_row1.txt="benchy"', cmds)                # the stick has its own button, no USB row
        self.assertIn('b_sdate.txt="Date ↓"', cmds)
        self.assertIn('vis p_chk1,1', cmds)
        self.assertTrue(any(c.startswith('t_inf1.txt=') and '2.4 MB' in c for c in cmds), cmds)
        self.assertIn('t_path.txt="6 files"', cmds)
        col = own_hmi.PICTURES['colours'][0]
        self.assertIn('b_loc.txt="Local"', cmds)
        self.assertIn('b_loc.picc=b_loc.picc2', cmds)            # local is the one shown

    def test_folder_and_back(self):
        os.makedirs(os.path.join(self.tmp, 'gcodes', 'USB'))
        open(os.path.join(self.tmp, 'gcodes', 'USB', 'stick.gcode'), 'w').close()
        self.s.handle('files:src usb')
        settle()
        cmds = drain(self.panel)
        self.assertIn(('server.files.get_directory', {'path': 'gcodes/USB', 'extended': False}), self.s.mr.calls)
        self.assertIn('b_row2.txt="stick"', cmds)
        self.assertIn('b_usb.picc=b_usb.picc2', cmds)
        self.s.mr.dirs.pop('gcodes/USB')                          # stick pulled: the list falls back to the root
        self.s.handle('files:open')
        settle()
        self.assertEqual(self.s.files.path, '')

    def test_print_one_file(self):
        self.s.handle('files:print')                              # nothing checked
        settle()
        self.assertIn('t_title.txt="Pick one file"', drain(self.panel))
        self.panel.page_detected(own_hmi.PAGES['files'])
        self.s.handle('files:check 1')
        self.s.handle('files:print')
        settle()
        cmds = drain(self.panel)
        self.assertIn('page job', cmds)                            # the job page: preview, time, slots, start
        self.panel.page_detected(own_hmi.PAGES['job'])
        self.s.handle('job:open')
        settle()
        cmds = drain(self.panel)
        self.assertIn('t_jfile.txt="benchy"', cmds)
        self.assertIn('t_ji1.txt="About 2:15 h"', cmds)
        self.assertTrue(any(c.startswith('t_ji2.txt="Filament 12.3 m') for c in cmds), cmds)
        self.s.handle('job:start')
        settle()
        self.assertIn(('printer.print.start', {'filename': 'benchy.gcode'}), self.s.mr.calls)
        self.assertEqual(self.s.files.chosen(), [])

    def test_tap_on_a_file_opens_its_job_page(self):
        self.panel.page_detected(own_hmi.PAGES['files'])
        self.s.handle('files:row 1')
        settle()
        self.assertIn('page job', drain(self.panel))
        self.assertEqual(self.s.job['file'], 'benchy.gcode')

    def test_print_refused_while_printing(self):
        self.s.state['print_stats'] = {'state': 'printing'}
        self.s.handle('files:check 2')
        self.s.handle('files:print')
        settle()
        self.assertIn('t_title.txt="Printing"', drain(self.panel))

    def test_no_usb_stick(self):
        self.s.handle('files:src usb')
        settle()                                                  # the stick is looked for off the event loop
        self.assertIn('t_title.txt="No USB stick"', drain(self.panel))

    def test_delete_several(self):
        self.s.handle('files:check 1')
        self.s.handle('files:check 2')
        self.s.handle('files:delete')
        cmds = drain(self.panel)
        self.assertIn('t_title.txt="Delete 2 files?"', cmds)
        self.s.handle('confirm:yes')
        settle()
        deleted = [p['path'] for m, p in self.s.mr.calls if m == 'server.files.delete_file']
        self.assertEqual(sorted(deleted), ['gcodes/benchy.gcode', 'gcodes/cube.gcode'])
        self.assertEqual(self.s.files.chosen(), [])

    def test_delete_all_with_thinking_worm(self):
        self.s.handle('files:delall')
        cmds = drain(self.panel)
        self.assertIn('t_title.txt="Delete all 6 files?"', cmds)
        self.assertIn('p_worm.pic=%d' % own_hmi.PICTURES['think_base'], cmds)
        self.s.handle('confirm:yes')
        settle()
        deleted = [p['path'] for m, p in self.s.mr.calls if m == 'server.files.delete_file']
        self.assertEqual(len(deleted), 6)
        self.assertNotIn('gcodes/USB', deleted)                   # folders stay

    def test_sort_and_select_all(self):
        self.s.handle('files:sort name')
        cmds = drain(self.panel)
        self.assertIn('b_sname.txt="Name ↑"', cmds)
        self.assertIn('b_row1.txt="Adapter"', cmds)
        self.s.handle('files:all')
        self.assertEqual(len(self.s.files.chosen()), 6)


AMS_STATE = {'stage': 'motion', 'connected': True, 'responsive': True, 'version': 'V-H18-I18-F25328',
             'slots': [True, True, False, False], 'loaded': 2, 'filament_present': True}


class AmsPanel(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()
        self.s, self.panel, _, _ = make_screen(self.tmp)
        self.s.ams_obj = 'arco_ams'
        self.s.state['arco_ams'] = dict(AMS_STATE)
        self.s.state['extruder'] = {'temperature': 25.0, 'target': 0.0}
        self.panel.page_detected(own_hmi.PAGES['ams'])
        drain(self.panel)

    def scripts(self):
        return [p['script'] for m, p in self.s.mr.calls if m == 'printer.gcode.script']

    def ask(self, event=None):
        """an event that opens the temperature question (three buttons drawn on the confirm page)"""
        if event:
            self.s.handle(event)
        settle()
        return drain(self.panel)

    def tap(self, i):
        """release inside choice button i of the confirm page"""
        x, y, w, h = self.s.confirm_choice_boxes()[i]
        self.s.on_frame(tjc.Frame('xy', b'', x=x + w // 2, y=y + h // 2, pressed=False))
        settle()

    def test_status_renders(self):
        self.s.handle('ams:open')
        cmds = drain(self.panel)
        self.assertIn('t_sl1.txt="filament ready"', cmds)
        self.assertIn('t_sl2.txt="● in the head"', cmds)
        self.assertIn('t_sl3.txt="empty"', cmds)
        self.assertIn('t_conn.txt="AMS connected · firmware V-H18-I18-F25328"', cmds)
        self.assertIn('t_head.txt="Toolhead: filament in (slot 2)"', cmds)
        self.assertIn('t_job.txt="Ready"', cmds)

    def test_home_slot_lights(self):
        """Home: green = ready, red = no filament, green with an X = in the head (slot 2 here)"""
        col = own_hmi.PICTURES['colours'][0]
        self.s.klippy = 'ready'                                      # colours only from a live status (2026-12-14)
        self.panel.page_detected(own_hmi.PAGES['home'])
        cmds = drain(self.panel)
        self.assertIn('cirs 112,428,22,%d' % col['ok'], cmds)       # slot 1 ready
        self.assertIn('cirs 176,428,22,%d' % col['ok'], cmds)       # slot 2 in the head
        self.assertIn('cirs 240,428,22,%d' % col['danger'], cmds)   # slot 3 empty
        self.assertTrue(any(c.startswith('line 167,419,185,437') for c in cmds), cmds)
        self.assertFalse(any(c.startswith('line ') and ',' + '240' in c.split()[1][:4] for c in cmds))
        self.s.merge({'arco_ams': {'loaded': 0}})                   # unchanged state draws nothing new
        self.s.merge({'arco_ams': {'slots': [True, True, True, False]}})
        self.assertIn('cirs 240,428,22,%d' % col['ok'], drain(self.panel))

    def test_load_and_unload(self):
        """three temperature buttons (2026-11-16: no list, no custom value), the choice kept per slot"""
        cmds = self.ask('ams:load 1')
        self.assertIn('page confirm', cmds)
        self.assertIn('t_title.txt="Material in slot 1?"', cmds)
        self.assertIn('vis b_yes,0', cmds)
        self.assertIn('vis t_body,0', cmds)                       # its repaint would wipe the buttons out
        self.assertIn('b_no.txt="Cancel"', cmds)
        drawn = '\n'.join(cmds)
        for big, small in (('230 °C', 'PLA'), ('250 °C', 'PETG'), ('270 °C', 'ABS · ASA · PA')):
            self.assertIn('"%s"' % big, drawn)
            self.assertIn('"%s"' % small, drawn)
        self.tap(1)                                               # 250 °C
        self.assertIn('P1 T1 S250', self.scripts())               # arco_ams heats, feeds, purges
        self.assertIn(('printer.objects.query', {'objects': {'arco_ams': ownpanel.AMS_FIELDS}}), self.s.mr.calls)
        self.s.handle('ams:unload 1')                             # known slot: no question, same temperature
        settle()
        self.assertIn('P1 B1 S250', self.scripts())
        self.assertIn('t_title.txt="Unload slot 2?"', self.ask('ams:unload 2'))   # the slot in the head: asks first
        self.assertIn('t_title.txt="Material in slot 2?"', self.ask('confirm:yes'))   # unknown slot: asks
        self.tap(0)                                               # 230 °C
        self.assertIn('P1 B2 S230', self.scripts())

    def test_load_with_another_slot_in_the_head_is_a_change(self):
        """2026-11-23: slot 2 in the head, Load on slot 1 -> the change (arco_ams), named so"""
        self.s.settings.set('ams_mat', {'1': ['PETG', 250]})
        runs = []

        async def ams_run(script, label, prog=None):
            runs.append((script, label, prog))
        self.s.ams_run = ams_run
        self.s.handle('ams:load 1')
        settle()
        self.assertEqual(runs, [('P1 T1 S250', 'Changing slot 2 → 1 … (cut, pull back, feed, purge)', ('swap', 1, 250))])
        self.s.state['arco_ams']['loaded'] = 0                    # nothing in the head: a plain load
        self.s.state['arco_ams']['filament_present'] = False       # ... and the sensor sees none
        self.s.handle('ams:load 1')
        settle()
        self.assertEqual(runs[-1][2], ('load', 1, 250))

    def test_unload_into_the_buffer(self):
        """the box on the unload question: ARCO_AMS_PARK instead of the rollback onto the spool"""
        self.s.settings.set('ams_mat', {'1': ['PETG', 250], '2': ['PLA · TPU', 230]})
        cmds = self.ask('ams:unload 2')
        self.assertIn('t_title.txt="Unload slot 2?"', cmds)
        self.s.handle('confirm:yes')                              # box not ticked: back onto the spool
        settle()
        self.assertEqual(self.scripts(), ['P1 B2 S230'])
        self.ask('ams:unload 2')
        self.s.handle('confirm:opt')                              # tick "only into the buffer"
        self.assertTrue(self.s.settings.get('ams_park'))
        self.s.handle('confirm:yes')
        settle()
        self.assertEqual(self.scripts()[-1], 'ARCO_AMS_PARK S=230')      # KEY=VALUE: Klipper's extended syntax
        self.s.handle('ams:unload 1')                             # not in the head: no question, as before
        settle()
        self.assertEqual(self.scripts()[-1], 'P1 B1 S250')

    def test_taps_outside_the_buttons_do_nothing(self):
        self.ask('ams:load 1')
        self.s.on_frame(tjc.Frame('xy', b'', x=20, y=20, pressed=False))
        settle()
        self.assertEqual(self.scripts(), [])
        self.s.handle('confirm:no')                               # Cancel: back to the AMS page, nothing runs
        self.assertIn('page ams', drain(self.panel))
        self.assertIsNone(self.s.confirm_choices)
        self.assertEqual(self.scripts(), [])

    def test_load_progress_page(self):
        """the progress page follows the heating, then the markers arco_ams prints (2026-11-16)"""
        self.s.state['arco_ams']['loaded'] = 0                    # a plain load (with slot 2 in the head: a change)
        self.s.state['arco_ams']['filament_present'] = False       # ... and the sensor sees none
        self.ask('ams:load 1')
        gate, plain = Gate(), self.s.mr.call

        async def held(method, params=None, timeout=10):          # the load keeps running until the gate opens
            if method == 'printer.gcode.script':
                self.s.mr.calls.append((method, params))
                await gate.wait()
                return None
            return await plain(method, params, timeout)
        self.s.mr.call = held
        self.tap(2)                                               # 270 °C
        cmds = drain(self.panel)
        self.assertIn('t_title.txt="Loading slot 1"', cmds)
        self.assertIn('t_body.txt="Heating to 270 °C … now 25 °C"', cmds)
        self.assertIn('b_no.txt="Hide"', cmds)
        self.assertTrue(any(c.startswith('fill %d,%d' % self.s.PROG_BAR[:2]) for c in cmds))   # the bar
        self.s.merge({'extruder': {'temperature': 150.0}})
        self.assertIn('t_body.txt="Heating to 270 °C … now 150 °C"', drain(self.panel))
        for line, text in (('+P1Tn:0,1', 'Feeding the filament …'),
                           ('arco_ams: purge 140.0 mm at 270 C (prime 60 + first load 80)', 'Purging at the purge block …')):
            self.s.on_notify('notify_gcode_response', [line])
            self.assertIn('t_body.txt="%s"' % text, drain(self.panel))
        gate.set()
        settle()
        cmds = drain(self.panel)
        self.assertIn('t_body.txt="Done."', cmds)
        self.assertIn('b_no.txt="Close"', cmds)
        self.assertIsNone(self.s.fil_prog)
        time.sleep(ownpanel.PROG_CLOSE + 0.1)                     # "Done." closes by itself (2026-11-16)
        settle()
        self.assertIn('page ams', drain(self.panel))

    def test_hidden_progress_page_stays_hidden(self):
        self.ask('ams:load 1')
        gate, plain = Gate(), self.s.mr.call

        async def held(method, params=None, timeout=10):
            if method == 'printer.gcode.script':
                await gate.wait()
                return None
            return await plain(method, params, timeout)
        self.s.mr.call = held
        self.tap(0)
        self.s.handle('confirm:no')                               # Hide: back to the AMS page, the load runs on
        self.assertIn('page ams', drain(self.panel))
        self.s.merge({'extruder': {'temperature': 120.0}})
        self.s.on_notify('notify_gcode_response', ['+P1Tn:0,1'])
        self.assertNotIn('page confirm', drain(self.panel))
        gate.set()
        settle()

    def test_temperatures_come_from_the_owners_file(self):
        """written with the defaults when missing; the owner's lines next time the question opens (no restart)"""
        self.ask('ams:load 1')
        with open(self.s.temp_file, encoding='utf-8') as f:
            self.assertIn('250 = PETG', f.read())
        with open(self.s.temp_file, 'w', encoding='utf-8') as f:
            f.write('[buttons]\n235 = PLA\nhot = nonsense\n400 = too hot\n255 = PETG / CPE\n275 = ABS\n280 = PA\n')
        self.s.handle('confirm:no')
        drawn = '\n'.join(self.ask('ams:load 1'))
        # above the presets + 10 (220 / 240 / 260, ownams.load_choices): taken as written
        for big, small in (('235 °C', 'PLA'), ('255 °C', 'PETG / CPE'), ('275 °C', 'ABS')):
            self.assertIn('"%s"' % big, drawn)
            self.assertIn('"%s"' % small, drawn)
        self.assertNotIn('280', drawn)                            # three buttons at most
        self.tap(1)
        self.assertIn('P1 T1 S255', self.scripts())

    def test_a_known_slot_loads_at_the_temperature_its_material_has_now(self):
        """2026-12-25: changed with FILAMENT_TEMP (or in the file) after the slot was asked"""
        self.s.settings.set('ams_mat', {'1': ['PETG', 250], '2': ['Wood', 235], '3': ['PLA', 230]})
        self.assertEqual([self.s.mat_known(n) for n in (1, 2, 3, 4)], [250, 235, 230, None])
        with open(self.s.temp_file, 'w', encoding='utf-8') as f:
            f.write('[buttons]\n240 = PLA · TPU\n260 = PETG\n270 = ABS\n')
        self.assertEqual([self.s.mat_known(n) for n in (1, 2, 3, 4)], [260, 235, 240, None])

    def test_temperature_page_of_display_066(self):
        """display 0.6.6: a page of its own (filtemp) and the progress page with the panel's bar (progress)"""
        self.s.panel_fw = '0.6.6'
        self.s.state['arco_ams']['loaded'] = 0                    # a plain load (with slot 2 in the head: a change)
        self.s.state['arco_ams']['filament_present'] = False       # ... and the sensor sees none
        self.s.handle('ams:load 1')
        cmds = drain(self.panel)
        self.assertIn('page filtemp', cmds)
        self.assertIn('b_t2.txt="250 °C · PETG"', cmds)
        self.assertIn('t_title.txt="Material in slot 1?"', cmds)
        self.assertFalse(any(c.startswith(('fill', 'xstr')) for c in cmds))   # nothing drawn by the host
        gate, plain = Gate(), self.s.mr.call

        async def held(method, params=None, timeout=10):
            if method == 'printer.gcode.script':
                self.s.mr.calls.append((method, params))
                await gate.wait()
                return None
            return await plain(method, params, timeout)
        self.s.mr.call = held
        self.panel.page_detected(own_hmi.PAGES['filtemp'])
        self.s.handle('filtemp:pick 2')
        settle()
        self.assertIn('P1 T1 S250', self.scripts())
        cmds = drain(self.panel)
        self.assertIn('page progress', cmds)
        self.assertIn('t_title.txt="Loading slot 1"', cmds)
        self.assertIn('t_st.txt="Heating to 250 °C … now 25 °C"', cmds)
        self.panel.page_detected(own_hmi.PAGES['progress'])
        self.s.merge({'extruder': {'temperature': 137.5}})
        cmds = drain(self.panel)
        self.assertIn('t_st.txt="Heating to 250 °C … now 138 °C"', cmds)
        self.assertIn('j0.val=18', cmds)                          # 0.35 * (137.5 - 25) / 225 = 17.5 %
        self.assertFalse(any(c.startswith(('fill', 'xstr')) for c in cmds))
        self.s.on_notify('notify_gcode_response', ['arco_ams: purge 140.0 mm at 250 C (prime 60 + first load 80)'])
        cmds = drain(self.panel)
        self.assertIn('t_st.txt="Purging at the purge block …"', cmds)
        self.assertIn('j0.val=65', cmds)
        gate.set()
        settle()
        cmds = drain(self.panel)
        self.assertIn('t_st.txt="Done."', cmds)
        self.assertIn('j0.val=100', cmds)
        self.assertIn('b_hide.txt="Close"', cmds)
        time.sleep(ownpanel.PROG_CLOSE + 0.1)                     # closes by itself
        settle()
        self.assertIn('page ams', drain(self.panel))

    def test_temperature_page_cancel_and_progress_hide(self):
        self.s.panel_fw = '0.6.6'
        self.s.handle('ams:load 1')
        self.panel.page_detected(own_hmi.PAGES['filtemp'])
        drain(self.panel)
        self.s.handle('filtemp:cancel')
        self.assertIn('page ams', drain(self.panel))
        self.assertEqual(self.scripts(), [])
        self.s.handle('ams:load 1')
        gate, plain = Gate(), self.s.mr.call

        async def held(method, params=None, timeout=10):
            if method == 'printer.gcode.script':
                await gate.wait()
                return None
            return await plain(method, params, timeout)
        self.s.mr.call = held
        self.s.handle('filtemp:pick 1')
        settle()
        self.panel.page_detected(own_hmi.PAGES['progress'])
        drain(self.panel)
        self.s.handle('progress:hide')                            # back to the AMS page, the load runs on
        self.assertIn('page ams', drain(self.panel))
        self.panel.page_detected(own_hmi.PAGES['ams'])
        self.s.merge({'extruder': {'temperature': 120.0}})
        self.assertNotIn('page progress', drain(self.panel))      # no reopening
        gate.set()
        settle()

    def test_restarted_host_leaves_an_orphaned_progress_page(self):
        """test printer, 2026-11-20: arcoscreen restarted during "unload all" -- the panel kept "Homing" for good"""
        self.s.panel_fw = '0.6.6'
        drain(self.panel)
        self.panel.page_detected(own_hmi.PAGES['progress'])
        self.assertIn('page home', drain(self.panel))

    def test_older_display_keeps_the_drawn_buttons(self):
        self.s.panel_fw = '0.6.5'
        self.assertIn('page confirm', self.ask('ams:load 1'))
        self.s.panel_fw = None                                     # unknown: the same
        self.s.handle('confirm:no')
        self.assertIn('page confirm', self.ask('ams:load 1'))

    def test_load_and_unload_allowed_while_paused(self):
        """field report, 2026-11-26: the display refused loading in a paused print ("printing"), Mainsail's
        LOAD_FILAMENT SLOT=n worked and the print resumed"""
        self.s.settings.set('ams_mat', {'1': ['PETG', 250], '3': ['PLA', 230]})
        self.s.state['print_stats'] = {'state': 'printing'}
        self.s.handle('ams:load 1')
        settle()
        self.assertIn('t_title.txt="Printing"', drain(self.panel))
        self.assertEqual(self.scripts(), [])
        self.s.handle('confirm:no')
        self.s.state['print_stats'] = {'state': 'paused'}
        self.panel.page_detected(own_hmi.PAGES['ams'])
        self.s.handle('ams:load 1')
        settle()
        self.assertEqual(self.scripts(), ['P1 T1 S250'])
        self.s.handle('ams:unall')                                # all slots out: still not in a print
        cmds = drain(self.panel)
        self.assertIn('t_title.txt="Print paused"', cmds)          # the paused wording (2026-11-27)
        self.assertIn('t_body.txt="A print is paused. Resume or cancel it first."', cmds)

    def test_refusals(self):
        self.s.handle('ams:load 3')                               # empty slot
        self.assertIn('t_title.txt="Slot 3 is empty"', drain(self.panel))
        self.panel.page_detected(own_hmi.PAGES['ams'])
        self.s.state['print_stats'] = {'state': 'printing'}
        self.s.handle('ams:load 1')
        self.assertIn('t_title.txt="Printing"', drain(self.panel))
        self.s.state['print_stats'] = {'state': 'standby'}
        self.s.state['arco_ams']['connected'] = False
        self.panel.page_detected(own_hmi.PAGES['ams'])
        self.s.handle('ams:unload 1')
        self.assertIn('t_title.txt="No AMS"', drain(self.panel))
        self.assertEqual(self.scripts(), [])

    def test_unload_all_confirm(self):
        self.s.handle('ams:unall')
        cmds = drain(self.panel)
        self.assertIn('t_title.txt="Unload all slots?"', cmds)
        self.assertIn('p_worm.pic=%d' % own_hmi.PICTURES['think_base'], cmds)
        self.s.handle('confirm:yes')
        self.assertIn('t_title.txt="Material in slot 2?"', self.ask())   # slot 2 is in the head
        self.tap(2)                                                       # 270 °C
        self.assertIn('P2 A2 S270', self.scripts())

    def test_refill_switch(self):
        self.s.handle('ams:open')
        cmds = drain(self.panel)
        check = own_hmi.PICTURES['maint_base']
        self.assertIn('p_refill.pic=%d' % (check + 8), cmds)
        self.assertIn('t_refill.txt="Auto refill"', cmds)
        self.s.handle('ams:refill')
        settle()
        self.assertIn('ARCO_AMS_REFILL ENABLE=1', self.scripts())
        self.s.state['arco_ams']['refill'] = True
        self.s.handle('ams:open')
        self.assertIn('p_refill.pic=%d' % (check + 9), drain(self.panel))
        self.s.handle('ams:refill')
        settle()
        self.assertIn('ARCO_AMS_REFILL ENABLE=0', self.scripts())

    def test_job_error_shown(self):
        self.s.mr.fail.add('printer.gcode.script')
        self.panel.page_detected(own_hmi.PAGES['ams'])
        self.ask('ams:load 1')
        self.tap(0)
        self.assertTrue(self.s.ams_last.startswith('Error: printer.gcode.script failed'))
        self.assertIn('t_body.txt="Error: printer.gcode.script failed"', drain(self.panel))   # on the progress page
        self.assertIsNone(self.s.ams_job)
        time.sleep(ownpanel.PROG_CLOSE + 0.1)                     # an error stays up with Close
        settle()
        self.assertNotIn('page ams', drain(self.panel))


class Sound(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()
        self.s, self.panel, _, _ = make_screen(self.tmp)
        self.panel.page_detected(own_hmi.PAGES['settings'])
        drain(self.panel)

    def beeps(self):
        return [c for c in drain(self.panel) if c.startswith('beep ')]

    def test_the_sound_popup(self):
        """display 0.6.4 (2026-11-14): start chime, key click, errors, print done, notices"""
        self.panel.page_detected(own_hmi.PAGES['sound'])
        drain(self.panel)
        self.s.handle('sound:open')
        cmds = drain(self.panel)
        check = own_hmi.PICTURES['maint_base']
        on, off = 'pic=%d' % (check + 9), 'pic=%d' % (check + 8)
        self.assertIn('p_s1.' + on, cmds)                          # start chime: on
        self.assertIn('p_s2.' + off, cmds)                         # key click: off
        self.assertIn('p_s3.' + on, cmds)                          # errors: on
        self.assertIn('p_s4.' + on, cmds)                          # print done: on
        self.assertIn('p_s5.' + on, cmds)                          # notices: on
        self.assertIn('t_s4.txt="Print done"', cmds)
        self.s.handle('sound:toggle 2')
        self.assertIn('p_s2.' + on, drain(self.panel))
        self.assertTrue(self.s.settings.get('click'))
        self.s.handle('sound:toggle 3')
        self.assertFalse(self.s.sound_on('error'))
        self.assertTrue(self.s.sound_on('hint'))                   # one switch each now

    def test_the_old_signals_switch_carries_over(self):
        self.s.settings.set('signals', False)                      # set on a display before 0.6.4
        self.assertFalse(self.s.sound_on('error'))
        self.assertFalse(self.s.sound_on('hint'))
        self.assertTrue(self.s.sound_on('end'))

    def test_start_chime_off_silences_klippers_fallback(self):
        calls = []

        async def call(method, params=None, timeout=10):
            calls.append((method, params))
            return {}
        self.s.mr.call = call
        self.s.objects = ['gcode_macro _ARCO_STARTUP_BEEP', 'pwm_cycle_time beeper']
        run(self.s.startup_quiet())
        self.assertEqual(calls, [])                                # on: Klipper plays it
        self.s.handle('sound:toggle 1')                            # off
        run(self.s.startup_quiet())
        self.assertIn('SET_GCODE_VARIABLE MACRO=_ARCO_STARTUP_BEEP VARIABLE=done VALUE=1',
                      [p['script'] for m, p in calls if m == 'printer.gcode.script'])
        self.assertFalse(self.s.startup_beep_allowed())

    def test_saver_time_highlighted(self):
        """the chosen saver time stands out: its button shows the pressed picture for good (audit 2026-11-12)"""
        self.panel.page_detected(own_hmi.PAGES['home'])
        self.panel.page_detected(own_hmi.PAGES['settings'])
        cmds = drain(self.panel)
        self.assertIn('b_sl300.picc=b_sl300.picc2', cmds)        # default 5 min
        self.assertIn('b_sl60.picc=settings.pic', cmds)
        self.assertIn('b_off.txt="Standby\\rnever"', cmds)       # a new installation
        self.s.handle('settings:sleep 60')
        cmds = drain(self.panel)
        self.assertIn('b_sl60.picc=b_sl60.picc2', cmds)
        self.assertIn('b_sl300.picc=settings.pic', cmds)

    def test_french_and_spanish(self):
        """fr / es (2026-11-09): the host texts follow the panel language; unknown languages fall back to English"""
        for lang, i in (('fr', 4), ('es', 5)):
            self.s.handle('lang:%s' % lang)
            self.assertEqual(self.s.lang, lang)
            self.assertEqual(self.s.msg('s_click'), ownpanel.MSG['s_click'][i])
            self.assertNotEqual(self.s.msg('s_click'), ownpanel.MSG['s_click'][1])
        self.s.handle('lang:xx')
        self.assertEqual(self.s.lang, 'en')

    def test_brightness_never_below_the_minimum(self):
        """at 0 the screen is black and the slider cannot be found again: an old HMI's 0 becomes DIM_MIN"""
        self.s.set_brightness(5)
        cmds = drain(self.panel)
        self.assertEqual(self.s.settings.get('brightness'), ownpanel.DIM_MIN)
        self.assertIn('dim=%d' % ownpanel.DIM_MIN, cmds)
        self.s.set_brightness(70)
        self.assertEqual(self.s.settings.get('brightness'), 70)
        self.assertNotIn('dim=70', drain(self.panel))             # the slider itself already set it

    def test_wifi_chip_in_the_top_bar(self):
        """Wi-Fi page: a pill with the network and the IP; long names are shortened; privacy mode draws none"""
        self.s.wifi.connected_ssid, self.s.wifi.ip = 'Werkstatt', '192.168.1.50'
        self.panel.page_detected(own_hmi.PAGES['wifi'])
        cmds = drain(self.panel)
        self.assertTrue(any('"Connected to Werkstatt (192.168.1.50)"' in c for c in cmds), cmds)
        self.assertTrue(any(c.startswith('cirs ') for c in cmds))
        self.s.wifi.connected_ssid = 'A very long network name of somebody'
        self.s.render_wifi_chip()
        text = [c for c in drain(self.panel) if c.startswith('xstr')][0]
        self.assertIn('..', text)
        self.assertLessEqual(len(text.split('"')[1]), ownpanel.OwnScreen.WIFI_CHIP_FONT['lat'][1])
        self.assertIn(',16,', text)                               # the Latin 19 font
        self.s.wifi.connected_ssid = None
        self.s.render_wifi_chip()
        self.assertTrue(any('"Not connected"' in c for c in drain(self.panel)))
        self.s.settings.set('privacy', True)
        self.s.render_wifi_chip()
        self.assertFalse([c for c in drain(self.panel) if c.startswith('cirs')])

    def test_boot_page_after_a_system_boot(self):
        """the panel keeps its power through a reboot: right after a system boot the host starts it over on the
        boot page (which moves on by itself); a mere host restart leaves the page alone"""
        self.s.fresh_boot = lambda: True
        self.s.init_panel()
        self.s.boot_bar_page(own_hmi.PAGES['home'])                 # the panel answers: somewhere else
        self.assertIn('page boot', drain(self.panel))
        self.s.fresh_boot = lambda: False
        self.s.init_panel()
        self.assertNotIn('page boot', drain(self.panel))

    def test_boot_bar_follows_the_start_up(self):
        """the host stops the panel's own 3-second bar and finishes it only when Klipper is ready"""
        self.s.fresh_boot = lambda: True
        self.s.init_panel()
        self.s.boot_bar_page(own_hmi.PAGES['home'])
        cmds = drain(self.panel)
        self.assertIn('tm0.en=0', cmds)
        self.assertEqual(self.s.boot_bar['target'], ownpanel.BOOT_BAR['host'])
        self.s.boot_bar_stage(ownpanel.BOOT_BAR['klippy'])
        self.s.boot_bar_stage(ownpanel.BOOT_BAR['moonraker'])               # never backwards
        self.assertEqual(self.s.boot_bar['target'], ownpanel.BOOT_BAR['klippy'])
        self.s.klippy_back()                                                  # Klipper ready
        cmds = drain(self.panel)
        self.assertIn('j0.val=%d' % ownpanel.BOOT_BAR['handover'], cmds)
        self.assertIn('tm0.en=1', cmds)                                       # the panel finishes and leaves
        self.assertIn('tm0.tim=%d' % ownpanel.BOOT_BAR['finish_ms'], cmds)     # ... quickly
        self.s.klippy_back()
        self.assertNotIn('tm0.en=1', drain(self.panel))                      # only once

    def test_startup_beep_when_the_loading_screen_is_full(self):
        """the beep waits for the bar at 100 %: it sounds when the panel leaves the boot page by itself, once"""
        def beeps():
            return [p['script'] for m, p in self.s.mr.calls
                    if m == 'printer.gcode.script' and p['script'] == '_ARCO_STARTUP_BEEP']
        self.s.objects = ['gcode_macro _ARCO_STARTUP_BEEP']
        self.s.fresh_boot = lambda: True
        self.s.init_panel()
        self.s.boot_bar_page(own_hmi.PAGES['home'])                 # starts the boot page over
        self.s.klippy_back()                                        # Klipper ready: bar to 98, tm0 finishes it
        settle()
        self.assertEqual(beeps(), [])                               # not yet: the bar is not full
        self.panel.page_detected(own_hmi.PAGES['home'])             # tm0 reached 100 and left the page
        settle()
        self.assertEqual(beeps(), ['_ARCO_STARTUP_BEEP'])
        self.panel.page_detected(own_hmi.PAGES['settings'])
        self.panel.page_detected(own_hmi.PAGES['home'])
        settle()
        self.assertEqual(len(beeps()), 1)                           # once

    def test_no_startup_beep_without_the_macro_or_the_boot_page(self):
        self.s.objects = []                                         # an AddOn.cfg without _ARCO_STARTUP_BEEP
        self.s.fresh_boot = lambda: True
        self.s.init_panel()
        self.s.boot_bar_page(own_hmi.PAGES['home'])
        self.s.klippy_back()
        self.panel.page_detected(own_hmi.PAGES['home'])
        settle()
        self.assertFalse([1 for m, p in self.s.mr.calls if m == 'printer.gcode.script'
                          and p['script'] == '_ARCO_STARTUP_BEEP'])
        self.s.objects = ['gcode_macro _ARCO_STARTUP_BEEP']          # a Klipper restart: no loading screen, no beep
        self.s.klippy_back()
        self.panel.page_detected(own_hmi.PAGES['settings'])
        settle()
        self.assertFalse([1 for m, p in self.s.mr.calls if m == 'printer.gcode.script'
                          and p['script'] == '_ARCO_STARTUP_BEEP'])

    def test_startup_beep_right_after_a_klipper_restart(self):
        """2026-11-22: after a Klipper restart the chime came 45 s late (Klipper's fallback); no loading
        screen to wait for, so the display plays it as soon as Klipper is ready -- not when the boot page runs"""
        plain = self.s.mr.call

        async def call(method, params=None, timeout=10):
            if method == 'printer.objects.list':
                await plain(method, params, timeout)
                return {'objects': ['gcode_macro _ARCO_STARTUP_BEEP']}
            return await plain(method, params, timeout)
        self.s.mr.call = call

        def beeps():
            return [p['script'] for m, p in self.s.mr.calls
                    if m == 'printer.gcode.script' and p['script'] == '_ARCO_STARTUP_BEEP']
        self.panel.page_detected(own_hmi.PAGES['home'])
        self.s.on_notify('notify_klippy_disconnected', [])
        self.s.on_notify('notify_klippy_ready', [])
        settle()
        self.assertEqual(beeps(), ['_ARCO_STARTUP_BEEP'])
        self.panel.page_detected(own_hmi.PAGES['boot'])           # on the boot page the full bar plays it, not this
        self.s.on_notify('notify_klippy_ready', [])
        settle()
        self.assertEqual(len(beeps()), 1)

    def test_boot_bar_takes_over_where_the_panel_stands(self):
        """left on the boot page by our shutdown, the panel's slowed timer already moved the bar: the host stops it,
        reads the value and carries on from there instead of starting the page over"""
        self.s.settings.set('boot_secs', 30.0)
        self.s.fresh_boot = lambda: True
        self.s.init_panel()
        drain(self.panel)
        self.s.ask_drop_all('test')        # one question at a time: the earlier ones are not what this is about
        self.s.boot_bar_page(own_hmi.PAGES['boot'])
        cmds = drain(self.panel)
        self.assertIn('tm0.en=0', cmds)
        self.assertIn('get j0.val', cmds)
        self.assertNotIn('page boot', cmds)
        self.s.boot_bar_from(40)
        self.assertNotIn('j0.val=0', drain(self.panel))
        self.assertEqual(self.s.boot_bar['val'], 40.0)
        self.assertAlmostEqual(self.s.boot_bar_pace(time.monotonic() - self.s.boot_bar['since']), 40.0, delta=0.5)
        self.s.boot_bar_page(own_hmi.PAGES['boot'])                 # a late second answer changes nothing
        self.assertEqual(drain(self.panel), [])

    def test_panel_restart_while_the_printer_runs_finishes_the_bar_at_once(self):
        """after a flash the panel starts on its boot page, whose bar now crawls for a minute: with Klipper ready
        the host takes it over and finishes it right away"""
        self.s.fresh_boot = lambda: False
        self.s.klippy = 'ready'
        self.s.on_frame(tjc.Frame('ready', b''))
        cmds = drain(self.panel)
        self.assertIn('get dp', cmds)
        self.s.boot_bar_page(own_hmi.PAGES['boot'])
        self.s.boot_bar_from(6)
        cmds = drain(self.panel)
        self.assertIn('j0.val=%d' % ownpanel.BOOT_BAR['handover'], cmds)
        self.assertIn('tm0.tim=%d' % ownpanel.BOOT_BAR['finish_ms'], cmds)
        self.assertIn('tm0.en=1', cmds)

    def test_host_restart_alone_leaves_the_page(self):
        """arcoscreen restarted, the panel did not: no boot page"""
        self.s.fresh_boot = lambda: False
        self.s.init_panel()
        self.assertNotIn('get dp', drain(self.panel))
        self.assertFalse(hasattr(self.s, 'boot_bar') and self.s.boot_bar and not self.s.boot_bar['done'])

    def test_boot_bar_finishes_when_klipper_stopped_with_an_error(self):
        """fresh install from factory Buster: the old MCU firmware keeps Klipper in 'error' for good. The bar must
        still leave the loading screen, or the setup and the MCU flash that cures the error never come
        (test printer, 2026-11-16)"""
        self.s.fresh_boot = lambda: False
        self.s.klippy = 'error'
        self.s.on_frame(tjc.Frame('ready', b''))                    # the panel restarted after its flash
        drain(self.panel)
        self.s.boot_bar_page(own_hmi.PAGES['boot'])
        self.s.boot_bar_from(100)
        cmds = drain(self.panel)
        self.assertTrue(self.s.boot_bar['done'])
        self.assertIn('j0.val=%d' % ownpanel.BOOT_BAR['handover'], cmds)
        self.assertIn('tm0.en=1', cmds)

    def test_boot_bar_loop_ends_when_klipper_fails_while_it_runs(self):
        """the loop itself (driven directly: the tests' sleep returns at once, a spawned loop would spin)"""
        self.s.fresh_boot = lambda: False
        self.s.init_panel()
        self.panel.page_detected(own_hmi.PAGES['home'])
        self.panel.goto('boot')
        drain(self.panel)
        now = time.monotonic()
        self.s.boot_bar = {'val': 20.0, 'target': 60.0, 'done': False, 'since': now, 'host_start': now,
                           'started': True}
        self.s.klippy = 'error'                                     # the 90 s MCU connect timeout ran out
        run(self.s.boot_bar_loop())
        self.assertTrue(self.s.boot_bar['done'])
        self.assertIn('tm0.en=1', drain(self.panel))

    def test_boot_secs_learned_only_from_a_ready_klipper(self):
        self.s.settings.set('boot_secs', 30.0)
        self.s.fresh_boot = lambda: True
        self.s.klippy = 'error'
        self.s.init_panel()
        self.s.boot_bar['host_start'] -= 200                         # 200 s on the loading screen
        self.s.boot_bar_done()
        self.assertEqual(self.s.settings.get('boot_secs'), 30.0)

    def test_host_restart_takes_over_a_panel_stuck_on_the_loading_screen(self):
        """arcoscreen restarted while the panel sat on the boot page with tm0 stopped by the last host: the
        sendme answer shows the boot page, the host takes the bar over and lets it finish"""
        self.s.fresh_boot = lambda: False
        self.s.klippy = 'error'
        self.s.init_panel()
        drain(self.panel)
        self.s.ask_drop_all('test')        # one question at a time: the earlier ones are not what this is about
        self.panel.page_detected(own_hmi.PAGES['boot'])              # answer to init_panel's sendme
        self.assertIn('get dp', drain(self.panel))
        self.s.boot_bar_page(own_hmi.PAGES['boot'])
        self.s.boot_bar_from(100)
        self.assertTrue(self.s.boot_bar['done'])
        self.assertIn('tm0.en=1', drain(self.panel))

    def test_host_restart_on_another_page_starts_no_boot_bar(self):
        self.s.fresh_boot = lambda: False
        self.s.init_panel()
        drain(self.panel)
        self.panel.page_detected(own_hmi.PAGES['home'])
        self.panel.page_detected(own_hmi.PAGES['boot'])              # later visits are the panel's own business
        self.assertNotIn('get dp', drain(self.panel))

    def test_second_boot_bar_start_ends_the_first(self):
        self.s.fresh_boot = lambda: True
        self.s.init_panel()
        first = self.s.boot_bar
        self.s.init_panel()
        self.assertTrue(first['done'])
        self.assertFalse(self.s.boot_bar['done'])

    def test_shutdown_leaves_the_boot_bar_creeping(self):
        """at a system shutdown the boot page gets a slow timer, so the bar moves from the first second"""
        from arcoscreen import __main__ as m
        self.assertGreaterEqual(m.BOOT_TIMER_MS * 50 / 1000.0, 45.0)    # a minute to full: longer than a boot

    def test_klippy_hint_in_the_status_bar(self):
        """while Klipper restarts a pill in the top bar says so; ready again -> it goes away, once"""
        self.panel.page_detected(own_hmi.PAGES['home'])
        self.s.klippy = 'ready'
        drain(self.panel)
        self.s.on_notify('notify_klippy_disconnected', [])
        cmds = drain(self.panel)
        self.assertTrue(any(c.startswith('xstr') and self.s.msg('kb_start') in c for c in cmds))
        self.s.klippy = 'startup'                                   # the same words: not drawn again
        self.assertFalse([c for c in drain(self.panel) if c.startswith('xstr')])
        self.s.on_notify('notify_klippy_ready', [])
        cmds = drain(self.panel)
        self.assertTrue(any(c.startswith('fill') for c in cmds))
        self.assertFalse([c for c in cmds if self.s.msg('kb_start') in c])
        self.s.klippy = 'ready'
        self.assertFalse([c for c in drain(self.panel) if c.startswith('fill')])

    def test_klippy_hint_states_and_pages(self):
        """stopped, error and Moonraker gone have their own words; pages without a status bar get nothing, and a
        page entered while Klipper is away gets the hint at once"""
        from arcoscreen import moonraker
        self.panel.page_detected(own_hmi.PAGES['home'])
        self.s.klippy = 'ready'
        drain(self.panel)
        self.s.klippy = 'shutdown'
        self.assertTrue(any(self.s.msg('k_shut_t') in c for c in drain(self.panel)))
        self.s.on_notify(moonraker.LOST, [])
        self.assertEqual(self.s.klippy, 'offline')
        self.assertTrue(any(self.s.msg('kb_off') in c for c in drain(self.panel)))
        self.panel.page_detected(own_hmi.PAGES['saver'])
        self.s.on_page_enter('saver')
        self.s.klippy = 'error'
        self.assertFalse([c for c in drain(self.panel) if c.startswith('xstr')])
        self.panel.page_detected(own_hmi.PAGES['move'])
        self.s.on_page_enter('move')
        self.assertTrue(any(self.s.msg('k_err_t') in c for c in drain(self.panel)))

    def test_klippy_hint_tap_asks_again(self):
        """the dialog answered with "No": a tap on the pill brings the question back"""
        spawned = []
        self.s.spawn = lambda coro: spawned.append(coro) or coro.close()
        self.panel.page_detected(own_hmi.PAGES['home'])
        self.s.klippy = 'shutdown'
        self.s.klippy_seen = 'MCU shutdown'
        x, y, w, h = self.s.klippy_bar_box('home')
        self.s.on_frame(tjc.Frame('xy', b'', x=x + w // 2, y=y + h // 2, pressed=False))
        self.assertIsNone(self.s.klippy_seen)
        self.assertEqual(len(spawned), 1)
        self.s.on_frame(tjc.Frame('xy', b'', x=100, y=300, pressed=False))   # elsewhere: nothing
        self.assertEqual(len(spawned), 1)

    def test_wifi_chip_yields_to_the_klippy_hint(self):
        self.panel.page_detected(own_hmi.PAGES['wifi'])
        self.s.klippy = 'disconnected'
        drain(self.panel)
        self.s.render_wifi_chip()
        self.assertEqual(drain(self.panel), [])

    def test_boot_bar_pace_over_time(self):
        """the bar moves on its own over the expected start-up time and stops short of full"""
        self.s.settings.set('boot_secs', 30.0)
        self.s.boot_bar = {'val': 0.0, 'target': float(ownpanel.BOOT_BAR['host']), 'done': False, 'since': 0.0}
        self.assertEqual(self.s.boot_bar_pace(0), ownpanel.BOOT_BAR['host'])
        self.assertAlmostEqual(self.s.boot_bar_pace(15), (ownpanel.BOOT_BAR['host'] + ownpanel.BOOT_BAR['cap']) / 2)
        self.assertEqual(self.s.boot_bar_pace(300), ownpanel.BOOT_BAR['cap'])           # never full by time alone
        self.s.boot_bar_stage(ownpanel.BOOT_BAR['klippy'])
        self.assertEqual(self.s.boot_bar_pace(1), ownpanel.BOOT_BAR['klippy'])          # a stage is a floor

    def test_send_now_bypasses_the_queue(self):
        """the last commands at shutdown are written at once (the writer task is cancelled right after)"""
        written = []
        p = Panel(written.append, own_hmi.OBJECTS, own_hmi.PAGES, pace=0)
        p.send_now('page boot')
        self.assertEqual(written, [tjc.encode('page boot')])
        self.assertTrue(p.queue.empty())

    def test_brightness_restored_after_a_panel_restart(self):
        self.s.settings.set('brightness', 0)                      # saved by an older version
        self.s.init_panel()
        self.assertIn('dim=%d' % ownpanel.DIM_MIN, drain(self.panel))
        self.s.settings.set('brightness', 60)
        self.s.init_panel()
        self.assertIn('dim=60', drain(self.panel))
        self.panel.page_detected(own_hmi.PAGES['home'])
        self.panel.page_detected(own_hmi.PAGES['settings'])
        self.assertIn('h_dim.val=60', drain(self.panel))

    def test_key_click_on_every_press_only_when_on(self):
        press = tjc.Frame('xy', b'', x=10, y=10, pressed=True)
        release = tjc.Frame('xy', b'', x=10, y=10, pressed=False)
        self.s.on_frame(press)
        self.assertEqual(self.beeps(), [])
        self.s.settings.set('click', True)
        self.s.on_frame(press)
        self.s.on_frame(release)
        self.assertEqual(self.beeps(), ['beep 20'])

    def test_signals_for_errors_notices_and_the_end_of_a_print(self):
        self.s.merge({'print_stats': {'state': 'printing'}})
        drain(self.panel)
        self.s.merge({'print_stats': {'state': 'complete'}})      # end of a print: ta-da-daa (2026-11-14)
        run(asyncio.sleep(0.2))
        self.assertEqual(self.beeps(), ['beep 70', 'beep 70', 'beep 380'])
        self.s.merge({'print_stats': {'state': 'printing'}})
        self.s.merge({'print_stats': {'state': 'paused'}})        # notice: two short
        settle()
        self.assertEqual(self.beeps(), ['beep 60', 'beep 60'])
        self.s.merge({'print_stats': {'state': 'error'}})         # error: three long
        settle()
        self.assertEqual(self.beeps(), ['beep 250'] * 3)
        self.s.handle('settings:signals')                         # off
        self.s.merge({'print_stats': {'state': 'printing'}})
        self.s.merge({'print_stats': {'state': 'paused'}})
        settle()
        self.assertEqual(self.beeps(), [])


class KlippyTrouble(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()
        self.s, self.panel, _, _ = make_screen(self.tmp)
        self.s.klippy = 'ready'
        self.panel.page_detected(own_hmi.PAGES['home'])
        drain(self.panel)

    def shutdown(self, msg="MCU 'mcu' shutdown: Timer too close\nThis often indicates the host computer is overloaded"):
        self.s.mr.printer_info = {'state': 'shutdown', 'state_message': msg}
        self.s.on_notify('notify_klippy_shutdown', [])
        settle()

    def test_shutdown_asks_for_firmware_restart_and_goes_away(self):
        self.shutdown()
        cmds = drain(self.panel)
        self.assertIn('page confirm', cmds)
        self.assertIn('t_title.txt="Klipper stopped"', cmds)
        self.assertTrue(any("Timer too close\\rRestart the firmware now?" in c or
                            ('Timer too close' in c and 'Restart the firmware now?' in c) for c in cmds), cmds)
        self.assertIn('p_worm.pic=%d' % own_hmi.PICTURES['worker_base'], cmds)
        self.panel.page_detected(own_hmi.PAGES['confirm'])
        self.s.handle('confirm:yes')
        settle()
        self.assertIn(('printer.firmware_restart', None), self.s.mr.calls)
        cmds = drain(self.panel)
        self.assertIn('t_title.txt="Restarting …"', cmds)
        self.assertIn('page home', cmds)                        # Klipper ready again: the dialog goes away itself
        self.assertIsNone(self.s.klippy_dialog)

    def test_once_per_message(self):
        self.shutdown()
        self.panel.page_detected(own_hmi.PAGES['confirm'])
        self.s.handle('confirm:no')                             # put away
        drain(self.panel)
        self.shutdown()                                         # the same message again: no second dialog
        self.assertNotIn('page confirm', drain(self.panel))
        self.shutdown('Lost communication with MCU')            # a new one: asked again
        self.assertIn('page confirm', drain(self.panel))

    def test_config_error_after_restart(self):
        self.s.mr.klippy_state = 'error'
        self.s.mr.printer_info = {'state': 'error', 'state_message': "Option 'x' is not valid in section 'stepper_x'"}
        self.s.on_notify('notify_klippy_disconnected', [])
        settle()
        cmds = drain(self.panel)
        self.assertIn('t_title.txt="Klipper error"', cmds)
        self.panel.page_detected(own_hmi.PAGES['confirm'])
        self.s.handle('confirm:yes')
        settle()
        self.assertIn(('printer.restart', None), self.s.mr.calls)

    def test_error_that_asks_for_a_firmware_restart(self):
        """an MCU left shut down makes Klipper start into 'error' -- and only FIRMWARE_RESTART helps"""
        self.s.mr.klippy_state = 'error'
        self.s.mr.printer_info = {'state': 'error', 'state_message':
                                  "Can not update MCU 'mcu' config as it is shutdown\nOnce the underlying issue is "
                                  'corrected, use the\n"FIRMWARE_RESTART" command to reset the firmware'}
        self.s.on_notify('notify_klippy_disconnected', [])
        settle()
        self.assertIn('t_title.txt="Klipper stopped"', drain(self.panel))
        self.panel.page_detected(own_hmi.PAGES['confirm'])
        self.s.handle('confirm:yes')
        settle()
        self.assertIn(('printer.firmware_restart', None), self.s.mr.calls)
        self.assertNotIn(('printer.restart', None), self.s.mr.calls)

    def test_restart_into_the_same_failure_asks_again_and_silence_lets_go(self):
        self.shutdown()
        self.panel.page_detected(own_hmi.PAGES['confirm'])
        self.s.mr.klippy_state = 'shutdown'                     # it comes back broken
        self.s.handle('confirm:yes')
        settle()
        cmds = drain(self.panel)
        self.assertIn('t_title.txt="Klipper stopped"', cmds)    # asked again, not stuck on "Restarting"
        self.assertEqual(self.s.klippy_dialog, 'trouble')
        self.s.handle('confirm:yes')
        self.s.mr.klippy_state = 'startup'                      # never answers
        settle()
        self.assertIsNone(self.s.klippy_dialog)
        self.assertIn('page home', drain(self.panel))

    def test_ready_after_a_restart_shows_nothing(self):
        self.s.on_notify('notify_klippy_disconnected', [])
        self.s.on_notify('notify_klippy_ready', [])
        settle()
        self.assertNotIn('page confirm', drain(self.panel))


class Flash(unittest.TestCase):
    def test_inspect(self):
        tmp = tempfile.mkdtemp()
        ok = os.path.join(tmp, 'a.tft')
        fake_tft(ok, size=5000)
        self.assertEqual(tftflash.inspect(ok)['size'], 5000)
        short = os.path.join(tmp, 'b.tft')
        fake_tft(short, size=5000)
        with open(short, 'r+b') as f:
            f.truncate(4000)
        with self.assertRaises(tftflash.FlashError):
            tftflash.inspect(short)


if __name__ == '__main__':
    unittest.main()
