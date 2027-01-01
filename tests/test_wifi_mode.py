"""scripts/arco-wifi-mode.sh: who does the Wi-Fi handshake (the Wi-Fi service or the chip), and the way back.

The helper has fixed paths and a fixed PATH (it runs as root through sudo without a password), so the tests run a
COPY with exactly those lines pointed at a temporary tree and at fakes. The fakes form a small radio: the driver
carries a way ("chip" or "service"), and a list says with which of them the router lets the printer in. Also here:
the display's second attempt (arcoscreen/wifi.py) and what optimize-boot.sh installs."""
import asyncio
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from arcoscreen import wifi as wifimod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, 'scripts', 'arco-wifi-mode.sh')
POSIX = os.name == 'posix' and shutil.which('bash') and shutil.which('flock')
OPTION = 'options brcmfmac feature_disable=0x2000'

FIXED = {
    'PATH': 'PATH=/usr/sbin:/usr/bin:/sbin:/bin',
    'CONF': 'CONF=/etc/modprobe.d/arco-wifi.conf',
    'WPA_CONF': 'WPA_CONF=/etc/wpa_supplicant/wpa_supplicant-wlan0.conf',
    'SYS_NET': 'SYS_NET=/sys/class/net',
    'PRIVACY_STATE': 'PRIVACY_STATE=/var/lib/arco-unbound/privacy',
    'LOG': 'LOG=/var/lib/arco-unbound/wifi-mode.log',
    'LOCK': 'LOCK=/run/arco-wifi-mode.lock',
    'PORTAL_RUN_PARENT': 'PORTAL_RUN_PARENT=/run',
}


def read(path):
    with open(path, encoding='utf-8') as fh:
        return fh.read()


def write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', newline='\n', encoding='utf-8') as fh:
        fh.write(text)
    if mode:
        os.chmod(path, mode)


class Contract(unittest.TestCase):
    def setUp(self):
        self.src = read(SCRIPT)
        self.ob = read(os.path.join(ROOT, 'scripts', 'optimize-boot.sh'))

    def test_fixed_paths_and_no_environment(self):
        for line in FIXED.values():
            self.assertEqual(len(re.findall('^' + re.escape(line) + '$', self.src, re.M)), 1, line)
        self.assertNotRegex(self.src, r'\$\{?(ARCO_|HOME|USER|SUDO_)')

    def test_the_display_calls_the_installed_path(self):
        self.assertEqual(wifimod.MODE_HELPER, ['sudo', '-n', '/usr/local/sbin/arco-wifi-mode'])

    def test_the_sudoers_rule_covers_the_four_calls_and_nothing_else(self):
        rule = re.search(r'_wm_rule="([^"]+)"', self.ob).group(1)
        p = '/usr/local/sbin/arco-wifi-mode '
        self.assertEqual(rule, '$AUSER ALL=(root) NOPASSWD: ' + ', '.join(p + w for w in
                                                                          ('status', 'other', 'keep', 'back')))
        self.assertIn('visudo -cqf "$_wm_tmp"', self.ob)
        self.assertIn('install -o root -g root -m 755 "$_WM_SRC" /usr/local/sbin/arco-wifi-mode', self.ob)

    def test_the_setting_is_the_line_the_helper_knows(self):
        self.assertIn('\n' + OPTION + '\n', self.ob)
        self.assertIn('BITS=0x2000 ', self.src)

    def test_the_setting_is_never_made_without_the_check(self):
        block = self.ob[self.ob.index('_WM_SRC='):self.ob.index('# 5. unbound.local')]
        self.assertLess(block.index('systemctl enable arco-wifi-mode.service'), block.index(OPTION))
        self.assertIn('elif [ -e "$_mp/arco-wifi.conf" ]; then', block)      # decided once, never overwritten
        self.assertNotRegex(block, r'(re)?start wpa_supplicant|modprobe -r')  # a running Wi-Fi is not touched

    def test_a_network_written_during_the_first_start_is_checked_too(self):
        """the check runs at boot, before the stick's network is written: whoever writes one starts it once more"""
        for name in ('apply-selfflash-seed.sh', 'arco-firstwifi'):
            s = read(os.path.join(ROOT, 'scripts', name))
            again = s.index('systemctl --no-block start arco-wifi-mode.service')
            self.assertLess(s.index('systemctl restart wpa_supplicant@wlan0'), again, name)
        # within the time the first start waits for the Wi-Fi before it goes on to the display firmware
        sec = {k: int(re.search('^%s=([0-9]+)' % k, self.src, re.M).group(1))
               for k in ('JOIN_WAIT', 'TRIAL_WAIT')}
        cap = int(re.search(r'cap="\$\{2:-([0-9]+)\}"', read(os.path.join(ROOT, 'scripts', 'arco-firstrun.sh'))).group(1))
        self.assertLess(sec['JOIN_WAIT'] + 15 + sec['TRIAL_WAIT'], cap)


@unittest.skipUnless(POSIX, 'needs bash and flock on a POSIX system')
class Helper(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        j = lambda *a: os.path.join(self.d, *a)
        self.bin, self.conf, self.calls = j('bin'), j('modprobe.d', 'arco-wifi.conf'), j('calls.log')
        self.way, self.works, self.active = j('way'), j('works'), j('wpa-active')
        self.reach, self.wlan = j('reach'), j('net', 'wlan0')
        self.logf, self.priv = j('var', 'wifi-mode.log'), j('var', 'privacy')
        self.wpaconf, self.print_state = j('wpa.conf'), j('print')
        self.listing = j('listing')
        os.makedirs(j('var'))
        os.makedirs(j('run'))
        os.makedirs(j('drivers', 'brcmfmac'))
        os.makedirs(os.path.join(self.wlan, 'device'))
        os.symlink(j('drivers', 'brcmfmac'), os.path.join(self.wlan, 'device', 'driver'))
        write(self.way, 'service\n')
        write(self.works, 'service chip\n')
        write(self.reach, 'yes\n')
        write(self.active, '')
        write(self.print_state, 'standby\n')
        write(self.conf, OPTION + '\n')
        write(self.wpaconf, 'ctrl_interface=/run/wpa_supplicant\nnetwork={\n\tssid="Home"\n\tpsk=00\n}\n')
        write(self.listing, 'network id / ssid / bssid / flags\n0\tHome\tany\t[TEMP-DISABLED]\n')
        v = dict(way=self.way, works=self.works, reach=self.reach, active=self.active, wlan=self.wlan,
                 away=j('wlan0.away'), calls=self.calls, conf=self.conf, listing=self.listing, ps=self.print_state,
                 noload=j('noload'))
        self.noload = v['noload']
        self.fake('id', 'echo 0')
        self.fake('sleep', ':')
        self.fake('sync', ':')
        self.fake('pgrep', 'exit 1')
        self.fake('curl', 'printf \'{"result":{"status":{"print_stats":{"state": "%%s"}}}}\' "$(cat %(ps)s)"' % v)
        self.fake('iw', 'echo "Wiphy phy0"; grep -q chip %(way)s && echo "  * [ 4WAY_HANDSHAKE_STA_PSK ]: x"; true' % v)
        # the last option on the line counts, and the file's own comes before it
        self.fake('modprobe', '''
echo "modprobe $*" >> %(calls)s
case "$*" in
  "-r brcmfmac") [ -e %(noload)s ] && exit 1; mv %(wlan)s %(away)s ;;
  -r*) exit 1 ;;
  brcmfmac*) [ -e %(wlan)s ] && exit 0
    o="$(sed -n 's/^options brcmfmac //p' %(conf)s) $2"; o="${o##*feature_disable=}"
    [ "${o%% *}" = 0x2000 ] && echo service > %(way)s || echo chip > %(way)s
    mv %(away)s %(wlan)s ;;
esac''' % v)
        self.fake('systemctl', '''
echo "systemctl $*" >> %(calls)s
case "$1" in
  is-active) [ -e %(active)s ] ;;
  stop) mv %(active)s %(active)s.off ;;
  start) [ -e %(active)s ] || mv %(active)s.off %(active)s ;;
esac''' % v)
        self.fake('wpa_cli', '''
[ -e %(active)s ] || exit 1
case "$3" in
  list_networks) cat %(listing)s ;;
  status) if grep -q no %(reach)s; then echo wpa_state=SCANNING
          elif grep -qw "$(cat %(way)s)" %(works)s; then echo wpa_state=COMPLETED
          else echo wpa_state=ASSOCIATING; fi ;;
esac''' % v)
        self.fake('ip', 'grep -qw "$(cat %(way)s)" %(works)s && echo "3: wlan0    inet 192.168.1.5/24 scope global"'
                  % v)
        s = read(SCRIPT)
        repl = {'PATH': 'PATH=%s:/usr/sbin:/usr/bin:/sbin:/bin' % self.bin, 'CONF': 'CONF=' + self.conf,
                'WPA_CONF': 'WPA_CONF=' + self.wpaconf, 'SYS_NET': 'SYS_NET=' + j('net'),
                'PRIVACY_STATE': 'PRIVACY_STATE=' + self.priv, 'LOG': 'LOG=' + self.logf,
                'LOCK': 'LOCK=' + j('lock'), 'PORTAL_RUN_PARENT': 'PORTAL_RUN_PARENT=' + j('run')}
        for k, line in FIXED.items():
            s = re.sub('^' + re.escape(line) + '$', lambda m, k=k: repl[k], s, flags=re.M)
        self.copy = j('arco-wifi-mode')
        write(self.copy, s, 0o755)

    def fake(self, name, body):
        write(os.path.join(self.bin, name), '#!/bin/bash\n' + body + '\n', 0o755)

    def run_it(self, *args):
        p = subprocess.run(['bash', self.copy] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           timeout=60)
        self.out = p.stdout.decode('utf-8', 'replace')
        return p.returncode

    def now(self):
        return read(self.way).strip()

    def stored(self):
        return 'service' if re.search('^' + OPTION + '$', read(self.conf), re.M) else 'chip'

    def reloads(self):
        return read(self.calls).count('modprobe -r brcmfmac\n') if os.path.exists(self.calls) else 0

    # ---- the check at boot
    def test_connected_nothing_is_touched(self):
        self.assertEqual(self.run_it('boot'), 0)
        self.assertEqual(self.out, 'arco-wifi-mode: connected, handshake by: service\n')   # no log file yet: no complaint
        self.assertEqual((self.reloads(), self.now(), self.stored()), (0, 'service', 'service'))
        self.assertIn('connected, handshake by: service', read(self.logf))

    def test_only_the_chip_gets_in_and_is_kept(self):
        write(self.works, 'chip\n')
        self.assertEqual(self.run_it('boot'), 0)
        self.assertEqual((self.reloads(), self.now(), self.stored()), (1, 'chip', 'chip'))
        self.assertTrue(os.path.exists(self.active))
        # and the next boot is quiet
        self.assertEqual(self.run_it('boot'), 0)
        self.assertEqual(self.reloads(), 1)

    def test_it_works_the_other_way_round_too(self):
        write(self.way, 'chip\n')
        write(self.conf, '# set to: chip\n')
        write(self.works, 'service\n')
        self.assertEqual(self.run_it('boot'), 0)
        self.assertEqual((self.now(), self.stored()), ('service', 'service'))

    def test_neither_gets_in_the_setting_stays(self):
        write(self.works, 'none\n')                              # a changed password, for one
        self.assertEqual(self.run_it('boot'), 0)
        self.assertEqual((self.reloads(), self.now(), self.stored()), (2, 'service', 'service'))
        self.assertTrue(os.path.exists(self.active))
        self.assertIn('not the cause', read(self.logf))

    def test_out_of_range_nothing_is_touched(self):
        write(self.reach, 'no\n')
        write(self.works, 'none\n')
        self.assertEqual(self.run_it('boot'), 0)
        self.assertEqual(self.reloads(), 0)
        self.assertIn('not in range', read(self.logf))

    def test_joined_without_an_address_counts_as_not_connected(self):
        write(self.works, 'service chip\n')
        self.fake('ip', 'grep -q chip %s && echo "3: wlan0    inet 192.168.1.5/24 scope global"' % self.way)
        self.assertEqual(self.run_it('boot'), 0)
        self.assertEqual((self.now(), self.stored()), ('chip', 'chip'))

    def test_never_during_a_print_or_in_the_privacy_mode_or_beside_the_portal(self):
        write(self.works, 'chip\n')
        for state in ('printing', 'paused'):
            write(self.print_state, state + '\n')
            self.assertEqual(self.run_it('boot'), 0)
            self.assertEqual(self.reloads(), 0, state)
            self.assertEqual(self.run_it('other'), 3)
        write(self.print_state, 'standby\n')
        write(self.priv, '')
        self.assertEqual(self.run_it('boot'), 0)
        self.assertEqual(self.run_it('other'), 3)
        os.unlink(self.priv)
        os.makedirs(os.path.join(self.d, 'run', 'arco-portal.abc123'))
        self.assertEqual(self.run_it('boot'), 0)
        self.assertEqual(self.run_it('other'), 3)
        self.assertEqual((self.reloads(), self.stored()), (0, 'service'))

    def test_a_network_being_chosen_on_the_display_is_left_to_the_display(self):
        write(self.works, 'chip\n')
        for listing in ('h\n0\tHome\tany\t[DISABLED]\n', 'h\n0\tHome\tany\t\n1\tNew\tany\t[CURRENT]\n'):
            write(self.listing, listing)
            self.assertEqual(self.run_it('boot'), 0)
            self.assertEqual(self.reloads(), 0)

    def test_nothing_stored_another_driver_no_service(self):
        write(self.works, 'chip\n')
        write(self.wpaconf, 'ctrl_interface=/run/wpa_supplicant\n')
        self.assertEqual(self.run_it('boot'), 0)
        write(self.wpaconf, 'network={\n\tssid="Home"\n}\n')
        os.rename(self.active, self.active + '.off')
        self.assertEqual(self.run_it('boot'), 0)
        os.rename(self.active + '.off', self.active)
        drv = os.path.join(self.wlan, 'device', 'driver')
        os.unlink(drv)
        os.symlink('/x/drivers/r8723bs', drv)
        self.assertEqual(self.run_it('boot'), 0)
        self.assertEqual(self.run_it('other'), 1)
        self.assertEqual((self.reloads(), self.stored()), (0, 'service'))

    def test_a_driver_that_does_not_unload_leaves_the_wifi_service_running(self):
        write(self.works, 'chip\n')
        write(self.noload, '')
        self.run_it('boot')
        self.assertEqual((self.now(), self.stored()), ('service', 'service'))
        self.assertTrue(os.path.exists(self.active))

    # ---- the single calls
    def test_other_keep_back(self):
        self.assertEqual(self.run_it('other'), 0)
        self.assertEqual((self.now(), self.stored()), ('chip', 'service'))       # until the next restart only
        self.assertEqual(self.run_it('back'), 0)
        self.assertEqual((self.now(), self.stored()), ('service', 'service'))
        self.assertEqual(self.run_it('other'), 0)
        self.assertEqual(self.run_it('keep'), 0)
        self.assertEqual((self.now(), self.stored()), ('chip', 'chip'))
        self.assertEqual(self.run_it('back'), 0)
        self.assertEqual(self.now(), 'chip')
        self.assertEqual(os.stat(self.conf).st_mode & 0o777, 0o644)
        self.assertEqual(os.listdir(os.path.dirname(self.conf)), ['arco-wifi.conf'])

    def test_by_hand_and_status(self):
        self.assertEqual(self.run_it('status'), 0)
        self.assertEqual(self.out.strip(), 'service')
        self.assertEqual(self.run_it('chip'), 0)
        self.assertEqual((self.now(), self.stored()), ('chip', 'chip'))
        self.assertEqual(self.run_it('service'), 0)
        self.assertEqual((self.now(), self.stored()), ('service', 'service'))

    def test_wrong_arguments(self):
        for a in ((), ('on',), ('other', 'x'), ('',)):
            self.assertEqual(self.run_it(*a), 2, a)


class Radio:
    """wpa_cli and the helper for the display's side: `works` = the ways the router lets the printer in with"""

    def __init__(self, works, way='service', helper_rc=0, address=True):
        self.works, self.way, self.stored, self.helper_rc, self.address = works, way, way, helper_rc, address
        self.helper, self.saved = [], 0

    async def __call__(self, args, timeout=45):
        if args[:3] == wifimod.MODE_HELPER:
            what = args[3]
            self.helper.append(what)
            if self.helper_rc:
                return self.helper_rc, '', 'sudo: a password is required\n'
            if what == 'other':
                self.way = 'chip' if self.way == 'service' else 'service'
            elif what == 'keep':
                self.stored = self.way
            else:
                self.way = self.stored
            return 0, '', ''
        if args[0] == 'hostname':
            return 0, '\n', ''
        what = args[3]
        if what == 'status':
            if self.way not in self.works:
                return 0, 'wpa_state=SCANNING\n', ''
            return 0, 'wpa_state=COMPLETED\nssid=Home\n' + ('ip_address=192.168.1.5\n' if self.address else ''), ''
        if what == 'add_network':
            return 0, '0\n', ''
        if what == 'save_config':
            self.saved += 1
        return 0, 'OK\n', ''


async def no_sleep(_):
    pass


class SecondAttempt(unittest.TestCase):
    NET = {'ssid': 'Home', 'raw': b'Home', 'secure': True}

    def wifi(self, *a, **k):
        self.r = Radio(*a, **k)
        self.told = []
        return wifimod.Wifi(None, runner=self.r, sleep=no_sleep)

    def join(self, w, net=None):
        return asyncio.new_event_loop().run_until_complete(
            w.join(net or self.NET, 'secret123', lambda: self.told.append(1)))

    def test_the_first_failure_is_reported_at_once(self):
        w = self.wifi(('chip',))
        self.assertEqual(self.join(w), 'fail')
        self.assertEqual((self.r.helper, self.told), ([], []))

    def test_the_second_one_finds_the_other_way_and_keeps_it(self):
        w = self.wifi(('chip',))
        self.join(w)
        self.assertEqual(self.join(w), 'ok')
        self.assertEqual((self.r.helper, self.r.stored, self.told), (['other', 'keep'], 'chip', [1]))
        self.assertEqual(self.r.saved, 1)
        self.assertIsNone(w.failed_raw)

    def test_a_wrong_password_ends_where_it_began(self):
        w = self.wifi(())
        self.assertEqual([self.join(w), self.join(w)], ['fail', 'fail'])
        self.assertEqual((self.r.helper, self.r.way, self.r.stored), (['other', 'back'], 'service', 'service'))

    def test_another_network_starts_anew(self):
        w = self.wifi(())
        self.join(w)
        self.join(w, {'ssid': 'Guest', 'raw': b'Guest', 'secure': True})
        self.join(w)
        self.assertEqual(self.r.helper, [])

    def test_an_open_network_has_no_handshake(self):
        w = self.wifi(())
        net = dict(self.NET, secure=False)
        self.join(w, net)
        self.join(w, net)
        self.assertEqual(self.r.helper, [])

    def test_no_address_both_ways(self):
        w = self.wifi(('service', 'chip'), address=False)
        self.assertEqual([self.join(w), self.join(w)], ['noip', 'noip'])
        self.assertEqual(self.r.helper, ['other', 'back'])

    def test_without_the_helper_it_fails_as_before(self):
        w = self.wifi(('chip',), helper_rc=1)
        self.assertEqual([self.join(w), self.join(w)], ['fail', 'fail'])
        self.assertEqual(self.r.helper, ['other'])


if __name__ == '__main__':
    unittest.main()
