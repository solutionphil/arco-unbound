# Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.
"""Wi-Fi through wpa_cli: status, scan, connect. The drawing belongs to the subclass (ownwifi.OwnWifi).

Network stack: wpa_supplicant@wlan0 + systemd-networkd (no NetworkManager). `/usr/sbin/wpa_cli` works as the
service user (group netdev owns the control socket). wpa_cli is always called with an argument list (no shell);
the SSID is passed hex-encoded and the key as the derived 64-hex PSK, so no character in an SSID or password
needs quoting. Passwords are never logged.
"""
import asyncio
import hashlib
import logging

from . import ssidtext

log = logging.getLogger('arcoscreen.wifi')

WPA_CLI = '/usr/sbin/wpa_cli'
IFACE = 'wlan0'
CONNECT_TIMEOUT = 30
ADDRESS_TIMEOUT = 20           # s for the router to give an address after joining
# who does the WPA2 handshake, the Wi-Fi service or the chip (2027-01-01): the root-owned copy of
# scripts/arco-wifi-mode.sh, installed with its sudoers rule by scripts/optimize-boot.sh
MODE_HELPER = ['sudo', '-n', '/usr/local/sbin/arco-wifi-mode']


def wpa(*args):
    return [WPA_CLI, '-i', IFACE] + list(args)


def unescape_ssid(s):
    """The name to show for an SSID as wpa_cli prints it. Only \\xNN used to be undone, so Home\\"Net and Back\\\\slash
    kept their backslashes and never connected (2026-12-14, audit 5 W5-3); ssidtext undoes every escape wpa_cli
    writes. For joining and comparing use the bytes (ssidtext.decode_scan), not this text."""
    return ssidtext.label(ssidtext.decode_scan(s))


def raw_of(ssid):
    """bytes as they are; text (a name typed or shown) as its UTF-8 bytes"""
    return bytes(ssid) if isinstance(ssid, (bytes, bytearray)) else str(ssid).encode('utf-8')


def dbm_to_percent(dbm):
    return int(max(0, min(100, 2 * (dbm + 100))))


def is_raw_key(password):
    """64 hex digits: a finished key, not a passphrase (wpa_supplicant's rule; a passphrase has at most 63)"""
    return len(password) == 64 and all(c in '0123456789abcdefABCDEF' for c in password)


def psk_hex(ssid, password):
    """the 64-hex key for set_network psk. A password that already is 64 hex digits is that key, set as it is (in
    lower case), like the portal, the stick seed and /boot/arco-wifi.txt do it (2026-12-14, audit 5 W5-11): PBKDF2
    over it gave another key, and such a network never connected from the display."""
    if is_raw_key(password):
        return password.lower()
    return hashlib.pbkdf2_hmac('sha1', password.encode('utf-8'), raw_of(ssid), 4096, 32).hex()


async def run_cmd(args, timeout=45):
    try:
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
    except (OSError, NotImplementedError) as e:
        return 127, '', str(e)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, '', 'timeout'
    return proc.returncode, out.decode('utf-8', 'replace'), err.decode('utf-8', 'replace')


class Wifi(object):
    """network list and connection state; render() and render_status() are drawn by the subclass"""
    ROWS = 3                        # rows per list page (the subclass sets its own)

    def __init__(self, panel, runner=run_cmd, sleep=asyncio.sleep):
        self.panel, self.run = panel, runner
        self.sleep = sleep
        self.networks = []          # [{'ssid', 'signal', 'secure', 'active'}]
        self.page = 0
        self.connected_ssid = None      # the name shown
        self.connected_raw = None       # its real bytes, for comparing (2026-12-14)
        self.ip = None
        self.no_address = False         # joined, but the router has given the Wi-Fi no address (2027-01-01)
        self.selected = None
        self.failed_raw = None          # the network the last attempt did not get onto (2027-01-01)

    # ------------------------------------------------------------------ status
    async def refresh_status(self):
        rc, out, _ = await self.run(wpa('status'))
        st = {}
        if rc == 0:
            for line in out.splitlines():
                k, _, v = line.partition('=')
                st[k.strip()] = v.strip()
        ok = st.get('wpa_state') == 'COMPLETED' and st.get('ssid')
        self.connected_raw = ssidtext.decode_scan(st['ssid']) if ok else None
        self.connected_ssid = self.shown(self.connected_raw) if ok else None
        self.ip = st.get('ip_address') or None
        # before the fallback below: that one is the address of another adapter (LAN)
        self.no_address = bool(ok) and not self.ip
        if not self.ip:
            rc, out, _ = await self.run(['hostname', '-I'])
            self.ip = out.split()[0] if rc == 0 and out.split() else None
        self.render_status()

    async def wait_address(self):
        """after joining: True once the Wi-Fi has an address, False when none came within ADDRESS_TIMEOUT"""
        for i in range(ADDRESS_TIMEOUT):
            await self.refresh_status()
            if not self.no_address:
                return True
            await self.sleep(1)
        return False

    def shown(self, raw):
        """the text shown for a network's bytes; the panel's subclass also spells out characters its font lacks"""
        return ssidtext.label(raw)

    def render_status(self):
        """draw the connection state (subclass)"""

    # ------------------------------------------------------------------ list
    async def scan(self, rescan=False):
        if rescan:
            await self.run(wpa('scan'))
            await self.sleep(3)             # wpa_supplicant scans in the background
        rc, out, err = await self.run(wpa('scan_results'))
        nets = {}
        if rc == 0:
            for line in out.splitlines()[1:]:          # header: bssid / frequency / signal level / flags / ssid
                f = line.split('\t')
                if len(f) < 5 or not f[4]:
                    continue
                # the real bytes of the name (2026-12-14): joined and compared by those, shown by its label;
                # the all-zero name of a hidden network is no name to pick
                raw = ssidtext.decode_scan(f[4])
                if not ssidtext.usable(raw):
                    continue
                try:
                    sig = dbm_to_percent(int(f[2]))
                except ValueError:
                    sig = 0
                secure = any(k in f[3] for k in ('WPA', 'WEP', 'SAE', 'RSN'))
                cur = nets.get(raw)
                if cur is None or sig > cur['signal']:
                    nets[raw] = {'ssid': self.shown(raw), 'raw': raw, 'signal': sig, 'secure': secure,
                                 'active': raw == (self.connected_raw if self.connected_raw is not None
                                                   else raw_of(self.connected_ssid or ''))}
        else:
            log.error('wifi scan failed: %s', (err or out).strip()[:200])
        self.networks = sorted(nets.values(), key=lambda n: (not n['active'], -n['signal'], n['ssid'].lower()))
        if not rescan:
            self.page = 0                   # a fresh list starts at the top ...
        self.page = min(self.page, self.pages - 1)   # ... a background rescan keeps the page the user is on
        self.render()

    @property
    def pages(self):
        return max(1, (len(self.networks) + self.ROWS - 1) // self.ROWS)

    def render(self):
        """draw the network list (subclass)"""

    def flip(self, delta):
        new = min(max(0, self.page + delta), self.pages - 1)
        if new != self.page:
            self.page = new
            self.render()

    # ------------------------------------------------------------------ selection / connect
    def pick(self, row):
        k = self.page * self.ROWS + row
        if k >= len(self.networks):
            return None
        self.selected = self.networks[k]
        return self.selected

    async def handshake(self, what):
        """ask the root helper for the other way of the handshake ('other'), to keep what runs now ('keep') or to go
        back to the stored way ('back'); True when it did"""
        try:
            rc, out, err = await self.run(MODE_HELPER + [what], 75)     # s: it reloads the driver
        except Exception as e:
            log.warning('wifi handshake %s: %s', what, e)
            return False
        if rc != 0:
            log.warning('wifi handshake %s: rc %s %s', what, rc, ((out or '') + (err or '')).strip()[-200:])
        return rc == 0

    async def join(self, net, password, other_way=None):
        """join a network of the list: 'ok', 'noip' (joined, but no address) or 'fail'.

        The first failure is reported at once: it is nearly always a mistyped password. When the same network fails
        a second time in a row, the handshake is done the other way (Wi-Fi service or chip) and the network is
        tried once more. Only a real connection keeps that way, anything else puts the old one back. other_way() is
        called before that, so the page can say that it takes longer."""
        raw = net.get('raw') or raw_of(net['ssid'])
        res = await self._join_once(raw, password)
        if res != 'ok' and net.get('secure') and self.failed_raw == raw:
            if other_way:
                other_way()
            log.info('wifi: second failure in a row, trying the handshake the other way')
            if await self.handshake('other'):
                if await self._join_once(raw, password) == 'ok':
                    res = 'ok'
                    await self.handshake('keep')
                else:
                    await self.handshake('back')
        self.failed_raw = None if res == 'ok' else raw
        return res

    async def _join_once(self, raw, password):
        if not await self._wpa_connect(raw, password):
            return 'fail'
        return 'ok' if await self.wait_address() else 'noip'

    async def _wpa_connect(self, ssid, password):
        """add (or reuse) a network block, select it, wait for COMPLETED; always re-enable the other networks.
        ssid: the bytes of a network from the list (its 'raw'), or text; both are compared and set as bytes, so a
        name with a quote, a backslash or one that is no valid UTF-8 is joined as it is (2026-12-14)"""
        raw = raw_of(ssid)
        rc, out, _ = await self.run(wpa('list_networks'))
        nid = None
        for line in (out.splitlines()[1:] if rc == 0 else []):
            f = line.split('\t')
            if len(f) >= 2 and ssidtext.decode_scan(f[1]) == raw:
                nid = f[0]
        if nid is None:
            rc, out, _ = await self.run(wpa('add_network'))
            nid = out.strip().splitlines()[-1].strip() if rc == 0 and out.strip() else ''
            if not nid.isdigit():
                log.error('wifi: add_network failed')
                return False
        steps = [('ssid', wpa('set_network', nid, 'ssid', raw.hex()))]
        if password:
            steps += [('key_mgmt', wpa('set_network', nid, 'key_mgmt', 'WPA-PSK')),
                      ('psk', wpa('set_network', nid, 'psk', psk_hex(raw, password)))]
        else:
            steps += [('key_mgmt', wpa('set_network', nid, 'key_mgmt', 'NONE'))]
        steps += [('select', wpa('select_network', nid))]
        for what, args in steps:
            rc, out, _ = await self.run(args)
            if rc != 0 or 'FAIL' in out:
                log.error('wifi: %s failed', what)               # never log the arguments (psk)
                await self.run(wpa('enable_network', 'all'))
                return False
        for _ in range(CONNECT_TIMEOUT):
            await self.sleep(1)
            rc, out, _ = await self.run(wpa('status'))
            st = dict(l.partition('=')[::2] for l in out.splitlines())
            if st.get('wpa_state') == 'COMPLETED' and ssidtext.decode_scan(st.get('ssid', '')) == raw:
                await self.run(wpa('enable_network', 'all'))      # keep the other saved networks usable
                rc, out, _ = await self.run(wpa('save_config'))
                if rc != 0 or 'FAIL' in out:
                    log.warning('wifi: connected, but save_config failed (update_config=1 missing?) - '
                                'the network will not be remembered after a reboot')
                return True
        log.error('wifi: %r did not connect within %d s', ssidtext.label(raw), CONNECT_TIMEOUT)
        await self.run(wpa('enable_network', 'all'))
        await self.run(wpa('reconnect'))
        return False
