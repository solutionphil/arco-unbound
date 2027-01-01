"""Actions on the display that wait say so: "One moment" after a slow "Yes", "Starting" on the Start key, "Scanning" on
the Wi-Fi page, and a "Yes" to a question from before the program's start (2027-01-02).

Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.

py -3 tests/test_display_quick_feedback.py"""
import asyncio
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from test_ownpanel import make_screen, settle                     # noqa: E402
from arcoscreen import own_hmi, ownpanel, ownprint, textfit      # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.s, self.panel, self.runner, _ = make_screen(tempfile.mkdtemp())
        self.s.settings.set('lang', 'en')
        for target, name in ((ownpanel, 'YES_NOTE'), (ownprint, 'START_HOLD')):
            p = mock.patch.object(target, name, 0.01)
            p.start()
            self.addCleanup(p.stop)
        self.gate = asyncio.Event()

    def page(self, name):
        self.panel.page_detected(own_hmi.PAGES[name])

    def text(self, page, obj):
        return (self.panel.desired.get((page, obj, 'txt')) or '').strip('"').replace('\\r', '\r')

    def seen(self, page, obj):
        """every text that went out for it on its own page"""
        out = []
        while not self.panel.queue.empty():
            cmd = str(self.panel.queue.get_nowait())
            if cmd.startswith('%s.txt=' % obj):
                out.append(cmd.split('=', 1)[1].strip('"').replace('\\r', '').strip())
        return out

    def tap(self, event):
        self.s.handle(event)
        settle()

    def release(self):
        self.gate.set()
        settle()


class SlowYes(Base):
    def ask(self, action, **more):
        self.page('system')
        self.s.confirm('Question?', 'Body', action=action, **more)
        settle()

    async def slow(self):
        await self.gate.wait()

    def test_a_slow_action_says_one_moment_and_ends_on_the_page_before(self):
        self.ask(self.slow)
        seq = self.s.confirm_seq
        self.tap('confirm:yes')
        self.assertEqual((self.text('confirm', 't_body'), self.text('confirm', 'b_no')), ('One moment …', 'Close'))
        self.assertEqual(self.panel.desired[('confirm', 'b_yes', 'vis')], '0')
        self.assertEqual(self.s.confirm_seq, seq)            # print_call and others compare it
        self.release()
        self.assertEqual(self.panel.current_page, 'system')

    def test_a_quick_action_shows_no_note(self):
        async def quick():
            self.panel.goto('home')
        self.ask(quick)
        self.tap('confirm:yes')
        self.assertEqual(self.panel.current_page, 'home')
        self.assertNotIn('One moment …', self.seen('confirm', 't_body'))

    def test_the_action_s_own_notice_stays(self):
        async def own():
            self.s.confirm('Running', 'Step 1', buttons=False)
            await self.gate.wait()
        self.ask(own)
        self.tap('confirm:yes')
        self.assertEqual(self.text('confirm', 't_body'), 'Step 1')
        self.release()
        self.assertEqual(self.panel.current_page, 'confirm')

    def test_a_notice_opened_after_the_note_stays(self):
        async def late():
            await self.gate.wait()
            self.s.confirm('Failed', 'Why', yes=False)
        self.ask(late)
        self.tap('confirm:yes')
        self.release()
        self.assertEqual((self.panel.current_page, self.text('confirm', 't_body')), ('confirm', 'Why'))

    def test_close_leaves_the_action_running_and_is_no_no(self):
        said, done = [], []

        async def act():
            await self.gate.wait()
            done.append(1)
        self.ask(act, no=lambda: said.append('no'))
        self.tap('confirm:yes')
        self.tap('confirm:no')
        self.assertEqual((self.panel.current_page, said, done), ('system', [], []))
        self.panel.goto('home')
        self.release()
        self.assertEqual((self.panel.current_page, done), ('home', [1]))       # and the end moves nobody

    def test_an_action_that_fails_after_the_note_leaves_the_page(self):
        async def bad():
            await self.gate.wait()
            raise RuntimeError('x')
        self.ask(bad)
        self.tap('confirm:yes')
        with self.assertLogs('arcoscreen.ownpanel', 'ERROR'):
            self.release()
        self.assertEqual(self.panel.current_page, 'system')

    def test_cancelling_a_print(self):
        call = self.s.mr.call

        async def slow_cancel(method, params=None, timeout=10):
            if method == 'printer.print.cancel':
                await self.gate.wait()
            return await call(method, params, timeout)
        self.s.mr.call = slow_cancel
        self.s.state['print_stats'] = {'state': 'printing', 'filename': 'a.gcode'}
        self.page('printing')
        self.tap('print:stop')
        self.tap('confirm:yes')
        self.assertEqual(self.text('confirm', 't_body'), 'One moment …')
        self.release()
        self.assertEqual(self.panel.current_page, 'printing')
        self.assertIn('printer.print.cancel', [m for m, _ in self.s.mr.calls])


class OldQuestion(Base):
    def test_yes_to_a_question_of_the_program_before_goes_back(self):
        self.page('confirm')
        self.tap('confirm:yes')
        self.assertEqual(self.panel.current_page, 'system')        # where its "No" goes too

    def test_a_second_tap_on_yes_moves_nothing(self):
        async def act():
            await self.gate.wait()
        self.page('home')
        self.s.confirm('Question?', 'Body', action=act)
        self.s.handle('confirm:yes')
        self.s.handle('confirm:yes')
        settle()
        self.assertEqual(self.panel.current_page, 'confirm')


class Start(Base):
    def setUp(self):
        super(Start, self).setUp()
        self.s.open_job('a.gcode', {'filament_type': 'PLA'})
        settle()
        self.seen('job', 'b_jstart')
        call = self.s.mr.call

        async def slow(method, params=None, timeout=10):
            if method == 'printer.print.start':
                await self.gate.wait()
            return await call(method, params, timeout)
        self.s.mr.call = slow

    def test_the_key_says_starting_at_once(self):
        self.tap('job:start')
        self.assertEqual(self.seen('job', 'b_jstart'), ['Starting …'])
        self.release()                                       # taken: the word stays until the print's page comes ...
        asyncio.get_event_loop().run_until_complete(asyncio.sleep(0.05))
        self.assertEqual(self.seen('job', 'b_jstart'), ['Print'])      # ... or the hold is over
        self.assertNotIn(('job', 'b_jstart', 'txt'), self.panel.desired)
        self.assertNotIn(('job', 'b_jstart', 'font'), self.panel.desired)

    def test_a_refused_start_gives_the_word_back(self):
        self.s.mr.fail.add('printer.print.start')
        self.tap('job:start')
        self.release()
        self.assertEqual(self.panel.current_page, 'confirm')
        self.assertNotIn(('job', 'b_jstart', 'txt'), self.panel.desired)

    def test_no_word_when_nothing_starts(self):
        self.s.state['print_stats'] = {'state': 'printing', 'filename': 'b.gcode'}
        self.tap('job:start')
        self.assertEqual(self.seen('job', 'b_jstart'), [])


class Scan(Base):
    def setUp(self):
        super(Scan, self).setUp()
        self.page('wifi')
        self.scans = []

        async def scan(rescan=False):
            self.scans.append(rescan)
            if rescan:
                await self.gate.wait()
        self.s.wifi.scan = scan

    def test_the_key_says_scanning_and_a_second_tap_starts_no_second_scan(self):
        self.tap('wifi:scan')
        self.tap('wifi:scan')
        self.assertEqual(self.seen('wifi', 'b_scan'), ['Scanning …'])
        self.assertEqual(self.scans, [False, True])
        self.release()
        self.assertEqual(self.seen('wifi', 'b_scan'), ['Rescan'])
        self.assertNotIn(('wifi', 'b_scan', 'txt'), self.panel.desired)
        self.tap('wifi:scan')
        self.assertEqual(self.scans, [False, True, False, True])

    def test_a_scan_that_fails_gives_the_key_back(self):
        async def bad(rescan=False):
            raise RuntimeError('no wpa')
        self.s.wifi.scan = bad
        with self.assertLogs('arcoscreen.ownpanel', 'ERROR'):
            self.tap('wifi:scan')
        self.assertEqual(self.seen('wifi', 'b_scan')[-1], 'Rescan')
        self.assertEqual(self.s.wifi_scans, 0)


class Words(Base):
    def test_every_word_fits_its_key_in_every_language(self):
        for key, page, obj in (('j_starting', 'job', 'b_jstart'), ('home_print', 'job', 'b_jstart'),
                               ('w_scanning', 'wifi', 'b_scan'), ('w_scan', 'wifi', 'b_scan')):
            for lang in ownpanel.LANGS:
                self.s.settings.set('lang', lang)
                word = self.s.msg(key)
                font = self.s.fitters[0].font_for(page, obj, word)[0]
                self.assertTrue(all(textfit.holds(font, c) for c in word), (key, lang, font))
                self.assertNotEqual(font, 4, (key, lang))      # the thin font: and Flexit's key has no symbol in it
                self.assertLess(textfit.width(font, word), own_hmi.SIZES[page][obj][0] - 16, (key, lang))


if __name__ == '__main__':
    unittest.main()
