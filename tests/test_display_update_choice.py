"""The display's update key with a choice, the restart offered after a kit update from elsewhere, and a Wi-Fi that is
joined but has no address (2027-01-01).

Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.

py -3 tests/test_display_update_choice.py"""
import asyncio
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from test_ownpanel import make_screen, settle                     # noqa: E402
from arcoscreen import own_hmi, ownpanel, ownsystem, textfit, update, updatepkg, wifi      # noqa: E402

LANGS = ownpanel.LANGS


class Base(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.s, self.panel, self.runner, _ = make_screen(tempfile.mkdtemp())
        self.s.settings.set('lang', 'en')
        self.boot = 'boot-1'
        for target, name, value in ((ownsystem, 'boot_id', lambda: self.boot),
                                    (updatepkg, 'kit_version', lambda: self.version),
                                    (updatepkg, 'detect_after_pending', lambda: self.pending)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.version, self.pending = '1.2.13', None

    def page(self, name):
        self.panel.page_detected(own_hmi.PAGES[name])

    def text(self, page, obj):
        return (self.panel.desired.get((page, obj, 'txt')) or '').strip('"').replace('\\r', '\r')

    def tap(self, event):
        self.s.handle(event)
        settle()


VI = {'system': {'package_count': 12},
      'arco-unbound': {'version': 'v1.2.13-0-g1a2b3c4', 'remote_version': 'v1.2.14-0-g9f8e7d6'},
      'klipper': {'version': 'v0.14.0-20-gabcdef12', 'remote_version': 'v0.14.0-31-g12345678'},
      'moonraker': {'version': 'v0.11.0-37', 'remote_version': 'v0.11.0-40'},
      'mainsail': {'version': 'v2.13.1', 'remote_version': 'v2.13.2'},
      'fluidd': {'version': 'v1.30.0', 'remote_version': 'v1.30.1'},
      'Spoolman': {'version': 'v0.27.1', 'remote_version': 'v0.28.0'}}


class Choice(Base):
    def open(self, vi):
        self.s.mr.version_info = vi
        self.page('system')
        self.tap('system:update')

    def upgraded(self):
        return [p['name'] for m, p in self.s.mr.calls if m == 'machine.update.upgrade']

    def test_only_the_kit_is_chosen_to_begin_with(self):
        self.open(VI)
        self.assertEqual(self.panel.current_page, 'list')
        self.assertEqual(self.text('list', 't_ltitle'), 'Choose updates')
        self.assertEqual((self.text('list', 'b_row1'), self.text('list', 't_inf1')), ('→ Install now', '1 selected'))
        self.assertEqual(self.text('list', 'b_row2'), '● Unbound kit')
        self.assertEqual(self.text('list', 't_inf2'), 'v1.2.13-0\r→ v1.2.14-0')
        rows = [self.s.update_pick_row(i)[0] for i in self.s.lst_items[2:]]
        self.assertEqual(len(rows), 6)
        self.assertFalse([r for r in rows if r.startswith('●')])
        self.tap('list:row 1')
        self.assertEqual(self.panel.current_page, 'confirm')
        self.assertEqual(self.s.confirm_back, 'list')                    # No: back to the list
        self.assertNotIn('Klipper', self.text('confirm', 't_body'))
        self.tap('confirm:yes')
        self.assertEqual(self.upgraded(), ['arco-unbound'])
        self.assertEqual(self.text('confirm', 't_title'), 'Restart needed')
        self.assertTrue(self.s.update_reboot_due())
        self.assertNotIn('machine.reboot', [m for m, _ in self.s.mr.calls])
        self.tap('confirm:yes')
        self.assertIn('machine.reboot', [m for m, _ in self.s.mr.calls])

    def test_a_tap_chooses_and_the_order_is_moonrakers(self):
        self.open(VI)
        names = [i and i[0] for i in self.s.lst_items]
        for name in ('moonraker', 'klipper', 'system'):
            i = names.index(name)
            self.s.lst_page = i // 6
            self.tap('list:row %d' % (i % 6 + 1))
        self.s.lst_page = 0
        self.tap('list:row 1')
        self.tap('confirm:yes')
        self.assertEqual(self.upgraded(), ['system', 'arco-unbound', 'klipper', 'moonraker'])

    def test_without_a_kit_update_nothing_is_chosen(self):
        self.open({k: v for k, v in VI.items() if k != 'arco-unbound'})
        self.assertEqual(self.text('list', 't_inf1'), '0 selected')
        self.tap('list:row 1')
        self.assertEqual(self.text('confirm', 't_title'), 'Nothing selected')
        self.assertEqual(self.upgraded(), [])
        self.page('list')
        self.s.lst_page = 0
        i = [i and i[0] for i in self.s.lst_items].index('klipper')
        self.tap('list:row %d' % (i + 1))
        self.tap('list:row 1')
        self.tap('confirm:yes')
        self.assertEqual(self.upgraded(), ['klipper'])
        self.assertEqual(self.text('confirm', 't_title'), 'Update finished')        # no restart of the printer
        self.assertEqual(self.s.confirm_back, 'system')
        self.assertFalse(self.s.update_reboot_due())

    def test_a_single_update_is_asked_at_once(self):
        self.open({'klipper': VI['klipper']})
        self.assertEqual(self.panel.current_page, 'confirm')
        self.assertIn('Klipper', self.text('confirm', 't_body'))

    def test_back_leads_to_system_and_a_print_refuses(self):
        self.open(VI)
        self.s.state['print_stats'] = {'state': 'printing'}
        self.tap('list:row 1')
        self.assertEqual(self.upgraded(), [])
        self.assertIsNone(self.s.pending)
        self.page('list')
        self.tap('list:back')
        self.assertEqual(self.panel.current_page, 'system')

    def test_a_print_started_under_the_question(self):
        self.open(VI)
        self.tap('list:row 1')
        self.s.state['print_stats'] = {'state': 'printing'}
        self.tap('confirm:yes')
        self.assertEqual(self.upgraded(), [])

    def test_the_right_arrow_goes_on_to_the_installation(self):
        self.open({k: VI[k] for k in ('arco-unbound', 'system')})
        self.assertEqual(self.text('list', 't_lpage'), 'Install: 1 selected')
        self.tap('list:row 3')
        self.assertEqual(self.text('list', 't_lpage'), 'Install: 2 selected')
        self.tap('list:next')
        self.assertEqual((self.panel.current_page, self.s.confirm_back), ('confirm', 'list'))
        self.assertEqual(self.upgraded(), [])                            # asked first
        self.tap('confirm:yes')
        self.assertEqual(self.upgraded(), ['system', 'arco-unbound'])

    def test_with_two_pages_the_arrow_turns_the_page_first(self):
        self.open(VI)
        self.assertEqual(self.text('list', 't_lpage'), 'Page 1 / 2 · 8 entries')
        self.tap('list:next')
        self.assertEqual((self.panel.current_page, self.s.lst_page), ('list', 1))
        self.assertEqual(self.text('list', 't_lpage'), 'Install: 1 selected')
        self.tap('list:prev')
        self.assertEqual(self.s.lst_page, 0)
        self.tap('list:next')
        self.tap('list:next')
        self.assertEqual(self.panel.current_page, 'confirm')
        self.tap('confirm:yes')
        self.assertEqual(self.upgraded(), ['arco-unbound'])

    def slow(self, answer):
        """a check that answers only when self.gate is set"""
        self.gate, self.asked, real = asyncio.Event(), 0, self.s.mr.call

        async def call(method, params=None, **kw):
            if method != 'machine.update.status':
                return await real(method, params, **kw)
            self.asked += 1
            await self.gate.wait()
            if isinstance(answer, Exception):
                raise answer
            return {'version_info': answer}
        self.s.mr.call = call
        self.page('system')
        self.tap('system:update')

    def answer(self):
        self.gate.set()
        settle()

    def test_the_check_is_said_at_once(self):
        self.slow(VI)
        self.assertEqual(self.text('confirm', 't_title'), 'Checking for updates …')
        self.assertEqual((self.panel.current_page, self.s.confirm_back), ('confirm', 'system'))
        self.answer()
        self.assertEqual(self.panel.current_page, 'list')

    def test_the_check_ends_in_up_to_date_or_an_error(self):
        for reply, title in (({}, 'Everything is up to date'), (RuntimeError('offline'), 'Update failed')):
            self.slow(reply)
            self.answer()
            self.assertEqual(self.text('confirm', 't_title'), title)
            self.page('system')

    def test_a_closed_check_opens_nothing(self):
        self.slow(VI)
        self.tap('confirm:no')
        self.page('system')
        self.answer()
        self.assertEqual(self.panel.current_page, 'system')

    def test_a_second_tap_brings_the_note_back_without_a_second_check(self):
        self.slow(VI)
        self.tap('confirm:no')
        self.page('system')
        self.tap('system:update')
        self.assertEqual(self.text('confirm', 't_title'), 'Checking for updates …')
        self.answer()
        self.assertEqual((self.panel.current_page, self.asked), ('list', 1))

    def test_another_question_meanwhile_is_not_replaced(self):
        self.slow(VI)
        self.s.confirm('Something else', 'x')
        self.answer()
        self.assertEqual(self.text('confirm', 't_title'), 'Something else')

    def test_a_long_list_says_how_many_more(self):
        self.open(VI)
        self.s.upd_chosen = set(VI)
        self.tap('list:row 1')
        lines = self.text('confirm', 't_body').split('\r')
        self.assertEqual((len(lines), lines[-1]), (6, '… +2'))

    def test_the_rows_fit(self):
        w, _ = own_hmi.SIZES['list']['b_row1']
        font = own_hmi.FONTS['list'].get('b_row1', textfit.DEFAULT_FONT)
        iw, ifont = own_hmi.SIZES['list']['t_inf1'][0], own_hmi.FONTS['list'].get('t_inf1', textfit.DEFAULT_FONT)
        for lang in LANGS:
            self.s.settings.set('lang', lang)
            self.open(VI)
            self.s.upd_chosen = set(VI)
            for item in self.s.lst_items:
                name, info = self.s.update_pick_row(item)
                self.assertLessEqual(textfit.width(font, name), w, (lang, name))
                for line in info.split('\r'):
                    self.assertLessEqual(textfit.width(ifont, line), iw, (lang, line))


class RestartNotice(Base):
    def setUp(self):
        Base.setUp(self)
        self.s._klippy = 'ready'
        self.page('home')
        self.assertFalse(self.s.kit_restart_notice())                    # the first look of this boot

    def looks(self, n):
        return [self.s.kit_restart_notice() for _ in range(n)]

    def test_nothing_changed(self):
        self.assertEqual(self.looks(4), [False] * 4)

    def test_asked_once_from_the_second_look_on(self):
        self.version = '1.2.14'
        self.assertEqual(self.looks(2), [False, True])
        self.assertIn('Arco Unbound 1.2.14 is installed.', self.text('confirm', 't_body'))
        self.assertIn('Restart now?', self.text('confirm', 't_body'))
        self.tap('confirm:no')
        self.page('home')
        self.assertEqual(self.looks(5), [False] * 5)
        self.assertTrue(self.s.update_reboot_due())                      # the System page says "restart pending"
        self.assertNotIn('machine.reboot', [m for m, _ in self.s.mr.calls])

    def test_a_restart_of_the_display_program_changes_nothing(self):
        self.version = '1.2.14'
        self.s.kit_looks = 0                                             # as after its start: same settings, same boot
        self.assertEqual(self.looks(2), [False, True])

    def test_after_the_printers_restart_it_is_over(self):
        self.version = '1.2.14'
        self.looks(2)
        self.boot = 'boot-2'
        self.page('home')
        self.s.pending = self.s.pending_no = None
        self.assertEqual(self.looks(4), [False] * 4)
        self.assertFalse(self.s.update_reboot_due())

    def test_never_in_a_print_and_later_all_the_same(self):
        self.version = '1.2.14'
        for state in ('printing', 'paused'):
            self.s.state['print_stats'] = {'state': state}
            self.assertEqual(self.looks(4), [False] * 4)
        self.s.state['print_stats'] = {'state': 'complete'}
        self.assertEqual(self.looks(1), [True])

    def test_waits_for_another_page_dialog_or_update(self):
        self.version = '1.2.14'
        self.looks(1)
        for name, value in (('up_run', {'ordered': ['unbound'], 'done': 0}), ('upd_prog', {'x': 1}), ('saver', True),
                            ('pending', lambda: None)):
            old = getattr(self.s, name, None)
            setattr(self.s, name, value)
            self.assertEqual(self.looks(1), [False], name)
            setattr(self.s, name, old)
        self.page('move')
        self.assertEqual(self.looks(1), [False])
        self.page('home')
        self.assertEqual(self.looks(1), [True])

    def test_an_after_update_still_at_work(self):
        self.version, self.pending = '1.2.14', 'abcdef1234567'
        self.assertEqual(self.looks(9), [False] * 9)
        self.assertEqual(self.looks(1), [True])                          # left over: asked all the same, in the end

    def test_the_stick_has_asked_already(self):
        self.s.settings.set(update.REBOOT_DUE, self.boot)
        self.version = '1.2.14'
        self.assertEqual(self.looks(4), [False] * 4)

    def test_no_boot_id_no_question(self):
        self.boot, self.version = '', '1.2.14'
        self.assertEqual(self.looks(4), [False] * 4)


class NoAddress(Base):
    def status(self, *answers):
        """wpa_cli status answers in turn, the last one for good; `hostname -I` gives a LAN address"""
        answers, real = list(answers), self.runner

        async def call(args, timeout=45):
            if args[-1] == 'status':
                return 0, answers.pop(0) if len(answers) > 1 else answers[0], ''
            if args[0] == 'hostname':
                return 0, '10.9.9.9\n', ''
            return await real(args, timeout)
        self.s.wifi.run = call

    JOINED = 'wpa_state=COMPLETED\nssid=Net0\n'
    THERE = JOINED + 'ip_address=192.168.1.50\n'

    def connect(self):
        self.page('wifi')
        self.s.wifi.selected = {'ssid': 'Net0', 'raw': b'Net0', 'secure': True}
        asyncio.get_event_loop().run_until_complete(self.s.wifi.connect('secret123'))

    def drawn(self):
        self.page('wifi')
        sent = []
        with mock.patch.object(self.panel, 'command', lambda c, *a, **k: sent.append(str(c))):
            self.s.render_wifi_chip()
        return ' '.join(sent)

    def test_joined_without_an_address(self):
        self.status(self.JOINED)
        self.connect()
        self.assertEqual(self.text('confirm', 't_title'), 'No address from the router')
        self.assertIn('WPA2', self.text('confirm', 't_body'))
        self.assertIn('No address: Net0', self.drawn())
        self.assertNotIn('Connected', self.drawn())
        self.s.render_status()
        self.assertEqual(self.panel.desired[('wifi', 'p_wifi', 'pic')], str(self.s.icon('wifi_off')))

    def test_the_address_may_take_a_moment(self):
        self.status(self.JOINED, self.JOINED, self.JOINED, self.THERE)
        self.connect()
        self.assertFalse(self.s.wifi.no_address)
        self.assertIn('Connected to Net0 (192.168.1.50)', self.drawn())

    def test_not_joined_is_no_address_problem(self):
        self.status('wpa_state=SCANNING\n')
        asyncio.get_event_loop().run_until_complete(self.s.wifi.refresh_status())
        self.assertFalse(self.s.wifi.no_address)
        self.assertEqual(self.s.wifi.ip, '10.9.9.9')                     # the LAN address, for the System page
        self.assertIn('Not connected', self.drawn())

    def test_the_wait_ends(self):
        self.status(self.JOINED)
        n = []
        real = self.s.wifi.refresh_status

        async def count():
            n.append(1)
            await real()
        self.s.wifi.refresh_status = count
        self.assertFalse(asyncio.get_event_loop().run_until_complete(self.s.wifi.wait_address()))
        self.assertEqual(len(n), wifi.ADDRESS_TIMEOUT)

    def test_the_notice_fits(self):
        w, h = own_hmi.SIZES['confirm']['t_body']
        for lang in LANGS:
            i = LANGS.index(lang)
            for body in (ownpanel.MSG['wifi_noip_b'][i] % ('W' * 20),
                         update.MSG['up_kit_new'][i] % '1.2.13' + '\r' + update.MSG['up_reboot_b1'][i]):
                lines = ownsystem.body_lines(body)
                self.assertLessEqual(lines, ownsystem.BODY_LINES, (lang, body))


if __name__ == '__main__':
    unittest.main()
