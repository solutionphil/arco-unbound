"""What a failed update step says on the display (2026-11-27): the installer's refusals carry a keyword the display
turns into a sentence an owner can act on, the other steps a generic sentence instead of a bare rc=<n>, the display
flasher's errors their own sentences, the installer a time limit; plus the network update list, the factory reset
during a print and the UART after a display upload.   py tests/test_update_host_errors.py

The shell part (real bash and git) needs a POSIX system (WSL: python3 -m unittest tests.test_update_host_errors)."""
import asyncio
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from arcoscreen import own_hmi, ownfirmware, ownpanel, ownsystem, textfit, tftflash, update   # noqa: E402
from arcoscreen import updatepkg as uu                                   # noqa: E402
from test_ownpanel import make_screen, run, settle                       # noqa: E402
from test_update import MANIFEST, Base                                   # noqa: E402

INSTALLER = os.path.join(ROOT, 'scripts', 'unbound-install.sh')
LANGS = ownpanel.LANGS
FONT = textfit.DEFAULT_FONT
BODY_W, BODY_LINES = own_hmi.SIZES['confirm']['t_body'][0] - 2, own_hmi.SIZES['confirm']['t_body'][1] // 25
NEW_KEYS = ('up_verify', 'up_step_fail', 'up_fe_nottft', 'up_fe_short', 'up_fe_res', 'up_fe_panel', 'fr_busy_b') \
    + tuple(update.HOST_WHY.values())
POSIX = os.name == 'posix' and shutil.which('bash') and shutil.which('git')


def flat(text):
    """a text as the panel got it, without the line breaks the host put in (and the spaces they replaced)"""
    return text.replace('\r', '').replace(' ', '')


def lines(text, width=BODY_W):
    return len(textfit.wrap(text, width, FONT).split('\r'))


def script():
    with open(INSTALLER, encoding='utf-8') as f:
        return f.read()


class InstallerKeywords(unittest.TestCase):
    """the script and the display's table stay together"""

    def test_every_die_names_a_keyword_the_display_knows(self):
        calls = re.findall(r'\bdie (\S+)', script())
        self.assertGreater(len(calls), 15)
        used = set()
        for first in calls:
            if first == '"$WHY_KW"':             # bridge_refusal: its keyword is set just before
                continue
            m = re.fullmatch(r'"\[([a-z]+)\]"', first)
            self.assertIsNotNone(m, first)
            used.add(m.group(1))
        dynamic = set(re.findall(r'WHY_KW="\[([a-z]+)\]"', script()))
        self.assertEqual(dynamic, {'unrelated', 'damaged'})
        used |= dynamic
        self.assertEqual(used, set(update.HOST_WHY) - {uu.TIMEOUT_KW})        # none without a sentence, none unused

    def test_die_puts_the_keyword_first_on_the_marked_line(self):
        self.assertIn('die(){ local kw="$1"; shift; echo "[unbound-install] ERROR: $kw $*" >&2; exit 1; }', script())

    def test_the_english_has_no_place_on_the_display_any_more(self):
        """the shell hints of the reasons stay for the console; the display's sentences name none"""
        for key in NEW_KEYS:
            for t in update.MSG[key]:
                for bad in ('scripts/', 'git ', 'git -C', 'HEAD', 'rc='):
                    self.assertNotIn(bad, t, key)


class Texts(unittest.TestCase):
    def test_six_languages_the_font_holds_them_and_the_notice_fits(self):
        for key in NEW_KEYS:
            texts = update.MSG[key]
            self.assertEqual(len(texts), len(LANGS), key)
            self.assertIs(ownpanel.MSG[key], texts)
            for i, t in enumerate(texts):
                self.assertEqual(re.findall(r'%[sd]', t), [], (key, LANGS[i]))
                self.assertNotIn('"', t)
                self.assertTrue(textfit.holds(FONT, t), (key, LANGS[i]))
                # as the update page shows it: the component's name, the sentence, the code for support
                body = 'Unbound (Host)\r%s\r(rc=1)' % t if key == 'up_step_fail' else 'Unbound (Host)\r' + t
                self.assertLessEqual(lines(body), BODY_LINES, (key, LANGS[i]))
                self.assertLessEqual(len(body), 200, (key, LANGS[i]))           # update_run cuts there

    def test_the_ssh_states_name_the_support_bundle(self):
        for key in ('up_hx_unrelated', 'up_hx_clone', 'up_hx_half', 'up_step_fail', 'up_hx_retry', 'up_hx_timeout',
                    'up_verify'):
            for i, t in enumerate(update.MSG[key]):
                self.assertIn('UNBOUND_SUPPORT', t, (key, LANGS[i]))
        for key in ('up_hx_unrelated', 'up_hx_clone', 'up_hx_half'):
            for t in update.MSG[key]:
                self.assertIn('SSH', t, key)

    def test_the_failed_ams_question_fits(self):
        for i, t in enumerate(update.MSG['up_amsre_b']):
            body = 'AMS\r%s\r(rc=1)' % t
            self.assertLessEqual(lines(body), BODY_LINES, LANGS[i])

    def test_french_puts_a_space_before_the_colon(self):
        fr = LANGS.index('fr')
        for key in NEW_KEYS + ('upn_sys',):
            t = update.MSG[key][fr]
            self.assertIsNone(re.search(r'\S:', t.replace('UNBOUND_SUPPORT', '')), (key, t))
            self.assertIsNone(re.search(r'\S;', t), (key, t))

    def test_the_update_list_words(self):
        for key in ('upn_kit', 'upn_web', 'upn_sys', 'upn_sys_n'):
            for i, t in enumerate(update.MSG[key]):
                self.assertTrue(textfit.holds(FONT, t), (key, LANGS[i]))
        for t in update.MSG['upn_sys']:
            self.assertEqual(re.findall(r'%[sd]', t), ['%d'])
        for t in update.MSG['upn_web']:
            self.assertEqual(re.findall(r'%[sd]', t), ['%s'])


class HostText(Base):
    def test_a_keyword_becomes_its_sentence(self):
        self.s.settings.set('lang', 'en')
        for kw, key in update.HOST_WHY.items():
            got = self.s.update_host_text('[%s] some English reason -- switch the channel first (scripts/channel.sh)'
                                          % kw, 1)
            self.assertEqual(got, update.MSG[key][1])

    def test_an_installer_without_keywords_shows_its_line_as_before(self):
        self.s.settings.set('lang', 'en')
        got = self.s.update_host_text('the package is older than the installed kit', 1)
        self.assertEqual(got, 'The kit was left unchanged.\rthe package is older than the installed kit')

    def test_an_unknown_keyword_and_no_line_get_the_generic_sentence(self):
        self.s.settings.set('lang', 'en')
        self.assertEqual(self.s.update_host_text('[newer] something new', 1),
                         update.MSG['up_step_fail'][1] + '\r(something new)')
        self.assertEqual(self.s.update_host_text(None, 3), update.MSG['up_step_fail'][1] + '\r(rc=3)')

    def test_the_page_shows_the_sentence(self):
        self.INSTALLED = {'unbound': '1.2.0', 'display': '2.0.0', 'ams': 'V-H18-I18-F25328'}
        self.rc['unbound'] = 1
        why = "[branch] the package is for 'beta ', this printer follows 'main' -- switch the channel first"
        with mock.patch.object(uu, 'host_error', why):
            self.open()
            self.tap(3)
            self.go()
            self.yes()
        self.assertEqual(self.title(), 'Update fehlgeschlagen')
        self.assertEqual(flat(self.body()), flat('Unbound (Host)\r' + update.MSG['up_hx_branch'][0]))
        self.assertEqual(self.flashed, [])

    def test_another_step_gets_the_generic_sentence_with_its_code(self):
        self.s.settings.set(update.AMS_SETTING, True)
        self.rc['ams'] = 2
        self.open()
        self.tap(2)                                          # the AMS alone
        self.go()
        self.yes()
        self.assertEqual(self.title(), 'Update fehlgeschlagen')
        self.assertEqual(flat(self.body()), flat('AMS\r%s\r(rc=2)' % update.MSG['up_step_fail'][0]))

    def test_the_version_check_says_what_next(self):
        self.INSTALLED = {'unbound': '1.2.0', 'display': '2.0.0', 'ams': 'V-H18-I18-F25328'}
        m = json.loads(json.dumps(MANIFEST))
        m['components'][0]['reboot'] = False
        self.write_manifest(m)
        with mock.patch.object(uu, 'verify_component', lambda cid, want: False):
            self.open()
            self.tap(2)
            self.tap(3)
            self.go()
            self.yes()
        self.assertIn(flat('Drucker neu starten und das Update wiederholen.'), flat(self.body()))
        self.assertIn('UNBOUND_SUPPORT', flat(self.body()))


class FlashTexts(Base):
    def test_the_flashers_errors_an_owner_meets(self):
        self.s.settings.set('lang', 'en')
        for err, key in (('not a TJC .tft file', 'up_fe_nottft'),
                         ('file incomplete: header says 10 bytes, file has 5', 'up_fe_short'),
                         ('wrong resolution 480x272 (panel is 800x480)', 'up_fe_res'),
                         ('panel does not answer on any baud rate', 'up_fe_panel'),
                         ('panel not ready for the upload (no 0x05); the display is unchanged', 'up_fe_panel'),
                         ('no ack at 40% - flash again (the panel bootloader is intact)', 'up_fe_panel'),
                         ('only 10 of 20 bytes sent', 'up_fe_panel')):
            self.assertEqual(self.s.update_flash_text(tftflash.FlashError(err)), update.MSG[key][1], err)
        self.assertIsNone(self.s.update_flash_text(tftflash.FlashError('serial flashing needs Linux (termios)')))

    def test_a_file_that_is_no_display_firmware(self):
        self.open()
        with open(os.path.join(self.pkg, 'arco-unbound-2.3.0.tft'), 'wb') as f:
            f.write(b'\0' * 300)
        ok, why = run(self.s.update_step(uu, 'display', self.s.up_comps['display']))
        self.assertFalse(ok)
        self.assertEqual(why, update.MSG['up_fe_nottft'][0])
        self.assertEqual(self.flashed, [])

    def test_a_failed_upload_says_what_helps(self):
        def broken(port, path, prog, upload_baud=None):
            raise tftflash.FlashError('panel does not answer on any baud rate')
        self.s.flasher = broken
        self.open()
        self.tap(3)
        self.go()
        self.yes()
        self.assertEqual(self.title(), 'Display-Update fehlgeschlagen')
        self.assertEqual(flat(self.body()), flat(update.MSG['up_fe_panel'][0]))

    def test_an_unknown_error_keeps_its_text(self):
        def broken(port, path, prog, upload_baud=None):
            raise RuntimeError('something else')
        self.s.flasher = broken
        self.open()
        self.tap(3)
        self.go()
        self.yes()
        self.assertEqual(self.body(), 'something else')


class InstallerTimeout(unittest.TestCase):
    def test_a_generous_limit(self):
        self.assertGreaterEqual(uu.INSTALL_TIMEOUT, 15 * 60)
        self.assertLessEqual(uu.INSTALL_TIMEOUT, 60 * 60)

    def test_a_hanging_installer_is_stopped_with_its_group_and_reported(self):
        pkg = tempfile.mkdtemp()
        open(os.path.join(pkg, 'unbound-install.sh'), 'w').close()
        seen = {}

        class Hangs(object):
            pid, returncode = 4321, None

            def __init__(self, cmd, **kw):
                seen['kw'] = kw
                self.calls = 0

            def communicate(self, timeout=None):
                self.calls += 1
                seen.setdefault('timeouts', []).append(timeout)
                if self.calls == 1:
                    raise subprocess.TimeoutExpired('bash', timeout)
                return None, 'half a line\n'
        stopped = []
        with mock.patch.object(uu.subprocess, 'Popen', Hangs), \
                mock.patch.object(uu, '_stop_group', lambda p: stopped.append(p.pid)), \
                redirect_stdout(io.StringIO()), mock.patch.object(sys, 'stderr', io.StringIO()) as err:
            rc = uu.install_unbound({'file': 'k.bundle'}, pkg, False)
        self.assertEqual(rc, 124)
        self.assertEqual(stopped, [4321])
        self.assertEqual(seen['timeouts'][0], uu.INSTALL_TIMEOUT)
        self.assertEqual(seen['kw'].get('start_new_session'), os.name == 'posix')
        self.assertEqual(uu.host_error_parts(uu.host_error)[0], uu.TIMEOUT_KW)
        self.assertIn(uu.HOST_ERROR_MARK + '[timeout]', err.getvalue())

    def test_a_marked_line_splits(self):
        self.assertEqual(uu.host_error_parts('[older] the package is older'), ('older', 'the package is older'))
        self.assertEqual(uu.host_error_parts('the package is older'), (None, 'the package is older'))
        self.assertEqual(uu.host_error_parts(None), (None, None))


@unittest.skipUnless(POSIX, 'needs bash and git (WSL)')
class InstallerRuns(unittest.TestCase):
    """the real installer against throwaway repositories: the marked line starts with its keyword"""

    ENV = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t', 'GIT_COMMITTER_NAME': 't',
           'GIT_COMMITTER_EMAIL': 't@t', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}

    def git(self, cwd, *args):
        return subprocess.run(['git'] + list(args), cwd=cwd, env=dict(os.environ, **self.ENV), check=True,
                              capture_output=True, text=True).stdout.strip()

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.src = os.path.join(self.d, 'src')
        os.makedirs(os.path.join(self.src, 'scripts'))
        with open(os.path.join(self.src, 'VERSION'), 'w') as f:
            f.write('1.0.0\n')
        with open(os.path.join(self.src, 'scripts', 'selfupdate.sh'), 'w') as f:
            f.write('#!/bin/bash\nexit 0\n')
        self.git(self.src, 'init', '-q', '-b', 'main')
        self.git(self.src, 'add', '-A')
        self.git(self.src, 'commit', '-qm', 'one')
        self.old_bundle = os.path.join(self.d, 'old.bundle')
        self.git(self.src, 'bundle', 'create', self.old_bundle, 'main')
        with open(os.path.join(self.src, 'VERSION'), 'w') as f:
            f.write('1.0.1\n')
        self.git(self.src, 'commit', '-qam', 'two')
        self.git(self.src, 'branch', 'beta')
        self.beta_bundle = os.path.join(self.d, 'beta.bundle')
        self.git(self.src, 'bundle', 'create', self.beta_bundle, 'beta')
        self.kit = os.path.join(self.d, 'kit')
        self.git(self.d, 'clone', '-q', self.src, self.kit)

    def install(self, bundle, kit=None):
        env = dict(os.environ, ARCO_KIT=kit or self.kit, ARCO_LOCK_WAIT='1', **self.ENV)
        r = subprocess.run(['bash', INSTALLER, bundle], env=env, capture_output=True, text=True)
        marked = [l for l in r.stderr.splitlines() if l.startswith(uu.HOST_ERROR_MARK)]
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertTrue(marked, r.stderr)
        return uu.host_error_parts(marked[-1][len(uu.HOST_ERROR_MARK):])

    def test_older(self):
        self.assertEqual(self.install(self.old_bundle)[0], 'older')

    def test_branch(self):
        kw, reason = self.install(self.beta_bundle)
        self.assertEqual(kw, 'branch')
        self.assertIn("this printer follows 'main'", reason)       # the English stays for the console

    def test_damaged(self):
        self.assertEqual(self.install(os.path.join(self.d, 'missing.bundle'))[0], 'damaged')
        junk = os.path.join(self.d, 'junk.bundle')
        with open(junk, 'wb') as f:
            f.write(b'not a bundle')
        self.assertEqual(self.install(junk)[0], 'damaged')

    def test_clone(self):
        flat = os.path.join(self.d, 'flat')
        os.makedirs(flat)
        self.assertEqual(self.install(self.old_bundle, kit=flat)[0], 'clone')


class UpdateList(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.s, self.panel, _, _ = make_screen(tempfile.mkdtemp())

    def listing(self, lang, vi):
        self.s.settings.set('lang', lang)

        async def status(method, params=None, timeout=None):
            return {'version_info': vi}
        with mock.patch.object(self.s.mr, 'call', status):
            run(self.s.system_update())
        self.s.upd_chosen = set(vi)                            # the list page (2027-01-01): all of them
        self.s.update_pick_tap(None)
        return self.panel.desired[('confirm', 't_body', 'txt')].strip('"').replace('\\r', '\r').split('\r')

    VI = {'system': {'package_count': 12},
          'arco-unbound': {'version': 'v1.0.8-3-g1a2b3c4', 'remote_version': 'v1.0.9-12-g9f8e7d6c5'},
          'klipper': {'version': 'v0.13.0-412-gabcdef12-dirty', 'remote_version': 'v0.14.0-2-g12345678'},
          'moonraker': {'version': 'v0.9.3-1-gaaaa111', 'remote_version': 'v0.9.3-5-gbbbb222'},
          'mainsail': {'version': 'v2.13.1', 'remote_version': 'v2.13.2'},
          'crowsnest': {'version': 'v4.1.0', 'remote_version': 'v4.1.0'}}

    def test_owner_names_in_the_order_of_the_update(self):
        got = self.listing('en', self.VI)
        self.assertEqual(got[0], 'System packages: 12')
        self.assertTrue(got[1].startswith('Unbound kit: v1.0.8-3'))
        self.assertTrue(got[2].startswith('Web interface Mainsail: v2.13.1 → v2.13.2'))
        self.assertTrue(got[3].startswith('Klipper: '))
        self.assertTrue(got[4].startswith('Moonraker: '))
        self.assertEqual(len(got), 5)                          # crowsnest is up to date

    def test_every_line_fits_one_line_in_every_language(self):
        for lang in LANGS:
            for line in self.listing(lang, self.VI):
                self.assertTrue(textfit.holds(FONT, line), (lang, line))
                self.assertLessEqual(textfit.width(FONT, line), ownsystem.LIST_W, (lang, line))

    def test_the_hash_goes_only_where_the_line_would_not_fit(self):
        self.s.settings.set('lang', 'en')
        self.assertEqual(self.s.update_list_line('moonraker', 'v0.9.3-1-gaaaa111', 'v0.9.3-5-gbbbb222'),
                         'Moonraker: v0.9.3-1-gaaaa111 → v0.9.3-5-gbbbb222')
        long = self.s.update_list_line('klipper', 'v0.13.0-412-gabcdef12-dirty', 'v0.14.0-2-g12345678')
        self.assertEqual(long, 'Klipper: v0.13.0-412-dirty → v0.14.0-2')

    def test_the_progress_names_the_part_too(self):
        self.s.settings.set('lang', 'de')
        self.s.upd_prog = {'names': ['system', 'arco-unbound'], 'x': 2, 'step': 0.0, 'pct': 0}
        self.assertIn('Unbound-Kit', self.s.update_progress_text())


class FactoryReset(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()
        self.s, self.panel, self.runner, _ = make_screen(self.tmp)
        self.s.settings.set('lang', 'de')
        self.s.settings.set('maint', {'hours': 12})

    def test_refused_while_printing_and_said_so(self):
        for state in ('printing', 'paused'):
            self.s.state['print_stats'] = {'state': state}
            self.s.handle('system:factory_reset')
            settle()
            self.assertFalse([c for c in self.runner.cmds if c[0].endswith('wpa_cli')], state)
            self.assertEqual(self.s.settings.get('maint'), {'hours': 12})
            self.assertTrue(os.path.exists(self.s.settings.path))
            self.assertNotIn(('server.database.delete_item', {'namespace': 'mainsail', 'key': 'general.printername'}),
                             self.s.mr.calls)
            body = self.panel.desired[('confirm', 't_body', 'txt')].strip('"').replace('\\r', '\r')
            self.assertEqual(flat(body), flat(update.MSG['fr_busy_b'][0]))

    def test_without_a_print_as_before(self):
        self.s.handle('system:factory_reset')
        settle()
        self.assertTrue([c for c in self.runner.cmds if c[0].endswith('wpa_cli')])
        self.assertFalse(os.path.exists(self.s.settings.path))


class UartBack(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()
        self.s, self.panel, _, self.uart = make_screen(self.tmp)

    def flaky(self, fails):
        real = self.uart.open
        left = [fails]

        def open_():
            if left[0]:
                left[0] -= 1
                raise OSError('device busy')
            real()
        self.uart.open = open_

    def test_a_failed_reopen_clears_the_flag_and_tries_again(self):
        self.flaky(2)
        backs = []
        self.s.uart_back = lambda: backs.append(1)
        tft = os.path.join(self.tmp, 'x.tft')
        open(tft, 'wb').close()

        async def kit_version(expr, timeout=3.0):    # the restarted panel reports it (fw_check_flashed)
            return '9.9.9'
        self.s.ask_panel = kit_version
        with mock.patch.object(self.s, 'fw_expected', lambda: (tft, '9.9.9')):
            run(self.s.flash_firmware(tft, 0))
        self.assertFalse(self.s.fw_flashing)
        settle()
        self.assertEqual(self.uart.events, ['close', 'open'])     # the third try opened it
        self.assertEqual(backs, [1])                               # and the panel was set up anew

    def test_a_failing_flasher_and_reopen_still_clear_the_flag(self):
        self.flaky(1)
        self.s.flasher = lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom'))
        run(self.s.flash_firmware(os.path.join(self.tmp, 'x.tft'), 0))
        self.assertFalse(self.s.fw_flashing)
        settle()
        self.assertEqual(self.uart.events, ['close', 'open'])

    def test_flash_tft_reopens_through_the_same_way(self):
        self.flaky(1)
        self.assertTrue(run(self.s.flash_tft(os.path.join(self.tmp, 'x.tft'))))
        settle()
        self.assertEqual(self.uart.events, ['close', 'open'])


class Notice(unittest.TestCase):
    def test_ascii_lines_that_fit_and_do_not_overlap(self):
        notice = ownfirmware.FW_NOTICE
        self.assertEqual(len(notice), 6)
        longest = len('Bitte warten, bis das Update fertig ist. Nicht ausschalten.')    # fitted 760 px before
        ys = [y for _, y, _ in notice]
        self.assertEqual(ys, sorted(ys))
        for (text, y, _), nxt in zip(notice, ys[1:] + [None]):
            self.assertTrue(all(32 <= ord(ch) < 127 for ch in text), text)
            self.assertNotIn('"', text)
            self.assertLessEqual(len(text), longest, text)
            if nxt is not None:
                self.assertGreaterEqual(nxt - y, 45, text)
        self.assertLessEqual(ys[-1] + ownfirmware.FW_NOTICE_H, 480)
        self.assertIn('Ne pas eteindre', notice[4][0])
        self.assertIn('No apagar', notice[5][0])
        x, y, w, h = ownfirmware.FW_BAR                     # the bar stands between the first line and the rest
        self.assertLessEqual(ys[0] + ownfirmware.FW_NOTICE_H, y)
        self.assertGreaterEqual(ys[1], y + h)

    def test_quickstart_names_the_wait(self):
        with open(os.path.join(ROOT, 'docs', 'QUICKSTART.md'), encoding='utf-8') as f:
            text = f.read()
        self.assertIn('Preparing the\n   display update', text)
        self.assertIn('at most 20 minutes', text)
        self.assertEqual(ownfirmware.FirmwareMixin.FW_HOLD_MAX, 20 * 60)


if __name__ == '__main__':
    unittest.main()
