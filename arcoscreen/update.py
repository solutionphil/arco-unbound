# Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.
"""Update package from a USB stick on the panel (mixin for ownpanel.OwnScreen), page `update`.

System -> USB looks for UNBOUND-UPDATE/manifest.json on the stick (a release the user downloaded from GitHub). With
one, the update page shows the package's components, one row each: a check box, the name, `installed -> package`
and the state on the right (update available, up to date, package is older, not installed, file missing).
What has an update is ticked to begin with; a tap anywhere on a row ticks or unticks it, "All / none" does all rows.

"Install" shows the plan first -- with more than one component the question is always "Install one after the other?":
the components are installed in sequence, never two at once (host, display, AMS), and what a chosen component needs
comes along, marked *. While it runs the page shows each row's state (done, installing, waiting), the step and a
progress bar in steps of 20 %. Without a package on the stick, System -> USB keeps its old meaning: one .tft,
flashed after a question.

Manifest, versions and the plan come from updatepkg.py (one source for the panel and the command
line). The steps differ in one place: on the command line the display step stops arcoscreen and calls
arcoscreen.flashcli; here arcoscreen flashes the panel itself (tftflash, it owns the UART) and carries on afterwards. During that step
the panel shows its own upload screen, not this page.

Events:  @update:open (the page's preinit) | row <n> | all | go | back

State of the three steps (2026-11-13):
  display   uses the proven display update (flash_tft); the version goes into the marker file afterwards
  host      runs the release's own installer from the package (scripts/unbound-install.sh: fast-forward of the kit
            clone from the package's git bundle), then asks for the restart that puts it to work; steps left over
            are saved, and on the first Home after the restart arcoscreen offers them (update_resume)
  ams       On by default since 2026-11-14 (proven on a real AMS through the display, including an update broken
            off in the middle and repeated); the setting ams_ota_ok: false switches it off. Runs the kit's AMS
            updater (scripts/ams-update.py, root-owned read-only copy, checksum checked; it checks the AMS model
            first) on the user's own firmware file, which must be a checked
            one (firmware/ams/known.json) and match the package's version. While it runs the panel says not to
            switch the AMS off; arco_ams has handed over the port (ARCO_AMS_PORT) and gets it back afterwards
            even when the update fails. An update that did not finish is offered again on the first Home
            (ams_resume), from a copy of the firmware the step kept.
"""
import asyncio
import json
import logging
import os
import re
import shutil

from . import own_hmi, ownsystem, textfit, tftflash
from . import updatepkg as uu

log = logging.getLogger('arcoscreen.update')

AMS_SETTING = 'ams_ota_ok'           # settings key: the AMS step is allowed
# settings key: the boot in which a host step asked for its restart; while it is still this boot, the System page
# says "restart pending" (the owner said No, or the restart failed) -- another boot id: the restart has happened
REBOOT_DUE = 'up_reboot_boot'
AMS_DEFAULT = True                   # on for everyone (2026-11-14, after the abort test on a real AMS)
AMS_WHY = {'tool': 'up_ams_tool', 'unknown': 'up_ams_unknown', 'mismatch': 'up_ams_mismatch',
           'model': 'up_ams_model', 'noams': 'up_ams_noams', 'pending': 'up_amsre_b'}
PANEL_BOOT = 8.0                     # s the panel needs after its own update before it shows pages again
ROWS = own_hmi.PICTURES.get('update_rows', 4)
RESUME_WAIT = 60                     # s to wait after the restart for the stick (the automount may come after us)
# the saved job's field with the checksum of the manifest the update was planned from (2026-11-30): only the path was
# saved, and another package at that path after the restart was installed with its own manifest and checksums
PENDING_SHA = 'manifest_sha256'
PROGRESS_STEP = 20                   # the bar moves in steps of 20 % (2026-11-12)
# the page's two buttons are part of its picture: while an installation runs they are hidden and painted over
# (boxes as in the page picture of page_update, two pixels more for the outline)
BUTTONS = (('b_all', (70, 410, 174, 64)), ('b_go', (520, 410, 274, 64)))
# the keyword of an installer refusal (scripts/unbound-install.sh die, updatepkg.install_unbound) -> its sentence
HOST_WHY = {'damaged': 'up_hx_damaged', 'branch': 'up_hx_branch', 'older': 'up_hx_older', 'busy': 'up_hx_busy',
            'retry': 'up_hx_retry', 'unrelated': 'up_hx_unrelated', 'clone': 'up_hx_clone', 'half': 'up_hx_half',
            'space': 'up_hx_space', 'printing': 'up_hx_printing', uu.TIMEOUT_KW: 'up_hx_timeout'}
# what tftflash.FlashError says that an owner can meet -> its sentence; anything else keeps its raw text
FLASH_WHY = ((re.compile(r'^not a TJC \.tft file'), 'up_fe_nottft'),
             (re.compile(r'^file incomplete'), 'up_fe_short'),
             (re.compile(r'^wrong resolution'), 'up_fe_res'),
             (re.compile(r'^(panel does not answer|panel not ready|no ack at|only \d+ of \d+ bytes sent)'),
              'up_fe_panel'))
RAW_TAIL = 60                        # characters of a raw reason kept after a sentence, for support

MSG = {   # key: (de, en, zh_hans, zh_hant, fr, es)
    'up_st_ok': ('aktuell', 'up to date', '已是最新', '已是最新', 'à jour', 'al día'),
    'up_st_update': ('Update verfügbar', 'update available', '可更新', '可更新', 'mise à jour dispo.',
                     'actualización disponible'),
    'up_st_down': ('Paket ist älter', 'package is older', '更新包较旧', '更新包較舊', 'paquet plus ancien',
                   'paquete más antiguo'),
    'up_st_new': ('nicht installiert', 'not installed', '未安装', '未安裝', 'non installé', 'no instalado'),
    # the same version number on another commit (updatepkg.STATUS_OTHER_BUILD): offered, not ticked
    'up_st_other': ('anderer Stand dieser Version', 'other build of this version', '同版本的其他构建',
                    '同版本的其他建置', 'autre état de cette version', 'otro estado de esta versión'),
    # the kit's after-update failed on its current commit (updatepkg.STATUS_UNFINISHED, 2026-11-30): offered and
    # ticked, the same package run again finishes it
    'up_st_unfinished': ('Update nicht abgeschlossen', 'update not finished', '更新未完成', '更新未完成',
                         'mise à jour inachevée', 'actualización sin terminar'),
    # the host step of an older package failed: its installer sends no keyword (HOST_WHY), its English reason follows
    'up_host_kept': ('Der Kit blieb unverändert.', 'The kit was left unchanged.', '套件未作任何更改。',
                     '套件未作任何變更。', "Le kit n'a pas été modifié.", 'El kit no se modificó.'),
    'up_st_unknown': ('Version unbekannt', 'version unknown', '版本未知', '版本未知', 'version inconnue',
                      'versión desconocida'),
    'up_nofile': ('Datei fehlt auf dem Stick', 'file missing on the stick', 'U 盘上缺少文件', '隨身碟上缺少檔案',
                  'fichier absent de la clé', 'falta el archivo'),
    # a USER: entry (the owner's own AMS firmware) is never part of a package: "file missing" read like a broken
    # download, so the row names the file the owner has to add to the package folder (2026-11-27)
    # (the pattern on a line of its own: the panel's line break cut it in the middle)
    'up_userfile': ('eigene Datei nötig:\r%s', 'own file needed:\r%s', '需要自己的文件：\r%s', '需要自己的檔案：\r%s',
                    'fichier personnel requis :\r%s', 'falta tu archivo:\r%s'),
    # a file of the package differs from the checksum in its manifest (2026-11-27): a damaged stick or copy
    'up_badfile': ('Datei beschädigt: %s\rKopiere das Paket neu auf den Stick.',
                   'File damaged: %s\rCopy the package to the stick again.',
                   '文件已损坏：%s\r请将更新包重新复制到 U 盘。', '檔案已損壞：%s\r請將更新包重新複製到隨身碟。',
                   'Fichier endommagé : %s\rCopiez à nouveau le paquet sur la clé.',
                   'Archivo dañado: %s\rVuelve a copiar el paquete en la memoria USB.'),
    'up_hint': ('%d ausgewählt · wird nacheinander installiert', '%d selected · installed one after the other',
                '已选 %d 项 · 依次安装', '已選 %d 項 · 依序安裝', "%d choisi(s) · installés l'un après l'autre",
                '%d elegido(s) · se instalan uno tras otro'),
    'up_r_done': ('fertig', 'done', '已完成', '已完成', 'terminé', 'listo'),
    'up_r_run': ('wird installiert …', 'installing …', '正在安装 …', '正在安裝 …', 'installation …', 'instalando …'),
    'up_r_wait': ('wartet', 'waiting', '等待中', '等待中', 'en attente', 'en espera'),
    'up_none_t': ('Nichts ausgewählt', 'Nothing selected', '未选择任何项', '未選擇任何項', 'Rien de sélectionné',
                  'Nada seleccionado'),
    'up_none_b': ('Tippe eine Zeile an, um sie auszuwählen.', 'Tap a row to select it.', '点按一行即可选择。',
                  '點按一列即可選擇。', 'Touchez une ligne pour la choisir.', 'Toca una fila para elegirla.'),
    'up_one_t': ('Installieren?', 'Install?', '安装？', '安裝？', 'Installer ?', '¿Instalar?'),
    'up_plan_t': ('Nacheinander installieren?', 'Install one after the other?', '依次安装？', '依序安裝？',
                  "Installer l'un après l'autre ?", '¿Instalar uno tras otro?'),
    'up_added': ('* wird dafür benötigt', '* needed for this', '* 为此所需', '* 為此所需', '* requis pour cela',
                 '* necesario para ello'),
    'up_block_t': ('So nicht möglich', 'Not possible like this', '无法这样安装', '無法這樣安裝', 'Impossible ainsi',
                   'Así no es posible'),
    'up_block_b': ('%s braucht %s %s.\rDas Paket enthält keine passende Version.',
                   '%s needs %s %s.\rThe package has no matching version.',
                   '%s 需要 %s %s。\r更新包中没有匹配的版本。', '%s 需要 %s %s。\r更新包中沒有相符的版本。',
                   '%s nécessite %s %s.\rLe paquet ne contient pas de version adaptée.',
                   '%s necesita %s %s.\rEl paquete no trae una versión adecuada.'),
    'up_ams_off_t': ('AMS-Update ausgeschaltet', 'AMS update switched off', 'AMS 更新已关闭', 'AMS 更新已關閉',
                     'MàJ AMS désactivée', 'Actualización AMS desactivada'),
    'up_ams_off_b': ('Das AMS-Update über den Drucker ist\rauf diesem Drucker ausgeschaltet.\rBitte ohne AMS installieren.',
                     'The AMS update through the printer\ris switched off on this printer.\rPlease install without the AMS.',
                     '此打印机已关闭通过打印机更新 AMS 的功能。\r请不要选择 AMS。', '此印表機已關閉透過印表機更新 AMS 的功能。\r請不要選擇 AMS。',
                     "La mise à jour de l'AMS par l'imprimante\rest désactivée sur cette imprimante.\rInstaller sans l'AMS.",
                     'La actualización del AMS desde la\rimpresora está desactivada aquí.\rInstalar sin el AMS.'),
    'up_ams_run_t': ('AMS wird aktualisiert', 'Updating the AMS', '正在更新 AMS', '正在更新 AMS',
                     "Mise à jour de l'AMS", 'Actualizando el AMS'),
    'up_ams_run_b': ('Dauert etwa 5 Minuten.\rAMS nicht ausschalten,\rUSB-Kabel nicht ziehen.',
                     'Takes about 5 minutes.\rDo not switch the AMS off\ror unplug its USB cable.',
                     '大约需要 5 分钟。\r请勿关闭 AMS，\r请勿拔下 USB 线。', '大約需要 5 分鐘。\r請勿關閉 AMS，\r請勿拔下 USB 線。',
                     "Environ 5 minutes.\rN'éteignez pas l'AMS,\rne débranchez pas le câble USB.",
                     'Tarda unos 5 minutos.\rNo apagues el AMS\rni desconectes el cable USB.'),
    'up_ams_tool': ('AMS-Updater fehlt oder ist verändert.\rDrucker einmal aus- und einschalten.',
                    'The AMS updater is missing or changed.\rSwitch the printer off and on once.',
                    'AMS 更新程序缺失或已被更改。\r请将打印机关机再开机一次。', 'AMS 更新程式缺失或已被更改。\r請將印表機關機再開機一次。',
                    "Le programme de mise à jour AMS\rmanque ou a été modifié.\rÉteignez et rallumez l'imprimante.",
                    'Falta el actualizador del AMS\ro fue modificado.\rApaga y enciende la impresora.'),
    'up_ams_unknown': ('Unbekannte AMS-Firmware-Datei.\rNur geprüfte Versionen werden installiert.',
                       'Unknown AMS firmware file.\rOnly checked versions are installed.',
                       '未知的 AMS 固件文件。\r只安装经过检查的版本。', '未知的 AMS 韌體檔案。\r只安裝經過檢查的版本。',
                       'Fichier de firmware AMS inconnu.\rSeules les versions vérifiées sont installées.',
                       'Archivo de firmware AMS desconocido.\rSolo se instalan versiones comprobadas.'),
    'up_ams_mismatch': ('Die Firmware-Datei passt nicht\rzur Version im Update-Paket.',
                        'The firmware file does not match\rthe version in the update package.',
                        '固件文件与更新包中的版本不符。', '韌體檔案與更新包中的版本不符。',
                        'Le fichier de firmware ne correspond pas\rà la version du paquet.',
                        'El archivo de firmware no coincide\rcon la versión del paquete.'),
    'up_ams_model': ('Dieses AMS ist ein anderes Modell\rals die Firmware-Datei. Nichts geändert.',
                     'This AMS is another model than\rthe firmware file. Nothing was changed.',
                     '此 AMS 的型号与固件文件不符。\r未做任何更改。', '此 AMS 的型號與韌體檔案不符。\r未做任何變更。',
                     "Cet AMS est d'un autre modèle\rque le firmware. Rien n'a été modifié.",
                     'Este AMS es de otro modelo\rque el firmware. No se cambió nada.'),
    'up_ams_noams': ('Kein AMS erkannt.\rAMS einschalten und USB-Kabel prüfen.',
                     'No AMS found.\rSwitch the AMS on and check its USB cable.',
                     '未检测到 AMS。\r请打开 AMS 并检查 USB 线。', '未偵測到 AMS。\r請開啟 AMS 並檢查 USB 線。',
                     "Aucun AMS détecté.\rAllumez l'AMS et vérifiez le câble USB.",
                     'No se detecta el AMS.\rEnciende el AMS y revisa el cable USB.'),
    # the updater refused before sending anything (exit 3, 2026-12-14): no answer, another model, port not free
    'up_ams_untouched': ('Das AMS hat nicht wie erwartet geantwortet.\rAm AMS wurde nichts geändert;\r'
                         'es arbeitet weiter wie bisher.',
                         'The AMS did not answer as expected.\rNothing was changed on the AMS;\r'
                         'it works on as before.',
                         'AMS 没有按预期响应。\rAMS 未做任何更改，\r仍照常工作。',
                         'AMS 沒有按預期回應。\rAMS 未做任何變更，\r仍照常運作。',
                         "L'AMS n'a pas répondu comme prévu.\rRien n'a été modifié sur l'AMS ;\r"
                         'il fonctionne comme avant.',
                         'El AMS no respondió como se esperaba.\rNo se cambió nada en el AMS;\r'
                         'sigue funcionando como antes.'),
    'up_ams_retry': ('Jetzt wiederholen?', 'Repeat now?', '现在重试？', '現在重試？', 'Recommencer ?',
                     '¿Repetir ahora?'),
    'up_ams_run_b2': ('Dauert etwa 5 Minuten. Nicht ausschalten.\rRührt sich nach einer Minute nichts:\r'
                      'AMS einmal aus- und einschalten.',
                      'Takes about 5 minutes. Do not switch off.\rIf nothing happens within a minute:\r'
                      'switch the AMS off and on once.',
                      '大约需要 5 分钟，请勿关机。\r若一分钟内没有反应：\r将 AMS 关闭后再打开一次。',
                      '大約需要 5 分鐘，請勿關機。\r若一分鐘內沒有反應：\r將 AMS 關閉後再開啟一次。',
                      "Environ 5 minutes. Ne pas éteindre.\rSi rien ne se passe en une minute :\r"
                      "éteignez puis rallumez l'AMS.",
                      'Unos 5 minutos. No apagar.\rSi no pasa nada en un minuto:\rapaga y enciende el AMS una vez.'),
    'up_amsre_t': ('AMS-Update nicht abgeschlossen', 'AMS update not finished', 'AMS 更新未完成', 'AMS 更新未完成',
                   "Mise à jour de l'AMS inachevée", 'Actualización del AMS sin terminar'),
    'up_amsre_b': ('Das AMS wartet im Update-Modus\rund arbeitet erst danach wieder.\rUpdate jetzt wiederholen?',
                   'The AMS waits in its update mode\rand works again only after it.\rRepeat the update now?',
                   'AMS 正处于更新模式，\r完成后才能恢复工作。\r现在重新更新？', 'AMS 正處於更新模式，\r完成後才能恢復運作。\r現在重新更新？',
                   "L'AMS attend en mode mise à jour\ret ne fonctionne qu'après.\rRelancer la mise à jour ?",
                   'El AMS espera en modo actualización\ry solo funciona después.\r¿Repetir la actualización?'),
    'up_bad_t': ('Update-Paket unbrauchbar', 'Update package not usable', '更新包无法使用', '更新包無法使用',
                 'Paquet inutilisable', 'Paquete no utilizable'),
    # the step ran, but the component does not report the package's version: say what to do next (U5, 2026-11-27)
    'up_verify': ('Die Version stimmt danach nicht.\rDrucker neu starten und das Update wiederholen. Bleibt es so: '
                  'Support-Paket sammeln (Makro UNBOUND_SUPPORT in Mainsail).',
                  'The version does not match afterwards.\rRestart the printer and run the update again. If it '
                  'stays so: collect the support bundle (macro UNBOUND_SUPPORT in Mainsail).',
                  '安装后的版本与预期不符。\r请重启打印机后再次更新。若仍如此：请收集支持包（Mainsail 中的宏 UNBOUND_SUPPORT）。',
                  '安裝後的版本與預期不符。\r請重新啟動印表機後再次更新。若仍如此：請收集支援包（Mainsail 中的巨集 UNBOUND_SUPPORT）。',
                  "La version ne correspond pas après l'installation.\rRedémarrez l'imprimante et refaites la mise "
                  "à jour. Sinon : collectez le paquet de support (macro UNBOUND_SUPPORT dans Mainsail).",
                  'La versión no coincide después de instalar.\rReinicia la impresora y repite la actualización. '
                  'Si sigue así: recoge el paquete de soporte (macro UNBOUND_SUPPORT en Mainsail).'),
    # A step failed (U5, 2026-11-27): instead of a bare rc=<n> or a raw line of English. The code or the raw text
    # follows on a line of its own, for support. Every refusal and failure of scripts/unbound-install.sh carries a
    # keyword (HOST_WHY); an installer of an older package without one shows its line as before.
    'up_step_fail': ('Dieser Schritt schlug fehl, danach wurde nichts installiert.\rPaket neu auf den Stick '
                     'kopieren und wiederholen. Sonst: Support-Paket sammeln (Makro UNBOUND_SUPPORT in Mainsail).',
                     'This step failed; nothing after it was installed.\rCopy the package to the stick again and '
                     'retry. If it fails again: support bundle (macro UNBOUND_SUPPORT in Mainsail).',
                     '此步骤失败，之后的内容均未安装。\r请将更新包重新复制到 U 盘后重试。若仍失败：请收集支持包（Mainsail 中的宏 UNBOUND_SUPPORT）。',
                     '此步驟失敗，之後的內容均未安裝。\r請將更新包重新複製到隨身碟後重試。若仍失敗：請收集支援包（Mainsail 中的巨集 UNBOUND_SUPPORT）。',
                     "Cette étape a échoué ; rien n'a été installé après.\rRecopiez le paquet sur la clé et "
                     "réessayez. Sinon : paquet de support (macro UNBOUND_SUPPORT dans Mainsail).",
                     'Este paso falló; no se instaló nada después.\rVuelve a copiar el paquete y reintenta. Si falla '
                     'otra vez: paquete de soporte (macro UNBOUND_SUPPORT en Mainsail).'),
    'up_hx_damaged': ('Das Update-Paket ist beschädigt oder unvollständig. Nichts wurde geändert.\rPaket neu auf '
                      'den Stick kopieren und wiederholen.',
                      'The update package is damaged or incomplete. Nothing was changed.\rCopy the package to the '
                      'stick again and retry.',
                      '更新包已损坏或不完整，未做任何更改。\r请将更新包重新复制到 U 盘后重试。',
                      '更新包已損壞或不完整，未做任何變更。\r請將更新包重新複製到隨身碟後重試。',
                      "Le paquet est endommagé ou incomplet. Rien n'a été modifié.\rCopiez à nouveau le paquet sur "
                      "la clé et réessayez.",
                      'El paquete está dañado o incompleto. No se cambió nada.\rVuelve a copiar el paquete en la '
                      'memoria USB y reintenta.'),
    'up_hx_branch': ('Das Paket gehört zu einem anderen Update-Kanal als dieser Drucker. Nichts wurde geändert.'
                     '\rDas Paket des Kanals nehmen, dem dieser Drucker folgt.',
                     'This package is for another update channel than this printer. Nothing was changed.\rUse the '
                     'package of the channel this printer follows.',
                     '此更新包属于另一个更新通道，与本打印机不符。未做任何更改。\r请使用本打印机所用通道的更新包。',
                     '此更新包屬於另一個更新通道，與本印表機不符。未做任何變更。\r請使用本印表機所用通道的更新包。',
                     "Ce paquet est pour un autre canal de mise à jour. Rien n'a été modifié.\rUtilisez le paquet "
                     "du canal que suit cette imprimante.",
                     'Este paquete es de otro canal de actualización. No se cambió nada.\rUsa el paquete del canal '
                     'que sigue esta impresora.'),
    'up_hx_older': ('Das Paket ist älter als der installierte Kit. Nichts wurde geändert.\rFür ein Update ein '
                    'neueres Paket nehmen.',
                    'The package is older than the installed kit. Nothing was changed.\rUse a newer package to '
                    'update.',
                    '更新包比已安装的套件旧，未做任何更改。\r请使用较新的更新包。',
                    '更新包比已安裝的套件舊，未做任何變更。\r請使用較新的更新包。',
                    "Le paquet est plus ancien que le kit installé. Rien n'a été modifié.\rUtilisez un paquet plus "
                    "récent.",
                    'El paquete es más antiguo que el kit instalado. No se cambió nada.\rUsa un paquete más '
                    'reciente.'),
    'up_hx_busy': ('Gerade läuft schon ein anderes Update des Kits. Nichts wurde geändert.\rDrucker neu starten '
                   'und dann noch einmal versuchen.',
                   'Another update of the kit is running right now. Nothing was changed.\rRestart the printer, '
                   'then try again.',
                   '套件的另一项更新正在进行，未做任何更改。\r请重启打印机后再试。',
                   '套件的另一項更新正在進行，未做任何變更。\r請重新啟動印表機後再試。',
                   "Une autre mise à jour du kit est en cours. Rien n'a été modifié.\rRedémarrez l'imprimante, "
                   "puis réessayez.",
                   'Ya hay otra actualización del kit en curso. No se cambió nada.\rReinicia la impresora y vuelve '
                   'a intentarlo.'),
    'up_hx_retry': ('Das Update ließ sich nicht ausführen; der Kit blieb unverändert.\rDrucker neu starten und '
                    'wiederholen. Sonst: Support-Paket sammeln (Makro UNBOUND_SUPPORT in Mainsail).',
                    'The update could not be carried out; the kit was left unchanged.\rRestart the printer and '
                    'retry. If it fails again: support bundle (macro UNBOUND_SUPPORT in Mainsail).',
                    '无法执行更新，套件未作任何更改。\r请重启打印机后重试。若仍失败：请收集支持包（Mainsail 中的宏 UNBOUND_SUPPORT）。',
                    '無法執行更新，套件未作任何變更。\r請重新啟動印表機後重試。若仍失敗：請收集支援包（Mainsail 中的巨集 UNBOUND_SUPPORT）。',
                    "La mise à jour n'a pas pu se faire ; le kit n'a pas été modifié.\rRedémarrez et réessayez. "
                    "Sinon : paquet de support (macro UNBOUND_SUPPORT dans Mainsail).",
                    'No se pudo hacer la actualización; el kit no se modificó.\rReinicia y reintenta. Si falla otra '
                    'vez: paquete de soporte (macro UNBOUND_SUPPORT en Mainsail).'),
    'up_hx_unrelated': ('Der installierte Kit hat eigene Änderungen, die das Paket nicht kennt. Nichts wurde '
                        'geändert.\rDas geht nur über SSH: Support-Paket sammeln (Makro UNBOUND_SUPPORT in '
                        'Mainsail).',
                        'The installed kit has changes of its own that the package does not know. Nothing was '
                        'changed.\rThis needs SSH: collect the support bundle (macro UNBOUND_SUPPORT in Mainsail).',
                        '已安装的套件含有更新包不认识的自有更改，未做任何更改。\r这只能通过 SSH 处理：请收集支持包（Mainsail 中的宏 UNBOUND_SUPPORT）。',
                        '已安裝的套件含有更新包不認識的自有變更，未做任何變更。\r這只能透過 SSH 處理：請收集支援包（Mainsail 中的巨集 UNBOUND_SUPPORT）。',
                        "Le kit installé a ses propres modifications, inconnues du paquet. Rien n'a été modifié."
                        "\rCela demande SSH : collectez le paquet de support (macro UNBOUND_SUPPORT dans Mainsail).",
                        'El kit instalado tiene cambios propios que el paquete no conoce. No se cambió nada.\rEsto '
                        'requiere SSH: recoge el paquete de soporte (macro UNBOUND_SUPPORT en Mainsail).'),
    'up_hx_clone': ('Der Kit auf diesem Drucker ist beschädigt oder so nicht zu aktualisieren.\rDas geht nur über '
                    'SSH: Support-Paket sammeln (Makro UNBOUND_SUPPORT in Mainsail).',
                    'The kit on this printer is damaged or in a state the package cannot update.\rThis needs SSH: '
                    'collect the support bundle (macro UNBOUND_SUPPORT in Mainsail).',
                    '本打印机上的套件已损坏，或处于更新包无法更新的状态。\r这只能通过 SSH 处理：请收集支持包（Mainsail 中的宏 UNBOUND_SUPPORT）。',
                    '本印表機上的套件已損壞，或處於更新包無法更新的狀態。\r這只能透過 SSH 處理：請收集支援包（Mainsail 中的巨集 UNBOUND_SUPPORT）。',
                    "Le kit de cette imprimante est endommagé ou ne peut pas être mis à jour ainsi.\rCela demande "
                    "SSH : collectez le paquet de support (macro UNBOUND_SUPPORT dans Mainsail).",
                    'El kit de esta impresora está dañado o no se puede actualizar así.\rEsto requiere SSH: recoge '
                    'el paquete de soporte (macro UNBOUND_SUPPORT en Mainsail).'),
    # the way back failed half-way: the marker the installer left lets its next run repair the kit first
    'up_hx_half': ('Das Update brach mittendrin ab und ließ sich nicht zurücknehmen.\rPaket neu kopieren und '
                   'wiederholen: das repariert den Kit. Sonst nur über SSH: Support-Paket (Makro UNBOUND_SUPPORT).',
                   'The update stopped half-way and could not undo itself.\rCopy the package again and retry: that '
                   'repairs the kit. If not, it needs SSH: support bundle (macro UNBOUND_SUPPORT).',
                   '更新中途停止，且无法自动撤销。\r请重新复制更新包后重试：这会修复套件。若仍失败，只能通过 SSH 处理：请收集支持包（宏 UNBOUND_SUPPORT）。',
                   '更新中途停止，且無法自動復原。\r請重新複製更新包後重試：這會修復套件。若仍失敗，只能透過 SSH 處理：請收集支援包（巨集 UNBOUND_SUPPORT）。',
                   "La mise à jour s'est arrêtée en cours sans pouvoir s'annuler.\rRecopiez le paquet et "
                   "réessayez : cela répare le kit. Sinon, SSH : paquet de support (macro UNBOUND_SUPPORT).",
                   'La actualización se detuvo a medias y no pudo deshacerse.\rVuelve a copiar el paquete y '
                   'reintenta: eso repara el kit. Si no, requiere SSH: paquete de soporte (macro UNBOUND_SUPPORT).'),
    # updatepkg.install_unbound stopped an installer that ran longer than INSTALL_TIMEOUT (S13, 2026-11-27)
    'up_hx_timeout': ('Der Installer wurde nicht rechtzeitig fertig und wurde gestoppt.\rDrucker neu starten und '
                      'wiederholen. Sonst: Support-Paket sammeln (Makro UNBOUND_SUPPORT in Mainsail).',
                      'The installer did not finish in time and was stopped.\rRestart the printer and retry. If it '
                      'fails again: support bundle (macro UNBOUND_SUPPORT in Mainsail).',
                      '安装程序未能及时完成，已被停止。\r请重启打印机后重试。若仍失败：请收集支持包（Mainsail 中的宏 UNBOUND_SUPPORT）。',
                      '安裝程式未能及時完成，已被停止。\r請重新啟動印表機後重試。若仍失敗：請收集支援包（Mainsail 中的巨集 UNBOUND_SUPPORT）。',
                      "L'installation n'a pas fini à temps et a été arrêtée.\rRedémarrez et réessayez. Sinon : "
                      "paquet de support (macro UNBOUND_SUPPORT dans Mainsail).",
                      'El instalador no terminó a tiempo y se detuvo.\rReinicia y reintenta. Si falla otra vez: '
                      'paquete de soporte (macro UNBOUND_SUPPORT en Mainsail).'),
    # scripts/unbound-install.sh refused before it changed anything (2026-12-14): too little free space for the
    # update, or a print running
    'up_hx_space': ('Auf dem Drucker ist zu wenig Platz für das Update. Nichts wurde geändert.\rAlte Druckdateien '
                    'oder Zeitraffer löschen und dann noch einmal versuchen.',
                    'Not enough free space on the printer for the update. Nothing was changed.\rDelete old print '
                    'files or timelapses, then try again.',
                    '打印机上没有足够的空间进行更新，未做任何更改。\r请删除旧的打印文件或延时摄影后再试。',
                    '印表機上沒有足夠的空間進行更新，未做任何變更。\r請刪除舊的列印檔案或縮時攝影後再試。',
                    "Pas assez d'espace libre sur l'imprimante pour la mise à jour. Rien n'a été modifié.\r"
                    "Supprimez d'anciens fichiers d'impression ou timelapses, puis réessayez.",
                    'No hay espacio libre suficiente en la impresora para la actualización. No se cambió nada.\r'
                    'Borra archivos de impresión o timelapses antiguos y vuelve a intentarlo.'),
    'up_hx_printing': ('Der Drucker druckt gerade. Nichts wurde geändert.\rNach dem Druck noch einmal versuchen.',
                       'The printer is printing right now. Nothing was changed.\rTry again after the print.',
                       '打印机正在打印，未做任何更改。\r请在打印结束后再试。',
                       '印表機正在列印，未做任何變更。\r請在列印結束後再試。',
                       "L'imprimante est en train d'imprimer. Rien n'a été modifié.\rRéessayez après l'impression.",
                       'La impresora está imprimiendo. No se cambió nada.\rVuelve a intentarlo después de la '
                       'impresión.'),
    # what tftflash.FlashError says, for an owner (U5, 2026-11-27); FLASH_WHY maps the texts
    'up_fe_nottft': ('Das ist keine Display-Firmware-Datei.\rDie Display-Datei des Pakets nehmen oder das Paket '
                     'neu kopieren.',
                     'This is not a display firmware file.\rUse the display file of the package, or copy the '
                     'package again.',
                     '这不是屏幕固件文件。\r请使用更新包中的屏幕文件，或重新复制更新包。',
                     '這不是螢幕韌體檔案。\r請使用更新包中的螢幕檔案，或重新複製更新包。',
                     "Ce n'est pas un fichier de firmware d'écran.\rUtilisez le fichier d'écran du paquet, ou "
                     "recopiez le paquet.",
                     'No es un archivo de firmware de pantalla.\rUsa el archivo de pantalla del paquete o vuelve a '
                     'copiar el paquete.'),
    'up_fe_short': ('Die Display-Datei ist unvollständig.\rNeu auf den Stick kopieren und wiederholen.',
                    'The display file is incomplete.\rCopy it to the stick again and retry.',
                    '屏幕文件不完整。\r请重新复制到 U 盘后重试。', '螢幕檔案不完整。\r請重新複製到隨身碟後重試。',
                    "Le fichier d'écran est incomplet.\rRecopiez-le sur la clé et réessayez.",
                    'El archivo de pantalla está incompleto.\rVuelve a copiarlo en la memoria USB y reintenta.'),
    'up_fe_res': ('Diese Display-Firmware ist für eine andere Bildschirmgröße (dieses Display: 800x480).\rDie '
                  'Datei für diesen Drucker nehmen.',
                  'This display firmware is for another screen size (this display: 800x480).\rUse the file made '
                  'for this printer.',
                  '此屏幕固件适用于其他屏幕尺寸（本屏幕：800x480）。\r请使用适用于本打印机的文件。',
                  '此螢幕韌體適用於其他螢幕尺寸（本螢幕：800x480）。\r請使用適用於本印表機的檔案。',
                  "Ce firmware est pour une autre taille d'écran (cet écran : 800x480).\rUtilisez le fichier "
                  "prévu pour cette imprimante.",
                  'Este firmware es para otro tamaño de pantalla (esta: 800x480).\rUsa el archivo hecho para esta '
                  'impresora.'),
    'up_fe_panel': ('Das Display hat beim Hochladen nicht geantwortet.\rDrucker aus- und einschalten und '
                    'wiederholen. Bleibt das Display dunkel, spielt der nächste Start seine Firmware selbst neu auf.',
                    'The display did not answer during the upload.\rSwitch the printer off and on and retry. If '
                    'the display stays dark, the next start installs its firmware again by itself.',
                    '上传时屏幕没有响应。\r请将打印机关机再开机后重试。若屏幕保持黑屏，下次启动时会自动重新安装其固件。',
                    '上傳時螢幕沒有回應。\r請將印表機關機再開機後重試。若螢幕保持黑屏，下次啟動時會自動重新安裝其韌體。',
                    "L'écran n'a pas répondu pendant l'envoi.\rÉteignez et rallumez l'imprimante, puis réessayez. "
                    "Si l'écran reste noir, le prochain démarrage réinstalle son firmware.",
                    'La pantalla no respondió durante la carga.\rApaga y enciende la impresora y reintenta. Si la '
                    'pantalla sigue oscura, el próximo arranque reinstala su firmware sola.'),
    # the list of updates from the network (ownsystem.update_pick_open): its title, and the row that installs
    'l_updates': ('Updates auswählen', 'Choose updates', '选择更新', '選擇更新', 'Choisir les mises à jour',
                  'Elegir actualizaciones'),
    'upd_go': ('Installieren', 'Install', '安装', '安裝', 'Installer', 'Instalar'),
    'upd_go_now': ('→ Jetzt installieren', '→ Install now', '→ 立即安装', '→ 立即安裝', '→ Installer maintenant',
                   '→ Instalar ahora'),
    'upd_go_i': ('%d ausgewählt', '%d selected', '已选 %d 项', '已選 %d 項', '%d choisi(s)', '%d elegido(s)'),
    # the check asks every source on the internet, about 20 seconds: said at once (ownsystem.system_update)
    'upd_chk_t': ('Suche nach Updates …', 'Checking for updates …', '正在检查更新 …', '正在檢查更新 …',
                  'Recherche de mises à jour …', 'Buscando actualizaciones …'),
    'upd_chk_b': ('Das dauert bis zu einer Minute. Das Ergebnis erscheint von selbst.',
                  'This takes up to a minute. The result appears by itself.', '最多需要一分钟。结果会自动显示。',
                  '最多需要一分鐘。結果會自動顯示。', "Cela prend jusqu'à une minute. Le résultat s'affiche tout seul.",
                  'Tarda hasta un minuto. El resultado aparece solo.'),
    # Moonraker's update list on the display (ownsystem.system_update, U11, 2026-11-27): what an owner calls them
    'upn_kit': ('Unbound-Kit', 'Unbound kit', 'Unbound 套件', 'Unbound 套件', 'Kit Unbound', 'Kit Unbound'),
    'upn_web': ('Weboberfläche %s', 'Web interface %s', '网页界面 %s', '網頁介面 %s', 'Interface web %s',
                'Interfaz web %s'),
    'upn_sys': ('Systempakete: %d', 'System packages: %d', '系统软件包：%d 个', '系統軟體包：%d 個',
                'Paquets système : %d', 'Paquetes del sistema: %d'),
    'upn_sys_n': ('Systempakete', 'System packages', '系统软件包', '系統軟體包', 'Paquets système',
                  'Paquetes del sistema'),
    # the panel asked for its factory reset while a print runs or is paused: the host half is refused (U15)
    'fr_busy_b': ('Ein Druck läuft oder ist pausiert: der Drucker wurde nicht zurückgesetzt. WLAN, Zeitzone und '
                  'Display-Einstellungen bleiben.\rNach dem Druck erneut zurücksetzen.',
                  'A print is running or paused, so the printer was not reset: Wi-Fi, time zone and display '
                  'settings are kept.\rReset it again after the print.',
                  '正在打印或打印已暂停，因此未恢复出厂设置：Wi-Fi、时区和屏幕设置均保留。\r请在打印结束后再重置。',
                  '正在列印或列印已暫停，因此未恢復原廠設定：Wi-Fi、時區和螢幕設定均保留。\r請在列印結束後再重設。',
                  "Une impression est en cours ou en pause : l'imprimante n'a pas été réinitialisée. Le Wi-Fi, le "
                  "fuseau horaire et les réglages restent.\rRéinitialisez après l'impression.",
                  'Hay una impresión en curso o en pausa: la impresora no se restableció. El Wi-Fi, la zona '
                  'horaria y los ajustes se conservan.\rRestablécela después de imprimir.'),
    # the factory reset could take the stored Wi-Fi networks out neither of the file nor of wpa_supplicant (2026-12-14)
    'fr_wifi_t': ('WLAN nicht gelöscht', 'Wi-Fi not deleted', '未删除 Wi-Fi', '未刪除 Wi-Fi', 'Wi-Fi non supprimé',
                  'Wi-Fi no borrado'),
    'fr_wifi_b': ('Der Drucker wurde zurückgesetzt, aber die gespeicherten WLAN-Netze konnten nicht gelöscht '
                  'werden.\rBitte noch einmal zurücksetzen.',
                  'The printer was reset, but its stored Wi-Fi networks could not be deleted.\rPlease reset it once '
                  'more.',
                  '打印机已重置，但无法删除已保存的 Wi-Fi 网络。\r请再重置一次。',
                  '印表機已重設，但無法刪除已儲存的 Wi-Fi 網路。\r請再重設一次。',
                  "L'imprimante a été réinitialisée, mais ses réseaux Wi-Fi enregistrés n'ont pas pu être "
                  "supprimés.\rRéinitialisez-la encore une fois.",
                  'La impresora se restableció, pero no se pudieron borrar sus redes Wi-Fi guardadas.\rRestablécela '
                  'otra vez.'),
    'up_reboot_t': ('Neustart nötig', 'Restart needed', '需要重启', '需要重新啟動', 'Redémarrage requis',
                    'Reinicio necesario'),
    # the steps after the restart read their files from the stick: without it the continuation fails (2026-11-27)
    'up_reboot_b': ('Der Rest wird nach dem Neustart installiert.\rUSB-Stick eingesteckt lassen.\rJetzt neu starten?',
                    'The rest is installed after the restart.\rLeave the USB stick plugged in.\rRestart now?',
                    '其余部分将在重启后安装。\r请勿拔下 U 盘。\r现在重启？',
                    '其餘部分將在重新啟動後安裝。\r請勿拔下隨身碟。\r現在重新啟動？',
                    'Le reste est installé après le redémarrage.\rLaissez la clé USB branchée.\rRedémarrer maintenant ?',
                    'El resto se instala tras el reinicio.\rDeja la memoria USB conectada.\r¿Reiniciar ahora?'),
    'up_reboot_b1': ('Das Update wird mit dem Neustart wirksam.\rJetzt neu starten?',
                     'The update takes effect with the restart.\rRestart now?',
                     '更新将在重启后生效。\r现在重启？', '更新將在重新啟動後生效。\r現在重新啟動？',
                     'La mise à jour prend effet au redémarrage.\rRedémarrer maintenant ?',
                     'La actualización se aplica al reiniciar.\r¿Reiniciar ahora?'),
    # the kit was updated from Mainsail, the macro or SSH (ownsystem.kit_restart_notice); goes before up_reboot_b1
    'up_kit_new': ('Arco Unbound %s ist installiert.', 'Arco Unbound %s is installed.', '已安装 Arco Unbound %s。',
                   '已安裝 Arco Unbound %s。', 'Arco Unbound %s est installé.', 'Arco Unbound %s está instalado.'),
    # the restart after the host step did not happen: Moonraker refused it, or the owner said No (audit 2026-11-26)
    'up_reboot_fail_t': ('Neustart fehlgeschlagen', 'Restart failed', '重启失败', '重新啟動失敗',
                         'Échec du redémarrage', 'Error al reiniciar'),
    'up_reboot_fail_b': ('Bitte den Drucker aus- und einschalten.', 'Please switch the printer off and on.',
                         '请关闭打印机再开机。', '請關閉印表機再開機。', "Éteindre et rallumer l'imprimante.",
                         'Apaga y enciende la impresora.'),
    'up_reboot_due': ('Neustart ausstehend', 'restart pending', '待重启', '待重新啟動', 'redémarrage en attente',
                      'reinicio pendiente'),
    'up_resume_t': ('Update fortsetzen?', 'Continue the update?', '继续更新？', '繼續更新？',
                    'Continuer la mise à jour ?', '¿Continuar la actualización?'),
    'up_lost_t': ('Update nicht fortgesetzt', 'Update not continued', '更新未继续', '更新未繼續',
                  'Mise à jour non poursuivie', 'Actualización no continuada'),
    'up_lost_b': ('Der USB-Stick mit dem Update-Paket fehlt.\rStick einstecken, dann System → USB.',
                  'The USB stick with the update package is missing.\rInsert it, then System → USB.',
                  '缺少装有更新包的 U 盘。\r插入 U 盘后，选择 系统 → USB。',
                  '缺少裝有更新包的隨身碟。\r插入隨身碟後，選擇 系統 → USB。',
                  'La clé USB avec le paquet manque.\rInsérez-la, puis Système → USB.',
                  'Falta la memoria USB con el paquete.\rInsértala y luego Sistema → USB.'),
    # the saved steps belong to another package than the one at their path now (update_resume, 2026-11-30)
    'up_changed_b': ('Auf dem Stick liegt nicht mehr das Paket, mit dem das Update begann.\rNichts installiert. '
                     'Paket prüfen, dann System → USB.',
                     'The stick no longer holds the package the update began with.\rNothing installed. Check the '
                     'package, then System → USB.',
                     'U 盘上已不是开始更新时的更新包。\r未安装任何内容。请检查更新包，然后选择 系统 → USB。',
                     '隨身碟上已不是開始更新時的更新包。\r未安裝任何內容。請檢查更新包，然後選擇 系統 → USB。',
                     'La clé ne contient plus le paquet du début de la mise à jour.\rRien installé. Vérifiez le '
                     'paquet, puis Système → USB.',
                     'La memoria USB ya no tiene el paquete con el que empezó la actualización.\rNada instalado. '
                     'Revisa el paquete y luego Sistema → USB.'),
    # System -> USB with a single .tft that is not the kit's own display firmware (ownsystem.usb_update, 2026-11-27):
    # the factory firmware on a stick fits format and resolution too, and after it the panel no longer talks to the kit
    'usb_foreign_t': ('Fremde Display-Firmware', 'Foreign display firmware', '非本套件的屏幕固件', '非本套件的螢幕韌體',
                      "Firmware d'écran étrangère", 'Firmware de pantalla ajena'),
    'usb_foreign_b': ('%s\rDas ist nicht die Display-Firmware dieses Kits. Das Display arbeitet danach '
                      'wahrscheinlich nicht mehr mit Unbound. Nur flashen, wenn du weißt, warum.',
                      '%s\rThis is not the display firmware of this kit. The display will probably not work with '
                      'Unbound afterwards. Flash it only if you know why.',
                      '%s\r这不是本套件的屏幕固件。刷写后屏幕很可能无法与 Unbound 配合使用。除非你清楚原因，否则请勿刷写。',
                      '%s\r這不是本套件的螢幕韌體。刷寫後螢幕很可能無法與 Unbound 配合使用。除非你清楚原因，否則請勿刷寫。',
                      "%s\rCe n'est pas le firmware d'écran de ce kit. L'écran ne fonctionnera probablement plus "
                      "avec Unbound. Ne le flashez que si vous savez pourquoi.",
                      '%s\rNo es el firmware de pantalla de este kit. Después la pantalla probablemente no '
                      'funcionará con Unbound. Flashéalo solo si sabes por qué.'),
    'usb_foreign_yes': ('Trotzdem flashen', 'Flash anyway', '仍要刷写', '仍要刷寫', 'Flasher quand même',
                        'Flashear igualmente'),
    'up_done_b': ('Die gewählten Komponenten sind installiert.', 'The selected components are installed.',
                  '所选组件已安装。', '所選元件已安裝。', 'Les composants choisis sont installés.',
                  'Los componentes elegidos están instalados.'),
    # (2026-12-14) a package in a folder on the printer whose every component is installed: offer to delete it
    'up_del_t': ('Altes Paket löschen?', 'Delete the old package?', '删除旧更新包？', '刪除舊更新包？',
                 "Supprimer l'ancien paquet ?", '¿Borrar el paquete antiguo?'),
    'up_del_b': ('Alles in diesem Paket ist schon installiert. Es liegt auf dem Drucker selbst, nicht auf einem '
                 'USB-Stick. Den Ordner löschen?\r%s',
                 'Everything in this package is installed already. It lies on the printer itself, not on a USB '
                 'stick. Delete the folder?\r%s',
                 '此更新包中的所有内容均已安装。它位于打印机本身，不在 U 盘上。要删除该文件夹吗？\r%s',
                 '此更新包中的所有內容均已安裝。它位於印表機本身，不在隨身碟上。要刪除該資料夾嗎？\r%s',
                 "Tout ce paquet est déjà installé. Il se trouve sur l'imprimante même, pas sur une clé USB. "
                 "Supprimer le dossier ?\r%s",
                 'Todo este paquete ya está instalado. Está en la propia impresora, no en una memoria USB. '
                 '¿Borrar la carpeta?\r%s'),
    # (2026-12-14) the package lies in a folder of another name (copied into a folder of the owner's): only the
    # files its manifest names are deleted, the folder and everything else in it stay
    'up_del_files_b': ('Alles in diesem Paket ist schon installiert. Es liegt auf dem Drucker selbst. Nur die '
                       'Paketdateien löschen? Andere Dateien im Ordner bleiben.\r%s',
                       'Everything in this package is installed already. It lies on the printer itself. Delete only '
                       'the package files? Other files in the folder stay.\r%s',
                       '此更新包中的所有内容均已安装。它位于打印机本身。只删除更新包文件吗？文件夹中的其他文件保留。\r%s',
                       '此更新包中的所有內容均已安裝。它位於印表機本身。只刪除更新包檔案嗎？資料夾中的其他檔案保留。\r%s',
                       "Tout ce paquet est déjà installé. Il se trouve sur l'imprimante même. Supprimer seulement "
                       "les fichiers du paquet ? Les autres fichiers du dossier restent.\r%s",
                       'Todo este paquete ya está instalado. Está en la propia impresora. ¿Borrar solo los archivos '
                       'del paquete? Los demás archivos de la carpeta se quedan.\r%s'),
    'up_del_yes': ('Löschen', 'Delete', '删除', '刪除', 'Supprimer', 'Borrar'),
    'up_del_done_t': ('Paket gelöscht', 'Package deleted', '更新包已删除', '更新包已刪除', 'Paquet supprimé',
                      'Paquete borrado'),
    'up_del_fail_t': ('Nicht gelöscht', 'Not deleted', '未删除', '未刪除', 'Non supprimé', 'No borrado'),
    'up_del_no_b': ('Dieser Ordner wird nicht gelöscht: er liegt auf einem USB-Stick, hinter einem Link oder nicht '
                    'in einem USB-Ordner des Druckers.',
                    'This folder is not deleted: it is on a USB stick, behind a link, or not inside a USB folder of '
                    'the printer.',
                    '不删除此文件夹：它在 U 盘上、在链接之后，或不在打印机的 USB 文件夹中。',
                    '不刪除此資料夾：它在隨身碟上、在連結之後，或不在印表機的 USB 資料夾中。',
                    "Ce dossier n'est pas supprimé : il est sur une clé USB, derrière un lien ou hors d'un dossier "
                    "USB de l'imprimante.",
                    'Esta carpeta no se borra: está en una memoria USB, tras un enlace o fuera de una carpeta USB de '
                    'la impresora.'),
}


class PkgRefused(Exception):
    """a package folder that must not be deleted from the display (update_local_check): a stick, a link, a place
    outside gcodes/USB*, no manifest"""


def bind_pending(sha):
    """the job updatepkg.save_pending just wrote gets the checksum of the manifest the update was planned from
    (PENDING_SHA, 2026-11-30), written beside it and swapped in, on the disk before the restart. Without a job or a
    checksum nothing changes; a failed write leaves the job without it, which update_resume checks in full."""
    job = uu.load_pending()
    if job is None or not sha:
        return
    job[PENDING_SHA] = sha
    tmp = uu.PENDING + '.tmp'
    try:
        with open(tmp, 'w') as f:
            json.dump(job, f)
            f.flush()
            os.fsync(f.fileno())             # a restart follows at once, as in save_pending
        os.replace(tmp, uu.PENDING)
    except OSError as e:
        log.warning('update: the saved steps keep no manifest checksum: %s', e)


def package_rank(manifest):
    """how new a package is, for the choice between several (find_update_package, 2026-12-14): the versions of the
    kit, the display and the AMS in that order, read and compared as the page compares them (updatepkg.parse_ver);
    a component the package lacks, or a version that does not read, counts lowest, an unreadable manifest lowest of
    all"""
    try:
        _, comps = uu.read_manifest(manifest)
    except (OSError, ValueError, KeyError, TypeError):
        return ()
    rank = []
    for cid in sorted(uu.ORDER_DEFAULT, key=uu.ORDER_DEFAULT.get):
        v = uu.parse_ver(uu.KIND[cid], comps[cid]['version']) if cid in comps else None
        rank.append((0,) if v is None else (1, v))
    return tuple(rank)


class UpdateMixin:
    def init_update(self):
        self.up_dir = None                   # the package folder on the stick
        self.up_manifest_sha = None          # checksum of the manifest up_comps were read from (bind_pending)
        self.up_comps = {}                   # manifest components by id
        self.up_rows = []                    # the rows shown: status dicts of updatepkg.status_rows + file_ok
        self.up_installed = {}               # installed versions by id, as detected
        self.up_sel = set()                  # ids ticked on the page
        self.up_note = ''                    # the step line while the versions are read
        self.up_where = ''                   # the step line until the first tap: the package is not on a stick
        self.up_run = None                   # while installing: {'ordered': [ids], 'done': number of finished steps}
        self.up_resume_checked = False       # the steps saved for after a restart are looked for once (first Home)
        # steps were saved when this start began: update_resume drops the file once the owner answered (or when
        # nothing is left to offer), and the display check of the start (ownfirmware.display_firmware_decide) may
        # look before or after that -- see update_waiting
        self.up_waiting = uu.load_pending() is not None

    def update_waiting(self):
        """an update left steps for after its restart -- now, or when this start began. Their question ("Continue
        the update?") is the only one about the display then; the start's own display question waits for the next
        start (the confirm page holds one question, the later one replaced the earlier)"""
        return bool(getattr(self, 'up_waiting', False) or uu.load_pending() is not None)

    # ------------------------------------------------------------------ finding and listing
    def find_update_package(self, dirs=None):
        """the folder with manifest.json on a stick, None without one (updatepkg.package_in: UNBOUND-UPDATE/, the
        stick's top folder, one folder deeper -- also the one beside a .tft, which then opens the package). dirs: the
        places to look in, every USB* folder without. Several packages: the newest (package_rank), on equal versions
        the first in sorted order -- before 2026-12-14 the first one always won, also when it was the older one"""
        best, rank = None, None
        for d in sorted(self.usb_dirs() if dirs is None else dirs):
            found = uu.package_in(d)
            if found:
                r = package_rank(found)
                if best is None or r > rank:
                    best, rank = os.path.dirname(found), r
        return best

    async def update_call(self, fn, *args):
        """a blocking updater function (git, HTTP, a flasher) off the event loop"""
        return await asyncio.get_event_loop().run_in_executor(None, fn, *args)

    def update_bad_text(self, bad):
        """the notice body for the first entry of updatepkg.bad_files: the component, then what is wrong with it"""
        cid, name, why = bad[0]
        comp = self.up_comps.get(cid, {}).get('name', cid)
        name = os.path.basename(name)[:40]
        if why == 'missing':
            return ('%s\r%s\r%s' % (comp, self.msg('up_nofile'), name))[:200]
        return ('%s\r%s' % (comp, self.msg('up_badfile', name)))[:200]

    def update_fail_text(self, raw=None):
        """a failed step: what happened and what to do (up_step_fail), the code or the raw reason on its own line"""
        text = self.msg('up_step_fail')
        raw = ' '.join(str(raw or '').split())
        return '%s\r(%s)' % (text, raw[:RAW_TAIL]) if raw else text

    def update_flash_text(self, err):
        """an owner's sentence for a FlashError text (FLASH_WHY), None for one that has none"""
        text = str(err)
        for rx, key in FLASH_WHY:
            if rx.match(text):
                return self.msg(key)
        return None

    def update_host_text(self, line, rc):
        """the installer's refusal: its keyword's sentence; an unknown keyword the generic one with the reason; the
        line of an older installer without a keyword as before, after "The kit was left unchanged" """
        kw, reason = uu.host_error_parts(line)
        if kw in HOST_WHY:
            return self.msg(HOST_WHY[kw])
        if kw or not line:
            return self.update_fail_text(reason or 'rc=%s' % rc)
        return '%s\r%s' % (self.msg('up_host_kept'), line)

    def update_file(self, uu, c):
        """the component's file in the package (the user's own file for USER: entries), None when it is missing"""
        if str(c['file']).startswith('USER:'):
            return uu.user_file(c, self.up_dir)
        path = os.path.join(self.up_dir, c['file'])
        return path if os.path.isfile(path) else None

    def update_nofile_text(self, c):
        """what is said for a component without its file: a USER: entry names the owner's own file it waits for"""
        if str(c.get('file', '')).startswith('USER:'):
            return self.msg('up_userfile', str(c['file'])[5:][:40])
        return self.msg('up_nofile')

    @staticmethod
    def update_tickable(row):
        """a row a tap may tick: it has its file, and it is not a kit older than the installed one (the installer
        refuses every downgrade, and nothing after the failed step would be installed -- 2026-11-27)"""
        return row['file_ok'] and not (row['id'] == 'unbound' and row['status'] == uu.STATUS_DOWNGRADE)

    async def update_open(self, pkgdir, where=None):
        """the update page for the package in pkgdir; where: its gcodes folder when that is no USB stick (usb_local
        in the step line until the first tap, 2026-12-14: the page looked the same as for a stick, and an old package
        left on the printer passed for the new one)"""
        manifest = os.path.join(pkgdir, 'manifest.json')
        try:
            # the checksum before the read: a manifest replaced in between no longer matches it, and a resume of
            # this update is refused rather than bound to the wrong package (2026-11-30)
            sha = uu.file_sha256(manifest)
            _, comps = uu.read_manifest(manifest)
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning('update package %s: %s', pkgdir, e)
            self.confirm(self.msg('up_bad_t'), str(e)[:200], yes=False, worm=True)
            return
        self.up_dir, self.up_comps, self.up_sel, self.up_rows, self.up_run = pkgdir, comps, set(), [], None
        self.up_manifest_sha = sha
        self.up_where = self.msg('usb_local', where) if where else ''
        self.up_note = self.msg('l_loading')
        self.panel.goto('update')
        installed = await self.update_call(uu.installed_versions)
        ams = self.state.get(getattr(self, 'ams_obj', None) or '', {}).get('version')
        if ams and not installed.get('ams'):                 # the panel already knows it from arco_ams
            installed['ams'] = ams
        if self.up_dir != pkgdir or self.up_run:             # opened again meanwhile
            return
        rows = uu.status_rows(comps, installed)
        for row in rows:
            row['file_ok'] = self.update_file(uu, comps[row['id']]) is not None
        if len(rows) > ROWS:
            log.warning('update package: %d components, the page shows the first %d', len(rows), ROWS)
        self.up_installed, self.up_rows, self.up_note = installed, rows[:ROWS], ''
        self.up_sel = {r['id'] for r in self.up_rows if r['default'] and r['file_ok']}
        self.update_render()
        if where and rows and all(r['status'] == uu.STATUS_UPTODATE for r in rows):
            await self.update_offer_remove(pkgdir)

    # ------------------------------------------------------------------ a package left on the printer
    # (2026-12-14) A package copied over the network into a folder like gcodes/USB-NET/UNBOUND-UPDATE stays there for
    # good and comes up on every System -> USB. The question is asked when such a package is opened and holds nothing
    # that is not installed (every row up to date), not right after the run that installed it: a host step ends in a
    # reboot and a display step restarts the panel, so a question then would often be lost. Only a tap on "Delete"
    # deletes: a folder named UNBOUND-UPDATE whole, in any other folder only the files the manifest names (C5-3,
    # 2026-12-14: a package copied into a folder of the owner's took the owner's print files with it).
    async def update_offer_remove(self, pkgdir):
        try:
            await self.update_call(self.update_local_check, pkgdir)
        except (PkgRefused, OSError, ValueError) as e:
            log.info('update package %s stays: %s', pkgdir, e)
            return
        if self.up_dir != pkgdir or self.up_run or self.panel.current_page != 'update':
            return                               # opened again, started or left meanwhile
        name = self.update_local_name(pkgdir)

        async def remove():
            try:
                gone = await self.update_call(self.update_local_remove, pkgdir)
            except PkgRefused as e:              # changed since the question: a link, a stick now
                log.warning('update package %s not deleted: %s', pkgdir, e)
                self.confirm(self.msg('up_del_fail_t'), self.msg('up_del_no_b'), yes=False, worm=True)
            except Exception as e:               # noqa: BLE001 -- shown with its reason
                log.warning('update package %s not deleted: %r', pkgdir, e)
                self.confirm(self.msg('up_del_fail_t'), self.call_error_text(e), yes=False, worm=True)
            else:
                log.info('update package deleted: %s', ', '.join(gone))
                self.up_dir, self.up_comps, self.up_rows, self.up_sel = None, {}, [], set()
                self.confirm(self.msg('up_del_done_t'), name, yes=False)
            self.confirm_back = 'system'

        body = 'up_del_b' if self.update_local_whole(pkgdir) else 'up_del_files_b'
        self.confirm(self.msg('up_del_t'), self.msg(body, name), action=remove, worm='think',
                     yes_label=self.msg('up_del_yes'), guard=lambda: not self.up_run)
        self.confirm_back = 'update'

    def update_local_name(self, pkgdir):
        """the package folder as the question names it: relative to gcodes, one line of the notice body"""
        try:
            rel = os.path.relpath(os.path.abspath(pkgdir), os.path.abspath(self.gcodes)).replace(os.sep, '/')
        except ValueError:
            rel = os.path.basename(pkgdir)
        while len(rel) > 1 and textfit.width(textfit.DEFAULT_FONT, rel) > ownsystem.LIST_W:
            rel = '…' + rel[2:]
        return rel

    def update_local_check(self, pkgdir):
        """the real path of a package folder the display may delete -- BLOCKING (update_call). Raises PkgRefused
        unless: it lies inside a USB* folder of the gcodes folder (never that folder itself, which may hold the
        owner's files), no symbolic link on the way (the real path is the folder's own path under the real gcodes
        folder), the USB* folder is no mount point in the mount table (a stick), no folder from it down to the
        package and none inside the package is a mount point, and the manifest is still there"""
        base = os.path.abspath(self.gcodes)
        given = os.path.abspath(pkgdir)
        try:
            rel = os.path.relpath(given, base)
        except ValueError:                       # another drive (not Linux)
            raise PkgRefused('%s lies outside the gcodes folder' % pkgdir)
        parts = rel.split(os.sep)
        if os.path.isabs(rel) or len(parts) < 2 or not parts[0].startswith('USB') \
                or any(p in ('', os.curdir, os.pardir) for p in parts):
            raise PkgRefused('%s is no folder inside gcodes/USB*' % pkgdir)
        root = os.path.realpath(base)
        real = os.path.realpath(given)
        if os.path.normcase(real) != os.path.normcase(os.path.join(root, *parts)):
            raise PkgRefused('%s leads through a symbolic link to %s' % (pkgdir, real))
        mounts = self.usb_mounts()
        if mounts is None:
            raise PkgRefused('no mount table: a stick cannot be told from a folder')
        if parts[0] in {os.path.basename(m) for m in mounts}:
            raise PkgRefused('%s is on a stick' % pkgdir)
        path = root
        for part in parts:
            path = os.path.join(path, part)
            if os.path.islink(path) or os.path.ismount(path):
                raise PkgRefused('%s is a link or a mount point' % path)
        for top, dirs, _ in os.walk(real):       # links are not followed; rmtree deletes the link, not its target
            for d in dirs:
                if os.path.ismount(os.path.join(top, d)):
                    raise PkgRefused('%s holds a mount point' % pkgdir)
        if not os.path.isfile(os.path.join(real, 'manifest.json')):
            raise PkgRefused('%s holds no manifest.json' % pkgdir)
        return real

    @staticmethod
    def update_local_whole(pkgdir):
        """is the package folder the release's own (named UNBOUND-UPDATE), so that it goes as a whole?"""
        return os.path.basename(os.path.normpath(pkgdir)) == uu.PKG_SUBDIR

    @staticmethod
    def update_local_files(real):
        """the names of the package's own files in its folder, from its manifest -- BLOCKING. Plain names only (a
        name with a folder in it, or . and .., is no file of this folder); a USER: pattern (the owner's own AMS
        firmware) is no name: such files stay. The manifest itself comes last, so a delete cut short can be asked
        again."""
        _, comps = uu.read_manifest(os.path.join(real, 'manifest.json'))
        names = []
        for cid, c in comps.items():
            for name in (c['file'], c.get('install') or (uu.INSTALL_DEFAULT if cid == 'unbound' else None)):
                if not name or str(name).startswith('USER:'):
                    continue
                if name != os.path.basename(name) or name in (os.curdir, os.pardir) or os.altsep and os.altsep in name:
                    log.warning('update package: %r is no plain file name -- left alone', name)
                    continue
                if name not in names and name != 'manifest.json':
                    names.append(name)
        return names + ['manifest.json']

    def update_local_remove(self, pkgdir):
        """delete the package after update_local_check -- BLOCKING (update_call). A folder named UNBOUND-UPDATE is the
        release's own and goes whole. Any other folder (2026-12-14) may hold the owner's files as well: only the files
        the manifest names go, and the folder only when that leaves it empty. Then its parent goes too when it is the
        USB* folder, is left empty, and is neither a link nor a mount point. The paths deleted."""
        real = self.update_local_check(pkgdir)
        if self.update_local_whole(real):
            shutil.rmtree(real)
            gone = [real]
        else:
            gone = []
            for name in self.update_local_files(real):
                path = os.path.join(real, name)
                if os.path.islink(path) or os.path.isfile(path):     # a link goes as a link; never a folder
                    os.remove(path)
                    gone.append(path)
            if not os.listdir(real):
                os.rmdir(real)
                gone.append(real)
        if os.path.exists(real):
            return gone                           # the owner's folder stays, and so does the one around it
        parent = os.path.dirname(real)
        root = os.path.realpath(os.path.abspath(self.gcodes))
        if os.path.normcase(os.path.dirname(parent)) == os.path.normcase(root) \
                and os.path.basename(parent).startswith('USB') and not os.path.islink(parent) \
                and not os.path.ismount(parent) and not os.listdir(parent):
            os.rmdir(parent)
            gone.append(parent)
        return gone

    def update_event(self, action, arg):
        if action == 'open':                     # the page's preinit: it wiped every text
            self.update_render()
        elif self.up_run:                        # nothing to choose and no way back while it installs
            return
        elif action == 'back':
            self.panel.goto('system')
        elif action == 'row':
            try:
                row = self.up_rows[int(arg) - 1]
            except (ValueError, IndexError):
                return
            if self.update_tickable(row):        # without its file there is nothing to install
                self.up_sel ^= {row['id']}
                self.up_where = ''               # seen: the step line counts the ticks again
                self.update_render()
        elif action == 'all':
            self.up_where = ''
            # what the page ticks by itself (an update, not installed), not every row with a file: an older or the
            # same kit always failed and stopped everything after it (2026-11-27); the others stay tickable by hand
            wanted = {r['id'] for r in self.up_rows if r['default'] and self.update_tickable(r)}
            self.up_sel = set() if self.up_sel and wanted <= self.up_sel else wanted
            self.update_render()
        elif action == 'go':
            self.update_ask()

    # ------------------------------------------------------------------ the page
    def update_state(self, row):
        """(text, palette key) of a row's state on the right"""
        run, cid = self.up_run, row['id']
        if run and cid in run['ordered']:
            i = run['ordered'].index(cid)
            if i < run['done']:
                return self.msg('up_r_done'), 'ok'
            if i == run['done']:
                return self.msg('up_r_run'), 'accent_hi'
            return self.msg('up_r_wait'), 'muted'
        if not row['file_ok']:
            return self.update_nofile_text(self.up_comps.get(cid, {})), 'muted'
        key, colour = {uu.STATUS_UPTODATE: ('up_st_ok', 'ok'), uu.STATUS_UPDATE: ('up_st_update', 'accent_hi'),
                       uu.STATUS_DOWNGRADE: ('up_st_down', 'muted'),
                       uu.STATUS_OTHER_BUILD: ('up_st_other', 'text'),
                       uu.STATUS_UNFINISHED: ('up_st_unfinished', 'accent_hi'),
                       uu.STATUS_NEW: ('up_st_new', 'accent_hi')}.get(row['status'], ('up_st_unknown', 'muted'))
        return self.msg(key), ('muted' if run else colour)

    def update_percent(self):
        run = self.up_run
        if not run or not run['ordered']:
            return 0
        return int(run['done'] * 100 / len(run['ordered'])) // PROGRESS_STEP * PROGRESS_STEP

    def update_render(self):
        if self.panel.current_page != 'update':
            return
        p, run = self.panel, self.up_run
        check = own_hmi.PICTURES['maint_base'] + self.picset * own_hmi.PICTURES['maint_stride']
        for n in range(1, ROWS + 1):
            row = self.up_rows[n - 1] if n <= len(self.up_rows) else None
            p.vis('update', 'p_chk%d' % n, row is not None)
            if row is None:
                for name in ('t_nm', 't_ver', 't_st'):
                    p.set('update.%s%d.txt' % (name, n), '')
                continue
            ticked = row['id'] in (run['ordered'] if run else self.up_sel)
            state, colour = self.update_state(row)
            name = row['name'][:40]
            p.set('update.p_chk%d.pic' % n, check + (9 if ticked else 8))
            # the label font is Latin only: any other script gets the general font
            p.set('update.t_nm%d.font' % n, 8 if all(ord(ch) < 0x180 for ch in name) else 4)
            p.set('update.t_nm%d.pco' % n, self.colour('text' if self.update_tickable(row) else 'muted'))
            p.set('update.t_nm%d.txt' % n, name)
            p.set('update.t_ver%d.txt' % n, '%s → %s' % (row['installed'], row['available']))
            p.set('update.t_st%d.pco' % n, self.colour(colour))
            p.set('update.t_st%d.txt' % n, state)
        if run:
            total = len(run['ordered'])
            step = min(run['done'] + 1, total)
            cid = run['ordered'][step - 1]
            percent = self.update_percent()
            p.set('update.t_step.pco', self.colour('text'))
            p.set('update.t_step.txt', '%d / %d · %s' % (step, total, self.up_comps[cid]['name'][:40]))
            p.set('update.t_pct.txt', '%d %%' % percent)
            p.set('update.j_prog.val', percent)
        else:
            p.set('update.t_step.pco', self.colour('muted'))
            p.set('update.t_step.txt', self.up_note or getattr(self, 'up_where', '')
                  or self.msg('up_hint', len(self.up_sel)))
            p.set('update.t_pct.txt', '')
        p.vis('update', 'j_prog', bool(run))
        for name, box in BUTTONS:
            p.vis('update', name, not run)
            if run:                              # their shapes stay in the page picture: paint the page over them
                p.command('fill %d,%d,%d,%d,%d' % (box + (self.colour('bg'),)))

    # ------------------------------------------------------------------ plan and question
    def update_ask(self):
        comps = self.up_comps
        if not self.update_free():               # a print, or an MCU flash (2026-12-14)
            return
        if not self.up_sel:
            self.confirm(self.msg('up_none_t'), self.msg('up_none_b'), yes=False, worm='idea')
            return
        ordered, why = self.update_plan_check(comps, self.up_installed, self.up_sel)
        if why:
            self.confirm(self.msg('up_block_t'), why, yes=False, worm=True)
            return
        if 'ams' in ordered and not self.settings.get(AMS_SETTING, AMS_DEFAULT):
            self.confirm(self.msg('up_ams_off_t'), self.msg('up_ams_off_b'), yes=False, worm=True)
            return
        # more than one component: always one after the other, and the question says so
        title = self.msg('up_plan_t' if len(ordered) > 1 else 'up_one_t')
        self.confirm(title, self.update_plan_text(comps, self.up_installed, ordered, self.up_sel),
                     action=lambda: self.update_run(ordered), worm='think')

    def update_plan_check(self, comps, installed, selected):
        """(ordered ids, None) when the plan holds, (None, notice body) when not: what a selection needs and every
        file the plan uses on the stick. The page asks nothing without it, and the steps saved for after a restart
        go through it again before they are offered (2026-11-30) -- needs self.up_dir set to the package"""
        try:
            ordered, _ = uu.build_plan(comps, installed, sorted(selected))
        except uu.PlanBlocked as e:
            name = lambda cid: comps[cid]['name'] if cid in comps else cid          # noqa: E731
            return None, self.msg('up_block_b', name(e.cid), name(e.dep), e.constraint)
        except ValueError as e:
            return None, str(e)[:200]
        for cid in ordered:                      # something the plan pulled in may lack its file
            if self.update_file(uu, comps[cid]) is None:
                return None, '%s\r%s' % (comps[cid]['name'], self.update_nofile_text(comps[cid]))
        return ordered, None

    def update_plan_text(self, comps, installed, ordered, selected):
        """the question's lines: one per step, what the plan added marked *"""
        lines = ['%d. %s  %s → %s%s' % ((n, comps[cid]['name']) + uu.ver_labels(cid, comps[cid], installed)
                                         + ('' if cid in selected else ' *',))
                 for n, cid in enumerate(ordered, 1)]
        if any(cid not in selected for cid in ordered):
            lines.append(self.msg('up_added'))
        return '\r'.join(lines[:6])

    # ------------------------------------------------------------------ installing, one after the other
    def update_show(self):
        """the update page with the current state (after the question, and again after the panel's own update)"""
        if self.panel.current_page != 'update':
            self.panel.goto('update')            # its preinit answers with @update:open, which renders too
        self.update_render()

    async def update_run(self, ordered):
        if not self.update_free():               # a print, or an MCU flash (2026-12-14)
            return
        # the steps saved for after a restart are dropped only now that a run really starts (2026-11-27): the "Yes"
        # to update_resume ends here, and a run started from the page supersedes them; a host step in this run saves
        # what is left after it again
        await self.update_call(uu.clear_pending)
        total = len(ordered)
        self.up_run = {'ordered': list(ordered), 'done': 0}
        try:
            # every planned file against the manifest's checksums before anything is installed (2026-11-27); the
            # page shows the run meanwhile, so nothing can be tapped twice while a bundle of tens of MB is read
            self.update_show()
            bad = await self.update_call(uu.bad_files, self.up_comps, self.up_dir, list(ordered))
            if bad:
                log.error('update package: files damaged or missing: %s', bad)
                self.confirm(self.msg('upd_fail_t'), self.update_bad_text(bad), yes=False, worm=True)
                self.confirm_back = 'system'
                return
            for n, cid in enumerate(ordered, 1):
                c = self.up_comps[cid]
                rest = ordered[n:]
                log.info('update %d/%d: %s -> %s', n, total, cid, c['version'])
                self.update_show()
                try:
                    ok, why = await self.update_step(uu, cid, c)
                except Exception as e:
                    log.error('update step %s failed: %r', cid, e)
                    ok, why = False, self.update_fail_text(str(e) or type(e).__name__)
                if not ok:                       # stop here: nothing after a failed step is installed
                    log.error('update stopped at %s: %s', cid, why)
                    if why is not None and cid == 'ams' and await self.update_call(uu.ams_pending):
                        # the AMS waits in its update mode: offer the repeat at once, not only after a restart
                        # (its own question; the reason is in the log)
                        self.confirm(self.msg('upd_fail_t'), '%s\r%s' % (c['name'], self.msg('up_amsre_b')),
                                     action=self.ams_resume_run, worm=True)
                    elif why is not None:        # None: the step showed its own notice
                        self.confirm(self.msg('upd_fail_t'), ('%s\r%s' % (c['name'], why))[:200], yes=False,
                                     worm=True)
                    self.confirm_back = 'system'
                    return
                self.up_run['done'] = n
                if c.get('reboot'):              # the host changed under us: the restart puts it to work, and
                    if rest:                     # what is left runs after it (update_resume)
                        await self.update_call(uu.save_pending, self.up_dir, rest, False)
                        await self.update_call(bind_pending, self.up_manifest_sha)
                    boot = ownsystem.boot_id()
                    if boot:
                        self.settings.set(REBOOT_DUE, boot)
                    # guard: the question can stand for long -- a print started meanwhile must not lose its host
                    self.confirm(self.msg('up_reboot_t'), self.msg('up_reboot_b' if rest else 'up_reboot_b1'),
                                 action=self.update_reboot, worm='think', guard=self.update_free)
                    self.confirm_back = 'system'
                    return
            self.confirm(self.msg('upd_done_t'), self.msg('up_done_b'), yes=False)
            self.confirm_back = 'system'
        finally:
            self.up_run = None

    async def update_step(self, uu, cid, c):
        """install one component; (True, '') or (False, reason) -- reason None when a notice is already up"""
        path = self.update_file(uu, c)
        if path is None:
            return False, self.update_nofile_text(c)
        # again right before its file is used: the stick may have been changed since the run began
        bad = await self.update_call(uu.bad_files, {cid: c}, self.up_dir)
        if bad:
            log.error('update step %s: files damaged or missing: %s', cid, bad)
            self.confirm(self.msg('upd_fail_t'), self.update_bad_text(bad), yes=False, worm=True)
            return False, None
        if cid == 'display':
            try:
                tftflash.inspect(path)
            except (OSError, tftflash.FlashError) as e:
                return False, self.update_flash_text(e) or self.update_fail_text(str(e))
            if not await self.flash_tft(path):     # tftflash: 230400, on failure 115200
                return False, None
            await self.update_call(uu.write_display_marker, c['version'])
            await self.sleep(PANEL_BOOT)         # the panel restarts; the next page or notice needs it back
            return True, ''
        if cid == 'ams':
            if not self.settings.get(AMS_SETTING, AMS_DEFAULT):
                return False, self.msg('up_ams_off_b')
            why = await self.update_call(uu.ams_check, path, c['version'])
            if why == 'pending':                 # an earlier update did not finish: that one first
                self.confirm(self.msg('up_amsre_t'), self.msg('up_amsre_b'), action=self.ams_resume_run,
                             worm='think')
                return False, None
            if why:
                return False, self.msg(AMS_WHY.get(why, 'up_ams_tool'))
            self.ams_running_notice()
        rc = await self.update_call(uu.INSTALL[cid], c, self.up_dir, False)
        if rc != 0:
            if cid == 'unbound':                 # the installer says why, with a keyword the display translates
                return False, self.update_host_text(getattr(uu, 'host_error', None), rc)
            if cid == 'ams' and rc == uu.AMS_UNTOUCHED:
                # refused before anything was sent, and the marker taken back (updatepkg.run_ams_update): no
                # "waits in its update mode", no repeat (2026-12-14)
                return False, self.msg('up_ams_untouched')
            return False, self.update_fail_text('rc=%s' % rc)
        # with a commit in the package the kit must stand on it afterwards, not only on its number
        commit = uu.want_commit(cid, c)
        verify = (uu.verify_component, cid, c['version']) + ((commit,) if commit else ())
        if not await self.update_call(*verify):
            return False, self.msg('up_verify')
        return True, ''

    def update_resume_check(self):
        """on the first Home after the start: steps saved for after a restart? (a file test, nothing else)"""
        if self.up_resume_checked:
            return
        self.up_resume_checked = True
        if os.path.isfile(uu.PENDING):
            self.spawn(self.update_resume())
        elif os.path.isfile(uu.AMS_PENDING):
            self.spawn(self.ams_resume())

    def ams_running_notice(self, resume=False):
        """while the AMS is written: no buttons, and what must not happen now"""
        self.confirm(self.msg('up_ams_run_t'), self.msg('up_ams_run_b2' if resume else 'up_ams_run_b'),
                     buttons=False, worm='think')

    async def ams_resume(self):
        """an AMS update that did not finish (power, cable): the AMS waits in its update mode and does nothing
        else, so offer to repeat it -- from the copy of the firmware the step kept, no stick needed"""
        pend = await self.update_call(uu.ams_pending)
        if not pend or not self.settings.get(AMS_SETTING, AMS_DEFAULT):
            return
        if await self.ams_marker_stale(pend):
            return

        def later():                             # "No": asked again at the next start -- unless it is stale by then
            self.spawn(self.ams_marker_stale(pend))
        self.confirm(self.msg('up_amsre_t'), self.msg('up_amsre_b'), action=self.ams_resume_run, no=later,
                     worm='think')
        self.confirm_back = 'system'

    async def ams_marker_stale(self, pend):
        """The AMS of the marker answers arco_ams with its firmware version, so it does not wait in its update mode
        (2026-12-14): the marker is dropped instead of asking on every start. True when it was dropped."""
        try:
            stale = await self.update_call(uu.ams_pending_stale, pend)
        except Exception as e:                   # noqa: BLE001 -- unknown: the marker stays
            log.warning('AMS marker check: %r', e)
            return False
        if stale:
            log.warning('AMS update marker dropped: the AMS on %s answers with its firmware', pend.get('port'))
            await self.update_call(uu.clear_ams_pending)
        return bool(stale)

    async def ams_resume_run(self):
        if not self.update_free():               # a print, or an MCU flash (2026-12-14)
            return
        pend = await self.update_call(uu.ams_pending)
        if not pend:
            return
        why = await self.update_call(uu.ams_check, pend['firmware'], pend['version'], True)
        if why:
            self.confirm(self.msg('upd_fail_t'), 'AMS\r' + self.msg(AMS_WHY.get(why, 'up_ams_tool')), yes=False,
                         worm=True)
            self.confirm_back = 'system'
            return
        self.ams_running_notice(resume=True)
        try:
            rc = await self.update_call(uu.resume_ams, False)
        except Exception as e:                   # noqa: BLE001 -- shown, the marker stays for the next try
            log.error('AMS resume: %r', e)
            rc = 1
        if rc == 0:
            self.confirm(self.msg('upd_done_t'), self.msg('up_done_b'), yes=False)
        elif await self.update_call(uu.ams_pending):
            self.confirm(self.msg('upd_fail_t'), 'AMS\r%s\r(rc=%s)' % (self.msg('up_amsre_b'), rc),
                         action=self.ams_resume_run, worm=True)
        else:
            self.confirm(self.msg('upd_fail_t'), 'AMS\r' + self.update_fail_text('rc=%s' % rc), yes=False,
                         worm=True)
        self.confirm_back = 'system'

    async def update_resume(self):
        """after the restart a host step asked for: offer the steps it saved (updatepkg.save_pending), on the panel,
        with the same checks as before (print running, AMS lock, file on the stick). The saved steps stay until the
        owner has answered (2026-11-27): another dialog that replaces the question (Klipper reporting a problem right
        after the restart) keeps them, and the next start of the service asks again. "Yes" drops them when the run
        starts (update_run), "No" at once; a missing stick or nothing left to install drops them too, so those do
        not come back on every start.

        The saved steps are not trusted on their own (2026-11-30): only the path was saved, and another package at
        that path after the restart was installed with its own manifest and checksums, past the plan checks of the
        page -- a display firmware the page refused reached the flasher this way. Now the job carries the checksum of
        the manifest the update was planned from (bind_pending), and what is left goes through the page's plan
        checks again (update_plan_check). Jobs without the checksum are checked in full and offered when the checks
        hold: the arcoscreen that ran the host step is the one from before it, so the first update into this version
        always leaves such a job, and refusing it would stop every such update halfway. Either refusal drops the
        job, so it is not offered again."""
        pend = await self.update_call(uu.load_pending)
        if not pend:
            await self.update_call(uu.clear_pending)     # an unreadable file: not looked at on every start
            return
        pkgdir = pend['package']
        manifest = os.path.join(pkgdir, 'manifest.json')
        waited = 0
        while not os.path.isfile(manifest) and waited < RESUME_WAIT:
            await self.sleep(5)
            waited += 5
        try:
            sha = await self.update_call(uu.file_sha256, manifest)       # before the read, as update_open does
            _, comps = uu.read_manifest(manifest)
        except (OSError, ValueError, KeyError, TypeError) as e:
            log.warning('update resume: %s', e)
            await self.update_call(uu.clear_pending)     # the notice says how to go on: System -> USB
            self.confirm(self.msg('up_lost_t'), self.msg('up_lost_b'), yes=False, worm=True)
            return
        want = pend.get(PENDING_SHA)
        if want is not None and str(want).lower() != sha:
            log.error('update resume: the package at %s is not the one the update began with (manifest %s, saved %s)',
                      pkgdir, sha[:12], str(want)[:12])
            await self.update_resume_refused(self.msg('up_changed_b'))
            return
        rest = [cid for cid in pend['remaining'] if cid in comps]
        if not rest:
            await self.update_call(uu.clear_pending)
            return
        installed = await self.update_call(uu.installed_versions)
        ams = self.state.get(getattr(self, 'ams_obj', None) or '', {}).get('version')
        if ams and not installed.get('ams'):                 # the panel already knows it from arco_ams
            installed['ams'] = ams
        # What reached the package's version in the meantime is left out: a display flashed by the start's own
        # question, from the menu or by the repair of an interrupted upload was flashed a second time here, ten
        # minutes for nothing (audit 2026-11-26). Up to date means the number and, where the package names one,
        # the commit: another build of the same number is still to be installed.
        there = [cid for cid in rest if uu.comp_status(cid, comps[cid], installed) == uu.STATUS_UPTODATE]
        if there:
            log.info('update resume: %s at the package\'s version already -- left out', there)
            rest = [cid for cid in rest if cid not in there]
        if not rest:
            await self.update_call(uu.clear_pending)
            return
        rows = uu.status_rows(comps, installed)
        self.up_dir, self.up_comps, self.up_installed, self.up_run = pkgdir, comps, installed, None
        # a second host step in this run binds its own rest to the same manifest
        self.up_manifest_sha = sha
        # the plan as the page makes it: what is left must still fit what is installed now, and what it needs comes
        # along (marked *, as on the page)
        ordered, why = self.update_plan_check(comps, installed, rest)
        if why:
            log.error('update resume: %s refused by the plan: %s', rest, ' '.join(why.split()))
            await self.update_resume_refused(why)
            return
        for row in rows:
            row['file_ok'] = self.update_file(uu, comps[row['id']]) is not None
        self.up_rows, self.up_sel, self.up_note, self.up_where = rows[:ROWS], set(rest), '', ''
        log.info('update resume: %s from %s', ordered, pkgdir)
        # leaving the page or a dialog that replaces this one is no answer: the steps stay for the next start
        self.confirm(self.msg('up_resume_t'), self.update_plan_text(comps, installed, ordered, rest),
                     action=lambda: self.update_run(ordered), no=uu.clear_pending, worm='think')
        self.confirm_back = 'system'

    async def update_resume_refused(self, why):
        """the saved steps are not installed: dropped, so the next start does not offer them again, and the
        reason on the notice (the files on the stick stay as they are; System -> USB starts a new update)"""
        await self.update_call(uu.clear_pending)
        self.confirm(self.msg('up_lost_t'), why[:200], yes=False, worm=True)
        self.confirm_back = 'system'

    def update_reboot_ask(self, first=''):
        """a kit that came over the network is installed: offer the restart. `first`: a line before the question"""
        boot = ownsystem.boot_id()
        if boot:
            self.settings.set(REBOOT_DUE, boot)
        body = self.msg('up_reboot_b1')
        self.confirm(self.msg('up_reboot_t'), first + '\r' + body if first else body, action=self.update_reboot,
                     worm='think', guard=self.update_free)
        self.confirm_back = 'system'

    async def update_reboot(self):
        self.confirm(self.msg('pw_down_t'), self.msg('pw_reboot_b'), buttons=False, worm=True)
        log.warning('update: restart after the host step')
        try:
            await self.mr.call('machine.reboot')
        except RuntimeError as e:                # Moonraker's own error answer: it did not restart
            log.error('machine.reboot refused: %s', e)
            self.confirm(self.msg('up_reboot_fail_t'), '%s\r%s' % (str(e).strip()[:120], self.msg('up_reboot_fail_b')),
                         yes=False, worm=True)
            self.confirm_back = 'system'
        except Exception as e:                   # the connection drops while Linux goes down
            log.info('machine.reboot: %s', e)

    def update_reboot_due(self):
        """True while a host step's restart is still to come in this boot (System page)"""
        due = self.settings.get(REBOOT_DUE)
        if not due:
            return False
        if due == ownsystem.boot_id():
            return True
        self.settings.set(REBOOT_DUE, None)     # Linux has started again since
        return False
