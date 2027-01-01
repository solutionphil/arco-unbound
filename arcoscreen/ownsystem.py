# Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.
"""System page, G-code console, the Moonraker system update and the factory reset
(mixin for ownpanel.OwnScreen).
"""
import asyncio
import logging
import os
import re
import time

from . import own_hmi, textfit, tftflash, updatepkg
from . import settings as settings_mod
from . import wifi as wifimod
from .ownprint import BODY_LINES, BODY_W

log = logging.getLogger('arcoscreen.ownsystem')

# Moonraker's update list on the display (system_update, U11, 2026-11-27): one line per part in the notice body
LIST_W = own_hmi.SIZES['confirm']['t_body'][0] - 2
DESCRIBE_HASH = re.compile(r'-g[0-9a-f]{4,40}\b')     # git describe's commit tail
NAMED = {'klipper': 'Klipper', 'moonraker': 'Moonraker'}
WEB_UIS = {'mainsail': 'Mainsail', 'fluidd': 'Fluidd'}
# a factory reset refused during a print (factory_reset): the panel restarts after its own half; the notice waits
RESET_PANEL_BOOT = 8.0                 # s before the panel is looked at again (as update.PANEL_BOOT)
RESET_PANEL_WAIT = 60                  # s more at most while it still shows its boot page


def UPDATE_ORDER(name):
    """the order Moonraker's full update takes: system, the other repos, Klipper, Moonraker (restarts itself)"""
    return ({'system': 0, 'klipper': 2, 'moonraker': 3}.get(name, 1), name.lower())


UPDATE_LINES = 6                       # lines of the list in the question before an update


def is_kit(name):
    """Moonraker's name of the kit's repository, as system_info finds it"""
    return 'arco' in name.lower()


CONSOLE_LINES, CONSOLE_COLS = 8, 52
# the name of the kit's own display firmware and of the one in its update packages (arco-unbound-display-<v>.tft);
# "arco" alone also matches the factory firmware the way back to the factory system asks owners to put on a stick
KIT_TFT_PREFIX = 'arco-unbound'
# the kernel's id of this boot: another one means Linux has started again since (a restart of the display service
# keeps it). '' where it cannot be read (not Linux): then nobody can tell, and callers do what they did before.
BOOT_ID_FILE = '/proc/sys/kernel/random/boot_id'
# System -> USB reads the stick in a worker thread (usb_update, 2026-12-14, audit 5 D8): a search that takes longer
# than USB_FIND_QUIET says so on the panel, one past USB_FIND_LIMIT counts as a stick that does not answer (a hanging
# file system never returned, and every later tap on USB was dropped without a word until the service restarted)
USB_FIND_QUIET = 0.8                   # s
USB_FIND_LIMIT = 30.0                  # s
USB_NAME_MAX = 40                      # characters of a file name in a notice (cut in its middle, the version stays)
USB_NAME_TAIL = 12                     # the end of the name kept when it is cut: "-0.6.12.tft"


def tft_pick(files):
    """the .tft System -> USB offers: the kit's name first, then the newest -- BLOCKING (it reads the file times). A
    file that went away or cannot be read meanwhile (a stick pulled during the search) sorts last instead of ending
    the search (2026-12-14, audit 5 D8)"""
    def key(path):
        try:
            age = -os.path.getmtime(path)
        except OSError:
            age = 0.0
        return 0 if os.path.basename(path).lower().startswith(KIT_TFT_PREFIX) else 1, age
    files = sorted(files, key=key)
    return files[0] if files else None


def body_lines(text):
    return len(textfit.wrap(text, BODY_W, textfit.DEFAULT_FONT).split('\r'))


def name_cut(name, keep):
    """the file name in at most `keep` characters: cut in the middle, its start and its end (version, .tft) stay"""
    if len(name) <= keep:
        return name
    return name[:max(1, keep - USB_NAME_TAIL - 1)] + '…' + name[-USB_NAME_TAIL:]


def name_fit(build, name):
    """build(name) -> a notice body; the name shortened until the whole body fits the notice's lines. The line that
    says a file lies on the printer itself pushed the foreign-firmware warning to 7 lines with a long name, and its
    last sentence fell off (2026-12-14, audit 5 D9)."""
    keep = min(len(name), USB_NAME_MAX)
    body = build(name_cut(name, keep))
    while keep > USB_NAME_TAIL + 4 and body_lines(body) > BODY_LINES:
        keep -= 1
        body = build(name_cut(name, keep))
    return body


def boot_id():
    try:
        with open(BOOT_ID_FILE) as f:
            return f.read().strip()
    except OSError:
        return ''


class SystemMixin:
    # The update runs one component at a time (machine.update.upgrade name=<x>), in the order Moonraker's own full
    # update takes (UPDATE_ORDER): a full update reports every line as application 'full', so only our own loop
    # knows which one of how many is running. A percentage in a line (PackageKit reports one while it downloads and
    # installs) moves the bar inside the current step; never backwards, never 100 before the end (2026-11-12).
    PCT_RE = re.compile(r'(\d{1,3}(?:\.\d+)?)\s*%')
    MOONRAKER_BACK = 120                    # s to wait for Moonraker after it updated (it restarts itself)

    async def system_info(self):
        p = self.panel
        if hasattr(self, 'privacy_sync'):
            self.spawn(self.privacy_sync())      # the mode may have been switched off from a USB stick
        kit = klipper = '-'
        try:
            vi = (await self.mr.call('machine.update.status', {'refresh': False})).get('version_info', {})
            name = next((n for n in vi if 'arco' in n.lower()), None)
            kit = vi[name].get('version', '-') if name else '-'
            klipper = (vi.get('klipper') or {}).get('version', '-')
        except Exception as e:
            log.warning('version info: %s', e)
        if kit in (None, '', '-', '?'):
            # Moonraker's update manager knows no version while it cannot reach the repository (a private one, or no
            # network): the kit's own VERSION file, which every update moves -- also one from a USB stick. A report
            # from the field: only the display's 0.6.9 showed there, nobody could tell whether 1.0.7 had arrived
            # (2026-11-26).
            kit = updatepkg.detect_unbound() or '-'
        if getattr(self, 'update_reboot_due', None) and self.update_reboot_due():
            kit = '%s  (%s)' % (kit, self.msg('up_reboot_due'))    # an update waits for its restart (update.py)
        p.set('system.t_v2.txt', kit)
        p.set('system.t_v3.txt', klipper)
        await self.wifi.refresh_status()
        rc, out, _ = await self.cmd(['hostname'])
        host = out.strip() if rc == 0 and out.strip() else None
        # where Mainsail / Fluidd answer: the IP and the mDNS name (2026-11-09)
        reach = [a for a in (self.wifi.ip, host and host + '.local') if a]
        # two spaces, no '·': the value font (Barlow 28) has no middle dot, it showed as nothing (audit 2026-11-12)
        p.set('system.t_v4.txt', '   '.join(reach) or '-')
        name = None
        try:
            name = (await self.mr.call('server.database.get_item',
                                       {'namespace': 'mainsail', 'key': 'general.printername'})).get('value')
        except Exception:
            pass
        p.set('system.t_v5.txt', name or host or '-')        # tap: keyboard, the printer name in Mainsail

    async def load_printer_name(self):
        """Mainsail's printer name -> the extra .local name (mdns.Publisher)"""
        try:
            res = await self.mr.call('server.database.get_item', {'namespace': 'mainsail', 'key': 'general.printername'})
            name = (res or {}).get('value')
        except Exception:
            name = None                        # never set, or no Mainsail database
        if getattr(self, 'mdns', None) and isinstance(name, str):
            self.mdns.set_printer_name(name)
            self.spawn(self.mdns.check())

    async def set_printer_name(self, name):
        """the printer name Mainsail shows (its database, general.printername); the host name stays as it is"""
        name = name.strip()[:40]
        if not name:
            return
        try:
            await self.mr.call('server.database.post_item',
                               {'namespace': 'mainsail', 'key': 'general.printername', 'value': name})
            log.info('printer name: %s', name)
            self.spawn(self.setup_finale())                 # first setup: the closing dialog after the name
            if getattr(self, 'mdns', None):
                self.mdns.set_printer_name(name)
                self.spawn(self.mdns.check())
        except Exception as e:
            log.warning('printer name: %s', e)
        self.spawn(self.system_info())

    def tft_is_kit(self, path):
        """the kit's own display firmware: named like the kit's files, or byte for byte the kit's
        firmware/display/arco-unbound.tft (blocking: reads both files when the sizes match)"""
        if os.path.basename(path).lower().startswith(KIT_TFT_PREFIX):
            return True
        kit = os.path.join(self.FW_DIR, 'arco-unbound.tft')
        try:
            if os.path.getsize(kit) != os.path.getsize(path):
                return False
            return updatepkg.file_sha256(kit) == updatepkg.file_sha256(path)
        except OSError:
            return False

    def update_free(self):
        """updates and flashes: never with a print running or paused, nor while an MCU flash runs (2026-12-14: a .tft
        from the stick closed the panel UART under the flash's questions, a kit update restarts services) -- asked at
        the tap and again at the Yes"""
        if self.printing:
            self.confirm(self.msg('busy_t'), self.msg('busy_b'), yes=False, worm=True)
            return False
        return not self.mcu_flash_refused()

    def usb_look(self, dirs, local):
        """a package, else a .tft, in dirs: usb_find's dict for it, None for nothing -- BLOCKING"""
        package = self.find_update_package(dirs)     # UNBOUND-UPDATE/manifest.json: the component list
        path = None if package else tft_pick(self.usb_tfts(dirs))
        if not package and not path:
            return None
        where = None
        if local:
            where = os.path.relpath(package or path, self.gcodes).split(os.sep)[0]
            where = where if len(where) <= 12 else where[:11] + '…'
        if package:
            return {'package': package, 'where': where}
        found = {'tft': path, 'where': where, 'info': None, 'err': None, 'kit': False}
        try:
            found['info'] = tftflash.inspect(path)
        except (OSError, tftflash.FlashError) as e:
            found['err'] = e
            return found
        found['kit'] = self.tft_is_kit(path)
        return found

    def usb_find(self):
        """what System -> USB offers -- BLOCKING, it reads the stick (usb_update runs it off the event loop: a slow
        or damaged stick froze the display, 2026-12-14). A dict: 'package' (folder) or 'tft' (path, with 'info' from
        tftflash.inspect or 'err', and 'kit'), 'where' (the gcodes folder when it is no stick, else None), or for
        nothing found 'why': 'nostick', 'empty', 'packed' (with 'zip') or 'none' (no mount table: as before).
        Real sticks first: a package, else a .tft. Then the USB* folders that are no mount point.
        (2026-12-14, audit 5 D1) A stick that is in but holds no update says what it lacks (still packed, or
        nothing) before a folder on the printer is offered: an old package left in USB-NET opened instead, and the
        owner who had just brought the new one never heard about the stick. What a folder holds then comes along as
        'local', the second choice the notice offers."""
        sticks, folders, mounts = self.usb_places()
        found = self.usb_look(sticks, False) if sticks else None
        if found:
            return found
        local = self.usb_look(folders, True) if folders else None
        if mounts is None:                           # no mount table: every USB* folder was a stick (no folders)
            return local or {'why': 'none'}
        if not mounts:
            return local or {'why': 'nostick'}
        packed = self.usb_packed(sticks)
        miss = {'why': 'packed', 'zip': packed} if packed else {'why': 'empty'}
        miss['local'] = local
        return miss

    async def usb_update(self):
        if not self.update_free():
            return
        search = getattr(self, 'usb_search', None)
        if search is not None and not search.done():
            # a second tap while the stick is still read: no second search, one dialog (2026-12-14). It says why
            # nothing opens yet, once the first tap's own note is due (audit 5 D8: such taps were dropped silently)
            if getattr(self, 'usb_search_late', False):
                self.usb_hang_note()
            elif time.monotonic() - self.usb_search_at >= USB_FIND_QUIET:
                self.usb_wait_note()
            return
        self.usb_search_late = False
        self.usb_search_at = time.monotonic()
        self.usb_search = search = asyncio.ensure_future(self.update_call(self.usb_find))
        # a search given up on may still end with an error long after: taken here, never "exception not retrieved"
        search.add_done_callback(lambda f: f.cancelled() or f.exception())
        done, _ = await asyncio.wait({search}, timeout=USB_FIND_QUIET)
        if not done:
            self.usb_wait_note()                     # a slow stick: say it is being read (audit 5 D8)
            done, _ = await asyncio.wait({search}, timeout=max(0.0, USB_FIND_LIMIT - USB_FIND_QUIET))
        if not done:
            # the worker thread hangs in the stick's file system: it cannot be stopped, so no new search starts
            # while it runs; a tap meanwhile gets this notice again (usb_search_late)
            self.usb_search_late = True
            log.error('USB: the stick did not answer within %.0f s', USB_FIND_LIMIT)
            self.usb_hang_note()
            return
        try:
            found = search.result()
        except Exception as e:                       # pulled during the search, a folder that does not read (D8)
            log.warning('USB: the stick could not be read: %r', e)
            self.confirm(self.msg('usb_unread_t'), self.msg('usb_unread_b'), yes=False, worm=True)
            return
        await self.usb_show(found)

    def usb_wait_note(self):
        self.confirm(self.msg('usb_search_t'), self.msg('usb_search_b'), yes=False, worm='think')

    def usb_hang_note(self):
        self.confirm(self.msg('usb_hang_t'), self.msg('usb_unread_b'), yes=False, worm=True)

    async def usb_show(self, found):
        """the answer to System -> USB for what usb_find found"""
        if found.get('package'):
            await self.update_open(found['package'], where=found['where'])
            return
        path = found.get('tft')
        if not path:
            why = found['why']
            if why == 'packed':
                body = self.msg('usb_packed_b', found['zip'][:40])
            elif why in ('nostick', 'empty'):
                body = self.msg('usb_%s_b' % why)
            else:                                    # no mount table (not Linux): no telling stick from folder
                self.confirm(self.msg('usb_none_t'), self.msg('usb_none_b'), yes=False)
                return
            local = found.get('local')
            if not local:
                self.confirm(self.msg('usb_%s_t' % why), body, yes=False, worm='idea')
                return

            # (audit 5 D1) the stick first, the folder on the printer as the second choice
            async def second():
                await self.usb_show(local)
            self.confirm(self.msg('usb_%s_t' % why), body + '\r' + self.msg('usb_alt', local['where']),
                         action=second, guard=self.update_free, worm='idea', yes_label=self.msg('usb_alt_yes'),
                         no_label=self.msg('pr_close'))
            return
        # a file in a folder on the printer itself says so on its first line (2026-12-14)
        where = self.msg('usb_local', found['where']) + '\r' if found['where'] else ''
        name = os.path.basename(path)
        if found['err'] is not None:
            # an owner's sentence where tftflash's English has one (update.FLASH_WHY, 2026-11-27)
            e = found['err']
            why = getattr(self, 'update_flash_text', lambda err: None)(e) or e
            self.confirm(self.msg('usb_bad_t'), '%s\r%s' % (name[:40], why), yes=False, worm=True)
            return
        if not found['kit']:
            # format and resolution fit, but it is another firmware -- the factory one, say: after it the panel
            # no longer talks to this kit (2026-11-27). Still possible, as a warning with "Cancel" the plain answer.
            log.warning('USB: %s is not the display firmware of this kit', path)
            self.confirm(self.msg('usb_foreign_t'), name_fit(lambda n: where + self.msg('usb_foreign_b', n), name),
                         action=lambda: self.flash_tft(path), guard=self.update_free, worm=True,
                         yes_label=self.msg('usb_foreign_yes'))
            return
        size = found['info']['size'] / 1e6
        self.confirm(self.msg('usb_found_t'), name_fit(lambda n: where + self.msg('usb_found_b', n, size), name),
                     action=lambda: self.flash_tft(path), guard=self.update_free)

    async def system_update(self):
        if not self.update_free():                   # an update restarts Klipper and Moonraker: not under a flash
            return
        # Moonraker asks every source anew, about 20 seconds, and the key seemed dead (2027-01-01): a note at once. Closed
        # or left, the result opens nothing; a tap on the key meanwhile brings the note back, with no second check.
        self.confirm(self.msg('upd_chk_t'), self.msg('upd_chk_b'), yes=False, worm='think')
        self.upd_check_seq = self.confirm_seq
        if getattr(self, 'upd_checking', False):
            return
        self.upd_checking, vi, err = True, {}, None
        try:
            vi = (await self.mr.call('machine.update.status', {'refresh': True}, timeout=120)).get('version_info', {})
        except Exception as e:
            err = e
        finally:
            self.upd_checking = False
        if self.panel.current_page != 'confirm' or self.confirm_seq != self.upd_check_seq:
            return
        if err is not None:
            self.confirm(self.msg('upd_fail_t'), str(err)[:200], yes=False, worm=True)
            return
        avail = []                                   # (Moonraker's name, its line in the question, old, new)
        for name, info in sorted(vi.items(), key=lambda kv: UPDATE_ORDER(kv[0])):
            if name == 'system':
                if info.get('package_count'):
                    avail.append((name, self.update_list_fit(self.msg('upn_sys', info['package_count'])),
                                  '', str(info['package_count'])))
            elif info.get('remote_version') and info.get('version') != info.get('remote_version'):
                old, new = info.get('version'), info.get('remote_version')
                avail.append((name, self.update_list_line(name, old, new), str(old), str(new)))
        if not avail:
            self.confirm(self.msg('upd_none_t'), self.msg('upd_none_b'), yes=False)
        elif len(avail) == 1:
            self.update_list_ask(avail)
        else:
            self.update_pick_open(avail)

    def update_list_ask(self, avail):
        """the question before the run: every part by name, then how many more there are"""
        lines = [a[1] for a in avail]
        if len(lines) > UPDATE_LINES:
            lines = lines[:UPDATE_LINES - 1] + ['… +%d' % (len(lines) - UPDATE_LINES + 1)]
        names = [a[0] for a in avail]
        self.confirm(self.msg('upd_list_t', len(avail)), '\r'.join(lines), action=lambda: self.run_update(names),
                     guard=self.update_free)

    # ------------------------------------------------------------------ which updates
    # (2027-01-01) The key installed everything on offer, so a new Klipper came along with a kit update nobody had
    # meant it for. With more than one part the list page opens: "Install" in the first row, below it the parts,
    # chosen by a tap. Chosen to begin with is the kit alone; without a kit update nothing.
    def update_pick_open(self, avail):
        avail = sorted(avail, key=lambda a: not is_kit(a[0]))            # the kit first, the rest in Moonraker's order
        self.upd_chosen = {a[0] for a in avail if is_kit(a[0])}
        self.lst_mode, self.lst_page, self.lst_items, self.lst_note = 'updates', 0, [None] + avail, ''
        self.panel.goto('list')
        self.render_list()

    def update_pick_go(self):
        """the line beside the arrows on the last page: the right arrow goes on to the installation"""
        return '%s: %s' % (self.msg('upd_go'), self.msg('upd_go_i', len(self.upd_chosen)))

    def update_pick_row(self, item):
        """(name, info) of one row of the list; None: the row that installs"""
        if item is None:
            return self.msg('upd_go_now'), self.msg('upd_go_i', len(self.upd_chosen))
        name, _, old, new = item
        mark = '● ' if name in self.upd_chosen else '   '
        info = self.msg('upd_list_t', int(new)) if name == 'system' else '%s\r→ %s' % (
            DESCRIBE_HASH.sub('', old), DESCRIBE_HASH.sub('', new))
        return mark + self.update_label(name), info

    def update_pick_tap(self, item):
        if item is not None:
            self.upd_chosen ^= {item[0]}
            self.render_list()
            return
        if not self.update_free():
            return
        chosen = [a for a in self.lst_items if a and a[0] in self.upd_chosen]
        if chosen:
            self.update_list_ask(sorted(chosen, key=lambda a: UPDATE_ORDER(a[0])))
        else:
            self.confirm(self.msg('up_none_t'), self.msg('up_none_b'), yes=False, worm='idea')

    def update_label(self, name):
        """Moonraker's name of an updatable part -> what an owner calls it (U11, 2026-11-27); others stay as named"""
        low = name.lower()
        if low == 'system':
            return self.msg('upn_sys_n')
        if is_kit(name):
            return self.msg('upn_kit')
        if low in NAMED:
            return NAMED[low]
        if low in WEB_UIS:
            return self.msg('upn_web', WEB_UIS[low])
        return name

    @staticmethod
    def update_list_fit(line):
        """one line of the list as it fits the notice body: cut with an ellipsis only when nothing else helps"""
        if textfit.width(textfit.DEFAULT_FONT, line) <= LIST_W:
            return line
        while line and textfit.width(textfit.DEFAULT_FONT, line + '…') > LIST_W:
            line = line[:-1]
        return line.rstrip() + '…'

    def update_list_line(self, name, old, new):
        """'<part>: <installed> → <available>' on one line of the notice: git describe's -g<hash> tail goes when the
        whole line would not fit (v1.0.8-3-g1a2b3c4 -> v1.0.8-3)"""
        label = self.update_label(name)
        line = '%s: %s → %s' % (label, old, new)
        if textfit.width(textfit.DEFAULT_FONT, line) > LIST_W:
            line = '%s: %s → %s' % (label, DESCRIBE_HASH.sub('', str(old)), DESCRIBE_HASH.sub('', str(new)))
        return self.update_list_fit(line)

    async def run_update(self, names=()):
        if not self.update_free():
            return
        names = sorted(names, key=UPDATE_ORDER)
        if not names:
            return
        self.upd_prog = prog = {'names': names, 'x': 1, 'step': 0.0, 'pct': 0}
        self.confirm(self.msg('upd_run_t'), self.update_progress_text(), buttons=False, worm=True)
        self.confirm_back = 'system'                 # not the list of updates: it is out of date now
        try:
            for i, name in enumerate(names):
                prog['x'], prog['step'] = i + 1, 0.0
                self.update_progress_show()
                try:
                    await self.mr.call('machine.update.upgrade', {'name': name}, timeout=3600)
                except Exception as e:
                    # Moonraker restarts itself after its own update, so the answer to that call can get lost
                    if name != 'moonraker' or not await self.moonraker_back():
                        raise
                    log.info('moonraker update: %s, but it came back updated', e)
            self.upd_prog = None
            if any(map(is_kit, names)):              # the restart puts it to work, the display's part too
                self.update_reboot_ask()
            else:
                self.confirm(self.msg('upd_done_t'), self.msg('upd_done_b'), yes=False)
        except Exception as e:
            self.upd_prog = None
            self.confirm(self.msg('upd_fail_t'), str(e)[:200], yes=False, worm=True)

    # ------------------------------------------------------------------ the kit was updated from somewhere else
    # (2027-01-01) An update from Mainsail, Fluidd, the macro or SSH restarts Klipper, but the display program and what
    # needs root go on as before until the printer is switched off and on, and nobody said so at the printer. The kit's
    # VERSION at the first look of this boot is kept with the boot's id, so a restart of the display program alone
    # changes nothing. Another VERSION on the disk: one question per boot, and after it the System page says
    # "restart pending" (REBOOT_DUE in update.py, which an update from the stick sets with its own question).
    KIT_BOOT = 'kit_boot'                    # settings: [boot id, VERSION]
    KIT_AFTER_WAIT = 10                      # looks (minutes) to wait for an after-update that has not finished

    def kit_restart_notice(self):
        """asked every minute; True when the question was put"""
        boot, now = boot_id(), updatepkg.kit_version()
        if not boot or not now:
            return False
        seen = self.settings.get(self.KIT_BOOT)
        if not isinstance(seen, list) or len(seen) != 2 or seen[0] != boot:
            self.settings.set(self.KIT_BOOT, [boot, now])
            return False
        if now == seen[1]:
            self.kit_looks = 0
            return False
        # never at the first look: the files are there before the update is through
        self.kit_looks = getattr(self, 'kit_looks', 0) + 1
        if self.kit_looks < 2 or (updatepkg.detect_after_pending() and self.kit_looks < self.KIT_AFTER_WAIT):
            return False
        if self.update_reboot_due():
            return False
        quiet = (self.printer_idle and not self.saver and not self.pending and not self.pending_no
                 and not getattr(self, 'fw_notice_on', False) and not getattr(self, 'upd_prog', None)
                 and not getattr(self, 'up_run', None) and not self.mcu_flash_running()
                 and self.panel.current_page in ('home', 'settings', 'system'))
        if not quiet:
            return False
        log.info('the kit changed from %s to %s in this boot: offering the restart', seen[1], now)
        self.update_reboot_ask(self.msg('up_kit_new', now))
        return True

    async def moonraker_back(self):
        """after Moonraker's own update: True once it answers again with its new version"""
        for _ in range(self.MOONRAKER_BACK // 3):
            await self.sleep(3)
            try:
                vi = (await self.mr.call('machine.update.status', {'refresh': False})).get('version_info', {})
            except Exception:
                continue
            m = vi.get('moonraker', {})
            if m.get('version') and m.get('version') == m.get('remote_version'):
                return True
        return False

    def update_progress(self, resp):
        prog = self.upd_prog
        if resp.get('application') not in (prog['names'][prog['x'] - 1], 'full'):
            return
        m = self.PCT_RE.search(str(resp.get('message', '')))
        if m:
            prog['step'] = min(100.0, float(m.group(1)))
            self.update_progress_show()

    def update_progress_show(self):
        prog = self.upd_prog
        whole = ((prog['x'] - 1) + prog['step'] / 100.0) / len(prog['names']) * 100.0
        prog['pct'] = max(prog['pct'], min(99, int(whole)))
        if self.panel.current_page == 'confirm':
            self.panel.set('confirm.t_body.txt', self.update_progress_text())

    def update_progress_text(self):
        prog = self.upd_prog
        name = prog['names'][prog['x'] - 1]
        return '%s\r%d %%\r\r%s' % (self.msg('upd_step', prog['x'], len(prog['names']), self.update_label(name)),
                                    prog['pct'], self.msg('upd_wait'))

    async def factory_reset(self):
        """the panel already cleared its EEPROM and restarts itself; reset the host half.
        Kept on purpose: printer.cfg, calibration data, Klipper, Moonraker, gcode files.
        Never while a print runs or is paused (U15, 2026-11-27): the host half takes every Wi-Fi network, so
        Mainsail went away in the middle of the print, and the display settings. The panel's question and its own
        half live in the compiled display firmware; the host can only refuse its half and say so, once the panel
        is back from its restart (a notice sent before that is lost with the restart)."""
        if self.printing:
            log.warning('factory reset requested from the panel while a print runs -- the host half is refused')
            await self.wait_panel_back()
            self.confirm(self.msg('busy_t'), self.msg('fr_busy_b'), yes=False, worm=True)
            return
        log.warning('factory reset requested from the panel')
        # The stored networks (2026-12-14, audit 5 W5-2). wpa_cli alone needs a running wpa_supplicant; in the privacy
        # mode it does not run, nothing was removed, and switching the mode off below started it again with the old
        # file -- the printer was back in the old network. So: wpa_cli for a running one (as before), then the root
        # helper edits the file itself, and only after that the privacy mode goes off.
        live = await self.forget_wifi_live()
        why = await self.run_privacy('wifi-reset')
        privacy = self.settings.get('privacy', False)
        if privacy:
            await self.run_privacy('off')
            if why:
                # a helper without wifi-reset (its sudoers rule comes with the next optimize-boot): wpa_supplicant runs
                # again now, so take the networks out through it -- late, but not left behind
                live = await self.forget_wifi_live()
        wifi_left = bool(why) and not live
        if wifi_left:
            log.error('factory reset: the stored Wi-Fi networks could not be removed (helper: %s)', why)
        await self.set_timezone('UTC')
        self.settings.data = dict(settings_mod.FRESH)
        try:
            os.remove(self.settings.path)
        except OSError:
            pass
        try:
            await self.mr.call('server.database.delete_item', {'namespace': 'mainsail', 'key': 'general.printername'})
        except Exception:
            pass
        if wifi_left:
            # said once the panel is back from its own restart, as for the refusal above
            await self.wait_panel_back()
            self.confirm(self.msg('fr_wifi_t'), self.msg('fr_wifi_b'), yes=False, worm=True)

    async def wait_panel_back(self):
        """after the panel's own factory reset: wait until it shows a page again (a notice before that is lost)"""
        await self.sleep(RESET_PANEL_BOOT)
        for _ in range(RESET_PANEL_WAIT):
            if self.panel.current_page not in (None, 'boot'):
                break
            await self.sleep(1.0)

    async def forget_wifi_live(self):
        """every stored network out of a running wpa_supplicant, country 00, saved. True when all of it worked; False
        at once when wpa_supplicant does not answer (the privacy mode, for one)."""
        rc, out, _ = await self.cmd(wifimod.wpa('list_networks'))
        if rc != 0 or 'FAIL' in (out or ''):
            return False
        ok = True
        for line in out.splitlines()[1:]:
            nid = line.split('\t')[0].strip()
            if nid.isdigit():
                rc, o, _ = await self.cmd(wifimod.wpa('remove_network', nid))
                ok = ok and rc == 0 and 'FAIL' not in (o or '')
        await self.cmd(wifimod.wpa('set', 'country', '00'))
        rc, o, _ = await self.cmd(wifimod.wpa('save_config'))
        return ok and rc == 0 and 'FAIL' not in (o or '')

    def console_add(self, text):
        for line in text.splitlines():
            line = line.rstrip()
            if line:
                self.console.append(line)
        if self.panel.current_page == 'console':
            self.render_console()

    def render_console(self):
        if not self.console:
            self.panel.set('console.t_out.txt', self.msg('con_hint'))
            return
        rows = []
        for line in list(self.console)[-CONSOLE_LINES:]:
            rows.append(line if len(line) <= CONSOLE_COLS else line[:CONSOLE_COLS - 2] + '..')
        self.panel.set('console.t_out.txt', '\r'.join(rows))

    def ask_restart(self, firmware=False):
        """RESTART / FIRMWARE_RESTART through Moonraker, after a question; never while a print runs or is paused"""
        def idle():                                  # asked here and again at the Yes
            if self.printing:
                self.confirm(self.msg('f_busy_t'), self.msg('rst_print_b'), yes=False)
                self.confirm_back = 'console'
                return False
            # (2026-12-14) a restart under an MCU flash talks to a board that is being written
            if self.mcu_flash_refused():
                self.confirm_back = 'console'
                return False
            return True

        if not idle():
            return
        method, name = ('printer.firmware_restart', 'FIRMWARE_RESTART') if firmware else ('printer.restart', 'RESTART')

        async def restart():
            self.panel.goto('console')
            self.console_add(self.msg('rst_sent', name))
            log.info('console: %s', name)
            try:
                await self.mr.call(method)
            except Exception as e:
                self.console_add('!! %s: %s' % (name, e))

        self.confirm(self.msg('frst_t' if firmware else 'rst_t'), self.msg('frst_b' if firmware else 'rst_b'),
                     action=restart, worm='think', guard=idle)
        self.confirm_back = 'console'

    def console_history(self):
        if not self.history:
            return
        self.hist_pos = (self.hist_pos - 1) % len(self.history)
        self.panel.set('console.t_cmd.txt', self.history[self.hist_pos])

    async def console_send(self, command):
        command = command.strip()
        if not command:
            return
        if not self.history or self.history[-1] != command:
            self.history = (self.history + [command])[-30:]
        self.hist_pos = len(self.history)
        self.panel.set('console.t_cmd.txt', '')
        self.console_add('$ ' + command)
        log.info('console: %s', command)
        try:
            await self.mr.call('printer.gcode.script', {'script': command}, timeout=3600)
        except Exception as e:
            msg = '!! %s' % (getattr(e, 'message', None) or e)
            if not self.console or self.console[-1] != msg:
                self.console_add(msg)
