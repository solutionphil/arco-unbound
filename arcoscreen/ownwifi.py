# Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.
"""Country, time zone and the Wi-Fi list on our panel (mixin for ownpanel.OwnScreen).

OwnWifi is the Wi-Fi page itself (5 rows, lock and signal icons, a scrollbar, the password page);
WifiMixin sets the regulatory domain, the time zone and opens the list.
"""
import logging
import os
import time

from . import countries, own_hmi, ssidtext, textfit
from . import wifi as wifimod

log = logging.getLogger('arcoscreen.ownwifi')

ICON = own_hmi.PICTURES['icons']

# The fonts a network name is drawn in: the list rows, the password page's title, the body of the connect dialog.
NAME_FONTS = sorted({own_hmi.FONTS.get(page, {}).get(obj, textfit.DEFAULT_FONT)
                     for page, obj in (('wifi', 'b_row1'), ('wifipw', 't_ssid'), ('confirm', 't_body'))})


def panel_name(name, fonts=NAME_FONTS):
    """The name as the panel can draw it (2026-12-14, audit 5 C5-4 b). A font shows nothing for a character it lacks,
    so a network named only with emoji (valid UTF-8, so ssidtext.label keeps it as text) was an empty row. Each
    character missing from one of the fonts is spelled as its bytes in the \\xNN form wpa_cli prints -- what the
    list already shows for a name that is no text -- so the row is never empty and two such networks still differ.
    Joining uses the bytes, never this text."""
    out = []
    for ch in name:
        if all(textfit.holds(f, ch) for f in fonts):
            out.append(ch)
        else:
            out.append(ssidtext.escaped(ch.encode('utf-8', 'surrogateescape')))
    return ''.join(out)


def sig_icon(percent):
    return ICON['sig_1'] if percent < 40 else (ICON['sig_2'] if percent < 70 else ICON['sig_3'])


class OwnWifi(wifimod.Wifi):
    """Wi-Fi list on our `wifi` page: 5 rows, lock and signal icons, a scrollbar, the password page."""
    ROWS = 5

    def __init__(self, screen, runner, sleep):
        super(OwnWifi, self).__init__(screen.panel, runner=runner, sleep=sleep)
        self.screen = screen

    @property
    def pages(self):
        return max(1, (len(self.networks) + self.ROWS - 1) // self.ROWS)

    def pick(self, row):
        k = self.page * self.ROWS + row
        if 0 <= row < self.ROWS and k < len(self.networks):
            self.selected = self.networks[k]
            return self.selected
        return None

    def shown(self, raw):
        return panel_name(ssidtext.label(raw))

    def render_status(self):
        self.screen.render_status()

    def render(self):
        p = self.panel
        for i in range(self.ROWS):
            n, k = i + 1, self.page * self.ROWS + i
            if k < len(self.networks):
                net = self.networks[k]
                name = net['ssid'] if len(net['ssid']) <= 30 else net['ssid'][:28] + '..'
                p.set('wifi.b_row%d.txt' % n, ('● ' if net['active'] else '  ') + name)
                p.vis('wifi', 'p_lock%d' % n, net['secure'])
                p.set('wifi.p_sig%d.pic' % n, sig_icon(net['signal']) + self.screen.tofs)
                p.vis('wifi', 'p_sig%d' % n, True)
            else:
                p.set('wifi.b_row%d.txt' % n, '')
                p.vis('wifi', 'p_lock%d' % n, False)
                p.vis('wifi', 'p_sig%d' % n, False)
        top = self.pages - 1                     # vertical slider: maxval is the top end
        p.set('wifi.h_scroll.maxval', top)
        p.set('wifi.h_scroll.val', top - self.page)
        p.vis('wifi', 'h_scroll', self.pages > 1)

    def scroll_to(self, val):
        self.page = min(max(0, self.pages - 1 - int(val)), self.pages - 1)
        self.render()

    async def choose(self, row):
        net = self.pick(row)
        if not net:
            return
        if not net['secure']:
            await self.connect('')
            return
        self.panel.goto('wifipw')
        self.panel.set('wifipw.t_ssid.txt', net['ssid'])
        self.panel.set('wifipw.t_pw.txt', '')

    async def connect(self, password):
        net = self.selected
        if not net:
            return False
        s = self.screen
        s.confirm(s.msg('wifi_conn_t'), net['ssid'], buttons=False)
        log.info('connecting to %r', net['ssid'])            # never log the password
        # a second failure in a row tries the handshake the other way, which takes longer (2027-01-01)
        res = await self.join(net, password, lambda: s.confirm(
            s.msg('wifi_conn_t'), '%s\r%s' % (net['ssid'], s.msg('wifi_conn2_b')), buttons=False))
        ok = res != 'fail'
        if ok:
            await self.scan()
            if res == 'noip':
                # "Connected" was shown here while nothing on the network reached the printer (first report from the
                # field, 2026-12-28: a router with WPA2 + WPA3)
                log.warning('wifi: joined %r, but no address after %d s', net['ssid'], wifimod.ADDRESS_TIMEOUT)
                s.confirm(s.msg('wifi_noip_t'), s.msg('wifi_noip_b', net['ssid']), yes=False, worm=True)
                return ok
            s.confirm(s.msg('wifi_ok_t'), '%s\r%s' % (net['ssid'], self.ip or ''), buttons=False)
            await self.sleep(2)
            self.panel.goto('wifi')
            self.render()
        else:
            s.confirm(s.msg('wifi_fail_t'), s.msg('wifi_fail_b'), action=None, yes=False, worm=True)
        return ok


class WifiMixin:
    async def set_country(self, item):
        code = countries.code_from_item(item)
        if not code:
            log.warning('country item without a known code: %r', item)
            return
        self.settings.set('country', code)
        rc, out, _ = await self.cmd(wifimod.wpa('set', 'country', code))
        if rc == 0 and 'FAIL' not in out:
            await self.cmd(wifimod.wpa('save_config'))
        else:
            log.error('wifi: setting the regulatory domain %s failed', code)
        zones = countries.zones_for(code) or ['UTC']
        if self.settings.get('tz') not in zones:            # a new country: its main zone
            await self.set_timezone(zones[0])
        if self.panel.exists('country', 'cb_tz'):          # an older HMI with the comboboxes
            saved = self.settings.get('tz')
            self.panel.set('country.cb_tz.path', '\r'.join(zones))
            self.panel.set('country.cb_tz.val', zones.index(saved) if saved in zones else 0)
        self.render_country()

    def country_code(self):
        code = self.settings.get('country')
        return code if code in countries.COUNTRIES else countries.DEFAULT_FOR_LANG.get(self.lang, 'US')

    def render_country(self):
        if not self.panel.exists('country', 'b_country'):
            return
        code = self.country_code()
        tz = self.settings.get('tz') or (countries.zones_for(code) or ['UTC'])[0]
        self.panel.set('country.b_country.txt', '  ' + countries.item(code, self.lang))
        self.panel.set('country.b_tz.txt', '  ' + tz)

    async def set_timezone(self, zone):
        zone = zone.strip()
        if not zone or '/' not in zone and zone != 'UTC':
            return False
        self.settings.set('tz', zone)
        self.local_zone(zone)                  # the display's own clock follows at once, whatever the system allows
        for cmd in (['sudo', '-n', 'timedatectl', 'set-timezone', zone], ['timedatectl', 'set-timezone', zone]):
            rc, _, err = await self.cmd(cmd)
            if rc == 0:
                return True
        # the plain call works through the polkit rule optimize-boot.sh installs (50-arco-timezone.rules, 2026-11-16);
        # without it (an older install) the system stays on its zone and the display shows local time from the
        # saved setting
        log.warning('system time zone %s not set (display only): %s', zone, (err or '').strip()[:120])
        return False

    @staticmethod
    def local_zone(zone):
        if zone and os.path.exists(os.path.join('/usr/share/zoneinfo', zone)) or zone == 'UTC':
            os.environ['TZ'] = zone
            if hasattr(time, 'tzset'):
                time.tzset()

    async def wifi_list(self, rescan=False):
        busy = getattr(self, 'wifi_scans', 0)
        if rescan and busy:                             # a second tap on Rescan: the scan is on its way
            return
        self.wifi_scans = busy + 1
        # the scan takes some seconds, and the key seemed dead until the list changed (2027-01-02)
        self.panel.set('wifi.b_scan.txt', self.msg('w_scanning'))
        try:
            await self.wifi.refresh_status()
            self.render_wifi_chip()
            await self.wifi.scan(rescan=False)          # the cached results first, at once
            await self.wifi.scan(rescan=True)           # then a fresh scan (2026-11-09: the cache often
            #                                             holds only the own network, Rescan was needed)
        finally:
            self.wifi_scans -= 1
            if not self.wifi_scans:
                self.panel.set('wifi.b_scan.txt', self.msg('w_scan'))
                self.panel.forget('wifi.b_scan.txt')    # not held: the page sets its own word on every entry
