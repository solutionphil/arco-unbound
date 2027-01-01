# Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.
"""Host side of our own panel firmware.

The panel navigates by itself and tells the host what happened with event strings ("@page:action args",
0x40 frames, see tjc.py) and with a page frame (0x66, `sendme` at the end of every page's preinit). The host
answers by writing components (Panel keeps the desired state and flushes page-local values on page entry)
and, for host-driven flows, by switching pages.

Events (fixed in the panel firmware's editor project):
  @lang:<de|en|zh_hans|zh_hant|fr|es>  @setup:start / @setup:done
  @country:<item "Name (XX)">          -> Wi-Fi regulatory domain, time zone list for cb_tz
  @tz:<zone>                           -> system time zone
  @wifi:list|scan|prev|next|scroll     @wifi:row <n>     @wifi:connect <password>
  @system:info|usb|update|factory_reset   usb: an update package on the stick (update.py: list with tick
                                       marks, installed one after the other), else one .tft for the display
  @confirm:yes|no                      answers to a confirm page the host opened (boot.va_act=2)
  @nav:back|home|light                 @dialog:estop     @settings:dim|sleep <s>     @home:<tile>
  @theme:<n>                           theme picked (the panel already switched its pictures)
  @console:open|hist|send <command>    G-code console like Mainsail's (printer.gcode.script)
  @console:restart|fwrestart           Klipper / firmware restart (confirm, refused while printing)
  @settings:click|signals              key click / signal tones for errors and notices on the panel buzzer
                                       (`beep <ms>`), host settings; no tone at the end of a print
  @saver:wake                          the screensaver was tapped away (the panel restored page and brightness)
  @maint:open|interval <n>|toggle <n>|done <n>   maintenance counters (maint.py)
  @files:open|sort <date|name|size>|row <n>|check <n>|prev|next|scroll|all|delete|delall|print   file browser
                                       (filebrowser.py; the Home tile Print opens the page)
  @ams:open|load <n>|unload <n>|unall|refresh|refill   AMS page (arco_ams: P1 T<n>, P1 B<n>, P2 A2,
                                       ARCO_AMS_REFILL; Home -> Filament)
  @move:... @temps:... @calib:... @fil:... @system:privacy   pages of 2026-11-09, see ownpages.py

Klipper trouble: when Klipper shuts down (MCU timeout, the panel's emergency stop ...) or comes back from a restart
in the error state (printer.cfg), the host opens the confirm page once per message with the worker worm, Klipper's
message and a restart (FIRMWARE_RESTART after a shutdown, RESTART after a config error); it goes away by itself
when Klipper is ready again.

Screensaver: with `sendxy=1` every touch sends a 0x67/0x68 frame, so the host knows when the panel was last
used. After the "screensaver after" time on a quiet page the host opens `saver` (clock, print progress, the
worm reading - asleep on its book at night) at low brightness and moves its parts every minute; when not
printing it switches the backlight off 10 minutes later. A pause, an error or the end of a print wakes it.

Host texts (confirm page, list markers) are in the panel's language (`@lang`), four tables below; the
Chinese ones need a native speaker's look before release, like the panel's own texts.
"""
import asyncio
import collections
import logging
import os
import time

from . import countries, filebrowser, maint, mdns, moonraker, own_hmi, textfit, tftflash, views
from . import ownams, ownboot, ownfiles, ownfirmware, ownklipper, ownmaint, ownsaver, ownsound, ownsystem, ownwifi
from . import ownbig, ownlist, ownlook, ownmachine, ownmcu, ownpages, ownpaint, ownprint, ownviews, ownwebui, update
from . import light as lightmod
from . import settings as settings_mod
from . import texts as textsmod
from . import wifi as wifimod
from .ownams import AMS_FIELDS
from .ownboot import BOOT_BAR
from .ownklipper import STATUS_PAGES
from .ownsaver import SAVER_KINDS
from .ownwifi import OwnWifi
from .panel import Tracked

log = logging.getLogger('arcoscreen.ownpanel')

LANGS = countries.LANGS
SETTINGS_FILE = os.path.expanduser('~/.config/arcoscreen/ownpanel.json')
GCODES = os.path.expanduser('~/printer_data/gcodes')
TEXTS_FILE = os.path.expanduser('~/printer_data/config/arcoscreen_texts.cfg')   # own display texts (texts.py)
TEXTS_TRIGGER = 'arcoscreen-texts '      # RESPOND PREFIX of the UNBOUND_SCREEN_TEXTS_* macros (arcoscreen-texts.cfg)
PICS = own_hmi.PICTURES
ICON = dict(PICS['icons'], eye=PICS['eye']['eye'], eye_off=PICS['eye']['eye_off'])
BLOCK = PICS['block']               # pictures per theme: theme t uses id + t*BLOCK
THEMES = PICS['themes']
DIM_MIN = 20                        # lowest user brightness: at 0 the screen is black and cannot be found again
SCREEN_OFF_MODES = ('idle', 'never', 'always')     # settings 'screen_off': backlight off after 'off_after' s
# the standby button cycles through these (mode, seconds on the screensaver before the backlight goes off);
# idle = not while printing (2026-11-10: the time must be selectable)
SCREEN_OFF_CHOICES = (('never', 0), ('idle', 300), ('idle', 600), ('idle', 1800), ('idle', 3600), ('always', 600))

# Questions to the panel (`get`). Its answers (0x70 text, 0x71 number) carry nothing of the question they answer,
# and with bkcmd=0 a question it cannot answer gets no frame at all. Each answer used to go to the oldest waiting
# question: one lost answer and from then on every question got the answer of the one before it, until the service
# restarted. So only one question is on the line at a time (OwnScreen.get); the next goes out once it was answered
# or given up, and after one was given up the answers of ASK_QUIET seconds are dropped.
ASK_TIMEOUT = 1.5          # s a question waits for its answer once it was written
ASK_QUIET = 0.5            # s after a question ended without its answer: answers dropped, the next question waits
ASK_WRITE_GRACE = 5.0      # s more a question may wait behind other commands before it counts as unanswered


def answer_kind(expr):
    """the frame kind that answers `get expr`: 'string' for a .txt, 'number' for a .val / .pic / dp, None: either"""
    if expr.endswith('.txt'):
        return 'string'
    if expr.endswith(('.val', '.pic')) or expr == 'dp':
        return 'number'
    return None


class PanelAsk(object):
    """one `get` to the panel: callback(value) with its answer, none() (if given) when it ends without one"""
    __slots__ = ('expr', 'callback', 'none', 'kind', 'timeout', 'cmd', 'sent')

    def __init__(self, expr, callback, timeout, none):
        self.expr, self.callback, self.none, self.timeout = expr, callback, none, timeout
        self.kind = answer_kind(expr)
        self.cmd = None            # the queued command (Tracked) once it went to the writer
        self.sent = False          # written to the UART: from now on an answer can be its own


# Host-written labels and titles in the font of the labels drawn into the pictures (Barlow SemiBold: 8 = 22 px,
# 14 = 24 px, 16 = 19 px), where that font holds the text; else cjk24 (4), which holds Chinese too. The System
# values in Barlow 28 (1) like the editor gave the first four (audit 2026-11-12: Pause, Drucken, Speichern, the
# view titles came out thin next to the bold labels; the printer name stood smaller than the other values).
LABEL_22, TITLE_24, LABEL_19 = (8, 11, 4), (14, 12, 4), (16, 17, 4)     # Latin bold, Chinese bold, cjk24
# Home Print tile: the label sits under 5 blank lines of its own font 8 (26 px, top-aligned), its line at 130..156
# px. Font 8 has no Chinese; in font 11 (23 px) 5 lines put it at 115..138 (15 px higher), 6 lines at 138..161:
# centre 6.5 px lower, the closest whole line in a bold font, well inside the 206 px tile (2026-11-26). None = the
# tile's own font, so Latin labels and the percentage go out exactly as before, without a font command.
PRINT_TILE = (None, (11, ' \r' * 6), 4)
AUTO_FONTS = dict(
    [(('home', 'b_print'), PRINT_TILE),
     (('printing', 'b_pause'), LABEL_22), (('view', 'b_va'), LABEL_22), (('view', 'b_vb'), LABEL_22),
     (('view', 't_vtitle'), TITLE_24), (('list', 't_ltitle'), TITLE_24), (('confirm', 't_title'), TITLE_24),
     (('files', 'b_loc'), LABEL_22), (('files', 'b_usb'), LABEL_22), (('calib', 'b_acut'), LABEL_22),
     (('calib', 'b_apurge'), LABEL_22), (('calib', 'b_ast'), LABEL_22), (('tune', 'b_zst'), LABEL_22),
     (('console', 'b_krst'), LABEL_22), (('console', 'b_frst'), LABEL_22), (('mcuhelp', 't_title'), TITLE_24),
     (('mcuhelp', 'b_no'), TITLE_24), (('mcuhelp', 'b_yes'), TITLE_24),
     (('confirm', 'b_no'), TITLE_24), (('confirm', 'b_yes'), TITLE_24),    # font 14 holds no Chinese (2026-11-26)
     (('job', 'b_jstart'), TITLE_24), (('wifi', 'b_scan'), LABEL_22),      # as their page sets them
     (('filament', 'b_fext'), TITLE_24), (('ams', 'b_fil'), LABEL_22)] +
    [(('job', 'b_m%d' % i), LABEL_22) for i in range(1, 5)] +
    [(('system', 't_v%d' % i), (1, 4)) for i in range(1, 6)] +
    [(('calib', 'b_' + t), LABEL_19) for t in ('mesh', 'shaper', 'screws', 'ztilt')])


CLICK_MS = 20                       # key click (variant B of the 2026-11-09 test); settings 'click_ms' overrides
ACT_HOST = 2                        # boot.va_act: 1 = panel's own factory-reset confirm, 2 = host confirm
FONT_BIG, FONT_SMALL = 15, 14       # lat_b32 / lat_b24 (Latin, digits, °): host-drawn choice buttons
YES_NOTE = 1.0                      # s: an action still running this long after its "Yes" gets "One moment" (yes_note)
CONFIRM_LEFT = 1.0                  # s: the confirm page left without an answer this long -> its question is over
CHOICE_REDRAW = 0.4                 # s: the choice buttons are drawn again after the page change
PROG_CLOSE = 1.5                    # s "Done." stays up before the progress page closes by itself (2026-11-16)

MSG = {   # key: (de, en, zh_hans, zh_hant, fr, es)
    'usb_none_t': ('Kein Update gefunden', 'No update found', '未找到更新', '未找到更新',
                   'Aucune mise à jour', 'Sin actualización'),
    'usb_none_b': ('Auf dem USB-Stick liegt keine .tft-Datei.', 'There is no .tft file on the USB stick.',
                   'U 盘上没有 .tft 文件。', 'USB 隨身碟上沒有 .tft 檔案。',
                   'La clé USB ne contient aucun fichier .tft.',
                   'No hay ningún archivo .tft en la memoria USB.'),
    # System -> USB found nothing (ownsystem.usb_update, 2026-12-14): the cause decides the advice. "No .tft" was said
    # also when no stick was mounted at all, or when the update zip lay on the stick still packed
    'usb_nostick_t': ('Kein USB-Stick erkannt', 'No USB stick recognised', '未识别到 U 盘', '未識別到隨身碟',
                      'Aucune clé USB reconnue', 'Memoria USB no detectada'),
    'usb_nostick_b': ('Einen FAT32-Stick verwenden, einstecken und ein paar Sekunden warten, dann noch einmal USB '
                      'tippen.',
                      'Use a FAT32 stick, plug it in and wait a few seconds, then tap USB again.',
                      '请使用 FAT32 格式的 U 盘，插入后等待几秒，然后再点一次 USB。',
                      '請使用 FAT32 格式的隨身碟，插入後等待幾秒，然後再點一次 USB。',
                      'Utiliser une clé FAT32, la brancher et attendre quelques secondes, puis toucher à nouveau '
                      'USB.',
                      'Usa una memoria FAT32, conéctala y espera unos segundos; luego vuelve a tocar USB.'),
    'usb_empty_t': ('Kein Update auf dem Stick', 'No update on the stick', 'U 盘上没有更新', '隨身碟上沒有更新',
                    'Aucune mise à jour sur la clé', 'Sin actualización en la memoria'),
    'usb_empty_b': ('Das Zip so entpacken, dass der Ordner UNBOUND-UPDATE ganz oben auf dem Stick liegt.',
                    'Unpack the zip so that the folder UNBOUND-UPDATE is at the top of the stick.',
                    '请解压 zip 文件，使 UNBOUND-UPDATE 文件夹位于 U 盘的最上层。',
                    '請解壓縮 zip 檔案，使 UNBOUND-UPDATE 資料夾位於隨身碟的最上層。',
                    'Décompresser le zip pour que le dossier UNBOUND-UPDATE soit à la racine de la clé.',
                    'Descomprime el zip de modo que la carpeta UNBOUND-UPDATE quede en la raíz de la memoria.'),
    'usb_packed_t': ('Update noch gepackt', 'Update still packed', '更新仍是压缩包', '更新仍是壓縮檔',
                     'Mise à jour encore compressée', 'Actualización aún comprimida'),
    'usb_packed_b': ('%s\rAuf einem Computer entpacken und den Ordner UNBOUND-UPDATE auf den Stick kopieren.',
                     '%s\rUnpack it on a computer and copy the folder UNBOUND-UPDATE to the stick.',
                     '%s\r请在电脑上解压，然后将 UNBOUND-UPDATE 文件夹复制到 U 盘。',
                     '%s\r請在電腦上解壓縮，然後將 UNBOUND-UPDATE 資料夾複製到隨身碟。',
                     '%s\rLe décompresser sur un ordinateur et copier le dossier UNBOUND-UPDATE sur la clé.',
                     '%s\rDescomprímelo en un ordenador y copia la carpeta UNBOUND-UPDATE a la memoria.'),
    # what System -> USB opened lies in a gcodes/USB* folder that is no mount point (2026-12-14): a package once
    # copied over the network stays there and may be older than the owner thinks. %s: the folder
    'usb_local': ('In %s auf dem Drucker selbst, nicht auf einem USB-Stick.',
                  'In %s on the printer itself, not on a USB stick.',
                  '位于打印机本身的 %s 中，不在 U 盘上。', '位於印表機本身的 %s 中，不在隨身碟上。',
                  "Dans %s sur l'imprimante même, pas sur une clé USB.",
                  'En %s en la propia impresora, no en una memoria USB.'),
    # (2026-12-14, audit 5 D1) a stick without an update says so first; what a folder on the printer holds comes
    # second, under the stick's own notice, with a button that opens it. %s: the folder
    'usb_alt': ('In %s auf dem Drucker selbst liegt ein Update: »Öffnen« zeigt es.',
                'There is an update in %s on the printer itself: "Open" shows it.',
                '打印机本身的 %s 中有一个更新：点按“打开”查看。', '印表機本身的 %s 中有一個更新：點按「開啟」查看。',
                "Une mise à jour se trouve dans %s sur l'imprimante même : « Ouvrir » l'affiche.",
                'Hay una actualización en %s en la propia impresora: «Abrir» la muestra.'),
    'usb_alt_yes': ('Öffnen', 'Open', '打开', '開啟', 'Ouvrir', 'Abrir'),
    # (2026-12-14, audit 5 D8) the stick is read in a worker thread: slow, unreadable, or not answering at all
    'usb_search_t': ('Stick wird gelesen …', 'Reading the stick …', '正在读取 U 盘 …', '正在讀取隨身碟 …',
                     'Lecture de la clé …', 'Leyendo la memoria …'),
    'usb_search_b': ('Einen Moment bitte – ein großer oder langsamer Stick braucht etwas länger.',
                     'One moment please – a large or slow stick takes a little longer.',
                     '请稍候——容量大或速度慢的 U 盘需要更长时间。', '請稍候——容量大或速度慢的隨身碟需要更長時間。',
                     'Un instant – une clé grande ou lente demande un peu plus de temps.',
                     'Un momento: una memoria grande o lenta tarda un poco más.'),
    'usb_unread_t': ('Stick nicht lesbar', 'Stick not readable', '无法读取 U 盘', '無法讀取隨身碟',
                     'Clé illisible', 'Memoria ilegible'),
    'usb_hang_t': ('Stick antwortet nicht', 'The stick does not answer', 'U 盘无响应', '隨身碟無回應',
                   'La clé ne répond pas', 'La memoria no responde'),
    'usb_unread_b': ('Den Stick abziehen, wieder einstecken und noch einmal USB tippen. Hilft das nicht: den Stick '
                     'an einem Computer prüfen.',
                     'Unplug the stick, plug it in again and tap USB once more. If that does not help: check the '
                     'stick on a computer.',
                     '请拔出 U 盘，重新插入，然后再点一次 USB。如果仍然不行：请在电脑上检查 U 盘。',
                     '請拔出隨身碟，重新插入，然後再點一次 USB。如果仍然不行：請在電腦上檢查隨身碟。',
                     'Débrancher la clé, la rebrancher et toucher à nouveau USB. Sinon : vérifier la clé sur un '
                     'ordinateur.',
                     'Desconecta la memoria, vuelve a conectarla y toca USB otra vez. Si no ayuda: revisa la memoria '
                     'en un ordenador.'),
    'usb_bad_t': ('Datei unbrauchbar', 'File not usable', '文件无法使用', '檔案無法使用',
                  'Fichier inutilisable', 'Archivo no válido'),
    'usb_found_t': ('Display aktualisieren?', 'Update the display?', '更新屏幕？', '更新螢幕？',
                    "Mettre à jour l'écran ?", '¿Actualizar pantalla?'),
    'usb_found_b': ('%s\r%.1f MB\rDas Display startet danach neu.\rWährend des Updates nicht ausschalten.',
                    '%s\r%.1f MB\rThe display restarts afterwards.\rDo not switch off during the update.',
                    '%s\r%.1f MB\r更新后屏幕将重启。\r更新期间请勿关机。', '%s\r%.1f MB\r更新後螢幕將重新啟動。\r更新期間請勿關機。',
                    "%s\r%.1f Mo\rL'écran redémarre ensuite.\rNe pas éteindre pendant la mise à jour.",
                    '%s\r%.1f MB\rLa pantalla se reinicia después.\rNo apagar durante la actualización.'),
    'flash_t': ('Display wird aktualisiert', 'Updating the display', '正在更新屏幕', '正在更新螢幕',
                "Mise à jour de l'écran", 'Actualizando pantalla'),
    'flash_b': ('Bitte warten, nicht ausschalten.', 'Please wait, do not switch off.', '请稍候，请勿关机。',
                '請稍候，請勿關機。', 'Veuillez patienter, ne pas éteindre.', 'Espera, no apagues el equipo.'),
    'hmi_upd_t': ('Display-Update verfügbar', 'Display update available', '屏幕更新可用', '螢幕更新可用',
                  "Mise à jour de l'écran disponible", 'Actualización de pantalla disponible'),
    'hmi_upd_b': ('Version %s → %s. Jetzt installieren? Dauert etwa 10 Minuten, nicht ausschalten.',
                  'Version %s → %s. Install now? Takes about 10 minutes, do not switch off.',
                  '版本 %s → %s。现在安装？大约需要 10 分钟，请勿关机。', '版本 %s → %s。現在安裝？大約需要 10 分鐘，請勿關機。',
                  'Version %s → %s. Installer maintenant ? Environ 10 minutes, ne pas éteindre.',
                  'Versión %s → %s. ¿Instalar ahora? Unos 10 minutos, no apagar.'),
    'flash_fail_t': ('Display-Update fehlgeschlagen', 'Display update failed', '屏幕更新失败', '螢幕更新失敗',
                     'Échec de la MàJ écran', 'Error al actualizar pantalla'),
    'busy_t': ('Gerade nicht möglich', 'Not possible right now', '当前无法执行', '目前無法執行',
               "Impossible pour l'instant", 'No es posible ahora'),
    'busy_b': ('Der Drucker druckt gerade.', 'The printer is printing.', '打印机正在打印。', '印表機正在列印。',
               'Une impression est en cours.', 'La impresora está imprimiendo.'),
    # the same refusals while the print is PAUSED (2026-11-27): "is printing" was wrong and said nothing about
    # the way on; msg() picks it for busy_b / busy_print_b (PAUSED_WORDING)
    'busy_paused_b': ('Ein Druck ist pausiert. Erst fortsetzen oder abbrechen.',
                      'A print is paused. Resume or cancel it first.', '打印已暂停。请先恢复或取消打印。',
                      '列印已暫停。請先恢復或取消列印。',
                      "Une impression est en pause. La reprendre ou l'annuler d'abord.",
                      'Hay una impresión en pausa. Reanúdala o cancélala primero.'),
    # the same refusals while an MCU flash runs (ownmcu.mcu_flash_refused, 2026-12-14): a reboot or an update in the
    # middle of a write can leave a board without firmware
    'busy_mcu_b': ('Gerade wird Firmware geflasht. Bitte nicht ausschalten.',
                   'A firmware flash is running. Do not switch off.',
                   '正在刷写固件。请勿关机。', '正在燒錄韌體。請勿關機。',
                   "Un flash du firmware est en cours. Ne pas éteindre.",
                   'Se está flasheando el firmware. No apagues el equipo.'),
    'upd_none_t': ('Alles aktuell', 'Everything is up to date', '已是最新版本', '已是最新版本',
                   'Tout est à jour', 'Todo está actualizado'),
    'upd_none_b': ('Für keine Komponente gibt es ein Update.', 'No component has an update.', '所有组件均无可用更新。',
                   '所有元件均無可用更新。', 'Aucune mise à jour disponible.', 'Ningún componente tiene actualizaciones.'),
    'upd_list_t': ('%d Updates verfügbar', '%d updates available', '有 %d 个可用更新', '有 %d 個可用更新',
                   '%d MàJ disponibles', '%d actualizaciones'),
    'upd_run_t': ('Update läuft', 'Updating', '正在更新', '正在更新', 'Mise à jour', 'Actualizando'),
    # while it runs: which one of how many, the whole run in percent, and the warning (2026-11-12)
    'upd_step': ('Update %d von %d: %s', 'Update %d of %d: %s', '更新 %d / %d：%s', '更新 %d / %d：%s',
                 'Mise à jour %d sur %d : %s', 'Actualización %d de %d: %s'),
    'upd_wait': ('Bitte warten, bis alles fertig ist –\rnicht ausschalten.',
                 'Please wait until everything is done –\rdo not switch off.',
                 '请等待全部更新完成，\r请勿关机。', '請等待全部更新完成，\r請勿關機。',
                 "Patientez jusqu'à la fin –\rne pas éteindre.",
                 'Espera hasta que todo termine;\rno apagues el equipo.'),
    'upd_done_t': ('Update abgeschlossen', 'Update finished', '更新完成', '更新完成', 'MàJ terminée', 'Actualizado'),
    'upd_done_b': ('Klipper und Moonraker starten bei Bedarf neu.', 'Klipper and Moonraker restart if needed.',
                   'Klipper 和 Moonraker 将在需要时重启。', 'Klipper 和 Moonraker 將在需要時重新啟動。',
                   'Klipper et Moonraker redémarrent si besoin.',
                   'Klipper y Moonraker se reinician si es necesario.'),
    'upd_fail_t': ('Update fehlgeschlagen', 'Update failed', '更新失败', '更新失敗',
                   'Échec de la MàJ', 'Error al actualizar'),
    'wifi_conn_t': ('Verbinde …', 'Connecting …', '正在连接…', '正在連線…', 'Connexion …', 'Conectando …'),
    # the same network failed twice: the handshake is tried the other way (2027-01-01)
    'wifi_conn2_b': ('Ein zweiter Weg wird versucht. Das dauert bis zu zwei Minuten.',
                     'Trying a second way. This takes up to two minutes.',
                     '正在尝试另一种方式，最多需要两分钟。', '正在嘗試另一種方式，最多需要兩分鐘。',
                     "Essai d'une autre méthode. Cela prend jusqu'à deux minutes.",
                     'Probando otra forma. Tarda hasta dos minutos.'),
    'wifi_ok_t': ('Verbunden','Connected', '已连接', '已連線', 'Connecté', 'Conectado'),
    'wifi_fail_t': ('Verbindung fehlgeschlagen', 'Connection failed', '连接失败', '連線失敗',
                    'Échec de connexion', 'Error de conexión'),
    'wifi_fail_b': ('Passwort prüfen und erneut versuchen.', 'Check the password and try again.',
                    '请检查密码后重试。', '請檢查密碼後重試。',
                    'Vérifier le mot de passe et réessayer.',
                    'Revisar la contraseña y volver a intentarlo.'),
    # joined the network, but the router gave no address (2027-01-01)
    'wifi_noip_t': ('Keine Adresse vom Router', 'No address from the router', '路由器未分配地址', '路由器未分配位址',
                    'Aucune adresse du routeur', 'El router no da dirección'),
    'wifi_noip_b': ('Angemeldet bei %s, aber ohne Adresse.\rDrucker aus- und einschalten. Hilft das nicht: im Router '
                    'WPA2 (CCMP) einstellen.',
                    'Joined %s, but without an address.\rSwitch the printer off and on. If that does not help, set the '
                    'router to WPA2 (CCMP).',
                    '已加入 %s，但没有地址。\r请关闭打印机再开机。若仍无效，请将路由器设为 WPA2 (CCMP)。',
                    '已加入 %s，但沒有位址。\r請關閉印表機再開機。若仍無效，請將路由器設為 WPA2 (CCMP)。',
                    "Connecté à %s, mais sans adresse.\rÉteindre et rallumer l'imprimante. Sinon, régler le routeur sur "
                    'WPA2 (CCMP).',
                    'Unido a %s, pero sin dirección.\rApaga y enciende la impresora. Si no ayuda, pon el router en '
                    'WPA2 (CCMP).'),
    'con_krst': ('Klipper neu starten', 'Restart Klipper', '重启 Klipper', '重新啟動 Klipper',
                 'Redémarrer Klipper', 'Reiniciar Klipper'),
    'con_frst': ('Firmware neu starten', 'Restart firmware', '重启固件', '重新啟動韌體',
                 'Redémarrer firmware', 'Reiniciar firmware'),
    'rst_t': ('Klipper neu starten?', 'Restart Klipper?', '重启 Klipper？', '重新啟動 Klipper？',
              'Redémarrer Klipper ?', '¿Reiniciar Klipper?'),
    'rst_b': ('Klipper liest printer.cfg neu ein (etwa 10 s).\rDas Display bleibt verbunden.',
              'Klipper reads printer.cfg again (about 10 s).\rThe display stays connected.',
              'Klipper 重新读取 printer.cfg（约 10 秒）。\r屏幕保持连接。',
              'Klipper 重新讀取 printer.cfg（約 10 秒）。\r螢幕保持連線。',
              "Klipper relit printer.cfg (environ 10 s).\rL'écran reste connecté.",
              'Klipper vuelve a leer printer.cfg (unos 10 s).\rLa pantalla sigue conectada.'),
    'frst_t': ('Firmware neu starten?', 'Restart the firmware?', '重启固件？', '重新啟動韌體？',
               'Redémarrer le firmware ?', '¿Reiniciar firmware?'),
    'frst_b': ('Klipper und die Druckerplatinen starten neu (etwa 20 s).\rHeizungen und Motoren gehen aus.',
               'Klipper and the printer boards restart (about 20 s).\rHeaters and motors switch off.',
               'Klipper 和打印机主板将重启（约 20 秒）。\r加热器和电机将关闭。',
               'Klipper 和印表機主板將重新啟動（約 20 秒）。\r加熱器和馬達將關閉。',
               'Klipper et les cartes redémarrent (environ 20 s).\rChauffages et moteurs se coupent.',
               'Klipper y las placas se reinician (unos 20 s).\rCalentadores y motores se apagan.'),
    'rst_print_b': ('Neustarts gehen erst nach dem Druck.', 'Restarts are only possible after the print.',
                    '打印结束后才能重启。', '列印結束後才能重新啟動。',
                    "Redémarrage possible après l'impression.",
                    'Los reinicios esperan a que termine la impresión.'),
    'rst_sent': ('// Neustart angefordert: %s', '// restart requested: %s', '// 已请求重启：%s', '// 已要求重新啟動：%s',
                 '// redémarrage demandé : %s', '// reinicio solicitado: %s'),
    'k_shut_t': ('Klipper gestoppt', 'Klipper stopped', 'Klipper 已停止', 'Klipper 已停止',
                 'Klipper arrêté', 'Klipper detenido'),
    'k_shut_q': ('Firmware jetzt neu starten?', 'Restart the firmware now?', '现在重启固件？', '現在重新啟動韌體？',
                 'Redémarrer le firmware ?', '¿Reiniciar firmware ahora?'),
    'k_err_t': ('Klipper-Fehler', 'Klipper error', 'Klipper 错误', 'Klipper 錯誤', 'Erreur Klipper', 'Error de Klipper'),
    'k_err_q': ('printer.cfg prüfen, dann Klipper neu starten?', 'Check printer.cfg, then restart Klipper?',
                '请检查 printer.cfg，然后重启 Klipper？', '請檢查 printer.cfg，然後重新啟動 Klipper？',
                'Vérifier printer.cfg, puis redémarrer Klipper ?',
                '¿Revisar printer.cfg y reiniciar Klipper?'),
    'kb_start': ('Klipper startet …', 'Klipper starting …', 'Klipper 正在启动 …', 'Klipper 正在啟動 …',
                 'Klipper démarre …', 'Klipper iniciando …'),
    'kb_off': ('Moonraker getrennt', 'Moonraker offline', 'Moonraker 已断开', 'Moonraker 已斷線',
               'Moonraker déconnecté', 'Moonraker desconectado'),
    'k_rst_t': ('Neustart läuft …', 'Restarting …', '正在重启 …', '正在重新啟動 …', 'Redémarrage …', 'Reiniciando …'),
    'k_rst_b': ('Das Display meldet sich, sobald Klipper bereit ist.', 'The display comes back when Klipper is ready.',
                'Klipper 就绪后屏幕将恢复。', 'Klipper 就緒後螢幕將恢復。',
                "L'écran revient dès que Klipper est prêt.",
                'La pantalla vuelve cuando Klipper esté listo.'),
    's_click': ('Tastenton', 'Key click', '按键音', '按鍵音', 'Bip touches', 'Clic teclas'),
    's_lock': ('Beim Druck sperren', 'Lock while printing', '打印时锁定', '列印時鎖定',
               'Verrou en impression', 'Bloquear al imprimir'),
    'priv_bar': ('Privatmodus aktiv', 'Privacy mode on', '隐私模式已开启', '隱私模式已開啟', 'Mode privé actif',
                 'Modo privado activo'),
    'w_chip': ('Verbunden mit %s (%s)', 'Connected to %s (%s)', '已连接 %s（%s）', '已連線 %s（%s）', 'Connecté à %s (%s)',
               'Conectado a %s (%s)'),
    'nm_t': ('Wie heißt dein Drucker?', 'Name your printer', '为打印机命名', '為印表機命名', "Nom de l'imprimante",
             'Nombre de la impresora'),
    'nm_b': ('Unter diesem Namen erscheint er in Mainsail.\rÄndern geht später unter System.',
             'Mainsail shows the printer by this name.\rYou can change it later under System.',
             'Mainsail 将以此名称显示打印机。\r之后可在“系统”中修改。', 'Mainsail 將以此名稱顯示印表機。\r之後可在「系統」中修改。',
             "Mainsail affiche l'imprimante sous ce nom.\rModifiable plus tard dans Système.",
             'Mainsail muestra la impresora con este nombre.\rSe puede cambiar luego en Sistema.'),
    'nm_yes': ('Name eingeben', 'Enter name', '输入名称', '輸入名稱', 'Saisir le nom', 'Escribir nombre'),
    'fin_t': ('Alles bereit!', 'All set!', '一切就绪！', '一切就緒！', 'Tout est prêt !', '¡Todo listo!'),
    'fin_b': ('Vor dem ersten Druck, in dieser Reihenfolge:\rRahmen mit den Blöcken, Bettschrauben, Z ausrichten, '
              'Input Shaper. Das Handbuch zeigt wie.\rViel Spaß beim Drucken!',
              'Before the first print, in this order:\rframe with the blocks, bed screws, Level Z, input shaper. '
              'The manual shows how.\rHave fun printing!',
              '首次打印前，请按此顺序：\r用校准块调整机架、热床螺丝、Z 轴调平、输入整形。手册中有说明。\r祝打印愉快！',
              '首次列印前，請按此順序：\r用校準塊調整機架、熱床螺絲、Z 軸調平、輸入整形。手冊中有說明。\r祝列印愉快！',
              "Avant la première impression, dans cet ordre :\rcadre avec les cales, vis du plateau, Align. Z, input "
              "shaper. Le manuel montre comment.\rBonne impression !",
              'Antes de la primera impresión, en este orden:\rmarco con los bloques, tornillos de la cama, Nivelar Z, '
              'input shaper. El manual lo explica.\r¡Disfruta imprimiendo!'),
    'fin_cal': ('Kalibrieren', 'Calibrate', '校准', '校正', 'Calibrer', 'Calibrar'),
    'fin_later': ('Später', 'Later', '稍后', '稍後', 'Plus tard', 'Más tarde'),
    'sv_pick': ('Motiv: %s', 'Saver: %s', '屏保：%s', '螢幕保護：%s', 'Écran : %s', 'Salvapantallas: %s'),
    'sv_worm': ('Bücherwurm', 'Bookworm', '书虫', '書蟲', 'Ver lecteur', 'Gusano lector'),
    'sv_clock': ('Uhr', 'Clock', '时钟', '時鐘', 'Horloge', 'Reloj'),
    'sv_logo': ('UNBOUND', 'UNBOUND', 'UNBOUND', 'UNBOUND', 'UNBOUND', 'UNBOUND'),
    'sv_bounce': ('Springender Wurm', 'Bouncing worm', '弹跳书虫', '彈跳書蟲', 'Ver rebondissant', 'Gusano saltarín'),
    'nm_later': ('Später', 'Later', '稍后', '稍後', 'Plus tard', 'Más tarde'),
    'w_chip_noip': ('Ohne Adresse: %s', 'No address: %s', '无地址：%s', '無位址：%s', 'Sans adresse : %s',
                    'Sin dirección: %s'),
    'w_chip_off': ('Nicht verbunden', 'Not connected', '未连接', '未連線', 'Non connecté', 'Sin conexión'),
    's_sig': ('Signale', 'Signals', '提示音', '提示音', 'Signaux', 'Señales'),
    'con_hint': ('G-Code-Befehl eingeben, z. B. G28 oder HELP', 'Enter a G-code command, e.g. G28 or HELP',
                 '输入 G 代码命令，例如 G28 或 HELP', '輸入 G-code 指令，例如 G28 或 HELP',
                 'Saisir une commande G-code, p. ex. G28 ou HELP',
                 'Escribir comando G-code, p. ej. G28 o HELP'),
    'lock_hint': ('Zum Entsperren 2 s halten', 'Hold 2 s to unlock', '按住 2 秒解锁', '按住 2 秒解鎖',
                  'Maintenir 2 s pour déverrouiller', 'Mantener 2 s para desbloquear'),
    'lock_release': ('Loslassen', 'Release', '松开', '鬆開', 'Relâcher', 'Soltar'),
    # two lines: progress, then the time left (2026-11-09; saver t_info is 72 high)
    'saver_print': ('Druck %d %%\rnoch %s', 'Printing %d %%\r%s left', '打印中 %d %%\r剩余 %s',
                    '列印中 %d %%\r剩餘 %s', 'Impression %d %%\rreste %s', 'Imprimiendo %d %%\rfaltan %s'),
    'w_scan': ('Neu suchen', 'Rescan', '重新扫描', '重新掃描', 'Scanner', 'Buscar'),      # the page's own word
    'w_scanning': ('Sucht …', 'Scanning …', '扫描...', '掃描...', 'Recherche …', 'Buscando …'),
    'cf_wait': ('Einen Moment …', 'One moment …', '请稍候 …', '請稍候 …', 'Un instant …', 'Un momento …'),
    'cf_yes': ('Bestätigen', 'Confirm', '确认', '確認',
               'Valider', 'Aceptar'),             # the confirm page's own button words
    'cf_no': ('Abbrechen', 'Cancel', '取消', '取消', 'Annuler', 'Cancelar'),
    'saver_paused': ('Druck pausiert · %d %%', 'Print paused · %d %%', '打印已暂停 · %d %%', '列印已暫停 · %d %%',
                     'Impression en pause · %d %%', 'Impresión en pausa · %d %%'),
    'm_rails_clean': ('Linearschienen reinigen', 'Clean linear rails', '清洁直线导轨', '清潔線性滑軌',
                      'Nettoyer les rails', 'Limpiar guías lineales'),
    'm_rails_lube': ('Linearschienen schmieren', 'Lubricate linear rails', '润滑直线导轨', '潤滑線性滑軌',
                     'Lubrifier les rails', 'Lubricar guías lineales'),
    'm_belts': ('Riemenspannung prüfen', 'Check belt tension', '检查皮带张力', '檢查皮帶張力',
                'Vérifier les courroies', 'Revisar correas'),
    'm_off': ('ausgeschaltet', 'switched off', '已关闭', '已關閉', 'désactivé', 'desactivado'),
    'm_left': ('noch %d h', '%d h left', '剩余 %d 小时', '剩餘 %d 小時', 'reste %d h', 'faltan %d h'),
    'm_left_days': ('noch %d h · max. %d Tage', '%d h left · max. %d days', '剩余 %d 小时 · 最多 %d 天',
                    '剩餘 %d 小時 · 最多 %d 天', 'reste %d h · max. %d jours', 'faltan %d h · máx. %d días'),
    'f_loc': ('Lokal', 'Local', '本地', '本機', 'Local', 'Local'),
    'f_nousb_t': ('Kein USB-Stick', 'No USB stick', '没有 U 盘', '沒有 USB 隨身碟', 'Pas de clé USB',
                  'Sin memoria USB'),
    'f_nousb_b': ('Steck einen Stick mit Druckdateien ein,\rdann noch einmal USB tippen.',
                  'Plug in a stick with print files,\rthen tap USB again.', '插入带打印文件的 U 盘，\r再点一次 USB。',
                  '插入含列印檔案的 USB 隨身碟，\r再點一次 USB。', 'Brancher une clé avec des fichiers,\rpuis toucher à nouveau USB.',
                  'Conecta una memoria con archivos\ry vuelve a tocar USB.'),
    'f_root': ('Alle Dateien', 'All files', '全部文件', '全部檔案', 'Tous les fichiers', 'Todos los archivos'),
    'f_count': ('%d Dateien', '%d files', '%d 个文件', '%d 個檔案', '%d fichiers', '%d archivos'),
    'f_count1': ('1 Datei', '1 file', '1 个文件', '1 個檔案', '1 fichier', '1 archivo'),
    'f_none': ('Keine Druckdateien', 'No print files', '没有打印文件', '沒有列印檔案',
               'Aucun fichier à imprimer', 'No hay archivos'),
    'f_date': ('Datum', 'Date', '日期', '日期', 'Date', 'Fecha'),
    'f_name': ('Name', 'Name', '名称', '名稱', 'Nom', 'Nombre'),
    'f_size': ('Größe', 'Size', '大小', '大小', 'Taille', 'Tamaño'),
    'f_up': ('zurück', 'back', '返回', '返回', 'retour', 'atrás'),
    'f_pick_t': ('Eine Datei wählen', 'Pick one file', '请选择一个文件', '請選擇一個檔案',
                 'Choisir un fichier', 'Elegir un archivo'),
    'f_pick_b': ('Zum Drucken genau eine Datei ankreuzen.', 'Tick exactly one file to print it.',
                 '请勾选一个要打印的文件。', '請勾選一個要列印的檔案。',
                 "Cocher un seul fichier pour l'imprimer.", 'Marcar solo un archivo para imprimirlo.'),
    'f_none_t': ('Nichts ausgewählt', 'Nothing selected', '未选择文件', '未選擇檔案', 'Aucune sélection', 'Nada seleccionado'),
    'f_del_none': ('Zum Löschen Dateien ankreuzen.', 'Tick the files to delete.', '请勾选要删除的文件。',
                   '請勾選要刪除的檔案。', 'Cocher les fichiers à effacer.', 'Marcar los archivos a borrar.'),
    'f_busy_t': ('Druck läuft', 'Printing', '正在打印', '正在列印', 'Impression', 'Imprimiendo'),
    'f_busy_b': ('Ein neuer Druck geht erst nach dem laufenden.', 'A new print can start after the current one.',
                 '当前打印结束后才能开始新的打印。', '目前列印結束後才能開始新的列印。',
                 "Nouvelle impression possible après l'actuelle.",
                 'Una nueva impresión puede empezar tras la actual.'),
    'f_print_t': ('Druck starten?', 'Start the print?', '开始打印？', '開始列印？',
                  "Lancer l'impression ?", '¿Iniciar impresión?'),
    'f_meta': ('Dauer ca. %s · Filament %.1f m', 'About %s · filament %.1f m', '约 %s · 耗材 %.1f 米',
               '約 %s · 線材 %.1f 公尺', 'Env. %s · filament %.1f m', 'Aprox. %s · filamento %.1f m'),
    'f_del_t': ('%d Dateien löschen?', 'Delete %d files?', '删除 %d 个文件？', '刪除 %d 個檔案？',
                'Effacer %d fichiers ?', '¿Borrar %d archivos?'),
    'f_del_t1': ('Datei löschen?', 'Delete the file?', '删除文件？', '刪除檔案？',
                 'Effacer le fichier ?', '¿Borrar el archivo?'),
    'f_delall_t': ('Alle %d Dateien löschen?', 'Delete all %d files?', '删除全部 %d 个文件？', '刪除全部 %d 個檔案？',
                   'Effacer les %d fichiers ?', '¿Borrar los %d archivos?'),
    'f_delall_b': ('Alle Druckdateien in »%s« werden gelöscht.\rOrdner bleiben erhalten.',
                   'Every print file in "%s" is deleted.\rFolders are kept.', '“%s”中的所有打印文件将被删除。\r文件夹保留。',
                   '「%s」中的所有列印檔案將被刪除。\r資料夾保留。',
                   'Tous les fichiers de « %s » sont effacés.\rDossiers gardés.',
                   'Se borran todos los archivos de «%s».\rCarpetas intactas.'),
    # 2026-11-27: an update kept the owner's own edits to the kit folder in a git stash (kept_edits_notice)
    'kept_t': ('Eigene Änderungen aufbewahrt', 'Your own changes are kept', '您的修改已保留', '您的修改已保留',
               'Vos modifications sont gardées', 'Tus cambios se conservan'),
    'kept_b': ('Ein Update hat eigene Änderungen im Kit-Ordner beiseitegelegt. Sie bleiben aufbewahrt '
               '(git stash), nichts wurde gelöscht.\rWie du sie zurückholst, steht in der FAQ der Doku.',
               'An update set your own changes to the kit folder aside. They are kept (git stash); nothing '
               'was deleted.\rThe FAQ in the docs says how to get them back.',
               '更新时把您对套件文件夹的修改放到了一旁，已保留（git stash），没有删除任何内容。\r'
               '如何取回，请见文档中的 FAQ。',
               '更新時把您對套件資料夾的修改放到了一旁，已保留（git stash），沒有刪除任何內容。\r'
               '如何取回，請見文件中的 FAQ。',
               "Une mise à jour a mis de côté vos modifications du dossier du kit. Elles sont gardées "
               "(git stash) ; rien n'a été effacé.\rPour les reprendre : la FAQ de la documentation.",
               'Una actualización apartó tus cambios en la carpeta del kit. Se conservan (git stash); no se '
               'borró nada.\rCómo recuperarlos: la FAQ de la documentación.'),
    'a_empty': ('leer', 'empty', '空', '空', 'vide', 'vacío'),
    'a_refill': ('Auto-Refill', 'Auto refill', '自动续料', '自動續料', 'Recharge auto', 'Auto-recarga'),
    'a_fil_btn': ('Extruder', 'Extruder', '挤出机', '擠出機', 'Extrudeuse', 'Extrusor'),     # display 0.6.8
    'a_refill_on': ('Auto-Refill an: leere Spule → nächster Slot', 'Auto refill on: empty spool → next slot',
                    '自动续料开启：耗材用完 → 下一槽位', '自動續料開啟：線材用完 → 下一槽位',
                    'Recharge auto : bobine vide → slot suivant',
                    'Auto-recarga: bobina vacía → siguiente slot'),
    'a_refill_off': ('Auto-Refill aus: leere Spule pausiert den Druck', 'Auto refill off: an empty spool pauses',
                     '自动续料关闭：耗材用完即暂停', '自動續料關閉：線材用完即暫停',
                     'Sans recharge auto : bobine vide = pause',
                     'Sin auto-recarga: bobina vacía pausa'),
    'a_ready': ('Filament bereit', 'filament ready', '有耗材', '有線材', 'filament prêt', 'filamento listo'),
    # a slot whose material is known (ownams.render_ams; t_sl<n> holds about 154 px in font 4)
    'a_mat_ready': ('%s bereit', '%s ready', '%s 就绪', '%s 就緒', '%s prêt', '%s listo'),
    'a_mat_loaded': ('● %s im Kopf', '● %s in head', '● %s 已进料', '● %s 已進料', '● %s en tête', '● %s cargado'),
    # the material question when a spool goes into an AMS slot (ownams.slot_ask)
    'sw_new_t': ('Neue Spule – welches Material?', 'New spool – which material?', '新耗材 – 什么材料？',
                 '新線材 – 什麼材料？', 'Nouvelle bobine – quel matériau ?', 'Bobina nueva – ¿qué material?'),
    'sw_new_t1': ('Neue Spule in Slot %d – welches Material?', 'New spool in slot %d – which material?',
                  '槽位 %d 新耗材 – 什么材料？', '槽位 %d 新線材 – 什麼材料？',
                  'Nouvelle bobine slot %d – quel matériau ?', 'Bobina nueva en slot %d – ¿qué material?'),
    's_off_t_idle': ('Standby\rnach %d min', 'Standby\rafter %d min', '待机\r%d 分钟后', '待機\r%d 分鐘後',
                     'Veille\raprès %d min', 'Reposo\rtras %d min'),
    's_off_t_never': ('Standby\rnie', 'Standby\rnever', '待机\r从不', '待機\r從不', 'Veille\rjamais', 'Reposo\rnunca'),
    's_light_boot': ('Licht an\rbeim Start', 'Light on\rat start', '开机时\r开灯', '開機時\r開燈', 'Lumière au\rdémarrage',
                     'Luz al\riniciar'),
    's_off_t_always': ('Standby %d min\rauch im Druck', 'Standby %d min\ralso printing', '待机 %d 分钟\r打印时也生效',
                       '待機 %d 分鐘\r列印時也生效', 'Veille %d min\rmême en impression', 'Reposo %d min\rtambién imprimiendo'),
    'a_loaded': ('● im Druckkopf', '● in the head', '● 已进料', '● 已進料', '● dans la tête', '● en el cabezal'),
    'a_conn_ok': ('AMS verbunden · Firmware %s', 'AMS connected · firmware %s', 'AMS 已连接 · 固件 %s',
                  'AMS 已連線 · 韌體 %s', 'AMS connecté · firmware %s', 'AMS conectado · firmware %s'),
    'a_conn_mute': ('AMS verbunden, antwortet nicht', 'AMS connected, not answering', 'AMS 已连接，无响应',
                    'AMS 已連線，無回應', 'AMS connecté, sans réponse', 'AMS conectado, no responde'),
    'a_conn_off': ('Kein AMS verbunden', 'No AMS connected', '未连接 AMS', '未連線 AMS',
                   'Aucun AMS connecté', 'Sin AMS conectado'),
    'a_no_driver': ('AMS-Treiber (arco_ams) nicht geladen', 'AMS driver (arco_ams) not loaded',
                    'AMS 驱动 (arco_ams) 未加载', 'AMS 驅動 (arco_ams) 未載入',
                    'Pilote AMS (arco_ams) non chargé', 'Driver AMS (arco_ams) no cargado'),
    'a_head_slot': ('Druckkopf: Filament da (Slot %d)', 'Toolhead: filament in (slot %d)', '打印头：有耗材（槽位 %d）',
                    '列印頭：有線材（槽位 %d）', 'Tête : filament présent (slot %d)', 'Cabezal: con filamento (slot %d)'),
    # (2026-12-01) filament in the head and arco_ams does not know its slot (loaded_unknown, or no slot at all)
    'a_head_unknown': ('Druckkopf: Filament da, Slot unbekannt', 'Toolhead: filament in, slot unknown',
                       '打印头：有耗材（槽位未知）', '列印頭：有線材（槽位未知）', 'Tête : filament présent, slot inconnu',
                       'Cabezal: con filamento, slot desconocido'),
    'a_head_no': ('Druckkopf: kein Filament', 'Toolhead: no filament', '打印头：无耗材', '列印頭：無線材',
                  'Tête : pas de filament', 'Cabezal: sin filamento'),
    'a_idle': ('Bereit', 'Ready', '就绪', '就緒', 'Prêt', 'Listo'),
    'a_loading': ('Lade Slot %d … (heizt, lädt, spült – ca. 2–3 min)', 'Loading slot %d … (heat, feed, purge – 2–3 min)',
                  '正在从槽位 %d 进料 …（加热、送料、冲刷，约 2–3 分钟）', '正在從槽位 %d 進料 …（加熱、送料、沖刷，約 2–3 分鐘）',
                  'Chargement slot %d … (chauffe, charge, purge – 2–3 min)',
                  'Cargando slot %d … (calienta, carga, purga – 2–3 min)'),
    'a_unloading': ('Entlade Slot %d … (ca. 75 s)', 'Unloading slot %d … (about 75 s)', '槽位 %d 正在退料 …（约 75 秒）',
                    '槽位 %d 正在退料 …（約 75 秒）', 'Retrait slot %d … (env. 75 s)', 'Retirando del slot %d … (unos 75 s)'),
    'a_unloading_all': ('Entlade alle Slots …', 'Unloading all slots …', '全部槽位正在退料 …', '全部槽位正在退料 …',
                        'Retrait de tous les slots …', 'Retirando de todos los slots …'),
    # progress page of a load / unload (ownams.job_show) and of the input shaper (ownpages.shaper_show)
    'pj_load_t': ('Slot %d wird geladen', 'Loading slot %d', '正在从槽位 %d 进料', '正在從槽位 %d 進料',
                  'Chargement du slot %d', 'Cargando el slot %d'),
    'pj_unload_t': ('Slot %d wird entladen', 'Unloading slot %d', '槽位 %d 正在退料', '槽位 %d 正在退料',
                    'Retrait du slot %d', 'Retirando el slot %d'),
    # 2026-11-23: load another slot = the change of a print; unload with "only into the buffer"
    'a_swapping': ('Wechsel Slot %d → %d … (schneidet, zieht zurück, lädt, spült)',
                   'Changing slot %d → %d … (cut, pull back, feed, purge)',
                   '正在从槽位 %d 换到 %d …（切断、回抽、进料、冲刷）', '正在從槽位 %d 換到 %d …（切斷、回抽、進料、沖刷）',
                   'Changement slot %d → %d … (coupe, retrait, charge, purge)',
                   'Cambio de slot %d → %d … (corta, retira, carga, purga)'),
    'a_parking': ('Slot %d geht in den Puffer …', 'Slot %d goes back into the buffer …', '槽位 %d 正在退回缓冲器 …',
                  '槽位 %d 正在退回緩衝器 …', 'Le slot %d retourne dans le tampon …',
                  'El slot %d vuelve al búfer …'),
    'pj_swap_t': ('Wechsel auf Slot %d', 'Changing to slot %d', '换到槽位 %d', '換到槽位 %d',
                  'Changement vers le slot %d', 'Cambio al slot %d'),
    'pj_park_t': ('Slot %d in den Puffer', 'Slot %d into the buffer', '槽位 %d 退回缓冲器', '槽位 %d 退回緩衝器',
                  'Slot %d dans le tampon', 'Slot %d al búfer'),
    'a_unl_t': ('Slot %d entladen?', 'Unload slot %d?', '槽位 %d 退料？', '槽位 %d 退料？', 'Retirer le slot %d ?',
                '¿Retirar el slot %d?'),
    'a_unl_b': ('Das Filament wird abgeschnitten und zurückgezogen. Mit Haken nur bis in den Puffer des AMS, '
                'wie beim Farbwechsel im Druck, und der Rest geht aus der Düse in die Rutsche.',
                'The filament is cut and pulled back. Ticked, only into the AMS buffer, as in a colour change '
                'during a print, and the rest goes from the nozzle into the chute.',
                '耗材将被切断并回抽。勾选后只回抽到 AMS 缓冲器（与打印中换色相同），喷嘴中剩余部分推入废料槽。',
                '線材將被切斷並回抽。勾選後只回抽到 AMS 緩衝器（與列印中換色相同），噴嘴中剩餘部分推入廢料槽。',
                'Le filament est coupé et retiré. Coché, seulement dans le tampon de l\'AMS, comme lors d\'un '
                'changement de couleur en impression, et le reste sort de la buse dans la goulotte.',
                'El filamento se corta y se retira. Marcado, solo hasta el búfer del AMS, como en un cambio de '
                'color durante la impresión, y el resto sale de la boquilla a la rampa.'),
    'a_park_opt': ('Nur in den Puffer', 'Only into the buffer', '仅退回缓冲器', '僅退回緩衝器',
                   'Seulement dans le tampon', 'Solo al búfer'),
    'pj_unall_t': ('Alle Slots werden entladen', 'Unloading all slots', '全部槽位正在退料', '全部槽位正在退料',
                   'Retrait de tous les slots', 'Retirando todos los slots'),
    'pj_fil_load_t': ('Filament wird geladen', 'Loading filament', '正在进料', '正在進料',
                      'Chargement du filament', 'Cargando filamento'),
    'pj_fil_unload_t': ('Filament wird entladen', 'Unloading filament', '正在退料', '正在退料',
                        'Retrait du filament', 'Retirando filamento'),
    'pj_heat': ('Heizt auf %d °C … jetzt %.0f °C', 'Heating to %d °C … now %.0f °C', '加热到 %d °C … 当前 %.0f °C',
                '加熱到 %d °C … 目前 %.0f °C', 'Chauffe à %d °C … %.0f °C', 'Calentando a %d °C … ahora %.0f °C'),
    'pj_home': ('Referenzfahrt …', 'Homing …', '归零中 …', '歸零中 …', "Prise d'origine …", 'Haciendo home …'),
    'pj_feed': ('Filament wird eingezogen …', 'Feeding the filament …', '正在送入耗材 …', '正在送入線材 …',
                'Le filament avance …', 'Introduciendo el filamento …'),
    'pj_purge': ('Spült am Purge-Block …', 'Purging at the purge block …', '正在冲刷 …', '正在沖刷 …',
                 'Purge au bloc de purge …', 'Purgando en el bloque …'),
    'pj_cut': ('Schneidet das Filament …', 'Cutting the filament …', '正在切断耗材 …', '正在切斷線材 …',
               'Coupe du filament …', 'Cortando el filamento …'),
    'pj_back': ('Zieht das Filament zurück …', 'Pulling the filament back …', '正在退回耗材 …', '正在退回線材 …',
                'Le filament recule …', 'Retirando el filamento …'),
    'pj_done': ('Fertig.', 'Done.', '完成。', '完成。', 'Terminé.', 'Hecho.'),
    'pj_mesh_t': ('Bed Mesh wird gemessen', 'Measuring the bed mesh', '正在测量热床网格', '正在測量熱床網格',
                  'Mesure du maillage du plateau', 'Midiendo la malla de la cama'),
    'pj_screws_t': ('Bettschrauben werden gemessen', 'Checking the bed screws', '正在测量热床螺丝', '正在測量熱床螺絲',
                    'Mesure des vis du plateau', 'Midiendo los tornillos de la cama'),
    'pj_calib_heat': ('Heizt auf: Bett %.0f/%d °C · Düse %.0f/%d °C', 'Heating: bed %.0f/%d °C · nozzle %.0f/%d °C',
                      '加热中：热床 %.0f/%d °C · 喷嘴 %.0f/%d °C', '加熱中：熱床 %.0f/%d °C · 噴嘴 %.0f/%d °C',
                      'Chauffe : plateau %.0f/%d °C · buse %.0f/%d °C', 'Calentando: cama %.0f/%d °C · boquilla %.0f/%d °C'),
    # the heat soak after M190 (unbound_soak, 2026-11-30): the bed settles before homing and measuring
    'soak_left': ('Bett setzt sich (Heat-Soak): noch %d:%02d', 'Bed settling (heat soak): %d:%02d left',
                  '热床稳定中：还需 %d:%02d', '熱床穩定中：還需 %d:%02d',
                  'Stabilisation du plateau : encore %d:%02d', 'Cama estabilizándose: faltan %d:%02d'),
    'pj_probe_pt': ('Messpunkt %d von %d', 'Point %d of %d', '测量点 %d / %d', '測量點 %d / %d', 'Point %d sur %d',
                    'Punto %d de %d'),
    'pj_pid_t': ('PID der Düse wird kalibriert', 'Calibrating the nozzle PID', '正在校准喷嘴 PID', '正在校正噴嘴 PID',
                 'Calibrage du PID de la buse', 'Calibrando el PID de la boquilla'),
    'pj_pid_prep': ('Referenzfahrt und Position …', 'Homing and moving into place …', '归零并移动到位 …',
                    '歸零並移動到位 …', "Prise d'origine et mise en place …", 'Haciendo home y posicionando …'),
    'pj_pid_cycle': ('Regelschwingung %d von %d …', 'Control cycle %d of %d …', '调节周期 %d / %d …',
                     '調節週期 %d / %d …', 'Cycle de réglage %d sur %d …', 'Ciclo de ajuste %d de %d …'),
    'pj_shaper_t': ('Input Shaper misst','Measuring the input shaper', '正在测量输入整形', '正在測量輸入整形',
                    "Mesure de l'Input Shaper", 'Midiendo el input shaper'),
    'pj_shaper_prep': ('Bereitet vor … (laut, einige Minuten)', 'Getting ready … (loud, a few minutes)',
                       '准备中 …（噪音较大，需几分钟）', '準備中 …（噪音較大，需幾分鐘）',
                       'Préparation … (bruyant, quelques minutes)', 'Preparando … (ruidoso, unos minutos)'),
    'pj_shaper_axis': ('Achse %s: %d Hz von %d', 'Axis %s: %d Hz of %d', '%s 轴：%d / %d Hz', '%s 軸：%d / %d Hz',
                       'Axe %s : %d Hz sur %d', 'Eje %s: %d Hz de %d'),
    'pj_warm': ('Warm-up: Runde %d von %d', 'Warm-up: round %d of %d', '预热：第 %d / %d 轮', '預熱：第 %d / %d 輪',
                "Échauffement : tour %d sur %d", 'Calentamiento: ronda %d de %d'),
    'pj_shaper_calc': ('Berechnet die Werte für %s …', 'Calculating the values for %s …', '正在计算 %s 的参数 …',
                       '正在計算 %s 的參數 …', 'Calcul des valeurs pour %s …', 'Calculando los valores de %s …'),
    'a_done': ('Fertig', 'Done', '完成', '完成', 'Terminé', 'Hecho'),
    'a_fail': ('Fehler: %s', 'Error: %s', '错误：%s', '錯誤：%s', 'Erreur : %s', 'Error: %s'),
    'a_busy_t': ('AMS arbeitet', 'AMS busy', 'AMS 正在工作', 'AMS 正在工作', 'AMS occupé', 'AMS ocupado'),
    'a_busy_b': ('Bitte warten, bis der laufende Vorgang fertig ist.', 'Please wait until the current job is done.',
                 '请等待当前操作完成。', '請等待目前操作完成。',
                 "Attendre la fin de l'opération en cours.", 'Espera a que termine la tarea actual.'),
    'a_print_b': ('Laden und Entladen gehen, wenn der Druck pausiert oder fertig ist.',
                  'Loading and unloading work while the print is paused or after it.',
                  '打印暂停或结束后才能进料和退料。', '列印暫停或結束後才能進料和退料。',
                  "Chargement et retrait possibles quand l'impression est en pause ou terminée.",
                  'Cargar y retirar: con la impresión en pausa o terminada.'),
    'a_off_t': ('Kein AMS', 'No AMS', '没有 AMS', '沒有 AMS', 'Aucun AMS', 'Sin AMS'),
    'a_off_b': ('Das AMS ist nicht verbunden oder arco_ams ist nicht geladen.',
                'The AMS is not connected or arco_ams is not loaded.', 'AMS 未连接或 arco_ams 未加载。',
                'AMS 未連線或 arco_ams 未載入。',
                "L'AMS n'est pas connecté ou arco_ams n'est pas chargé.",
                'El AMS no está conectado o arco_ams no está cargado.'),
    'a_empty_t': ('Slot %d ist leer', 'Slot %d is empty', '槽位 %d 为空', '槽位 %d 為空', 'Slot %d vide', 'Slot %d vacío'),
    'a_empty_b': ('Zuerst Filament in den Slot einführen.', 'Feed filament into the slot first.', '请先将耗材插入槽位。',
                  '請先將線材插入槽位。',
                  "Insérer d'abord du filament dans le slot.",
                  'Primero introducir filamento en el slot.'),
    # loading a slot while the head sensor sees filament from a slot nobody knows (ownams.ams_ask_head)
    'a_hq_t': ('Filament im Druckkopf', 'Filament in the toolhead', '打印头中有耗材', '列印頭中有線材',
               'Filament dans la tête', 'Filamento en el cabezal'),
    'a_hq_b': ('Im Druckkopf steckt schon Filament. Stammt es aus Slot %d?',
               'There is already filament in the toolhead. Is it from slot %d?',
               '打印头中已有耗材。它来自槽位 %d 吗？', '列印頭中已有線材。它來自槽位 %d 嗎？',
               'Il y a déjà du filament dans la tête. Vient-il du slot %d ?',
               'Ya hay filamento en el cabezal. ¿Viene del slot %d?'),
    'a_hq_yes': ('Ja, Slot %d', 'Yes, slot %d', '是，槽位 %d', '是，槽位 %d', 'Oui, slot %d', 'Sí, slot %d'),
    'a_hq_no': ('Nein', 'No', '不是', '不是', 'Non', 'No'),
    'a_hq_other_t': ('Zuerst entladen', 'Unload first', '请先退料', '請先退料', "D'abord retirer",
                     'Primero retirar'),
    'a_hq_other_b': ('Das Filament im Kopf gehört zu einem anderen Slot. Zuerst »Alle entladen« benutzen, '
                     'dann den Slot laden.',
                     'The filament in the head belongs to another slot. Use "Unload all" first, then load '
                     'the slot.',
                     '打印头中的耗材属于另一个槽位。请先使用“全部退料”，再装入该槽位。',
                     '列印頭中的線材屬於另一個槽位。請先使用「全部退料」，再裝入該槽位。',
                     "Le filament dans la tête vient d'un autre slot. D'abord « Tout retirer », puis "
                     'charger le slot.',
                     'El filamento del cabezal es de otro slot. Primero usar «Retirar todo», luego cargar '
                     'el slot.'),
    # (2026-12-01) the same "No" when the question came from unloading a slot
    'a_hq_other_ub': ('Das Filament im Kopf gehört zu einem anderen Slot. »Alle entladen« nimmt es heraus, oder es '
                      'von Hand entladen.',
                      'The filament in the head belongs to another slot. "Unload all" takes it out, or unload it '
                      'by hand.',
                      '打印头中的耗材属于另一个槽位。请使用“全部退料”，或手动退料。',
                      '列印頭中的線材屬於另一個槽位。請使用「全部退料」，或手動退料。',
                      "Le filament dans la tête vient d'un autre slot. « Tout retirer » le sort, ou le retirer "
                      'à la main.',
                      'El filamento del cabezal es de otro slot. «Retirar todo» lo saca, o retíralo a mano.'),
    'a_unall_t':('Alle Slots entladen?', 'Unload all slots?', '全部退料？', '全部退料？', 'Tout retirer ?', '¿Retirar todo?'),
    'a_unall_b': ('Das Filament im Kopf wird abgeschnitten, alle Slots ziehen ihr Filament zurück.',
                  'The filament in the head is cut, every slot pulls its filament back.',
                  '打印头内的耗材将被切断，所有槽位回抽耗材。', '列印頭內的線材將被切斷，所有槽位回抽線材。',
                  'Le filament dans la tête est coupé, chaque slot retire son filament.',
                  'Se corta el filamento del cabezal y cada slot retira su filamento.'),
    'f_del_busy_t': ('Wird gerade gedruckt', 'Being printed', '正在打印', '正在列印', "En cours d'impression",
                     'Imprimiéndose'),
    'f_del_busy_b': ('Die Datei des laufenden Drucks kann erst nach dem Druck gelöscht werden.',
                     'The file of the running print can be deleted only after the print.',
                     '正在打印的文件需在打印结束后才能删除。', '正在列印的檔案需在列印結束後才能刪除。',
                     "Le fichier de l'impression en cours ne peut être effacé qu'après l'impression.",
                     'El archivo de la impresión en curso solo se puede borrar al terminar la impresión.'),
    'f_del_fail': ('Löschen fehlgeschlagen', 'Delete failed', '删除失败', '刪除失敗', 'Échec effacement', 'Error al borrar'),
    'f_start_fail': ('Druck nicht gestartet', 'Print not started', '打印未开始', '列印未開始',
                     'Impression non lancée', 'Impresión no iniciada'),
    'm_due': ('fällig · %d h gedruckt', 'due · %d h printed', '已到期 · 已打印 %d 小时', '已到期 · 已列印 %d 小時',
              'à faire · %d h imprimées', 'pendiente · %d h impresas'),
    # maintenance page buttons (display 0.6.7): belt tension, idler cleaning
    'm_run_belt': ('Riemen spannen', 'Tension belts', '张紧皮带', '張緊皮帶', 'Tendre les courroies', 'Tensar correas'),
    'm_run_idlers': ('Umlenkrollen reinigen', 'Clean idlers', '清洁惰轮', '清潔惰輪', 'Nettoyer les poulies',
                     'Limpiar poleas'),
    'mb_t': ('Riemen spannen', 'Tension the belts', '张紧皮带', '張緊皮帶', 'Tendre les courroies', 'Tensar las correas'),
    'mb_b': ('Der Kopf fährt (mit Referenzfahrt, wenn nötig) dorthin, wo beide Riemenhälften gleich lang sind. Die '
             'Motoren bleiben bestromt.',
             'The head moves (homing first if needed) to where both belt spans are equal. The motors stay powered.',
             '打印头（必要时先归零）移动到两段皮带等长的位置，电机保持通电。',
             '列印頭（必要時先歸零）移動到兩段皮帶等長的位置，馬達保持通電。',
             "La tête se place (après une prise d'origine si besoin) là où les deux brins sont égaux. Les moteurs "
             "restent alimentés.",
             'El cabezal va (con home si hace falta) donde ambos tramos de correa son iguales. Los motores siguen '
             'alimentados.'),
    'mb_moving': ('Fährt in Position …', 'Moving into place …', '正在移动到位 …', '正在移動到位 …', 'Mise en place …',
                  'Posicionando …'),
    'mb_done_t': ('Jetzt spannen', 'Tension now', '现在张紧', '現在張緊', 'Tendre maintenant', 'Tensar ahora'),
    'mb_done_b': ('Jeden Riemen zwischen Kopf und Umlenkrolle zupfen: Beide sollen gleich hoch klingen. Gleich ist '
                  'wichtiger als ein bestimmter Hz-Wert. Motoren nicht ausschalten.',
                  'Pluck each belt between head and idler: both should sound the same. Equal matters more than any Hz '
                  'figure. Do not switch the motors off.',
                  '在打印头与惰轮之间拨动每根皮带：两根音调应相同。相同比具体赫兹值更重要。请勿关闭电机。',
                  '在列印頭與惰輪之間撥動每條皮帶：兩條音調應相同。相同比具體赫茲值更重要。請勿關閉馬達。',
                  "Pincer chaque courroie entre la tête et la poulie : les deux doivent sonner pareil. L'égalité "
                  "compte plus qu'une valeur en Hz. Ne pas couper les moteurs.",
                  'Pulsa cada correa entre el cabezal y la polea: deben sonar igual. Que sean iguales importa más '
                  'que los Hz. No apagues los motores.'),
    'mi_t': ('Umlenkrollen reinigen', 'Clean the idlers', '清洁惰轮', '清潔惰輪', 'Nettoyer les poulies',
             'Limpiar las poleas'),
    'mi_left': ('Links', 'Left', '左侧', '左側', 'Gauche', 'Izquierda'),
    'mi_right': ('Rechts', 'Right', '右侧', '右側', 'Droite', 'Derecha'),
    'mi_side_s': ('Rollen dieser Seite', 'pulleys on this side', '此侧的惰轮', '此側的惰輪', 'poulies de ce côté',
                  'poleas de este lado'),
    'mi_run_t': ('Umlenkrollen werden gereinigt', 'Cleaning the idlers', '正在清洁惰轮', '正在清潔惰輪',
                 'Nettoyage des poulies', 'Limpiando las poleas'),
    'mi_run_b': ('Seite: %s · Durchgang %d\rEin Wattestäbchen an die drehende Rolle halten, in den Pausen '
                 'weiterdrehen. Finger weg vom Riemen.',
                 'Side: %s · pass %d\rHold a cotton bud against the turning pulley, turn the bud in the '
                 'pauses. Fingers away from the belt.',
                 '侧：%s · 第 %d 轮\r把棉签贴在转动的惰轮上，停顿时转动棉签。手指远离皮带。', '側：%s · 第 %d 輪\r把棉棒貼在轉動的惰輪上，停頓時轉動棉棒。手指遠離皮帶。',
                 "Côté : %s · passage %d\rTenir un coton-tige contre la poulie qui tourne, le tourner "
                 "pendant les pauses. Doigts loin de la courroie.",
                 'Lado: %s · pasada %d\rSujeta un bastoncillo contra la polea mientras gira y '
                 'gíralo en las pausas. Dedos lejos de la correa.'),
    'mi_stop': ('Stopp', 'Stop', '停止', '停止', 'Arrêter', 'Detener'),
    'maint_due_t': ('Wartung fällig', 'Maintenance due', '需要维护', '需要維護',
                    'Entretien à faire', 'Mantenimiento pendiente'),
    'maint_due_b': ('%s\r\rBestätigen: erledigt, Zähler neu.\rAbbrechen: später erinnern.',
                    '%s\r\rConfirm: done, the counter restarts.\rCancel: remind me later.',
                    '%s\r\r确认：已完成，重新计时。\r取消：稍后提醒。', '%s\r\r確認：已完成，重新計時。\r取消：稍後提醒。',
                    '%s\r\rValider : fait, le compteur repart à 0.\rAnnuler : rappel plus tard.',
                    '%s\r\rAceptar: hecho, reinicia el contador.\rCancelar: recordar luego.'),
}
# Refusals that say "printing" have their own wording while the print is paused (msg(), 2026-11-27): the update,
# the calibrations, the MCU and display flash and the filament page show these keys from many places.
# The restart, the power and the new-print refusals said "only after the print" in a pause as well (2026-11-27).
PAUSED_WORDING = {'busy_b': 'busy_paused_b', 'busy_print_b': 'busy_paused_b',
                  'rst_print_b': 'busy_paused_b', 'pw_busy_b': 'busy_paused_b', 'f_busy_b': 'busy_paused_b',
                  'busy_print_t': 'pr_paused_t', 'f_busy_t': 'pr_paused_t'}
# Klipper states in which no print can run or be paused: a shutdown or error ends the print, a Klipper that is
# gone or starting has none (a paused print does not survive a Klipper restart)
KLIPPY_DOWN = ('startup', 'shutdown', 'error', 'disconnected')
MSG.update(ownams.MSG)
MSG.update(ownpages.MSG)
MSG.update(ownprint.MSG)
MSG.update(ownmachine.MSG)
MSG.update(ownbig.MSG)
MSG.update(ownviews.MSG)
MSG.update(ownlist.MSG)
MSG.update(update.MSG)
MSG.update(ownmcu.MSG)
MSG.update(ownmaint.MSG)
MSG.update(ownsound.MSG)


# The screen is put together from mixins, one per area of the panel; each holds its own constants. Core (this
# file): start-up, Moonraker, panel frames and navigation, texts, the status bar, the main loop.
class OwnScreen(ownbig.BigMixin, ownmachine.MachineMixin, ownlook.LookMixin, ownwifi.WifiMixin, ownsystem.SystemMixin, ownfirmware.FirmwareMixin, ownboot.BootMixin,
                ownklipper.KlipperMixin, ownfiles.FilesMixin, ownams.AmsMixin, ownsaver.SaverMixin,
                ownsound.SoundMixin, ownmaint.MaintMixin,
                ownpages.PagesMixin, ownprint.PrintMixin, ownviews.ViewMixin, ownlist.ListMixin, update.UpdateMixin,
                ownmcu.McuMixin, ownwebui.WebUiLangMixin):
    PICS = PICS

    @property
    def klippy(self):
        return self._klippy

    @klippy.setter
    def klippy(self, state):
        changed = state != getattr(self, '_klippy', None)
        self._klippy = state
        if changed and hasattr(self, '_kbar'):
            self.render_klippy_bar()

    def __init__(self, panel, moonraker_factory, light=None, runner=wifimod.run_cmd, sleep=asyncio.sleep,
                 settings=None, gcodes=GCODES, uart=None, port='/dev/ttyS1', flasher=tftflash.flash,
                 poll=5.0, texts_file=TEXTS_FILE, look_dir=ownlook.LOOK_DIR):
        self.panel = panel
        self.mr = moonraker_factory(self.on_notify, self.on_connect)
        self.light = light if light is not None else lightmod.KlipperLight(self)
        self.cmd = runner
        self.sleep = sleep
        self.settings = settings if settings is not None else settings_mod.Settings(SETTINGS_FILE)
        self.texts = textsmod.Texts(texts_file, MSG, LANGS)
        self.texts.load()
        self.gcodes = gcodes
        self.uart = uart                     # object with close() / open(): released while flashing
        self.port = port
        self.flasher = flasher
        self.poll = poll
        self.state = {}
        self.klippy = None
        self._kbar = None                    # (page, text) of the status bar hint drawn now
        self.klippy_dialog = None            # 'trouble' / 'restarting' while our Klipper dialog is up
        self.klippy_seen = None              # the message already asked about (no second dialog for it)
        self.klippy_watching = False
        self.pending = None                  # coroutine factory run on @confirm:yes
        self.pending_guard = None            # the lock that question was asked under, asked again at the answer
        self.confirm_back = 'system'         # page the host returns to on @confirm:no
        self.wifi = OwnWifi(self, runner, sleep)
        self._getters = []                   # PanelAsk, oldest first: only the first one is on the line
        self._ask_quiet = 0.0                # answers dropped and no question sent until then (monotonic)
        self._last_status = None
        self.last_touch = time.monotonic()
        self.service_start = time.monotonic()  # the loading screen waits for Moonraker this long at most (ownboot)
        self.saver = False                  # screensaver page shown by us
        self.locked = False                  # the screensaver as a screen lock (hold 2 s to unlock)
        self.asleep = False                  # backlight off (sleep=1)
        self.saver_since = 0.0
        self.saver_moved = 0.0
        self.saver_layout = 0
        self.maint = maint.Maintenance(self.settings)
        self.files = filebrowser.FileBrowser()
        self.ams_job = None                  # text of the running AMS job (load / unload), None when idle
        self.ams_last = None                 # result of the last job ('a_done' or an error text)
        self.history_ok = True               # Moonraker job history available (else printing time is counted here)
        self.pending_no = None               # callback on @confirm:no (a reminder put off)
        self.pending_no_leave = False        # pending_no also runs when the question is left unanswered
        self.console = collections.deque(maxlen=200)
        self.history = []
        self.hist_pos = 0
        self.objects = []
        self.ams_obj = None                  # set by subscribe(); the AMS page may open before Klipper is ready
        self.chamber = None
        self.local_zone(self.settings.get('tz'))   # the display clock in the zone chosen at setup
        self.init_pages()
        self.init_print()
        self.init_views()
        self.init_list()
        self.init_update()
        self.init_mcu()
        self.writer_running = False
        panel.on_enter = self.on_page_enter
        kinds = {p: {n: m[1] for n, m in objs.items()} for p, objs in own_hmi.OBJECTS.items()}
        self.fitters = (textfit.Fitter(own_hmi.SIZES, own_hmi.FONTS, AUTO_FONTS, kinds),
                        textfit.Fitter(ownlook.sizes(own_hmi.SIZES), own_hmi.FONTS,
                                       {k: v for k, v in AUTO_FONTS.items() if not k[1].startswith('b_')}, kinds),
                        textfit.Fitter(ownmachine.sizes(own_hmi.SIZES), ownmachine.fonts(own_hmi.FONTS),
                                       {**AUTO_FONTS, **ownmachine.AUTO_FONTS}, kinds),
                        textfit.Fitter(ownpaint.sizes(own_hmi.SIZES, 'graphite'), own_hmi.FONTS, AUTO_FONTS, kinds))
        self.init_look(look_dir)

    # ------------------------------------------------------------------ helpers
    @property
    def lang(self):
        lang = self.settings.get('lang', 'en')
        return lang if lang in LANGS else 'en'

    @property
    def theme(self):
        t = self.settings.get('theme', 0)
        return t if isinstance(t, int) and 0 <= t < len(THEMES) else 0

    @property
    def tofs(self):
        """picture offset of the current theme"""
        return self.picset * BLOCK

    def icon(self, name):
        return ICON[name] + self.tofs

    def msg(self, key, *args):
        if key in PAUSED_WORDING and self.print_paused:
            key = PAUSED_WORDING[key]
        text = self.texts.get(self.lang, key) or MSG[key][LANGS.index(self.lang)]
        return text % args if args else text

    # A print counts only while Klipper is up (2026-11-27): after a shutdown or error in a print, or with Klipper
    # gone, the cached print_stats could stay at printing / paused, and the MCU flash, the USB update and the
    # display flash -- the ways out -- were refused as "printing" until the service restarted. Before Moonraker's
    # first answer (klippy None) the cache is empty; with Moonraker itself lost ('offline') Klipper may still print,
    # so the cache counts as it is.
    @property
    def printing(self):
        return (self.state.get('print_stats', {}).get('state') in ('printing', 'paused')
                and getattr(self, '_klippy', None) not in KLIPPY_DOWN)

    @property
    def print_paused(self):
        """a print is paused (and Klipper up, as for printing)"""
        return (self.state.get('print_stats', {}).get('state') == 'paused'
                and getattr(self, '_klippy', None) not in KLIPPY_DOWN)

    def print_cache_drop(self):
        """Klipper restarted or is gone: its print and idle state are void -- a fresh Klipper has no print, and until
        its first status nothing may count as printing or paused from the time before"""
        for obj in ('print_stats', 'idle_timeout'):
            self.state.pop(obj, None)

    @property
    def printer_idle(self):
        """Klipper ready and nothing going on: no print (also not paused), no moves or heating in progress
        (idle_timeout 'Printing' covers manual homing, heating and console commands), no AMS job"""
        return (self.klippy == 'ready' and not self.printing and not self.ams_job
                and self.state.get('idle_timeout', {}).get('state') != 'Printing')

    # ------------------------------------------------------------------ questions to the panel (see ASK_TIMEOUT)
    def get(self, expr, callback, timeout=ASK_TIMEOUT, none=None):
        """ask the panel for `expr`: callback(value) with its answer; none() (if given) when it ends without one
        (no answer in time, an error frame, the UART or the panel restarted). Returns the PanelAsk."""
        q = PanelAsk(expr, callback, timeout, none)
        self._getters.append(q)
        self.ask_next()
        return q

    def ask_next(self):
        """put the oldest question on the line, unless one is there already or the quiet time still runs"""
        if not self._getters or self._getters[0].cmd is not None:
            return
        loop = asyncio.get_event_loop()
        wait = self._ask_quiet - time.monotonic()
        if wait > 0:
            loop.call_later(wait, self.ask_next)
            return
        q = self._getters[0]
        q.cmd = Tracked('get %s' % q.expr)
        q.cmd.on_send = lambda: self.ask_sent(q)
        self.panel.command(q.cmd)
        # the writer may stall behind a long queue: given up all the same, but only while it was not written
        loop.call_later(q.timeout + ASK_WRITE_GRACE, self.ask_lapsed, q, True)

    def ask_sent(self, q):
        q.sent = True
        asyncio.get_event_loop().call_later(q.timeout, self.ask_lapsed, q, False)

    def ask_lapsed(self, q, unsent):
        if (unsent and q.sent) or not self._getters or self._getters[0] is not q:
            return
        log.info('panel: no answer to get %s', q.expr)
        self.ask_end(q, None, answered=False)

    def ask_end(self, q, value, answered=True):
        """the first question is over: hand it its answer (or none()), then the next one goes out"""
        if self._getters and self._getters[0] is q:
            self._getters.pop(0)
        if not answered:            # its answer may still come: it must not land on the next question
            self._ask_quiet = time.monotonic() + ASK_QUIET
        try:
            if answered:
                q.callback(value)
            elif q.none:
                q.none()
        finally:
            self.ask_next()

    def ask_cancel(self, q):
        """the asker gave up (ask_panel's own time ran out): a question not yet written leaves the queue; one on the
        line stays there to take its own answer"""
        if q not in self._getters or q.sent:
            return
        if q.cmd is not None:
            q.cmd.dropped = True
        self._getters.remove(q)
        self.ask_next()

    def ask_drop_all(self, why):
        """the UART was opened again or the panel restarted: no answer to what was asked before can come any more --
        every open question ends without one, nothing of them is written later"""
        old, self._getters = self._getters, []
        if old:
            log.info('panel: %d open question(s) dropped (%s)', len(old), why)
        if any(q.sent for q in old):
            self._ask_quiet = time.monotonic() + ASK_QUIET
        for q in old:
            if q.cmd is not None:
                q.cmd.dropped = True
            if q.none:
                try:
                    q.none()
                except Exception as e:
                    log.error('panel question %s: %r', q.expr, e)

    def panel_answer(self, frame):
        """a 0x70 / 0x71 frame: the answer of the question on the line -- if one is, the quiet time is over and the
        kind fits; anything else is a late answer to a question already given up and is dropped"""
        q = self._getters[0] if self._getters else None
        if q is None or not q.sent or time.monotonic() < self._ask_quiet:
            log.info('panel: answer %r without a question on the line -- dropped', frame.value)
            return
        if q.kind and frame.kind != q.kind:
            log.warning('panel: %s answer %r to get %s -- dropped', frame.kind, frame.value, q.expr)
            return
        self.ask_end(q, frame.value)

    def panel_error(self, frame):
        """an error frame (0x1A, invalid variable): only while bkcmd is not yet 0 -- it ends the question on the line
        without an answer (it may belong to another command: then the answer is dropped, never misplaced)"""
        q = self._getters[0] if self._getters else None
        if q is not None and q.sent:
            log.info('panel: error frame %s on get %s', frame.hex, q.expr)
            self.ask_end(q, None, answered=False)

    def confirm(self, title, body, action=None, buttons=True, yes=True, no=None, worm=False, yes_label=None,
                no_label=None, option=None, choices=None, on_choice=None, guard=None, no_on_leave=False):
        """open the confirm page with host texts; action() (a coroutine function) runs on @confirm:yes, no() (a plain
        function) on @confirm:no; worm=True (or 'work') shows the worker worm (hard hat, warning sign) for errors and
        updates, worm='think' the pondering worm with a question mark (questions such as deleting files),
        worm='idea' the worm with a thought bubble and a light bulb (explanations: the (i) buttons, hints),
        worm=('level', 0..4) the Z tilt worm behind a spirit level (0 left high, 2 level, 4 right high);
        choices=[(big line, small line), ...] draws up to three large buttons in the body area (host-drawn, see
        render_confirm_choices), a tap runs on_choice(index) (a coroutine function);
        guard: the lock the question is asked under (no print, no other job), as a function that is asked AGAIN when
        the answer comes -- True lets the action run. A question can stand for minutes, and meanwhile a print starts
        or a paused one resumes (Mainsail, a slicer, the other dialog): "Yes" then cut the filament or homed in the
        running print (audit 2026-11-26). A guard that refuses shows the same notice as when the question was
        asked (refuse_printing, ams_ready, ...); one that refuses without a word sends the page back (guard_passes);
        no_on_leave: leaving the page without an answer counts as No (confirm_left) -- only for a No that merely puts
        a reminder off, never for one that does something (stops a job, sends a command, opens a notice)"""
        self.pending = action
        self.pending_no = no
        self.pending_no_leave = bool(no and no_on_leave)
        self.pending_guard = guard
        self.klippy_dialog = None          # a Klipper dialog standing here is replaced (ownklipper sets it after)
        self.confirm_opt = option          # (text key, settings key, default): a check box under the body text
        self.confirm_choices = (list(choices), on_choice) if choices else None
        self.prog_shown = False            # any other confirm replaces the progress page (prog_show)
        self.confirm_seq = getattr(self, 'confirm_seq', 0) + 1   # which question is up (prog_autoclose)
        self.panel.command('boot.va_act.val=%d' % ACT_HOST)
        if self.panel.current_page != 'confirm':
            back = self.panel.current_page or 'system'
            self.confirm_back = 'home' if back in ('saver', 'kbd', 'boot') else back
            self.panel.goto('confirm')
        self.panel.set('confirm.t_title.txt', title)
        self.panel.set('confirm.t_body.txt', body)
        # button texts: the page's own words unless the question needs others; a notice closes with "Close"
        self.panel.set('confirm.b_yes.txt', yes_label or self.msg('cf_yes'))
        self.panel.set('confirm.b_no.txt', no_label or self.msg('cf_no' if yes and buttons else 'pr_close'))
        self.panel.vis('confirm', 'b_no', buttons)
        self.panel.vis('confirm', 'b_yes', buttons and yes)
        if worm:
            if isinstance(worm, tuple) and worm[0] == 'level':      # Z tilt: the level as tilted as the gantry
                pic = PICS['level_base'] + self.picset * 5 + worm[1]
            else:
                pic = {'think': PICS['think_base'], 'idea': PICS['idea_base']}.get(worm, PICS['worker_base'])
                pic += self.picset
            self.panel.set('confirm.p_worm.pic', pic)
        self.panel.vis('confirm', 'p_worm', worm)
        # the body text box lies under the choice buttons: hidden while they show, or its repaint wipes them out
        # (test printer, 2026-11-16: only the title and Cancel were to be seen)
        self.panel.vis('confirm', 't_body', not choices)
        self.render_confirm_opt()
        self.cover_confirm_buttons()
        self.render_confirm_choices()
        if choices:                                    # once more when the panel has surely built the page
            asyncio.get_event_loop().call_later(CHOICE_REDRAW, self.render_confirm_choices)
        if option:                                     # the same for the check box: the page build painted over it
            seq = self.confirm_seq                     # and the input shaper's warm-up box never showed (2026-11-18)
            asyncio.get_event_loop().call_later(
                CHOICE_REDRAW, lambda: self.confirm_seq == seq and self.render_confirm_opt())
        if worm and self.free:                       # and for the bookworm, which is drawn there too
            asyncio.get_event_loop().call_later(CHOICE_REDRAW, self.look_worm, self.confirm_seq)

    def confirm_left(self, seq):
        if getattr(self, 'confirm_seq', 0) == seq and self.panel.current_page not in ('confirm', 'saver', 'kbd'):
            no = self.pending_no if getattr(self, 'pending_no_leave', False) else None
            if no:
                log.info('confirm: left without an answer -- taken as No (put off)')
            elif self.pending or self.pending_no:
                log.info('confirm: left without an answer -- the question is dropped')
            self.pending = self.pending_no = self.pending_guard = None
            self.pending_no_leave = False
            if no:
                # the maintenance reminder: dropped without its snooze, it was due and not put off a minute later
                # and came back with its beep every minute (review 2026-11-27)
                no()

    async def yes_run(self, act):
        """the action of a "Yes". Most show a page or a notice of their own at once; one that waits (cancelling a print,
        the privacy mode) left the question standing as if the tap had been lost (2027-01-02)"""
        seq = getattr(self, 'confirm_seq', 0)
        timer = asyncio.get_event_loop().call_later(YES_NOTE, self.yes_note, seq)
        try:
            await act()
        finally:
            timer.cancel()
            # over without a page of its own: the note must not stay
            if (getattr(self, 'yes_noted', None) == seq == getattr(self, 'confirm_seq', 0)
                    and self.panel.current_page == 'confirm'):
                self.panel.goto(self.confirm_back)

    def yes_note(self, seq):
        """the answered question turns into "One moment": same title, same confirm_seq (the action may compare it), and
        "Close" in place of "No" -- the action goes on without the page"""
        if getattr(self, 'confirm_seq', 0) != seq or self.panel.current_page != 'confirm':
            return
        self.yes_noted = seq
        self.pending_no = None                         # "Close" is no No any more: the action runs
        self.confirm_opt = None
        self.render_confirm_opt()
        self.panel.set('confirm.t_body.txt', self.msg('cf_wait'))
        self.panel.set('confirm.b_no.txt', self.msg('pr_close'))
        self.panel.vis('confirm', 'b_yes', False)
        self.cover_confirm_buttons()

    def guard_passes(self):
        """the answer to a question came: is what it was asked under still true (confirm's guard=)? True = run it"""
        guard, self.pending_guard = getattr(self, 'pending_guard', None), None
        if guard is None:
            return True
        seq = getattr(self, 'confirm_seq', 0)
        if guard():
            return True
        log.warning('confirm: answered too late -- what it was asked under no longer holds, nothing is run')
        if getattr(self, 'confirm_seq', 0) == seq:     # refused without a notice of its own: back where it came from
            self.panel.goto(self.confirm_back)
        return False

    # The shapes of the buttons are part of the page picture, so a hidden button leaves an empty shape behind (on
    # the view page an orange "Save" with no label, audit 2026-11-12). The host paints what lies around it over it
    # (boxes as in the panel firmware's layout); showing the button again draws it from the picture. Two pixels more
    # on every side: the outline of a button lies half outside its box.
    HIDDEN_COVERS = {'confirm': (('b_no', (156, 314, 238, 76), 'card'), ('b_yes', (406, 314, 238, 76), 'card')),
                     'view': (('b_va', (478, 398, 154, 76), 'bg'),),
                     'mcuhelp': (('b_no', (394, 370, 184, 76), 'card'),)}

    def cover_hidden_buttons(self):
        page = self.panel.current_page
        for name, box, colour in self.HIDDEN_COVERS.get(page, ()):
            if self.panel.desired.get((page, name, 'vis')) == '0':
                self.panel.command('fill %d,%d,%d,%d,%d' % (box + (self.colour(colour),)))

    cover_confirm_buttons = cover_hidden_buttons

    # A check box on the confirm page, drawn by the host (no component for it in the display firmware): a tap
    # inside CONFIRM_OPT arrives as a touch frame and flips the setting. The body text keeps to three lines.
    CONFIRM_OPT = (160, 250, 480, 46)

    def render_confirm_opt(self):
        opt = getattr(self, 'confirm_opt', None)
        if self.opt_native():                      # 0.6.7: components, set like any other (no drawing, no flicker)
            for name in ('t_opt', 'p_opt'):            # the box last: refreshing its text repaints the body under both
                self.panel.vis('confirm', name, bool(opt))
            if opt:
                key, name, default = opt
                on = bool(self.settings.get(name, default))
                base = PICS['maint_base'] + self.picset * PICS['maint_stride']
                self.panel.set('confirm.p_opt.pic', base + (9 if on else 8))     # the maintenance check boxes
                self.panel.set('confirm.t_opt.txt', self.msg(key))
                if self.panel.current_page == 'confirm':
                    for name in ('t_opt', 'p_opt'):     # on top again: a new body text repaints the box under them
                        self.panel.command('ref %s' % name)
            return
        if not opt or self.panel.current_page != 'confirm':
            return
        key, name, default = opt
        on = bool(self.settings.get(name, default))
        x, y, w, h = self.CONFIRM_OPT
        c = self.colour
        bx, by, s = x + 4, y + 5, 36
        cmds = ['fill %d,%d,%d,%d,%d' % (x, y, w, h, c('card')),
                'fill %d,%d,%d,%d,%d' % (bx, by, s, s, c('accent_hi')),
                'fill %d,%d,%d,%d,%d' % (bx + 3, by + 3, s - 6, s - 6, c('accent_hi') if on else c('card'))]
        if on:                                     # a white tick, 3 px wide
            for d in (-1, 0, 1):
                cmds += ['line %d,%d,%d,%d,%d' % (bx + 8, by + 18 + d, bx + 15, by + 26 + d, c('on')),
                         'line %d,%d,%d,%d,%d' % (bx + 15, by + 26 + d, bx + 29, by + 10 + d, c('on'))]
        cmds.append(views.xstr(bx + s + 14, y, w - s - 18, h, self.msg(key), c('text'), xcen=0))
        for cmd in cmds:
            self.panel.command(cmd)

    def confirm_opt_hit(self, x, y):
        bx, by, w, h = self.CONFIRM_OPT
        return bx <= x <= bx + w and by - 4 <= y <= by + h + 4

    # Large choice buttons on the confirm page, drawn by the host like the check box: the body area (t_body, 492 x
    # 150 under the title) holds up to three, side by side; a release inside one arrives as a touch frame.
    # First use: the temperature for loading / unloading filament (2026-11-16: three buttons, not a list).
    CHOICE_AREA = (154, 160, 492, 136)
    CHOICE_GAP = 18

    def confirm_choice_boxes(self):
        n = len(self.confirm_choices[0]) if getattr(self, 'confirm_choices', None) else 0
        if not n:
            return []
        x, y, w, h = self.CHOICE_AREA
        bw = (w - (n - 1) * self.CHOICE_GAP) // n
        return [(x + i * (bw + self.CHOICE_GAP), y, bw, h) for i in range(n)]

    def render_confirm_choices(self):
        if not getattr(self, 'confirm_choices', None) or self.panel.current_page != 'confirm':
            return
        c = self.colour
        label = c('bg') if self.theme == 1 else c('on')     # white on Unleashed's blue, dark on Graphit's amber
        x0, y0, w0, h0 = self.CHOICE_AREA
        cmds = ['fill %d,%d,%d,%d,%d' % (x0, y0, w0, h0, c('card'))]
        for (x, y, w, h), (big, small) in zip(self.confirm_choice_boxes(), self.confirm_choices[0]):
            cmds += self.translate.round_box(x, y, w, h, self.translate.colour('accent')) if self.painted else [
                'fill %d,%d,%d,%d,%d' % (x, y, w, h, c('accent'))]
            cmds += [views.xstr(x, y + 16, w, 50, big, label, font=FONT_BIG),
                     views.xstr(x + 4, y + 72, w - 8, 44, small, label, font=FONT_SMALL)]
        for cmd in cmds:
            self.panel.command(cmd)

    # A progress page for long jobs (loading / unloading filament, the input shaper): the confirm page with the
    # worker worm, a title, one status line and a bar drawn by the host under it; "Hide" goes back and the job runs
    # on. prog_show() opens or updates it -- updates only rewrite the line and the bar, no page change, no flicker.
    # 2026-11-16: a "please wait" page with a progress bar, and a status while loading heats.
    # The bar lies in the gap between the body text (146..296) and the buttons (316): a new status line repaints the
    # text box only, so the bar is drawn once and then only grows (no repaint, no flicker -- test printer 2026-11-16).
    PROG_BAR = (164, 300, 472, 12)

    def prog_show(self, title, line, frac=None, back='home', done=False):
        if self.panel_has('progress'):
            self.prog_show_page(title, line, frac, back, done)
            return
        if not getattr(self, 'prog_shown', False):
            if getattr(self, 'prog_hidden', False):
                return                                       # hidden by the user: the job runs on, no page
            self.confirm(title, line, yes=False, no=self.prog_hide, no_label=self.msg('lvl_hide'), worm='work')
            self.confirm_back = back
            self.prog_shown, self.prog_frac, self.prog_line, self.prog_drawn = True, None, None, None

            def again():                               # once more when the panel has surely built the page
                if self.prog_shown and self.prog_frac is not None and self.panel.current_page == 'confirm':
                    self.prog_drawn = None
                    self.prog_bar(self.prog_frac)
            asyncio.get_event_loop().call_later(CHOICE_REDRAW, again)
        elif self.panel.current_page != 'confirm':
            return                                     # the page was left: no reopening, the job runs on
        self.panel.set('confirm.t_title.txt', title)
        if line != self.prog_line:
            self.panel.set('confirm.t_body.txt', line)
            self.prog_line = line
        if done:
            self.panel.set('confirm.b_no.txt', self.msg('pr_close'))
        if frac is not None:
            self.prog_bar(max(0.0, min(1.0, frac)))

    def prog_bar(self, frac):
        """the track once, then only the part that grew (a shrinking bar -- a new job -- draws it all again)"""
        x, y, w, h = self.PROG_BAR
        c = self.colour
        fw = int(round((w - 4) * frac))
        drawn = getattr(self, 'prog_drawn', None)
        if drawn is None or fw < drawn:
            for cmd in ('fill %d,%d,%d,%d,%d' % (x, y, w, h, c('card_line')),
                        'fill %d,%d,%d,%d,%d' % (x + 2, y + 2, w - 4, h - 4, c('deep'))):
                self.panel.command(cmd)
            drawn = 0
        if fw > drawn:
            self.panel.command('fill %d,%d,%d,%d,%d' % (x + 2 + drawn, y + 2, fw - drawn, h - 4, c('accent')))
        self.prog_drawn = fw
        self.prog_frac = frac

    def prog_show_page(self, title, line, frac, back, done):
        """display 0.6.6: the page `progress` -- title, status line and the panel's own bar j0 are components, so an
        update is a text and a value, nothing is drawn by the host (2026-11-16: no build-up, no flicker)"""
        p = self.panel
        if not getattr(self, 'prog_shown', False):
            if getattr(self, 'prog_hidden', False):
                return
            self.prog_shown, self.prog_back = True, back
            p.set('progress.b_hide.txt', self.msg('lvl_hide'))
            p.set('progress.j0.val', 0)
            p.set('progress.t_title.txt', title)
            p.set('progress.t_st.txt', line)
            p.goto('progress')
        elif p.current_page != 'progress':
            return                                     # the page was left: no reopening, the job runs on
        p.set('progress.t_title.txt', title)
        p.set('progress.t_st.txt', line)
        if done:
            p.set('progress.b_hide.txt', self.msg('pr_close'))
        if frac is not None:
            p.set('progress.j0.val', int(round(max(0.0, min(1.0, frac)) * 100)))

    def prog_hide(self):
        self.prog_shown, self.prog_hidden = False, True

    def prog_start(self):
        """a new job: its progress page may show again (a Hide only lasts for one job)"""
        self.prog_shown = self.prog_hidden = False
        self.prog_gen = getattr(self, 'prog_gen', 0) + 1

    def prog_end(self, close_to=None):
        """the job is over; close_to: a page to return to by itself after PROG_CLOSE (a job that went well -- an
        error stays up with Close). Only if the progress page is still the question on the panel."""
        shown, self.prog_shown = getattr(self, 'prog_shown', False), False
        if not (close_to and shown):
            return
        seq, gen = self.confirm_seq if hasattr(self, 'confirm_seq') else 0, getattr(self, 'prog_gen', 0)
        page = 'progress' if self.panel_has('progress') else 'confirm'

        def close():
            if getattr(self, 'prog_gen', 0) != gen or self.panel.current_page != page:
                return                                 # a new job, or the owner went elsewhere
            if page == 'confirm':
                if self.confirm_seq != seq:
                    return
                self.panel.drop('confirm')
                self.pending = self.pending_no = None
            self.panel.goto(close_to)
        asyncio.get_event_loop().call_later(PROG_CLOSE, close)

    # Pages a display firmware brought in later: the host uses them only when the panel says it has them (the
    # version it reports at start, boot.va_ver); an older panel keeps the host-drawn stand-ins.
    PAGE_SINCE = {'filtemp': (0, 6, 6), 'progress': (0, 6, 6), 'zpick': (0, 6, 9)}

    def panel_has(self, page):
        if page not in self.panel.pages:
            return False
        since = self.PAGE_SINCE.get(page)
        return not since or self.panel_fw_at_least(since)

    def panel_fw_at_least(self, version):
        try:
            return tuple(int(x) for x in str(getattr(self, 'panel_fw', '') or '').strip().split('.')[:3]) >= version
        except ValueError:
            return False

    def filtemp_slots_native(self):
        """display 0.6.9: filtemp has a row of four slot check boxes (p_c1-4 + t_c1-4, hidden by its preinit)"""
        return self.panel_has('filtemp') and self.panel_fw_at_least((0, 6, 9))

    def opt_native(self):
        """display 0.6.7: the confirm page's check box is a picture + a text of its own (p_opt, t_opt)"""
        return self.panel_fw_at_least((0, 6, 7)) and self.panel.exists('confirm', 'p_opt')

    def confirm_choice_hit(self, x, y):
        for i, (bx, by, w, h) in enumerate(self.confirm_choice_boxes()):
            if bx <= x <= bx + w and by <= y <= by + h:
                return i
        return None

    def spawn(self, coro):
        task = asyncio.ensure_future(coro)
        task.add_done_callback(lambda t: t.cancelled() or not t.exception() or
                               log.error('task failed: %r', t.exception()))
        return task

    # ------------------------------------------------------------------ moonraker
    async def on_connect(self):
        self.spawn(self.load_printer_name())
        self.spawn(self.webui_lang_sync())             # a language chosen before this existed, or while offline
        info = await self.mr.call('server.info')
        self.klippy = info.get('klippy_state')
        if self.klippy != 'ready':
            self.print_cache_drop()            # Klipper restarted while Moonraker was away: that print is over
        self.boot_bar_stage(BOOT_BAR['moonraker'])
        if self.klippy == 'startup':
            self.boot_bar_stage(BOOT_BAR['klippy'])
        if self.klippy == 'ready':
            self.boot_bar_done()
            if getattr(self, 'klippy_dialog', None):  # a trouble dialog from before the reconnect: Klipper is fine
                self.klippy_back()
            await self.subscribe()
            self.mcu_request_check_soon()             # the kit asks for an MCU flash after its update?
            self.shaper_offer_soon()                  # a fresh install: the input shaper before the first print
        elif self.klippy in ('shutdown', 'error'):
            await self.klippy_trouble()
        else:
            self.spawn(self.klippy_watch())

    async def subscribe(self):
        try:
            objs = (await self.mr.call('printer.objects.list')).get('objects', [])
        except Exception:
            objs = []
        self.objects = objs
        if getattr(self, 'restart_chime', False):
            self.restart_chime = False
            self.startup_beep()
        subs = {'extruder': ['temperature', 'target'], 'heater_bed': ['temperature', 'target'],
                'print_stats': ['state', 'print_duration', 'filename', 'info', 'message', 'filament_used'],
                'display_status': ['progress'], 'virtual_sdcard': ['progress'],
                'idle_timeout': ['state'],
                'toolhead': ['homed_axes', 'position', 'axis_minimum', 'axis_maximum', 'max_accel'],
                'gcode_move': ['gcode_position', 'homing_origin', 'speed_factor', 'extrude_factor'],
                'fan': ['speed']}
        if 'motion_report' in objs:
            subs['motion_report'] = ['live_velocity']           # print page
        for o in objs:
            if o.startswith(('filament_switch_sensor', 'filament_motion_sensor')):
                subs[o] = ['filament_detected']
            elif o.startswith(('fan_generic ', 'heater_fan ', 'controller_fan ', 'temperature_fan ')):
                subs[o] = ['speed']                             # fans page
            elif o.startswith('output_pin ') and 'fan' in o.lower():
                subs[o] = ['value']                             # the Arco's aux fan (fan_assist)
            elif o == 'output_pin chamber_light':
                subs[o] = ['value']                             # the light, owned by Klipper (light.KlipperLight)
        self.chamber = self.chamber_source(objs)
        if self.chamber and not self.chamber.startswith('moonraker '):
            subs[self.chamber] = ['temperature']
        if 'unbound_soak' in objs:
            subs['unbound_soak'] = ['waiting', 'goal', 'counted']   # the heat soak's rest, on the progress pages
        if 'unbound_filecheck' in objs:
            subs['unbound_filecheck'] = ['pending', 'reasons']       # the question before a print starts
        if 'gcode_macro _UNBOUND_BED_SOAK' in objs:
            subs['gcode_macro _UNBOUND_BED_SOAK'] = ['seconds']       # the soak switch on the temperature page
        if 'save_variables' in objs:
            subs['save_variables'] = ['variables']
        self.ams_obj = 'arco_ams' if 'arco_ams' in objs else None
        if self.ams_obj:
            subs[self.ams_obj] = AMS_FIELDS
        if 'gcode_macro M600' in objs:
            subs['gcode_macro M600'] = ['filament_change', 'stage']    # the steps of a manual colour change
        if 'gcode_macro CLEAN_IDLERS' in objs:
            subs['gcode_macro CLEAN_IDLERS'] = ['running', 'pass', 'side']   # idler cleaning from the maint page
        # the stored [probe] z_offset, once per Klipper start (it changes only with a restart), before the first
        # merge renders the Z offset fields -- configfile is large, so it is queried, not subscribed
        await self.load_probe_z()
        res = await self.mr.call('printer.objects.subscribe', {'objects': subs})
        self.merge(res.get('status', {}))
        await self.startup_quiet()
        if 'output_pin chamber_light' in objs:
            await self.light_at_boot()
            await self.light_back()

    def on_notify(self, method, params):
        if method == 'notify_status_update' and params:
            self.merge(params[0])
        elif method == 'notify_klippy_ready':
            self.print_cache_drop()            # a Klipper that just became ready prints nothing yet
            self.klippy = 'ready'
            self.klippy_back()
            # a Klipper restart (RESTART, FIRMWARE_RESTART, SAVE_CONFIG, the service) shows no loading screen, so
            # the chime waited for Klipper's own 45 s fallback (2026-11-22: "comes very late"): play it as
            # soon as the macros are known. On the boot page the full bar plays it, as before; the macro sounds
            # once per Klipper start either way.
            if self.panel.current_page != 'boot' and not getattr(self, 'boot_beep', False):
                self.restart_chime = True
            self.spawn(self.subscribe())
            self.mcu_request_check_soon()
            self.shaper_offer_soon()
            self.fw_ask_soon()
        elif method == 'notify_klippy_shutdown':
            self.klippy = 'shutdown'
            self.light_remember()
            self.spawn(self.klippy_trouble())
        elif method == 'notify_klippy_disconnected':
            self.print_cache_drop()
            self.klippy = 'disconnected'
            self.light_remember()
            self.save_gone()                     # a SAVE_CONFIG's restart: its progress page says so
            self.zt_close()                      # a Z offset test question has nobody left to answer it
            self.spawn(self.klippy_watch())
        elif method == moonraker.LOST:
            self.klippy = 'offline'
        elif method == 'notify_gcode_response' and params:
            if str(params[0]).lstrip('/ ').startswith(TEXTS_TRIGGER):
                self.texts_command(str(params[0]).lstrip('/ ')[len(TEXTS_TRIGGER):].strip())
            elif str(params[0]).lstrip('/ ').startswith(ownlook.LOOK_TRIGGER):
                self.look_command(str(params[0]).lstrip('/ ')[len(ownlook.LOOK_TRIGGER):])
            elif str(params[0]).lstrip('/ ').startswith(self.DISPLAY_TRIGGER):
                self.display_command(str(params[0]).lstrip('/ ')[len(self.DISPLAY_TRIGGER):].strip())
            elif str(params[0]).lstrip('/ ').startswith(self.MANUAL_TRIGGER):     # multicolour without AMS
                self.manual_command(str(params[0]).lstrip('/ ')[len(self.MANUAL_TRIGGER):].strip())
            elif str(params[0]).lstrip('/ ').startswith(self.ZT_TRIGGER):         # the Z offset test print
                self.zt_command(str(params[0]).lstrip('/ ')[len(self.ZT_TRIGGER):].strip())
            self.console_add(str(params[0]))
            self.job_response(str(params[0]).lstrip('/ ').strip())
            self.print_response(str(params[0]).lstrip('/ ').strip())   # AMS change, the print start page
            self.calib_response(str(params[0]))
            self.view_response(str(params[0]))
        elif method == 'notify_update_response' and params:
            if getattr(self, 'upd_prog', None):
                self.update_progress(params[0] or {})
                return
            line = (params[0] or {}).get('message', '').strip()
            if line and self.panel.current_page == 'confirm':
                self.panel.set('confirm.t_body.txt', line[-120:])

    def soak_rest(self):
        """(line, share done 0..1) while the heat soak after M190 waits, else None (unbound_soak, 2026-11-30: the
        progress pages said "Homing" or nothing for the six minutes)"""
        s = self.state.get('unbound_soak') or {}
        goal = int(s.get('goal') or 0)
        if not s.get('waiting') or goal <= 0:
            return None
        done = max(0, min(goal, int(s.get('counted') or 0)))
        rest = goal - done
        return self.msg('soak_left', rest // 60, rest % 60), done / float(goal)

    def merge(self, status):
        before = self.state.get('print_stats', {}).get('state')
        for obj, fields in status.items():
            self.state.setdefault(obj, {}).update(fields or {})
        self.render_home()
        if 'output_pin chamber_light' in status:
            self.render_light()
        if ('save_variables' in status or 'gcode_macro _UNBOUND_BED_SOAK' in status) \
                and self.panel.current_page == 'temps':
            self.render_soak()               # the heat soak switch, as UNBOUND_HEAT_SOAK left it
        if 'arco_ams' in status and self.panel.current_page == 'ams':
            self.render_ams()
        if 'arco_ams' in status:
            self.ams_mute_for()              # from when the AMS went silent (Home's hint), on any page
            self.render_ams_lights(force=False)
        self.slot_watch()                    # a spool put into / taken out of an AMS slot: the material question
        if 'extruder' in status:
            self.job_temp()                  # a load / unload heating: its progress page follows the nozzle
            self.pid_temp()                  # the nozzle PID: heating, then the peaks of the swing
        if 'extruder' in status or 'heater_bed' in status or 'unbound_soak' in status:
            self.probe_temp()                # mesh / bed screws heating (and the soak) before they probe
            self.zt_temp()                   # the Z offset test print heating: its progress page follows
        if 'gcode_macro CLEAN_IDLERS' in status:
            self.idler_view()                # idler cleaning: the pass count, the end of the loop
        page = self.panel.current_page
        if page == 'move' and ('toolhead' in status or 'gcode_move' in status):
            self.render_move()
        elif page == 'temps':
            self.render_temps()
        elif page == 'calib' and ('gcode_move' in status or 'toolhead' in status):
            self.render_calib()
        elif page == 'filament':
            self.render_filament()
        elif page == 'fans' and any('fan' in o.lower() for o in status):
            self.render_fans()
        after = self.state.get('print_stats', {}).get('state')
        self.print_status(status, before, after)
        if after != before and after in ('paused', 'error', 'complete', 'cancelled'):
            self.wake_saver()            # a pause, an error or the end of a print wakes the panel
            if after == 'error':
                self.signal('error')
            elif after == 'paused' and before == 'printing':
                self.signal('attention')                 # a pause, M600's filament change too
            elif after == 'complete' and before == 'printing':
                self.signal('end')

    def render_home(self):
        if self.machine:
            return self.machine_home()
        if self.big:
            return self.big_home()

        def pair(obj):
            d = self.state.get(obj, {})
            if d.get('temperature') is None:
                return '-'
            return '%d / %d°' % (round(d['temperature']), round(d.get('target') or 0))
        self.panel.set('home.t_noz.txt', pair('extruder'))
        self.panel.set('home.t_bed.txt', pair('heater_bed'))
        ch = self.state.get(getattr(self, 'chamber', None) or '', {}).get('temperature')
        self.panel.set('home.t_cham.txt', '%d°' % round(ch) if ch is not None else '-')
        self.render_bars()

    # ------------------------------------------------------------------ panel frames
    def on_frame(self, frame):
        if self.fw_frame(frame):                 # the panel shows none of our pages (first start of a fresh install)
            return
        if frame.kind in ('page', 'event', 'xy', 'touch', 'wake'):
            self.last_touch = time.monotonic()
        if frame.kind == 'wake':
            self.asleep = False
            if self.saver:
                self.wake_saver()
            return
        if frame.kind == 'xy' and frame.pressed and self.settings.get('click', False) and not self.saver:
            self.panel.command('beep %d' % int(self.settings.get('click_ms', CLICK_MS)))
        if (frame.kind == 'xy' and not frame.pressed and self.saver and not self.locked
                and self.panel.current_page == 'saver'):
            self.wake_saver()            # a tap on the clock or the worm (components swallow the page's touch event)
            return
        if frame.kind == 'xy':
            self.edge_touch(frame)
        if frame.kind == 'xy' and not frame.pressed and self._kbar and self.klippy_bar_hit(frame.x, frame.y):
            self.klippy_bar_tap()
        if (frame.kind == 'xy' and not frame.pressed and self.panel.current_page == 'theme'
                and self.saver_pick_hit(frame.x, frame.y)):
            kinds = list(SAVER_KINDS)
            self.settings.set('saver_kind', kinds[(kinds.index(self.saver_kind()) + 1) % len(kinds)])
            self.render_saver_pick()
        if (frame.kind == 'xy' and not frame.pressed and self.panel.current_page == 'settings'
                and self.light_boot_hit(frame.x, frame.y)):
            self.settings.set('light_boot', not self.settings.get('light_boot', False))
            self.render_light_boot()
        if (frame.kind == 'xy' and not frame.pressed and getattr(self, 'confirm_opt', None) and not self.opt_native()
                and self.panel.current_page == 'confirm' and self.confirm_opt_hit(frame.x, frame.y)):
            _, name, default = self.confirm_opt
            self.settings.set(name, not self.settings.get(name, default))
            self.render_confirm_opt()
        if (frame.kind == 'xy' and not frame.pressed and getattr(self, 'confirm_choices', None)
                and self.panel.current_page == 'confirm'):
            i = self.confirm_choice_hit(frame.x, frame.y)
            if i is not None:
                _, on_choice = self.confirm_choices
                self.confirm_choices = None
                self.panel.drop('confirm')
                self.pending = self.pending_no = None
                if self.guard_passes():
                    self.spawn(on_choice(i))
        if frame.kind == 'page':
            self.panel.page_detected(frame.page)
        elif frame.kind == 'event':
            page, _, action = frame.value.partition(':')
            if action in ('open', 'info') or frame.value == 'wifi:list':    # what the pages send when they open
                self.panel.page_named({'fil': 'filament', 'print': 'printing'}.get(page, page))
            self.handle(frame.value)
        elif frame.kind in ('string', 'number'):
            self.panel_answer(frame)
        elif frame.kind == 'overflow':
            self.panel.lost()
        elif frame.kind == 'invalid_variable':
            self.panel_error(frame)
        elif frame.kind == 'ready' or (frame.kind == 'raw' and frame.raw == b'\x00\x00\x00'):
            log.warning('panel (re)started')
            self.ask_drop_all('panel restarted')
            self.panel.forget_all()
            self.init_panel(panel_restart=True)

    def uart_back(self):
        """the UART is open again after a read error (SerialLink.on_reopen): the commands of those seconds were
        dropped while the panel model took them as sent. The panel itself kept running, so no boot bar: the same
        way as for a restarted host -- forget what was sent, set the panel up, `sendme` names its page"""
        log.warning('panel UART open again: sending everything anew')
        self.ask_drop_all('UART open again')
        self.panel.forget_all()
        if getattr(self, 'fw_notice_on', False):
            self.fw_notice()                     # "preparing the display update": drawn again, nothing else
            return
        self.init_panel()

    def init_panel(self, panel_restart=False):
        self.fw_unknown = False
        self.saver = self.asleep = False
        # a panel left asleep by the screensaver (a restarted host) answers nothing until it is woken
        self.panel.command('sleep=0')
        if self.fresh_boot() or panel_restart:
            # the printer just booted but the panel kept its power and still shows whatever it showed before (the
            # saver): start it over like a power-on, with the bar following the real start-up (boot_bar). The panel
            # restarted on its own (a flash, a power dip) while the printer runs: its boot bar now crawls for a minute
            # (tm0 at 1200 ms) -- take it over too, and finish it at once when Klipper is ready (2026-11-09)
            self.boot_bar_start()
        else:
            # only arcoscreen restarted: the panel may still sit on the loading screen with its timer stopped by the
            # last host (test printer, 2026-11-16: after the display flash, held there for good) -- the `sendme` below tells
            self.boot_check_pending = True
        self.panel.command('bkcmd=0')
        self.panel.command('sendxy=1')                 # touch frames: the screensaver knows when the panel was used
        if self.settings.get('brightness') is not None:   # the panel starts at its default: restore the user's
            self.panel.command('dim=%d' % self.brightness)
        if panel_restart:
            # maybe a new firmware, from the USB update: it was taken for the old one until the next start of this service,
            # and the Move page got its lines in the older map's scale (2026-12-27). Before the design: its colours and
            # the way pages are drawn depend on the version
            self.fw_ask_version()
        self.get('boot.va_theme.val', self.theme_from_panel)
        self.get('boot.va_lang.val', self.lang_from_panel)
        self.panel.command('sendme')
        self.render_status(force=True)

    FRESH_BOOT = 180.0                   # s of system uptime that still count as "the printer is starting"

    def fresh_boot(self):
        try:
            with open('/proc/uptime') as f:
                return float(f.read().split()[0]) < self.FRESH_BOOT
        except (OSError, ValueError, IndexError):
            return False

    @property
    def brightness(self):
        b = self.settings.get('brightness')
        return max(DIM_MIN, min(100, b)) if isinstance(b, int) else 100

    def set_brightness(self, value):
        """the settings slider was released (its minval keeps it at DIM_MIN or more; an old HMI may not)"""
        if not isinstance(value, int):
            return
        self.settings.set('brightness', max(DIM_MIN, min(100, value)))
        if value < DIM_MIN:
            self.panel.command('settings.h_dim.val=%d' % DIM_MIN)
            self.panel.command('dim=%d' % DIM_MIN)

    def lang_from_panel(self, value):
        if isinstance(value, int) and 0 <= value < len(LANGS) and LANGS[value] != self.lang:
            self.settings.set('lang', LANGS[value])
            self.spawn(self.webui_lang_sync())         # Mainsail and Fluidd follow (ownwebui)

    def theme_from_panel(self, value):
        if not isinstance(value, int) or not 0 <= value < len(THEMES):
            return
        before = self.theme
        if value != before:
            self.settings.set('theme', value)
            self.look_changed()
            self.render_status(force=True)
        elif self.free:                                # its colours are gone after a restart of the panel
            self.look_changed()

    def render_light(self, page=None):
        """the light button shows a white-filled bulb while the light is on: its crop picture is switched to the
        lit sheet; off, it goes back to the page's own picture (the preinit sets that on every page change)"""
        page = page or self.panel.current_page
        if not page or 'b_light' not in own_hmi.OBJECTS.get(page, ()):
            return
        if self.light and self.light.on:
            self.panel.command('b_light.picc=%d' % (PICS['light_on_base'] + self.picset))
        else:
            self.panel.command('b_light.picc=%s.pic' % page)

    async def toggle_light(self):
        if await self.light.set(not self.light.on):
            self.render_light()

    # ------------------------------------------------------------------ the light at system start
    # (2026-11-14) a switch on the settings page, in the brightness card right of its title: with it on, the
    # light goes on once per system start, as soon as Klipper is ready -- not again after a Klipper restart or an
    # arcoscreen restart (the boot id tells them apart). Off (the default) leaves the light as Klipper starts it: off.
    LIGHT_BOOT = (268, 56, 178, 52)
    BOOT_ID = '/proc/sys/kernel/random/boot_id'

    def boot_id(self):
        try:
            with open(self.BOOT_ID) as f:
                return f.read().strip() or None
        except OSError:
            return None

    async def light_at_boot(self):
        bid = self.boot_id()
        if not bid or self.settings.get('light_boot_id') == bid:
            return
        self.settings.set('light_boot_id', bid)       # this start is handled, whatever the switch says
        if self.settings.get('light_boot', False) and self.light and not self.light.on:
            log.info('light on at system start')
            if await self.light.set(True):
                self.render_light()

    # (2026-11-20) a Klipper restart (RESTART, FIRMWARE_RESTART, SAVE_CONFIG, the service) starts the
    # output_pin at its value 0: the light went off although it was on. The state before Klipper went away is kept
    # here and put back once Klipper is ready again -- whatever the start switch says, a restart is no start.
    def light_remember(self):
        if getattr(self, 'light_keep', None) is None and isinstance(self.light, lightmod.KlipperLight):
            self.light_keep = self.light.on          # the shutdown comes first on a FIRMWARE_RESTART: that one counts

    async def light_back(self):
        keep, self.light_keep = getattr(self, 'light_keep', None), None
        if keep and self.light and not self.light.on:
            log.info('light on again after the Klipper restart')
            if await self.light.set(True):
                self.render_light()

    def render_light_boot(self):
        if self.panel.current_page != 'settings':
            return
        on = bool(self.settings.get('light_boot', False))
        x, y, w, h = self.LIGHT_BOOT
        c = self.colour
        s = 30
        bx, by = x, y + (h - s) // 2
        cmds = ['fill %d,%d,%d,%d,%d' % (x, y, w, h, c('card')),
                'fill %d,%d,%d,%d,%d' % (bx, by, s, s, c('accent_hi')),
                'fill %d,%d,%d,%d,%d' % (bx + 3, by + 3, s - 6, s - 6, c('accent_hi') if on else c('card'))]
        if on:                                     # a white tick, 3 px wide (the confirm option's, scaled)
            for d in (-1, 0, 1):
                cmds += ['line %d,%d,%d,%d,%d' % (bx + 7, by + 15 + d, bx + 12, by + 22 + d, c('on')),
                         'line %d,%d,%d,%d,%d' % (bx + 12, by + 22 + d, bx + 24, by + 8 + d, c('on'))]
        lines = self.msg('s_light_boot').split('\r')
        lh = 25
        ty = y + (h - lh * len(lines)) // 2
        for i, line in enumerate(lines):
            cmds.append(views.xstr(bx + s + 10, ty + i * lh, w - s - 10, lh, line, c('text'), xcen=0))
        for cmd in cmds:
            self.panel.command(cmd)

    SETUP_SHOWN = 'first-setup.shown'           # next to first-setup; scripts/arco-firstrun.sh reads it

    def setup_shown_stamp(self):
        """the first-run setup stands on the panel now: a stamp for the first start (2026-12-14). An answering
        panel alone does not prove that the setup can be reached (a loading screen that never ended); without
        this stamp, written in this boot, arco-firstrun.sh opens the phone portal after its wait. The folder is not
        made here: a first start that waits for it has its first-setup marker there, and a folder made by this
        stamp would change what else lands beside it (the shaper offer marker)."""
        path = self.fw_path(self.SETUP_SHOWN)
        if not os.path.isdir(os.path.dirname(path)):
            return
        try:
            with open(path, 'w') as f:
                f.write('%d\n' % int(time.time()))
        except OSError as e:
            log.warning('setup stamp: %s', e)

    def light_boot_hit(self, x, y):
        bx, by, w, h = self.LIGHT_BOOT
        return bx - 6 <= x <= bx + w and by <= y <= by + h

    def on_page_enter(self, page):
        self.mach = {}                          # nothing drawn on it yet (ownmachine.py)
        if page not in ('confirm', 'saver') and getattr(self, 'klippy_dialog', None):
            self.klippy_dialog = None           # the Klipper dialog was left or replaced by another page
        if getattr(self, 'boot_check_pending', False):
            self.boot_check_pending = False
            bar = getattr(self, 'boot_bar', None)
            if page == 'boot' and (not bar or bar['done']):
                log.info('panel found on the loading screen: taking the boot bar over')
                self.boot_bar_start()
        if page != 'boot' and getattr(self, 'boot_beep', False):
            self.startup_beep()                 # the loading screen reached 100 % and left
        if page == 'setup':
            self.setup_shown_stamp()
            self.first_setup_quiet()            # the panel went there by itself (ownboot.boot_bar_leave)
        if page == 'progress' and not getattr(self, 'prog_gen', 0):   # no job started since arcoscreen started
            # a progress page nobody here runs: arcoscreen was restarted during a job (test printer, 2026-11-20: unload all,
            # the page stood on "Homing" for good while the AMS finished) -- the job goes on in Klipper, the page goes
            log.info('panel found on a progress page without a job: back to the home page')
            self.panel.goto('home')
            return
        if self.light and self.light.on:
            self.render_light(page)
        if page == 'home':
            self._bars = None                   # the page starts with empty bars
            self.render_home()
            self.render_noams()
            self.update_resume_check()          # steps an update left for after its restart (update.py)
            self.first_setup_check()            # a fresh install: the first-run setup (ownfirmware.py)
            self.mcu_resume_check()             # an MCU flash waiting for the open toolhead / its power-cycle
            self.panel.set('home.t_time.txt', time.strftime('%H:%M'))
        if page == 'settings':
            self.render_sound()
            if self.settings.get('brightness') is not None:
                self.panel.set('settings.h_dim.val', self.brightness)
        if page == 'home':
            self.render_print_tile()
            self.render_ams_lights()
        if page == 'settings':
            self.render_saver_times()
            self.render_light_boot()
        if page == 'theme':
            self.render_saver_pick()
        if page in self.HIDDEN_COVERS:
            self.cover_hidden_buttons()      # the page came back by itself (after the saver): its picture is whole again
        if page == 'confirm':
            self.render_confirm_choices()
            if getattr(self, 'prog_shown', False) and getattr(self, 'prog_frac', None) is not None:
                self.prog_bar(self.prog_frac)
        if page == 'saver' and not self.saver:
            # the panel was on the saver already (host restarted, or the panel went there by itself): adopt it,
            # otherwise nobody updates its clock (2026-11-09)
            self.saver = True
            self.saver_since = self.saver_moved = time.monotonic()
            self.render_saver(move=False)
        if page != 'saver' and self.saver:
            # left by the panel itself (tap) or by a host page change (end of print, a dialog, a print started from
            # Mainsail): brightness and sleep come back either way (audit 2026-11-09)
            if self.asleep:
                self.panel.command('sleep=0')
                self.asleep = False
            self.panel.command('dim=boot.va_dim.val')
            self.saver = False
            self.locked = False
        if page not in ('confirm', 'saver', 'kbd') and (self.pending or self.pending_no):
            # the question was left without Yes or No (Home, Back, a page of the panel's own): it is over, or a
            # callback left behind kept the maintenance reminder away for good (audit 2026-11-26). Looked at a
            # moment later: a page frame still on its way from before the dialog opened must not drop the question
            seq = getattr(self, 'confirm_seq', 0)
            asyncio.get_event_loop().call_later(CONFIRM_LEFT, self.confirm_left, seq)
        self._kbar = None
        self.render_privacy(page)
        if page == 'wifi':
            self.render_wifi_chip()
        self.render_klippy_bar(page)

    def handle(self, text):
        log.info('panel event %s', text if not text.startswith('wifi:connect') else 'wifi:connect ***')
        page, _, rest = text.partition(':')
        action, _, arg = rest.partition(' ')
        key = '%s:%s' % (page, action)
        if action in ('open', 'info') and self.num_pending:     # system's preinit sends @system:info
            self.num_return(page)                      # back from the keyboard: read the value typed
        if page == 'lang':
            self.settings.set('lang', action)
            self.spawn(self.webui_lang_sync())         # the setup's choice: Mainsail and Fluidd follow (ownwebui)
        elif key == 'country:open':
            self.render_country()
        elif key == 'country:pick':
            self.list_event('country', '')
        elif key == 'tz:pick':
            self.list_event('tz', '')
        elif key == 'country:next':
            if not self.settings.get('country'):              # the preselected country, never touched
                self.spawn(self.set_country(countries.item(self.country_code(), 'en')))
        elif page == 'country':                             # an older HMI: @country:<item text>
            self.spawn(self.set_country(rest))
        elif page == 'tz':
            self.spawn(self.set_timezone(rest))
        elif key == 'setup:done':
            first = not self.settings.get('setup_done', False)    # Wi-Fi "Done" later on asks nothing
            self.settings.set('setup_done', True)
            self.first_setup_done()                               # a fresh install's setup is over
            if first:
                self.ask_printer_name()
        elif key in ('wifi:list', 'wifi:scan'):
            self.spawn(self.wifi_list(rescan=(action == 'scan')))
        elif key == 'wifi:prev':
            self.wifi.flip(-1)
        elif key == 'wifi:next':
            self.wifi.flip(+1)
        elif key == 'wifi:scroll':
            self.get('wifi.h_scroll.val', self.wifi.scroll_to)
        elif key == 'wifi:row':
            if (arg or '').isdigit():
                self.spawn(self.wifi.choose(int(arg) - 1))
        elif key == 'wifi:connect':
            self.spawn(self.wifi.connect(arg))
        elif key == 'system:info':
            self.spawn(self.system_info())
        elif key == 'system:usb':
            self.spawn(self.usb_update())
        elif key == 'system:update':
            self.spawn(self.system_update())
        elif key == 'system:factory_reset':
            self.spawn(self.factory_reset())
        elif key == 'home:ams':
            # the tile opens `ams` itself; without a connected AMS -- no arco_ams, or the AMS off or unplugged
            # (2026-11-21: extrude / retract were out of reach then) -- the plain filament page
            # (2026-12-14) an AMS connected but not answering (switched off, cable in) is none for loading either: the
            # filament page, whose Back then leads to the AMS page that says "not answering" -- so it stays reachable
            if not self.ams_usable():
                if self.panel.exists('filament', 'va_from'):
                    # 0: its back button goes home, 1: to `ams` (the panel's own page code)
                    self.panel.command('filament.va_from.val=%d' % (1 if self.ams_connected() else 0))
                self.panel.goto('filament')
        elif page == 'move':
            self.move_event(action, arg)
        elif page == 'temps':
            self.temps_event(action, arg)
        elif page == 'calib':
            self.calib_event(action, arg)
        elif page == 'fil':
            self.fil_event(action, arg)
        elif key == 'system:privacy':
            self.privacy_event()
        elif page == 'ams':
            self.ams_event(action, arg)
        elif key == 'home:chamber':
            self.list_event('sensors', '')                 # pick the chamber temperature source
        elif key == 'home:print':
            self.home_print()                          # file list, or the printing page while a print runs
        elif page == 'print':
            self.print_event(action, arg)
        elif page == 'tune':
            self.tune_event(action, arg)
        elif page == 'job':
            self.job_event(action, arg)
        elif page == 'view':
            self.view_event(action, arg)
        elif page == 'list':
            self.list_event(action, arg)
        elif page == 'update':
            self.update_event(action, arg)
        elif page in ('mcu', 'mcuflash'):         # the page's preinit sends @mcuflash:open
            self.mcu_event(action, arg)
        elif page == 'mcuhelp':
            self.mcu_help_event(action)
        elif page == 'filtemp':                   # temperature for loading / unloading (display 0.6.6)
            self.filtemp_event(action, arg)
        elif page == 'zpick':                     # Z offset test: which field (display 0.6.9)
            self.zpick_event(action, arg)
        elif page == 'progress':                  # progress page (display 0.6.6)
            if action == 'hide':
                self.prog_hide()
                self.panel.goto(getattr(self, 'prog_back', 'home'))
        elif page == 'sound':                     # the sound popup (display 0.6.4)
            self.sound_event(action, arg)
        elif page == 'fans':
            self.fans_event(action, arg)
        elif page == 'num':
            self.num_event(action, arg)
        elif page == 'files':
            self.files_event(action, arg)
        elif key == 'confirm:opt':                # display 0.6.7: the check box's own picture / text was tapped
            if getattr(self, 'confirm_opt', None):
                _, name, default = self.confirm_opt
                self.settings.set(name, not self.settings.get(name, default))
                self.render_confirm_opt()
        elif key == 'confirm:yes':
            self.panel.drop('confirm')
            act, self.pending = self.pending, None
            if act and self.guard_passes():
                self.spawn(self.yes_run(act))
            elif not act and not getattr(self, 'confirm_seq', 0):
                # (2027-01-02) a question from before this program started: what it asked about is gone, and "Yes" did
                # nothing at all. Never for a question of this run -- there it is the second tap on "Yes"
                log.info('confirm: Yes to a question from before the start of this program -- back')
                self.panel.goto(self.confirm_back)
        elif key == 'confirm:no':
            self.panel.drop('confirm')
            self.pending = None
            self.confirm_choices = None
            no, self.pending_no = self.pending_no, None
            if no:
                no()
            self.panel.goto(self.confirm_back)
        elif key == 'dialog:estop':
            self.spawn(self.mr.call('printer.emergency_stop'))
        elif key == 'nav:light' and self.light:
            self.spawn(self.toggle_light())
        elif key == 'settings:dim':
            self.get('settings.h_dim.val', self.set_brightness)
        elif key == 'settings:sleep':
            try:
                self.settings.set('sleep', int(arg or 0))
            except ValueError:
                log.warning('settings:sleep %r', arg)
            self.render_saver_times()
        elif key == 'settings:off':
            if arg in SCREEN_OFF_MODES:                         # an explicit mode keeps the time
                self.settings.set('screen_off', arg)
            else:                                               # the button: next standby choice
                cur = self.standby_choice()
                choices = list(SCREEN_OFF_CHOICES)
                mode, secs = choices[(choices.index(cur) + 1) % len(choices) if cur in choices else 0]
                self.settings.set('screen_off', mode)
                if secs:
                    self.settings.set('off_after', secs)
            self.render_saver_times()
        elif key in ('settings:click', 'settings:signals', 'settings:lock'):
            # click / signals: the two switches of a display before 0.6.4; signals sets errors and notices together
            if action == 'signals':
                on = not self.sound_on('error')
                self.settings.set('snd_error', on)
                self.settings.set('snd_hint', on)
            else:
                on = not self.settings.get(action, False)
                self.settings.set(action, on)
            self.render_sound()
            if on and action == 'signals':
                self.signal('attention')                  # a sample of what it sounds like
        elif page == 'theme':
            try:
                self.settings.set('theme', int(action))
            except ValueError:
                return
            self.look_changed()
            self.render_status(force=True)
            if self.wifi.networks:
                self.wifi.render()
        elif key == 'console:open':
            self.render_console()
            self.panel.set('console.b_krst.txt', self.msg('con_krst'))
            self.panel.set('console.b_frst.txt', self.msg('con_frst'))
        elif key in ('console:restart', 'console:fwrestart'):
            self.ask_restart(firmware=action == 'fwrestart')
        elif key == 'console:hist':
            self.console_history()
        elif key == 'console:send':
            self.spawn(self.console_send(arg))
        elif key == 'saver:wake':
            self.saver = self.asleep = self.locked = False
        elif key == 'saver:hint' and self.locked:
            self.panel.set('saver.t_info.txt', self.msg('lock_hint'))
        elif key == 'saver:unlocked':
            self.panel.set('saver.t_info.txt', self.msg('lock_release'))
        elif page == 'maint':
            self.maint_event(action, arg)
        else:
            log.info('event %s: nothing to do on the host (yet)', text)

    # ------------------------------------------------------------------ own texts (texts.py)
    def texts_applied(self):
        """new texts from the file: show them -- the current page is opened again (its preinit asks the host for its
        texts), unless a dialog, the keyboard or the screensaver is up"""
        page = self.panel.current_page
        self.render_status(force=True)
        if page and page not in ('confirm', 'kbd', 'saver', 'boot'):
            self.panel.goto(page)

    def texts_command(self, what):
        """from the UNBOUND_SCREEN_TEXTS_EXPORT / _RELOAD macros (RESPOND PREFIX=arcoscreen-texts)"""
        if what == 'export':
            try:
                path = self.texts.export()
                note = 'arcoscreen: texts written to %s' % os.path.basename(path)
            except OSError as e:
                note = 'arcoscreen: could not write the texts: %s' % e
        elif what == 'reload':
            self.texts.load()
            self.texts_applied()
            n = sum(len(v) for v in self.texts.overrides.values())
            note = 'arcoscreen: %d own texts loaded' % n
            if self.texts.problems:
                note += ', %d skipped (%s)' % (len(self.texts.problems), self.texts.problems[0])
        else:
            return
        log.info(note)
        self.spawn(self.texts_reply(note))

    async def texts_reply(self, note):
        script = 'RESPOND MSG="%s"' % note.replace('"', "'")
        try:
            await self.mr.call('printer.gcode.script', {'script': script}, timeout=10)
        except Exception as e:
            log.info('texts reply: %s', e)

    # ------------------------------------------------------------------ status icons
    def render_status(self, force=False):
        conn = (self.wifi.connected_ssid is not None and not self.wifi.no_address
                and not self.settings.get('privacy', False))
        sig = next((n['signal'] for n in self.wifi.networks if n.get('active')), 100)
        wifi = self.icon('wifi_off' if not conn else ('wifi_1' if sig < 40 else 'wifi_2' if sig < 70 else 'wifi_3'))
        ams = self.icon('ams_on' if self.ams_usable() else 'ams_off')     # a silent AMS is off (2026-12-14)
        usb = self.icon('usb_on' if self.usb_present() else 'usb_off')    # the mount table, not the stick (P4)
        status = (wifi, ams, usb)
        if status == self._last_status and not force:
            return
        self._last_status = status
        for p in STATUS_PAGES:
            self.panel.set('%s.p_wifi.pic' % p, wifi)
            self.panel.set('%s.p_ams.pic' % p, ams)
            self.panel.set('%s.p_usb.pic' % p, usb)

    def render_privacy(self, page):
        """privacy mode on: "Privacy mode on" in the top bar left of the Wi-Fi icon (drawn by the host after the page
        came up, so no component on 25 pages), and the System page's button shown pressed"""
        if not self.settings.get('privacy', False):
            return
        if page in STATUS_PAGES:
            right = 516 if page == 'printing' else 598      # the printing page has the lock button there
            self.panel.command(views.xstr(right - 240, 6, 240, 32, self.msg('priv_bar'),
                                          self.colour('accent_hi'), xcen=2))
        if page == 'system':
            self.panel.command('b_privacy.picc=b_privacy.picc2')

    def ask_printer_name(self):
        """end of the first-run setup: offer the printer name (Mainsail's general.printername) on the keyboard, the
        same field as System -> name; OK lands on the System page with the name, IP and .local address"""
        async def enter():
            name = self.panel.desired.get(('system', 't_v5', 'txt'), '').strip('"')
            if not name or name == '-':
                rc, out, _ = await self.cmd(['hostname'])
                name = out.strip() if rc == 0 else ''
            self.num_event('system', 'name')
            p = self.panel
            p.set('system.t_v5.txt', name)
            for c in ('kbd.va_pg.val=%d' % own_hmi.PAGES['system'], 'kbd.va_cmp.val=system.t_v5.id',
                      'kbd.va_layer.val=0', 'kbd.t_in.txt=system.t_v5.txt', 'kbd.t_in.pw=0'):
                p.command(c)
            p.goto('kbd')
        self.setup_finale_due = True                       # the last word of the first setup comes after the name
        self.confirm(self.msg('nm_t'), self.msg('nm_b'), action=enter, worm='idea', yes_label=self.msg('nm_yes'),
                     no_label=self.msg('nm_later'), no=lambda: self.spawn(self.setup_finale()))
        self.confirm_back = 'home'

    async def setup_finale(self):
        """once, at the end of the first setup: calibrate first, have fun (2026-11-10)"""
        if not getattr(self, 'setup_finale_due', False):
            return
        self.setup_finale_due = False
        await self.sleep(0.4)                               # after the page the name dialog returned to
        # The input shaper first, as the one question at the end (2026-11-19): Yes starts it at once. While
        # Klipper is not ready or an MCU flash is due (a fresh install from the factory system), nothing about calibrating is
        # offered here -- the flash comes first, and the shaper question follows on a quiet Klipper (shaper_offer).
        if not self.setup_can_calibrate():
            return
        if os.path.exists(self.fw_path(self.SHAPER_OFFER)):
            done = await self.shaper_calibrated()
            if done is not None:
                self.shaper_ask(done)
                if not done:
                    return

        async def calibrate():
            self.panel.goto('calib')
        self.confirm(self.msg('fin_t'), self.msg('fin_b'), action=calibrate, worm='idea',
                     yes_label=self.msg('fin_cal'), no_label=self.msg('fin_later'))
        self.confirm_back = 'home'

    def setup_can_calibrate(self):
        """the end of the setup may talk about calibrating: Klipper ready, no Klipper/MCU question, no flash due"""
        if self.klippy != 'ready' or getattr(self, 'mcu_run', None) or getattr(self, 'klippy_dialog', None):
            return False
        if self.mcu_state_load().get('stage'):
            return False
        req = self.mcu_request()
        return not (req and req != self.settings.get('mcu_request_seen'))

    WIFI_CHIP = (176, 7, 416, 30)          # x, y, w, h in the Wi-Fi page's top bar, between title and status icons
    WIFI_CHIP_FONT = {'lat': (16, 40), 'cjk': (4, 28)}   # (font, characters that fit): the Latin SemiBold 19 for
                                                        # Latin texts and ASCII names, font 4 for Chinese and the rest

    def render_wifi_chip(self):
        """Wi-Fi page: a pill in the top bar, green dot + "Connected to <network> (<IP>)", grey dot + "Not connected"
        (2026-11-09); drawn by the host (cirs + fill + xstr), so no component and no picture change.
        Privacy mode keeps its own bar text there instead."""
        if self.panel.current_page != 'wifi' or self.settings.get('privacy', False) or self._kbar:
            return                                          # the Klipper hint has the spot
        col = self.pal()
        x, y, w, h = self.WIFI_CHIP
        r = h // 2
        ssid = self.wifi.connected_ssid
        latin = not self.lang.startswith('zh') and all(ord(c) < 128 for c in ssid or '')
        font, chars = self.WIFI_CHIP_FONT['lat' if latin else 'cjk']
        if ssid and self.wifi.no_address:            # joined, and nothing reaches the printer: no green dot
            room = chars - len(self.msg('w_chip_noip', ''))
            if len(ssid) > room:
                ssid = ssid[:max(3, room - 2)] + '..'
            text, dot, edge = self.msg('w_chip_noip', ssid), col['muted'], col['card_line']
        elif ssid:
            ip = self.wifi.ip or '-'
            room = chars - len(self.msg('w_chip', '', ip))
            if len(ssid) > room:
                ssid = ssid[:max(3, room - 2)] + '..'
            text, dot, edge = self.msg('w_chip', ssid, ip), col['ok'], col['accent_hi']
        else:
            text, dot, edge = self.msg('w_chip_off'), col['muted'], col['card_line']
        cmds = []
        for rr, c, dy in ((r, edge, 0), (r - 2, col['deep'], 2)):          # outline pill, then the inner pill
            cmds += ['cirs %d,%d,%d,%d' % (x + r, y + r, rr, c), 'cirs %d,%d,%d,%d' % (x + w - r, y + r, rr, c),
                     'fill %d,%d,%d,%d,%d' % (x + r, y + dy, w - 2 * r, h - 2 * dy, c)]
        cmds += ['cirs %d,%d,%d,%d' % (x + r + 2, y + r, 8, col['deep']),           # the dot with a soft ring
                 'cirs %d,%d,%d,%d' % (x + r + 2, y + r, 6, dot),
                 views.xstr(x + r + 14, y, w - 2 * r - 14, h, text, col['text'], xcen=0, font=font)]
        for c in cmds:
            self.panel.command(c)

    # ------------------------------------------------------------------ main loop
    def chamber_source(self, objs):
        """the object shown as chamber temperature (Home, temperature page): settings 'chamber_src' = 'auto' (the first
        temperature_sensor with "chamber" in its name), 'none', a Klipper object, or 'moonraker <id>' -- a Moonraker
        [sensor] (e.g. an external enclosure controller over MQTT), polled into state['moonraker <id>']"""
        src = self.settings.get('chamber_src', 'auto')
        if src == 'none':
            return None
        if src.startswith('moonraker '):
            return src
        if src != 'auto' and src in objs:
            return src
        return next((o for o in objs if o.startswith('temperature_sensor') and 'chamber' in o), None)

    async def poll_chamber(self):
        sid = self.chamber.split(' ', 1)[1]
        try:
            res = await self.mr.call('server.sensors.list')
        except Exception as e:
            log.info('moonraker sensor %s: %s', sid, e)
            return
        value = ownlist.sensor_temperature((res or {}).get('sensors', {}).get(sid))
        self.state[self.chamber] = {'temperature': value}
        self.render_home()
        if self.panel.current_page == 'temps':
            self.render_temps()

    # ------------------------------------------------------------------ edits an update set aside (2026-11-27)
    # selfupdate.sh and unbound-install.sh put the owner's own edits to the kit folder into a git stash before an
    # update. After a done update the stash is kept by design; after a failed one it stays when the edits could not
    # be put back. Both scripts list the kit's own stashes still there in KEPT_EDITS (beside the other kit state)
    # and remove the file when none is left. The display says so once per state: closing the notice (or leaving
    # it) remembers the file's text, and one notice per service start at most. Nothing is ever deleted here.
    KEPT_EDITS = 'kit-edits-stashed'
    KEPT_SEEN = 'kept_edits_seen'            # settings: the KEPT_EDITS text the owner has acknowledged

    def kept_edits_state(self):
        """the text of KEPT_EDITS (one stash name per line), None when there is none"""
        try:
            with open(self.fw_path(self.KEPT_EDITS), encoding='utf-8', errors='replace') as f:
                return f.read().strip() or None
        except OSError:
            return None

    def kept_edits_notice(self):
        """the notice, on a quiet page only (no print, no AMS job, no dialog, no screensaver); True when shown"""
        if getattr(self, 'kept_edits_shown', False):
            return False
        state = self.kept_edits_state()
        if state is None or state == self.settings.get(self.KEPT_SEEN):
            return False
        quiet = (not self.printing and not self.ams_job and not self.saver and not self.pending
                 and not self.pending_no and not getattr(self, 'fw_notice_on', False)
                 and self.panel.current_page in ('home', 'settings', 'system'))
        if not quiet:
            return False
        self.kept_edits_shown = True
        log.info('kit edits kept in the stash by an update: %s', state.replace('\n', ', '))
        self.confirm(self.msg('kept_t'), self.msg('kept_b'), yes=False, worm='idea', no_on_leave=True,
                     no=lambda: self.settings.set(self.KEPT_SEEN, state))
        return True

    async def poll_loop(self):
        n = 0
        while True:
            await self.sleep(self.poll)
            n += 1
            # (2026-12-14) this loop shares one gather with the panel writer and Moonraker (run): an exception here
            # ended the whole display service; one bad tick is logged, the next one runs
            try:
                self.poll_tick(n)
            except Exception:
                log.exception('poll tick failed')

    def poll_tick(self, n):
        """one poll step (every self.poll s)"""
        self.fw_notice_tick()                    # "preparing the display update" stays up until the flash
        self.render_status()
        self.ams_mute_for()                      # the silent AMS's count goes on (or restarts) on any page
        if self.panel.current_page == 'home':
            self.panel.set('home.t_time.txt', time.strftime('%H:%M'))
            # the AMS hint once the AMS has been silent long enough: no status update may come to show it
            self.render_ams_lights(force=False)
        self.saver_tick(time.monotonic())
        if (getattr(self, 'chamber', None) or '').startswith('moonraker '):
            self.spawn(self.poll_chamber())
        if self.texts.changed() and self.texts.load():
            self.texts_applied()
        self.look_poll()
        self.count_print_time(self.poll)
        if n % 60 == 1:                          # every 5 min: the odometer (job history)
            self.spawn(self.refresh_print_total())
        if n % 12 == 2:                          # every minute: due maintenance
            self.maint_reminder()
        if n % 12 == 4:                          # every minute until said: edits an update set aside
            self.kept_edits_notice()
        if n % 12 == 6:                          # every minute: was the kit updated since the printer started?
            self.kit_restart_notice()
        if n % 12 == 3 and getattr(self, 'mdns', None):   # every minute: avahi there? a new address?
            self.spawn(self.mdns.check())
        if n % 6 == 1:
            self.spawn(self.wifi.refresh_status())

    async def run(self):
        self.take_panel_lock()
        if not self.fw_first_look():             # a fresh install: display_firmware_check asks the panel first
            self.init_panel()
        self.spawn(self.display_firmware_check())
        self.writer_running = True
        # extra .local names: unbound.local and the printer's name, through avahi or our own responder
        self.mdns = mdns.Publisher()
        self.spawn(self.mdns.start())
        await asyncio.gather(self.panel.run_writer(), self.mr.run(), self.poll_loop())
