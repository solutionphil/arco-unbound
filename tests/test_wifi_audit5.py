"""Audit 5, Wi-Fi fixes of 2026-12-14.

  W5-1  the setup portal lists the networks with their real names: wpa_cli / iw print them escaped (Caf\\xc3\\xa9,
        Home\\"Net), the escaped text went into the Wi-Fi file as the name, the printer never joined and the portal
        came back after every restart. The list now carries the real bytes (hex), and the file gets them.
  W5-3  the display decoded only \\xNN: Home\\"Net and Back\\\\slash kept their backslashes and never connected.
        Both now use arcoscreen/ssidtext.py.
  W5-2  the factory reset in the privacy mode removed no network (wpa_supplicant does not run there) and then
        switched the mode off, which brought the old network back. The root helper (arco-privacy wifi-reset) now
        edits the file itself, before the mode goes off.
  W5-6  arco-wifi-rearm.sh armed the whole first start at every boot on a printer without Wi-Fi -- online by cable, or
        offline on purpose. Now only with no network at all and no "offline on purpose" stamp, and the first start it
        arms reads only wifi-seed.txt from the stick.

The shell parts need bash with GNU tools (WSL: cd tests; python3 -m unittest test_wifi_audit5)."""
import asyncio
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from arcoscreen import ownpanel, ssidtext, textfit, update, wifi as wifimod          # noqa: E402
from test_audit_small_display import BODY_LINES, BODY_W, lines                     # noqa: E402
from test_ownpanel import make_screen, settle                                        # noqa: E402
from test_portal_wpa import load_portal                                              # noqa: E402

SCRIPTS = os.path.join(ROOT, 'scripts')
PORTAL_PY = os.path.join(SCRIPTS, 'wifi-portal', 'portal.py')
PRIVACY = os.path.join(SCRIPTS, 'arco-privacy.sh')
REARM = os.path.join(SCRIPTS, 'arco-wifi-rearm.sh')
SEED = os.path.join(SCRIPTS, 'apply-selfflash-seed.sh')
FIRSTRUN = os.path.join(SCRIPTS, 'arco-firstrun.sh')
POSIX = os.name == 'posix' and bool(shutil.which('bash'))
FLOCK = POSIX and bool(shutil.which('flock'))

# the audit's names, plus bytes that are no UTF-8 and a control character
NAMES = [b'M\xc3\xbcller-G\xc3\xa4ste', b'Caf\xc3\xa9', '家里的WiFi'.encode('utf-8'), b'Home"Net', b'Back\\slash',
         b'tab\there', b'\xff\xfe-not-utf8', b' lead and trail ', b'plain']


def printf_encode(raw):
    """wpa_supplicant's printf_encode (src/utils/common.c): how wpa_cli prints an SSID"""
    out = []
    for c in raw:
        if c == 0x22:
            out.append('\\"')
        elif c == 0x5c:
            out.append('\\\\')
        elif c == 0x1b:
            out.append('\\e')
        elif c == 0x0a:
            out.append('\\n')
        elif c == 0x0d:
            out.append('\\r')
        elif c == 0x09:
            out.append('\\t')
        elif 32 <= c <= 126:
            out.append(chr(c))
        else:
            out.append('\\x%02x' % c)
    return ''.join(out)


def iw_escape(raw):
    """iw's print_ssid_escaped (util.c): how `iw scan` prints an SSID"""
    out = []
    for i, c in enumerate(raw):
        if 32 < c < 127 and c != 0x5c:
            out.append(chr(c))
        elif c == 0x20 and 0 < i < len(raw) - 1:
            out.append(' ')
        else:
            out.append('\\x%02x' % c)
    return ''.join(out)


def conf_ssid(text):
    """the SSID bytes wpa_supplicant reads from a written file (wpa_config_parse_string): quoted -> the bytes up to
    the LAST quote, else hex"""
    m = re.search(r'^[ \t]*ssid=(.*)$', text, re.M)
    assert m, text
    v = m.group(1)
    if v.startswith('"'):
        assert v.endswith('"') and len(v) >= 2, v
        return v[1:-1].encode('utf-8')
    return bytes.fromhex(v)


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', newline='\n', encoding='utf-8') as fh:
        fh.write(text)
    if mode:
        os.chmod(path, mode)


def read(path):
    with open(path, encoding='utf-8') as fh:
        return fh.read()


def run(coro):
    return asyncio.get_event_loop().run_until_complete(coro)


# ---- the shared decoder -------------------------------------------------------------------------------------------
class Decode(unittest.TestCase):
    def test_wpa_cli_form_back_to_the_bytes(self):
        for raw in NAMES:
            self.assertEqual(ssidtext.decode_scan(printf_encode(raw)), raw, raw)

    def test_iw_form_back_to_the_bytes(self):
        for raw in NAMES:
            self.assertEqual(ssidtext.decode_scan(iw_escape(raw)), raw, raw)

    def test_label_is_the_text_or_the_escaped_form(self):
        self.assertEqual(ssidtext.label(b'Caf\xc3\xa9'), 'Café')
        self.assertEqual(ssidtext.label('家里的WiFi'.encode('utf-8')), '家里的WiFi')
        self.assertEqual(ssidtext.label(b'Home"Net'), 'Home"Net')
        self.assertEqual(ssidtext.label(b'\xff\xfe-not-utf8'), '\\xff\\xfe-not-utf8')
        self.assertEqual(ssidtext.label(b'tab\there'), 'tab\\x09here')

    def test_quoted_only_what_the_quoted_form_carries(self):
        self.assertEqual(ssidtext.conf_value(b'Caf\xc3\xa9'), '"Café"')
        for raw in (b'Home"Net', b'Back\\slash', b'tab\there', b'\xff\xfe-not-utf8', b'a\x7fb', b'a\xc2\x85b'):
            self.assertEqual(ssidtext.conf_value(raw), raw.hex(), raw)

    def test_hidden_and_overlong_names_are_not_usable(self):
        self.assertFalse(ssidtext.usable(b''))
        self.assertFalse(ssidtext.usable(b'\x00\x00\x00'))
        self.assertFalse(ssidtext.usable(b'x' * 33))
        self.assertTrue(ssidtext.usable(b'x' * 32))


# ---- W5-1 the portal ----------------------------------------------------------------------------------------------
class PortalList(unittest.TestCase):
    def setUp(self):
        self.p = load_portal()
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.p.WPA_CONF = os.path.join(self.d, 'wpa.conf')
        self.p.retire_stick_wifi = lambda: None
        self.p.reboot_later = lambda: None

    def scan_lines(self, enc=printf_encode):
        return ('\n'.join(enc(r) for r in NAMES) + '\n').encode('ascii')

    def submit(self, body):
        h = self.p.H.__new__(self.p.H)
        h.path = '/connect'
        b = body.encode('ascii')
        h.headers = {'Content-Length': str(len(b))}
        h.rfile = io.BytesIO(b)
        sent = []
        h._send = lambda code, text, *a: sent.append((code, text))
        h.do_POST()
        return sent

    def test_the_list_carries_the_real_bytes(self):
        for enc in (printf_encode, iw_escape):
            nets = json.loads(self.p.networks_json(self.scan_lines(enc)))
            self.assertEqual([bytes.fromhex(n['hex']) for n in nets], NAMES, enc)
            self.assertEqual(nets[1]['name'], 'Café')
            self.assertEqual(nets[3]['name'], 'Home"Net')

    def test_picked_from_the_list_the_file_gets_the_real_name(self):
        nets = json.loads(self.p.networks_json(self.scan_lines()))
        for n, raw in zip(nets, NAMES):
            sent = self.submit('ssid_hex=%s&psk=password123&cc=DE' % n['hex'])
            self.assertEqual(sent, [(200, 'ok')], raw)
            text = read(self.p.WPA_CONF)
            self.assertEqual(conf_ssid(text), raw, text)
            if not ssidtext.quotable(raw):
                self.assertIn('psk=' + hashlib.pbkdf2_hmac('sha1', b'password123', raw, 4096, 32).hex(), text)

    def test_umlaut_names_stay_quoted_and_readable(self):
        nets = json.loads(self.p.networks_json(self.scan_lines()))
        self.submit('ssid_hex=%s&psk=password123&cc=DE' % nets[0]['hex'])
        self.assertIn('ssid="Müller-Gäste"', read(self.p.WPA_CONF))

    def test_a_32_byte_name_is_not_refused_for_its_escapes(self):
        raw = 'ü'.encode('utf-8') * 16                      # 32 bytes, 128 characters as wpa_cli prints it
        nets = json.loads(self.p.networks_json(printf_encode(raw).encode('ascii') + b'\n'))
        self.assertEqual(self.submit('ssid_hex=%s&psk=password123&cc=DE' % nets[0]['hex']), [(200, 'ok')])
        self.assertEqual(conf_ssid(read(self.p.WPA_CONF)), raw)

    def test_a_typed_name_is_taken_as_typed(self):
        self.assertEqual(self.submit('ssid=Caf%C3%A9&psk=password123&cc=DE'), [(200, 'ok')])
        self.assertEqual(conf_ssid(read(self.p.WPA_CONF)), b'Caf\xc3\xa9')

    def test_bad_hex_is_refused(self):
        code, _ = self.submit('ssid_hex=zz&psk=password123&cc=DE')[0]
        self.assertEqual(code, 400)
        self.assertFalse(os.path.exists(self.p.WPA_CONF))

    def test_hidden_entries_and_doubles_are_left_out(self):
        nets = json.loads(self.p.networks_json(b'\\x00\\x00\\x00\nplain\nplain\n'))
        self.assertEqual(nets, [{'name': 'plain', 'hex': b'plain'.hex()}])

    def test_an_old_list_of_strings_is_decoded_too(self):
        self.assertEqual(self.p.page_networks(['Caf\\xc3\\xa9']), [{'name': 'Café', 'hex': b'Caf\xc3\xa9'.hex()}])

    def test_the_page_sends_the_hex_back(self):
        page = self.p.PAGE
        self.assertIn("o.value=s.hex;o.textContent=s.name", page)
        self.assertIn("let field='ssid_hex'", page)
        self.assertIn("body:field+'='+encodeURIComponent(ssid)", page)

    def test_the_command_line_the_portal_script_uses(self):
        sh = read(os.path.join(SCRIPTS, 'wifi-portal', 'wifi-portal.sh'))
        self.assertIn('python3 -I -B "$DIR/portal.py" --networks-json', sh)
        self.assertNotIn('json.dumps([l.rstrip()', sh)
        r = subprocess.run([sys.executable, '-I', '-B', PORTAL_PY, '--networks-json'], input=self.scan_lines(),
                           capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([bytes.fromhex(n['hex']) for n in json.loads(r.stdout.decode('utf-8'))], NAMES)

    def test_the_doc_says_what_now_works(self):
        doc = read(os.path.join(ROOT, 'docs', 'TROUBLESHOOTING.md'))
        self.assertIn('works in the seed, in the portal and on the display', doc)


# ---- W5-3 the display ---------------------------------------------------------------------------------------------
class DisplayRunner(object):
    def __init__(self, names, connected=None):
        self.cmds = []
        self.names = names
        self.connected = connected

    async def __call__(self, args, timeout=45):
        self.cmds.append(list(args))
        a = list(args)
        if a[-1] == 'scan_results':
            return 0, 'bssid / frequency / signal level / flags / ssid\n' + ''.join(
                'aa:bb:cc:dd:ee:%02x\t2412\t-50\t[WPA2-PSK-CCMP][ESS]\t%s\n' % (i, printf_encode(r))
                for i, r in enumerate(self.names)), ''
        if a[-1] == 'list_networks':
            return 0, 'network id / ssid / bssid / flags\n', ''
        if a[-1] == 'add_network':
            return 0, '0\n', ''
        if a[-1] == 'status':
            if self.connected is None:
                return 0, 'wpa_state=SCANNING\n', ''
            return 0, 'wpa_state=COMPLETED\nssid=%s\nip_address=10.0.0.2\n' % printf_encode(self.connected), ''
        if 'set_network' in a and 'ssid' in a:
            self.connected = bytes.fromhex(a[-1])           # the radio joins exactly the bytes it was given
        return 0, 'OK\n', ''


async def no_sleep(_):
    return None


class DisplayWifi(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())

    def test_the_list_holds_the_real_bytes_and_shows_the_name(self):
        w = wifimod.Wifi(None, runner=DisplayRunner(NAMES), sleep=no_sleep)
        run(w.scan())
        by_raw = {n['raw']: n for n in w.networks}
        self.assertEqual(set(by_raw), set(NAMES))
        self.assertEqual(by_raw[b'Home"Net']['ssid'], 'Home"Net')
        self.assertEqual(by_raw[b'Back\\slash']['ssid'], 'Back\\slash')
        self.assertEqual(by_raw[b'Caf\xc3\xa9']['ssid'], 'Café')

    def test_joining_sets_the_real_bytes_and_the_key_over_them(self):
        for raw in NAMES:
            r = DisplayRunner([raw])
            w = wifimod.Wifi(None, runner=r, sleep=no_sleep)
            run(w.scan())
            net = w.networks[0]
            self.assertTrue(run(w._wpa_connect(net['raw'], 'password123')), raw)
            sets = {c[-2]: c[-1] for c in r.cmds if 'set_network' in c}
            self.assertEqual(sets['ssid'], raw.hex())
            self.assertEqual(sets['psk'], hashlib.pbkdf2_hmac('sha1', b'password123', raw, 4096, 32).hex())

    def test_the_status_name_is_decoded_whole(self):
        w = wifimod.Wifi(None, runner=DisplayRunner([], connected=b'Home"Net'), sleep=no_sleep)
        run(w.refresh_status())
        self.assertEqual(w.connected_ssid, 'Home"Net')
        self.assertEqual(w.connected_raw, b'Home"Net')
        self.assertEqual(wifimod.unescape_ssid('Back\\\\slash'), 'Back\\slash')

    def test_the_panel_passes_the_bytes(self):
        src = read(os.path.join(ROOT, 'arcoscreen', 'ownwifi.py'))
        self.assertIn('self.join(net, password', src)
        self.assertIn("raw = net.get('raw') or raw_of(net['ssid'])", read(os.path.join(ROOT, 'arcoscreen', 'wifi.py')))

    def test_portal_and_display_decode_alike(self):
        p = load_portal()
        # the same file, loaded by its path in the portal since 2026-12-14 (audit 5 S5-5): the same answers
        self.assertEqual(os.path.realpath(p.ssidtext.__file__), os.path.realpath(ssidtext.__file__))
        for raw in NAMES:
            for enc in (printf_encode, iw_escape):
                self.assertEqual(p.ssidtext.decode_scan(enc(raw)), ssidtext.decode_scan(enc(raw)))


# ---- W5-2 the factory reset ---------------------------------------------------------------------------------------
class ResetRunner(object):
    """wpa_cli fails while wpa_supplicant does not run (privacy on); the helper answers per mode"""

    def __init__(self, supplicant=False, helper_rc=None):
        self.cmds = []
        self.supplicant = supplicant
        self.helper_rc = helper_rc or {}

    async def __call__(self, args, timeout=45):
        a = list(args)
        self.cmds.append(a)
        if a[:2] == ['sudo', '-n']:
            mode = a[-1]
            rc = self.helper_rc.get(mode, 0)
            if mode == 'off' and rc == 0:
                self.supplicant = True
            return rc, '', ('sudo: a password is required\n' if rc == 1 else '')
        if a[0].endswith('wpa_cli'):
            if not self.supplicant:
                return 255, "Failed to connect to non-global ctrl_ifname: wlan0  error: No such file or directory\n", ''
            if a[-1] == 'list_networks':
                return 0, 'network id / ssid / bssid / flags\n0\tOld\tany\t\n', ''
            return 0, 'OK\n', ''
        return 0, '', ''


class FactoryReset(unittest.TestCase):
    def setUp(self):
        asyncio.set_event_loop(asyncio.new_event_loop())
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.s, self.panel, _, _ = make_screen(self.tmp)

    def reset(self, runner, privacy):
        self.s.cmd = runner
        self.s.wifi.run = runner
        self.s.settings.set('privacy', privacy)
        self.s.handle('system:factory_reset')
        settle()
        return [' '.join(c[2:] if c[0] == 'sudo' else c[3:]) for c in runner.cmds
                if c[0] == 'sudo' or c[0].endswith('wpa_cli')]

    def test_privacy_on_the_file_is_reset_before_the_mode_goes_off(self):
        steps = self.reset(ResetRunner(supplicant=False), True)
        helper = [s for s in steps if s.startswith('/usr/local/sbin/arco-privacy')]
        self.assertEqual(helper, ['/usr/local/sbin/arco-privacy wifi-reset', '/usr/local/sbin/arco-privacy off'])
        self.assertNotEqual(self.panel.current_page, 'confirm')

    def test_privacy_off_wpa_cli_as_before_and_the_file(self):
        steps = self.reset(ResetRunner(supplicant=True), False)
        self.assertIn('remove_network 0', steps)
        self.assertIn('set country 00', steps)
        self.assertIn('save_config', steps)
        self.assertIn('/usr/local/sbin/arco-privacy wifi-reset', steps)
        self.assertNotIn('/usr/local/sbin/arco-privacy off', steps)

    def test_an_older_helper_the_networks_go_after_the_mode_is_off(self):
        steps = self.reset(ResetRunner(supplicant=False, helper_rc={'wifi-reset': 1}), True)
        off = steps.index('/usr/local/sbin/arco-privacy off')
        self.assertIn('remove_network 0', steps[off:])
        self.assertIn('save_config', steps[off:])
        self.assertNotEqual(self.panel.current_page, 'confirm')

    def test_nothing_removed_is_said(self):
        self.reset(ResetRunner(supplicant=False, helper_rc={'wifi-reset': 1, 'off': 1}), True)
        self.assertEqual(self.panel.current_page, 'confirm')
        body = self.panel.desired[('confirm', 't_body', 'txt')]
        self.assertIn(update.MSG['fr_wifi_b'][1].split('\r')[0][:30], body.replace('\\r', '\r'))

    def test_six_languages_the_font_holds_and_the_notice_fits(self):
        for key in ('fr_wifi_t', 'fr_wifi_b'):
            texts = ownpanel.MSG[key]
            self.assertEqual(len(texts), len(ownpanel.LANGS), key)
            for lang, t in zip(ownpanel.LANGS, texts):
                self.assertNotIn('%', t)
                self.assertTrue(textfit.holds(textfit.DEFAULT_FONT, t), (lang, t))
        for lang, t in zip(ownpanel.LANGS, ownpanel.MSG['fr_wifi_b']):
            self.assertLessEqual(lines(t, BODY_W), BODY_LINES, lang)


class HelperContract(unittest.TestCase):
    def test_sudoers_rule_names_wifi_reset(self):
        ob = read(os.path.join(SCRIPTS, 'optimize-boot.sh'))
        rule = re.search(r'_pv_rule="([^"]+)"', ob).group(1)
        self.assertTrue(rule.endswith(', /usr/local/sbin/arco-privacy wifi-reset'), rule)

    def test_the_display_calls_the_helper_word(self):
        self.assertIn("self.run_privacy('wifi-reset')", read(os.path.join(ROOT, 'arcoscreen', 'ownsystem.py')))


@unittest.skipUnless(FLOCK, 'needs bash and flock on a POSIX system')
class HelperWifiReset(unittest.TestCase):
    CONF = ('ctrl_interface=DIR=/run/wpa_supplicant GROUP=netdev\nupdate_config=1\ncountry=DE\n\n'
            '# the home network\nnetwork={\n    # ssid="Home"\n    ssid="Home"\n    psk="secretpass"\n}\n'
            'network={\n\tssid=4361666500\n\tpsk=' + 'ab' * 32 + '\n\tscan_ssid=1\n}\n')

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.bin = os.path.join(self.d, 'bin')
        self.log = os.path.join(self.d, 'calls.log')
        self.wpa = os.path.join(self.d, 'etc', 'wpa_supplicant', 'wpa_supplicant-wlan0.conf')
        self.stamp = os.path.join(self.d, 'lib', 'offline-by-choice')
        self.active = os.path.join(self.d, 'active')
        os.makedirs(self.bin)
        os.makedirs(self.active)
        for name, body in (('id', 'echo 0'),
                           ('systemctl', 'echo "systemctl $*" >> "%s"\n[ "$1" = is-active ] && '
                                         '[ -e "%s/$3" ]' % (self.log, self.active)),
                           ('wpa_cli', 'echo "wpa_cli $*" >> "%s"' % self.log)):
            write(os.path.join(self.bin, name), '#!/bin/bash\n' + body + '\n', 0o755)
        s = read(PRIVACY)
        for old, new in (('PATH=/usr/sbin:/usr/bin:/sbin:/bin', 'PATH=%s:/usr/sbin:/usr/bin:/sbin:/bin' % self.bin),
                         ('STATE=/var/lib/arco-unbound/privacy', 'STATE=%s' % os.path.join(self.d, 'privacy')),
                         ('LOCK=/run/arco-privacy.lock', 'LOCK=%s' % os.path.join(self.d, 'lock')),
                         ('WPA_CONF=/etc/wpa_supplicant/wpa_supplicant-wlan0.conf', 'WPA_CONF=%s' % self.wpa),
                         ('OFFLINE_STAMP=/var/lib/arco-unbound/offline-by-choice', 'OFFLINE_STAMP=%s' % self.stamp)):
            self.assertEqual(s.count(old + '\n'), 1, old)
            s = s.replace(old + '\n', new + '\n')
        self.copy = os.path.join(self.d, 'arco-privacy')
        write(self.copy, s, 0o755)
        write(self.wpa, self.CONF, 0o600)
        write(self.stamp, 'x\n')

    def run_helper(self, *args):
        return subprocess.run(['/bin/bash', self.copy] + list(args), env={'PATH': '/nonexistent'},
                              capture_output=True, text=True)

    def calls(self):
        return read(self.log) if os.path.exists(self.log) else ''

    def test_every_network_goes_the_header_stays(self):
        r = self.run_helper('wifi-reset')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(read(self.wpa),
                         'ctrl_interface=DIR=/run/wpa_supplicant GROUP=netdev\nupdate_config=1\ncountry=00\n')
        self.assertEqual(os.stat(self.wpa).st_mode & 0o777, 0o600)
        self.assertFalse(os.path.exists(self.stamp))
        self.assertEqual([f for f in os.listdir(os.path.dirname(self.wpa)) if f.startswith('.arco')], [])

    def test_privacy_mode_nothing_is_started(self):
        self.run_helper('wifi-reset')
        self.assertNotIn('wpa_cli', self.calls())
        self.assertNotRegex(self.calls(), r'systemctl (re)?start')

    def test_a_running_supplicant_reads_the_file_again(self):
        write(os.path.join(self.active, 'wpa_supplicant@wlan0.service'), '')
        self.assertEqual(self.run_helper('wifi-reset').returncode, 0)
        self.assertIn('wpa_cli -i wlan0 reconfigure', self.calls())

    def test_missing_lines_are_added(self):
        write(self.wpa, 'network={\n ssid="x"\n psk="12345678"\n}\n', 0o600)
        self.assertEqual(self.run_helper('wifi-reset').returncode, 0)
        self.assertEqual(read(self.wpa), 'ctrl_interface=/run/wpa_supplicant\nupdate_config=1\ncountry=00\n')

    def test_no_file_no_network(self):
        os.remove(self.wpa)
        r = self.run_helper('wifi-reset')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(self.wpa))

    def test_other_words_still_refused(self):
        for args in (['wifi-reset', 'x'], ['wifi'], ['WIFI-RESET']):
            self.assertEqual(self.run_helper(*args).returncode, 2, args)
        self.assertEqual(read(self.wpa), self.CONF)


# ---- W5-6 the re-arm ----------------------------------------------------------------------------------------------
WLAN_TEST = '[ -d /sys/class/net/wlan0 ]'
EMPTY = 'ctrl_interface=/run/wpa_supplicant\nupdate_config=1\ncountry=00\n'


@unittest.skipUnless(POSIX, 'needs bash on a POSIX system')
class Rearm(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.bin = os.path.join(self.d, 'bin')
        self.stick = os.path.join(self.d, 'stick')
        self.wpa = os.path.join(self.d, 'etc', 'wpa.conf')
        self.calls = os.path.join(self.d, 'calls.log')
        self.net = os.path.join(self.d, 'online')                  # exists: a global IPv4 address
        self.sysnet = os.path.join(self.d, 'sysnet')
        self.stamp = os.path.join(self.d, 'lib', 'offline-by-choice')
        self.mark = os.path.join(self.d, 'lib', 'firstrun-rearmed')
        self.privacy = os.path.join(self.d, 'privacy')
        self.unit = os.path.join(self.d, 'units', 'arco-firstrun.service')
        os.makedirs(self.stick)
        os.makedirs(os.path.join(self.d, 'sys', 'wlan0'))
        open(self.calls, 'w').close()
        write(self.unit, '[Unit]\n')
        kit = os.path.join(self.d, 'home', 'arco-unbound', 'scripts')
        self.rearm = os.path.join(kit, 'arco-wifi-rearm.sh')
        write(self.rearm, read(REARM).replace(WLAN_TEST, '[ -d %s ]' % os.path.join(self.d, 'sys', 'wlan0')), 0o755)
        shutil.copy(SEED, os.path.join(kit, 'apply-selfflash-seed.sh'))
        write(os.path.join(kit, 'resize-emmc.sh'), 'echo "resize $*" >> "$CALLS"\n', 0o755)
        write(os.path.join(self.bin, 'systemctl'),
              '#!/bin/bash\necho "systemctl $*" >> "$CALLS"\n'
              'case "$1" in is-active|is-enabled) exit 3 ;; esac\nexit 0\n', 0o755)
        write(os.path.join(self.bin, 'ip'),
              '#!/bin/bash\necho "ip $*" >> "$CALLS"\n'
              'case "$*" in *"scope global"*) [ -e "$NET" ] && echo "2: eth0    inet 192.0.2.5/24 scope global eth0";; esac\n'
              'exit 0\n', 0o755)
        # a slow DHCP: the address comes after three seconds of a cable with a link
        write(os.path.join(self.bin, 'sleep'),
              '#!/bin/bash\nn=$(cat "$CLOCK" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "$CLOCK"\n'
              '[ -n "${NET_AFTER:-}" ] && [ "$n" -ge "$NET_AFTER" ] && : > "$NET"\nexit 0\n', 0o755)
        write(self.wpa, EMPTY, 0o600)
        # the stick of an earlier install, its markers still on it
        write(os.path.join(self.stick, '.arco-display-reflash'), '')
        write(os.path.join(self.stick, '.arco-skip-portal'), '')
        write(os.path.join(self.stick, '.arco-wifi.conf'), 'network={\n\tssid="Installer"\n\tpsk="password123"\n}\n')

    def eth(self, carrier):
        write(os.path.join(self.sysnet, 'eth0', 'type'), '1\n')
        write(os.path.join(self.sysnet, 'eth0', 'carrier'), '%d\n' % carrier)
        write(os.path.join(self.sysnet, 'wlan0', 'type'), '1\n')
        write(os.path.join(self.sysnet, 'wlan0', 'carrier'), '0\n')
        os.makedirs(os.path.join(self.sysnet, 'wlan0', 'wireless'), exist_ok=True)

    def run_rearm(self, **extra):
        env = dict(os.environ)
        env.update(PATH=self.bin + os.pathsep + env.get('PATH', ''), CALLS=self.calls, NET=self.net,
                   CLOCK=os.path.join(self.d, 'clock'), ARCO_WPA_CONF=self.wpa,
                   ARCO_REARM_LOG=os.path.join(self.d, 'rearm.log'), ARCO_USB_DIRS=self.stick, ARCO_USB_WAIT='0',
                   ARCO_SEED_STAMP=os.path.join(self.d, 'lib', 'seed-applied'),
                   ARCO_SEED_TMP=os.path.join(self.d, 'mnt'), ARCO_PRIVACY_STATE=self.privacy,
                   ARCO_OFFLINE_STAMP=self.stamp, ARCO_REARM_MARK=self.mark, ARCO_SYS_NET=self.sysnet,
                   ARCO_FIRSTRUN_UNITS=self.unit, ARCO_SKIP_STAMP=os.path.join(self.d, 'skip'),
                   ARCO_FLASH_FORCE=os.path.join(self.d, 'force'))
        env.update(extra)
        r = subprocess.run(['bash', self.rearm], env=env, capture_output=True, text=True, encoding='utf-8',
                           timeout=60)
        return r.returncode, r.stdout + r.stderr, read(self.calls)

    def assertNotArmed(self, calls, out):
        self.assertNotIn('systemctl enable arco-firstrun.service', calls, out)
        self.assertNotIn('systemctl start arco-firstrun.service', calls, out)
        self.assertFalse(os.path.exists(self.mark))

    def assertStickUntouched(self):
        for f in ('.arco-display-reflash', '.arco-skip-portal', '.arco-wifi.conf'):
            self.assertTrue(os.path.exists(os.path.join(self.stick, f)), f)
        self.assertEqual(read(self.wpa), EMPTY)
        self.assertFalse(os.path.exists(os.path.join(self.d, 'force')))

    def test_online_by_cable_no_rearm(self):
        self.eth(1)
        open(self.net, 'w').close()
        rc, out, calls = self.run_rearm()
        self.assertEqual(rc, 0, out)
        self.assertNotArmed(calls, out)
        self.assertIn('online without Wi-Fi', out)
        self.assertStickUntouched()

    def test_a_cable_gets_its_time_for_an_address(self):
        self.eth(1)
        rc, out, calls = self.run_rearm(NET_AFTER='3')
        self.assertEqual(rc, 0, out)
        self.assertNotArmed(calls, out)

    def test_offline_on_purpose_no_rearm(self):
        write(self.stamp, 'x\n')
        rc, out, calls = self.run_rearm()
        self.assertEqual(rc, 0, out)
        self.assertNotArmed(calls, out)
        self.assertStickUntouched()

    def test_offline_on_purpose_a_seed_still_works(self):
        write(self.stamp, 'x\n')
        write(os.path.join(self.stick, 'wifi-seed.txt'), 'SSID=NewPlace\nPSK=password123\nCOUNTRY=DE\n')
        rc, out, calls = self.run_rearm()
        self.assertEqual(rc, 0, out)
        self.assertIn('ssid="NewPlace"', read(self.wpa))
        self.assertTrue(os.path.exists(os.path.join(self.stick, '.arco-display-reflash')))

    def test_no_network_no_stamp_rearm_with_seed_only(self):
        self.eth(0)
        rc, out, calls = self.run_rearm()
        self.assertEqual(rc, 0, out)
        self.assertIn('systemctl enable arco-firstrun.service', calls)
        self.assertIn('systemctl start arco-firstrun.service', calls)
        self.assertTrue(os.path.exists(self.mark))
        self.assertStickUntouched()                          # the re-arm itself reads nothing on the stick
        self.assertNotIn('sleep', calls)                     # no cable link: no waiting

    def test_a_stored_network_clears_the_stamp(self):
        write(self.stamp, 'x\n')
        write(self.wpa, EMPTY + '\nnetwork={\n\tssid="Home"\n\tpsk="password123"\n}\n', 0o600)
        rc, out, calls = self.run_rearm()
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(self.stamp))
        self.assertNotArmed(calls, out)

    def test_privacy_on_nothing_brought_up(self):
        open(self.privacy, 'w').close()
        self.eth(1)
        rc, out, calls = self.run_rearm()
        self.assertEqual(rc, 0, out)
        self.assertNotArmed(calls, out)
        self.assertNotRegex(calls, r'ip (link|addr) (set|add)|systemctl (re)?start|rfkill|wpa_supplicant')
        self.assertStickUntouched()

    def test_an_armed_first_start_is_left_to_read_the_stick(self):
        write(os.path.join(self.bin, 'systemctl'),
              '#!/bin/bash\necho "systemctl $*" >> "$CALLS"\n'
              'case "$1" in is-active) exit 3 ;; is-enabled) exit 0 ;; esac\nexit 0\n', 0o755)
        open(self.net, 'w').close()
        write(os.path.join(self.stick, 'wifi-seed.txt'), 'SSID=NewPlace\nPSK=password123\n')
        rc, out, calls = self.run_rearm()
        self.assertEqual(rc, 0, out)
        self.assertIn('already armed', out)
        self.assertTrue(os.path.exists(os.path.join(self.stick, 'wifi-seed.txt')))   # not raced away


@unittest.skipUnless(POSIX, 'needs bash on a POSIX system')
class FirstStartAfterRearm(unittest.TestCase):
    """arco-firstrun.sh: armed by the re-arm -> the stick for wifi-seed.txt only; "Done" offline -> the stamp"""

    def setUp(self):
        from test_firstrun_display_proof import OfflineFirstStart
        self.h = OfflineFirstStart('run')
        self.h.setUp()
        self.addCleanup(shutil.rmtree, self.h.d, True)
        write(os.path.join(self.h.kit, 'apply-selfflash-seed.sh'), 'echo "seed [$*]" >> "$CALLS"\nexit 0\n', 0o755)
        self.mark = os.path.join(self.h.d, 'lib', 'firstrun-rearmed')
        self.stamp = os.path.join(self.h.d, 'lib', 'offline-by-choice')

    def firstrun(self):
        return self.h.run_firstrun(ARCO_REARM_MARK=self.mark, ARCO_OFFLINE_STAMP=self.stamp)

    def done_offline_on_the_display(self):
        open(self.h.active, 'w').close()
        self.h.hook('[ "$t" -ge 5 ] && [ ! -e "$MARKER" ] && { echo "done 0" > "$STATE"; mkdir -p "$(dirname "$MARKER")"; '
                    'echo 1.0.9 > "$MARKER"; }\n[ "$t" -ge 100 ] && { : > "$FIRST.shown"; rm -f "$FIRST"; }; exit 0')

    def test_rearmed_reads_the_seed_only_and_clears_the_mark(self):
        write(self.mark, 'x\n')
        self.done_offline_on_the_display()
        rc, out, calls = self.firstrun()
        self.assertEqual(rc, 0, out)
        self.assertIn('seed [--wifi-seed-only]', calls)
        self.assertFalse(os.path.exists(self.mark))

    def test_a_fresh_install_reads_the_whole_stick(self):
        self.done_offline_on_the_display()
        rc, out, calls = self.firstrun()
        self.assertEqual(rc, 0, out)
        self.assertIn('seed []', calls)

    def test_done_without_a_network_leaves_the_stamp(self):
        self.done_offline_on_the_display()
        rc, out, calls = self.firstrun()
        self.assertEqual(rc, 0, out)
        self.assertIn('setup done on the display', out)
        self.assertTrue(os.path.exists(self.stamp))

    def test_online_leaves_no_stamp(self):
        open(self.h.net, 'w').close()
        rc, out, calls = self.firstrun()
        self.assertEqual(rc, 0, out)
        self.assertFalse(os.path.exists(self.stamp))


if __name__ == '__main__':
    unittest.main()
