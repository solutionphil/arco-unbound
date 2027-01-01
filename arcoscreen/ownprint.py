# Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.
"""Host side of the print pages (mixin for ownpanel.OwnScreen): the printing page with the model preview, pause /
resume / cancel, the pause dialog, the progress on the Home Print tile.

Events:
  @home:print                          file list, or the printing page while a print runs or is paused
  @print:open|pause|tune|stop|lock     pause toggles pause / resume; stop asks first (printer.print.cancel);
                                       lock: the screensaver, locked (hold 2 s to unlock)
  @job:open|map <n>|start|cancel       the page before a print: preview, time, filament, tool -> AMS slot
                                       (ARCO_AMS_MAP, reset at the end of the print), start / back to the files
                                       (or to the history list it came from); start is refused while two colours
                                       are set to the same slot
  @tune:open|speed <+-n|=n>|flow <+-n|=n>|z <+1|-1>|zstep|fan <+-n|=n>|temp <n|b> <+-5>
                                       speed M220 (10-300 %), flow M221 (50-150 %), Z babystep 0.01 mm (also
                                       printing; z -1 raises the nozzle, the value shown is the z_offset; zstep: none),
                                       part fan M106 (S0 = off: the Arco has no [fan], so no M107), heater targets

A print that starts (from the panel, Mainsail or a macro) opens the printing page, unless the screensaver shows
(it carries the progress itself). A pause the panel did not ask for opens a dialog with the reason (why the AMS
failed, a filament runout when a sensor or the AMS says so) and "Resume". The end of a print (done, cancelled,
error) opens a summary with duration and filament and "Print again" (no tone).

The model preview: thumb.py turns the slicer's thumbnail into `fill` rectangles; they are queued after the page
change, so the panel paints them over the freshly drawn page. The drawing goes out in small chunks and stops when
the page changes.
"""
import asyncio
import json
import logging
import os
import re
import time

from . import bands, mosaic, own_hmi, textfit, thumb, views
from .ownams import TEMP_CHOICES, TIMEOUTS, fail_message as ams_fail_message, from_ams, timed_out

log = logging.getLogger('arcoscreen.ownprint')

MSG = {   # key: (de, en, zh_hans, zh_hant, fr, es)
    'pr_pause': ('Pause', 'Pause', '暂停', '暫停', 'Pause', 'Pausa'),
    'pr_resume': ('Fortsetzen', 'Resume', '恢复', '恢復', 'Reprendre', 'Reanudar'),
    'pr_state_printing': ('Druckt', 'Printing', '打印中', '列印中', 'Impression', 'Imprimiendo'),
    'pr_state_heating': ('Heizt auf', 'Heating', '加热中', '加熱中', 'Chauffe', 'Calentando'),
    'pr_state_paused': ('Pausiert', 'Paused', '已暂停', '已暫停', 'En pause', 'En pausa'),
    'pr_state_complete': ('Fertig', 'Done', '已完成', '已完成', 'Terminé', 'Hecho'),
    'pr_state_cancelled': ('Abgebrochen', 'Cancelled', '已取消', '已取消', 'Annulé', 'Cancelado'),
    'pr_state_error': ('Fehler', 'Error', '错误', '錯誤', 'Erreur', 'Error'),
    'pr_state_standby': ('Bereit', 'Ready', '就绪', '就緒', 'Prêt', 'Listo'),
    'pr_time': ('Zeit %s · Rest %s', 'Time %s · left %s', '用时 %s · 剩余 %s', '用時 %s · 剩餘 %s',
                'Durée %s · reste %s', 'Tiempo %s · faltan %s'),
    'pr_eta': ('Fertig gegen %s Uhr', 'Done at about %s', '预计 %s 完成', '預計 %s 完成', 'Fin vers %s', 'Fin aprox. %s'),
    'pr_layer': ('Schicht %s / %s', 'Layer %s / %s', '层 %s / %s', '層 %s / %s', 'Couche %s / %s', 'Capa %s / %s'),
    'pr_temps': ('Düse %s · Bett %s', 'Nozzle %s · bed %s', '喷嘴 %s · 热床 %s', '噴嘴 %s · 熱床 %s',
                 'Buse %s · plateau %s', 'Boquilla %s · cama %s'),
    'pr_speed': ('Tempo %d %% · %s', 'Speed %d %% · %s', '速度 %d %% · %s', '速度 %d %% · %s',
                 'Vitesse %d %% · %s', 'Velocidad %d %% · %s'),
    'pr_stop_t': ('Druck abbrechen?', 'Cancel the print?', '取消打印？', '取消列印？',
                  "Annuler l'impression ?", '¿Cancelar impresión?'),
    'pr_stop_b': ('Der Druck wird beendet und kann nicht fortgesetzt werden.',
                  'The print ends and cannot be continued.', '打印将结束，且无法继续。', '列印將結束，且無法繼續。',
                  "L'impression s'arrête et ne peut pas être reprise.",
                  'La impresión termina y no se puede reanudar.'),
    'pr_stop_yes': ('Druck abbrechen', 'Cancel print', '取消打印', '取消列印', 'Annuler impr.', 'Sí, cancelar'),
    'pr_paused_t': ('Druck pausiert', 'Print paused', '打印已暂停', '列印已暫停', 'Impression en pause', 'Impresión en pausa'),
    'pr_paused_b': ('Der Druck wartet. Fortsetzen, sobald alles bereit ist.',
                    'The print is waiting. Resume when everything is ready.', '打印正在等待。准备就绪后请恢复。',
                    '列印正在等待。準備就緒後請恢復。',
                    "L'impression attend. Reprendre quand tout est prêt.",
                    'La impresión espera. Reanudar cuando todo esté listo.'),
    # the AMS does not print above 45 °C (the dryer's heat): arco_ams tries again and resumes by itself
    'ah_t': ('AMS noch zu warm', 'AMS still too warm', 'AMS 温度仍过高', 'AMS 溫度仍過高', 'AMS encore trop chaud',
             'AMS aún demasiado caliente'),
    'ah_b': ('Die AMS-Einheit ist noch über 45 °C warm (der Trockner war an). Bitte warten, bis sie abgekühlt ist – '
             'der Druck geht dann von selbst weiter.',
             'The AMS unit is still above 45 °C (the dryer was on). Please wait until it has cooled down – the print '
             'then goes on by itself.',
             'AMS 单元仍高于 45 °C（干燥器刚开过）。请等待其冷却，之后打印会自动继续。',
             'AMS 單元仍高於 45 °C（乾燥器剛開過）。請等待其冷卻，之後列印會自動繼續。',
             "L'unité AMS est encore au-dessus de 45 °C (le séchoir était allumé). Patientez jusqu'à ce qu'elle "
             "refroidisse – l'impression reprend ensuite d'elle-même.",
             'La unidad AMS sigue por encima de 45 °C (el secador estaba encendido). Espera a que se enfríe: la '
             'impresión continúa sola después.'),
    'pr_runout_b': ('Filament ist zu Ende oder gerissen. Neues Filament laden (Home → Filament), dann fortsetzen.',
                    'The filament ran out or broke. Load new filament (Home → Filament), then resume.',
                    '耗材用完或断裂。请装入新耗材（主页 → 耗材），然后恢复。',
                    '線材用完或斷裂。請裝入新線材（主頁 → 線材），然後恢復。',
                    'Le filament est épuisé ou cassé. Charger du filament (Accueil → Filament), puis reprendre.',
                    'El filamento se acabó o se rompió. Cargar filamento nuevo (Inicio → Filamento) y reanudar.'),
    # the AMS feeds this print (work mode 1 / 2): Resume feeds the slot again (arco_ams refeed, field
    # report 2026-11-25) -- the filament page is no way out here, its load and unload are for printing without the AMS
    'pr_runout_ams_b': ('Slot %d ist leer oder das Filament ist gerissen. Neue Spule in Slot %d einlegen, dann '
                        'Fortsetzen: das AMS zieht sie ein, spült und druckt weiter.',
                        'Slot %d is empty or the filament broke. Put a new spool into slot %d, then Resume: the AMS '
                        'feeds it, purges and the print goes on.',
                        '槽位 %d 已空或耗材断裂。请将新料卷放入槽位 %d，然后恢复：AMS 会自动进料、冲刷并继续打印。',
                        '槽位 %d 已空或線材斷裂。請將新料卷放入槽位 %d，然後恢復：AMS 會自動進料、沖刷並繼續列印。',
                        "Le slot %d est vide ou le filament est cassé. Mettre une nouvelle bobine dans le slot %d, "
                        "puis Reprendre : l'AMS la charge, purge et l'impression continue.",
                        'El slot %d está vacío o el filamento se rompió. Pon una bobina nueva en el slot %d y '
                        'reanuda: el AMS la carga, purga y la impresión sigue.'),
    # a multicolour print without AMS: the question before the first layer, the manual colour change (M600)
    'mm_t': ('Mehrfarbig ohne AMS', 'Multicolour without AMS', '无 AMS 的多色打印', '無 AMS 的多色列印',
             'Multicolore sans AMS', 'Multicolor sin AMS'),
    'mm_b': ('Die Datei ist für mehrere Farben gesliced, aber kein AMS ist verbunden. Mit Farbwechsel von Hand '
             'drucken (pausiert bei jeder Farbe) oder abbrechen, z. B. um das AMS anzuschließen.',
             'The file is sliced for several colours, but no AMS is connected. Print with a manual change at every '
             'colour (it pauses each time), or cancel, e.g. to connect the AMS.',
             '此文件为多色切片，但未连接 AMS。可手动换色打印（每次换色都会暂停），或取消打印，例如先连接 AMS。',
             '此檔案為多色切片，但未連接 AMS。可手動換色列印（每次換色都會暫停），或取消列印，例如先連接 AMS。',
             "Fichier multicolore, mais aucun AMS n'est connecté. Imprimer avec changement manuel à chaque couleur "
             "(pause à chaque fois) ou annuler, p. ex. pour brancher l'AMS.",
             'Archivo multicolor, pero no hay AMS conectado. Imprimir con cambio manual en cada color (pausa cada '
             'vez) o cancelar, p. ej. para conectar el AMS.'),
    'mm_go': ('Von Hand drucken', 'Print, manual', '手动换色打印', '手動換色列印', 'Imprimer (manuel)', 'Imprimir manual'),
    'mm_cancel': ('Abbrechen', 'Cancel', '取消', '取消', 'Annuler', 'Cancelar'),
    # the file check before a print starts (klippy-extras/unbound_filecheck.py): a question, one line per finding
    'fc_t': ('Datei passt nicht ganz', 'Check this file first', '请先检查此文件', '請先檢查此檔案',
             'Fichier à vérifier', 'Revisa este archivo'),
    'fc_standard': ('Mit dem Standardprofil des Slicers gesliced, nicht mit UNBOUND: AMS und Spülmenge stimmen dann '
                    'nicht.',
                    "Sliced with the slicer's own profile, not with UNBOUND: AMS mode and purge amount are wrong then.",
                    '此文件使用切片软件自带的配置切片，而非 UNBOUND 配置：AMS 模式和冲刷量将不正确。',
                    '此檔案使用切片軟體自帶的設定檔切片，而非 UNBOUND 設定檔：AMS 模式和沖刷量將不正確。',
                    "Tranché avec le profil d'origine du slicer, pas avec UNBOUND : mode AMS et purge seront faux.",
                    'Laminado con el perfil propio del slicer, no con UNBOUND: el modo AMS y la purga no serán '
                    'correctos.'),
    'fc_other': ('Nicht mit einem UNBOUND-Profil gesliced. Ist die Datei für diesen Drucker?',
                 'Not sliced with an UNBOUND profile. Is the file for this printer?',
                 '此文件未使用 UNBOUND 配置切片。它适用于本打印机吗？',
                 '此檔案未使用 UNBOUND 設定檔切片。它適用於本印表機嗎？',
                 "Pas tranché avec un profil UNBOUND. Le fichier est-il pour cette imprimante ?",
                 'No se laminó con un perfil UNBOUND. ¿Es un archivo para esta impresora?'),
    'fc_unknown': ('Unbekannte Befehle, werden übersprungen: %s', 'Unknown commands, will be skipped: %s',
                   '未知命令，将被跳过：%s', '未知命令，將被跳過：%s', 'Commandes inconnues, ignorées : %s',
                   'Comandos desconocidos, se omiten: %s'),
    'fc_outside': ('Fährt über den Druckraum hinaus: der Druck würde dort abbrechen.',
                   'Moves outside the travel: the print would stop there.',
                   '移动超出行程范围：打印会在该处中止。', '移動超出行程範圍：列印會在該處中止。',
                   "Sort de la course de la machine : l'impression s'arrêterait là.",
                   'Se sale del recorrido: la impresión se detendría ahí.'),
    'fc_go': ('Trotzdem drucken', 'Print anyway', '仍然打印', '仍然列印', 'Imprimer quand même', 'Imprimir igual'),
    'fc_cut': ('Das Ende der Datei fehlt, das Hochladen oder der Export ist abgebrochen. Bitte neu slicen oder neu '
               'hochladen.',
               'The end of this file is missing, the upload or the export broke off. Slice or upload it again.',
               '文件结尾缺失，上传或导出中断。请重新切片或重新上传。', '檔案結尾缺失，上傳或匯出中斷。請重新切片或重新上傳。',
               "La fin du fichier manque, l'envoi ou l'export a été interrompu. Tranchez ou envoyez-le à nouveau.",
               'Falta el final del archivo, la subida o la exportación se cortó. Lamínalo o súbelo de nuevo.'),
    # the manual colour change (M600 without AMS) in two steps: load, then check and go on
    'm6_t': ('Farbwechsel', 'Colour change', '换色', '換色', 'Changement de couleur', 'Cambio de color'),
    'm6_load_b': ('Altes Filament herausziehen und die nächste Farbe in den Extruder einführen. Dann »Laden«.',
                  'Pull the old filament out and feed the next colour into the extruder. Then "Load".',
                  '拔出旧耗材，将下一种颜色送入挤出机，然后点“装入”。', '拔出舊線材，將下一種顏色送入擠出機，然後點「裝入」。',
                  "Retirer l'ancien filament et insérer la couleur suivante dans l'extrudeur. Puis « Charger ».",
                  'Saca el filamento viejo e introduce el siguiente color en el extrusor. Luego «Cargar».'),
    'm6_next': ('Nächste Farbe: Filament %d in Orca.', 'Next colour: filament %d in Orca.', '下一种颜色：Orca 中的耗材 %d。',
                '下一種顏色：Orca 中的線材 %d。', 'Couleur suivante : filament %d dans Orca.',
                'Siguiente color: filamento %d en Orca.'),
    'm6_load': ('Laden', 'Load', '装入', '裝入', 'Charger', 'Cargar'),
    'm6_check_b': ('Kommt die neue Farbe sauber aus der Düse? Sonst noch etwas spülen.',
                   'Does the new colour come out of the nozzle clean? If not, purge some more.',
                   '喷嘴挤出的新颜色是否干净？否则再冲刷一些。', '噴嘴擠出的新顏色是否乾淨？否則再沖刷一些。',
                   'La nouvelle couleur sort-elle propre de la buse ? Sinon, purger encore.',
                   '¿Sale limpio el nuevo color por la boquilla? Si no, purga un poco más.'),
    'm6_go': ('Weiterdrucken', 'Continue', '继续打印', '繼續列印', 'Reprendre', 'Continuar'),
    'm6_more': ('Mehr spülen', 'Purge more', '再冲刷', '再沖刷', 'Purger plus', 'Purgar más'),
    # an AMS colour change in the status line of the printing page
    'pr_state_change': ('Farbwechsel → Slot %d …', 'Colour change → slot %d …', '换色 → 槽位 %d …', '換色 → 槽位 %d …',
                        'Changement → slot %d …', 'Cambio → slot %d …'),
    # one line in printing.t_state (238 px, font 4) with slot numbers up to 16 (test_display_decisions)
    'pr_state_purge': ('Farbe → Slot %d: spült …', 'Colour → slot %d: purging …',
                       '换色 → 槽位 %d：冲刷中 …', '換色 → 槽位 %d：沖刷中 …', 'Couleur → slot %d : purge …',
                       'Color → slot %d: purga …'),
    # the print start page: homing, heating, bed mesh, AMS load, then the printing page
    'ps_t': ('Druck startet', 'Print starting', '打印即将开始', '列印即將開始', "Démarrage de l'impression",
             'Iniciando impresión'),
    'ps_prep': ('Bereitet den Druck vor …', 'Getting the print ready …', '正在准备打印 …', '正在準備列印 …',
                "Préparation de l'impression …", 'Preparando la impresión …'),
    'ps_mesh': ('Bed Mesh %s: Punkt %d von %d', 'Bed mesh %s: point %d of %d', '热床网格%s：测量点 %d / %d',
                '熱床網格%s：測量點 %d / %d', 'Maillage %s : point %d sur %d', 'Malla %s: punto %d de %d'),
    'ps_adaptive': ('(adaptiv)', '(adaptive)', '（自适应）', '（自適應）', '(adaptatif)', '(adaptativa)'),
    'ps_full': ('(voll)', '(full)', '（完整）', '（完整）', '(complet)', '(completa)'),
    'ps_ams': ('AMS lädt Slot %d …', 'AMS loading slot %d …', 'AMS 正在从槽位 %d 进料 …', 'AMS 正在從槽位 %d 進料 …',
               "L'AMS charge le slot %d …", 'El AMS carga el slot %d …'),
    'pr_close': ('Schließen', 'Close', '关闭', '關閉', 'Fermer', 'Cerrar'),
    'pr_no_tune_t': ('Anpassen', 'Tune', '调整', '調整', 'Régler', 'Ajustar'),
    'pr_no_tune_b': ('Diese Seite kommt mit dem nächsten Display-Update.', 'This page comes with the next display '
                     'update.', '此页面将随下一次屏幕更新提供。', '此頁面將隨下一次螢幕更新提供。',
                     "Cette page arrive avec la prochaine MàJ de l'écran.",
                     'Esta página llega con la próxima actualización de la pantalla.'),
    # Pause / Cancel sent while an AMS colour change runs: Klipper takes them only once it is done (2026-11-27)
    'pr_wait_t': ('Farbwechsel läuft', 'Colour change running', '正在换色', '正在換色', 'Changement de couleur',
                  'Cambio de color en curso'),
    'pr_wait_pause_b': ('Die Pause folgt nach dem Farbwechsel. Das kann einige Minuten dauern.',
                        'Pause is carried out after the colour change. That can take a few minutes.',
                        '换色完成后将暂停打印，可能需要几分钟。', '換色完成後將暫停列印，可能需要幾分鐘。',
                        'La pause se fera après le changement de couleur. Cela peut prendre quelques minutes.',
                        'La pausa se hará tras el cambio de color. Puede tardar unos minutos.'),
    'pr_wait_stop_b': ('Der Abbruch folgt nach dem Farbwechsel. Das kann einige Minuten dauern.',
                       'Cancel is carried out after the colour change. That can take a few minutes.',
                       '换色完成后将取消打印，可能需要几分钟。', '換色完成後將取消列印，可能需要幾分鐘。',
                       "L'annulation se fera après le changement de couleur. Cela peut prendre quelques minutes.",
                       'La cancelación se hará tras el cambio de color. Puede tardar unos minutos.'),
    'pr_fail_t': ('Befehl abgelehnt', 'Command refused', '命令被拒绝', '命令被拒絕', 'Commande refusée', 'Comando rechazado'),
    # RESUME was tried and arco_ams reported why it failed: not "refused", and its own sentence (2026-12-14)
    'pr_resume_fail_t': ('Fortsetzen fehlgeschlagen', 'Resume failed', '恢复失败', '恢復失敗', 'Échec de la reprise',
                         'Error al reanudar'),
    'pr_resume_fail_b': ('Der Druck bleibt pausiert.', 'The print stays paused.', '打印仍处于暂停状态。',
                         '列印仍處於暫停狀態。', "L'impression reste en pause.", 'La impresión sigue en pausa.'),
    # a slot loaded or changed by hand on the AMS page during the pause settles the change the print owes: for a
    # failure of one slot that is the way out, and the notice says so (2026-12-14)
    'pr_resume_fail_way': ('Der Druck bleibt pausiert. Auf der AMS-Seite lässt sich ein anderer Slot laden.',
                           'The print stays paused. Another slot can be loaded on the AMS page.',
                           '打印仍处于暂停状态。可在 AMS 页面装入另一个槽位。',
                           '列印仍處於暫停狀態。可在 AMS 頁面裝入另一個槽位。',
                           "L'impression reste en pause. Un autre slot peut être chargé sur la page AMS.",
                           'La impresión sigue en pausa. Se puede cargar otro slot en la página del AMS.'),
    # a Pause / Resume call that ran into its time limit is no refusal: the step may still run (2026-12-14)
    'pr_noanswer_t': ('Keine Antwort', 'No answer', '无响应', '無回應', 'Pas de réponse', 'Sin respuesta'),
    # a Moonraker call that raised without a message of its own (ownams.CallErrorMixin.call_error_text, for every
    # page; here, as ownams.MSG holds only the AMS's failure sentences): str() of a timeout is '', and the notice
    # said "Command refused" with nothing under it (2026-12-14)
    # (2026-12-14) neutral: every page uses it (calibration, AMS jobs, SAVE_CONFIG), and most of them run no print;
    # the print page's own calls say where to look (pr_timeout_b)
    'call_timeout_b': ('Keine rechtzeitige Antwort vom Drucker. Der Schritt läuft vielleicht noch – kurz warten, '
                       'dann wiederholen.',
                       'No answer from the printer in time. The step may still be running - wait a moment, then '
                       'repeat it.',
                       '打印机未及时响应。该步骤可能仍在进行，请稍候再重复。',
                       '印表機未及時回應。該步驟可能仍在進行，請稍候再重複。',
                       "Pas de réponse de l'imprimante à temps. L'étape est peut-être encore en cours : patienter, "
                       "puis la relancer.",
                       'La impresora no respondió a tiempo. El paso puede seguir en marcha: espera un momento y '
                       'repítelo.'),
    'pr_timeout_b': ('Keine rechtzeitige Antwort vom Drucker. Der Schritt läuft vielleicht noch – erst auf der '
                     'Druckseite nachsehen, dann wiederholen.',
                     'No answer from the printer in time. The step may still be running - look at the print page '
                     'before you repeat it.',
                     '打印机未及时响应。该步骤可能仍在进行，重复之前请先查看打印页面。',
                     '印表機未及時回應。該步驟可能仍在進行，重複之前請先查看列印頁面。',
                     "Pas de réponse de l'imprimante à temps. L'étape est peut-être encore en cours : regarder la "
                     "page d'impression avant de la relancer.",
                     'La impresora no respondió a tiempo. El paso puede seguir en marcha: mira la página de '
                     'impresión antes de repetirlo.'),
    'call_lost_b': ('Die Verbindung zum Dienst des Druckers ist abgebrochen. Kurz warten und noch einmal versuchen.',
                    "The connection to the printer's service was lost. Wait a moment and try again.",
                    '与打印机服务的连接已断开。请稍候再试。', '與印表機服務的連線已中斷。請稍候再試。',
                    "La connexion au service de l'imprimante est perdue. Patienter un instant et réessayer.",
                    'Se perdió la conexión con el servicio de la impresora. Espera un momento y vuelve a intentarlo.'),
    'call_nomsg_b': ('Der Schritt ist ohne Meldung fehlgeschlagen.', 'The step failed without a message.',
                     '该步骤失败，没有任何信息。', '該步驟失敗，沒有任何訊息。', "L'étape a échoué sans message.",
                     'El paso falló sin ningún mensaje.'),
    # Pause / Resume on its way: the button and the status line say so from the tap on, not only once Klipper's
    # state moved -- after an AMS pause the refeed and purge take about 90 s, and the page looked dead (2026-12-14).
    # The status line holds one line of 238 px (test_display_decisions): the button says "Resuming", the line why
    # it takes long. (2026-12-14) The long line only when the resume heats or feeds (pr_resume_slow); a plain pause
    # goes on in seconds, and its status line just says "Resuming"; French and Spanish got their "a few" back.
    'pr_resuming': ('Setzt fort …', 'Resuming …', '恢复中 …', '恢復中 …', 'Reprise …', 'Reanudando …'),
    'pr_pausing': ('Hält an …', 'Pausing …', '暂停中 …', '暫停中 …', 'Mise en pause …', 'Pausando …'),
    'pr_state_resuming': ('Heizt, lädt: einige Minuten', 'Heats, feeds: a few minutes', '加热、进料：需几分钟',
                          '加熱、進料：需幾分鐘', 'Chauffe et charge : qq. min', 'Calienta y carga: unos min.'),
    'pr_state_pausing': ('Pause: letzte Bewegung …', 'Pausing after this move', '完成当前动作后暂停',
                         '完成目前動作後暫停', 'Pause après ce mouvement', 'Pausa tras este movimiento'),
    'pr_busy_b': ('Schon unterwegs – bitte warten.', 'Already on its way - please wait.', '正在执行，请稍候。',
                  '正在執行，請稍候。', 'Déjà en cours – veuillez patienter.', 'Ya está en marcha: espera, por favor.'),
    'j_starting': ('Startet …', 'Starting …', '启动...', '啟動...', 'Démarrage …', 'Iniciando …'),
    'home_print': ('Drucken', 'Print', '打印', '列印', 'Imprimer', 'Imprimir'),
    'fin_complete': ('Druck fertig', 'Print finished', '打印完成', '列印完成', 'Impression terminée', 'Impresión lista'),
    'fin_cancelled': ('Druck abgebrochen', 'Print cancelled', '打印已取消', '列印已取消',
                      'Impression annulée', 'Impresión cancelada'),
    'fin_error': ('Druck mit Fehler beendet', 'Print ended with an error', '打印因错误结束', '列印因錯誤結束',
                  'Impression arrêtée sur erreur', 'Impresión con error'),
    'fin_body': ('%s\rDauer %s · Filament %.1f m', '%s\rTime %s · filament %.1f m', '%s\r用时 %s · 耗材 %.1f 米',
                 '%s\r用時 %s · 線材 %.1f 公尺', '%s\rDurée %s · filament %.1f m', '%s\rTiempo %s · filam. %.1f m'),
    'fin_again': ('Nochmal drucken', 'Print again', '重新打印', '重新列印', 'Réimprimer', 'Repetir'),
    'j_time': ('Dauer ca. %s', 'About %s', '约 %s', '約 %s', 'Env. %s', 'Aprox. %s'),
    'j_fil': ('Filament %.1f m · %d g', 'Filament %.1f m · %d g', '耗材 %.1f 米 · %d 克', '線材 %.1f 公尺 · %d 克',
              'Filament %.1f m · %d g', 'Filamento %.1f m · %d g'),
    'j_fil_m': ('Filament %.1f m', 'Filament %.1f m', '耗材 %.1f 米', '線材 %.1f 公尺', 'Filament %.1f m',
                'Filamento %.1f m'),
    'j_mat': ('%s · Schicht %s', '%s · layer %s', '%s · 层高 %s', '%s · 層高 %s', '%s · couche %s', '%s · capa %s'),
    'j_map': ('T%d %s → Slot %d', 'T%d %s → slot %d', 'T%d %s → 槽 %d', 'T%d %s → 槽 %d',
              'T%d %s → slot %d', 'T%d %s → slot %d'),
    # Start with two colours on one slot is refused (job_double, 2026-12-23)
    'j_dbl_t': ('Slot %d ist doppelt belegt', 'Slot %d is used twice', '槽位 %d 重复使用', '槽位 %d 重複使用',
                'Slot %d choisi deux fois', 'Slot %d usado dos veces'),
    'j_dbl_b': ('%s stehen auf Slot %d.\rJede Farbe braucht ihren eigenen Slot.',
                '%s are set to slot %d.\rEach colour needs a slot of its own.',
                '%s 都使用槽位 %d。\r每种颜色需要各自的槽位。', '%s 都使用槽位 %d。\r每種顏色需要各自的槽位。',
                '%s : slot %d.\rChaque couleur a besoin de son propre slot.',
                '%s: slot %d.\rCada color necesita su propio slot.'),
    'j_noams': ('Kein AMS: Druck mit dem geladenen Filament', 'No AMS: prints with the loaded filament',
                '无 AMS：使用已装入的耗材打印', '無 AMS：使用已裝入的線材列印',
                "Pas d'AMS : impression avec le filament chargé",
                'Sin AMS: imprime con el filamento cargado'),
    'j_single': ('Einfarbig: Druck mit dem geladenen Filament', 'Single colour: prints with the loaded filament',
                 '单色：使用已装入的耗材打印', '單色：使用已裝入的線材列印',
                 'Monochrome : impression avec le filament chargé',
                 'Monocolor: imprime con el filamento cargado'),
    # (2026-12-14) a single-colour job with a usable AMS names the slot it takes (job_single_slot): %s = "3 (PETG)"
    # or "3"; the mismatch line names the file's material
    'j_s_head': ('Einfarbig: Druck mit Slot %s', 'Single colour: prints with slot %s', '单色：使用槽位 %s 打印',
                 '單色：使用槽位 %s 列印', 'Monochrome : impression avec le slot %s',
                 'Monocolor: imprime con el slot %s'),
    'j_s_load': ('Einfarbig: lädt Slot %s', 'Single colour: loads slot %s', '单色：装入槽位 %s', '單色：裝入槽位 %s',
                 'Monochrome : charge le slot %s', 'Monocolor: carga el slot %s'),
    'j_s_unknown': ('Einfarbig: Filament aus unbekanntem Slot im Kopf. Erst auf der AMS-Seite seinen Slot nennen.',
                    'Single colour: filament from an unknown slot is in the head. Name its slot on the AMS page '
                    'first.',
                    '单色：打印头中有未知槽位的耗材。请先在 AMS 页面指明其槽位。',
                    '單色：列印頭中有未知槽位的線材。請先在 AMS 頁面指明其槽位。',
                    "Monochrome : filament d'un slot inconnu dans la tête. Nommer d'abord son slot sur la page AMS.",
                    'Monocolor: filamento de un slot desconocido en el cabezal. Indica primero su slot en la página '
                    'del AMS.'),
    'j_s_diff': ('Die Datei ist für %s gesliced – geladenes Filament prüfen.',
                 'The file is sliced for %s – check the loaded filament.',
                 '此文件按 %s 切片 – 请检查已装入的耗材。', '此檔案按 %s 切片 – 請檢查已裝入的線材。',
                 'Fichier tranché pour %s – vérifier le filament chargé.',
                 'Archivo laminado para %s – revisa el filamento cargado.'),
    'tu_spd': ('Tempo  %d %%', 'Speed  %d %%', '速度  %d %%', '速度  %d %%', 'Vitesse  %d %%', 'Veloc.  %d %%'),
    'tu_flw': ('Fluss  %d %%', 'Flow  %d %%', '流量  %d %%', '流量  %d %%', 'Débit  %d %%', 'Flujo  %d %%'),
    'tu_z': ('Z  %+.3f mm', 'Z  %+.3f mm', 'Z  %+.3f mm', 'Z  %+.3f mm', 'Z  %+.3f mm', 'Z  %+.3f mm'),
    'tu_z0': ('Z  –', 'Z  –', 'Z  –', 'Z  –', 'Z  –', 'Z  –'),     # the stored z_offset not known (yet)
    'tu_fan': ('Lüfter  %d %%', 'Fan  %d %%', '风扇  %d %%', '風扇  %d %%', 'Ventil.  %d %%', 'Vent.  %d %%'),
    'tu_tmp': ('%s · %s', '%s · %s', '%s · %s', '%s · %s', '%s · %s', '%s · %s'),
}

SPEED = (10, 300)                    # % (M220)
JOB_TOOLS = 4                        # tools shown on the job page
AMS_SLOTS = 4
JOB_SWATCH = ((352, 230), (568, 230), (352, 298), (568, 298))   # colour squares left of b_m1..b_m4
JOB_BTN = ((388, 214), (604, 214), (388, 282), (604, 282))     # b_m1..b_m4 (170 x 60): unused ones are painted over
JOB_NOTE = (352, 214, 422, 124)                                  # where t_jnote lay: the host draws the note there
JOB_NOTE_LINES = JOB_NOTE[3] // 30                               # lines of 30 px in it (job_drawing)


def start_refused(err):
    """a failed printer.print.start was certainly refused: Moonraker answered with an error (moonraker.py raises
    RuntimeError for it). A timeout or a broken connection leaves open whether the start went through (2026-12-14)."""
    return isinstance(err, RuntimeError) and not timed_out(err) and not isinstance(err, ConnectionError)


def meta_list(value):
    """a per-filament field of the file's metadata as a list of strings, one entry per filament, empty entries kept in
    their place (2026-12-14). Current slicer / Moonraker metadata gives filament_type as a JSON array string
    ('["PETG","PETG"]'), older files a ';'-separated string ('PLA;PETG'), and some a real list: split at ';' only,
    the JSON string came out as one entry, and the job page showed the whole list as the material of slot 1."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        items = list(value)
    else:
        text = str(value).strip()
        items = None
        if text.startswith('['):
            try:
                parsed = json.loads(text)
                items = list(parsed) if isinstance(parsed, list) else None
            except ValueError:
                items = None
            if items is None:                  # not valid JSON: the bracketed list split by hand
                items = text.strip('[]').split(',')
        if items is None:
            items = text.split(';') if text else []
    return ['' if v is None else str(v).strip().strip('"\'').strip() for v in items]


def hex565(colour):
    """'#RRGGBB' -> RGB565 (grey for anything else)"""
    c = (colour or '').strip().lstrip('#')
    try:
        r, g, b = int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)
    except (ValueError, IndexError):
        r = g = b = 128
    return ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
FLOW = (50, 150)                     # % (M221)

THUMB_CELLS = 110                    # preview grid: 110 x 110 cells of 2 px in the 220 px square (~900 fills, ~2 s)
THUMB_LEVELS = 16                    # colour steps per channel (fewer steps, fewer rectangles)
MOTION_EVERY = 1.0                   # s between two new figures of speed and acceleration on the print page
PAUSE_OWN = 8.0                      # s: a pause within this time after our own Pause press needs no dialog
TOGGLE_HOLD = 5.0                    # s: after Pause / Resume went through, the button does nothing until the state
                                     # changed (or this long): a second tap was sent to Klipper and refused
# Pause and Cancel wait this long for Moonraker's answer: during an AMS colour change (1 to 4 minutes) Klipper holds
# its G-code lock and takes them only afterwards -- at 30 s the display said "failed: timeout" and the pause or
# cancel came all the same later (2026-11-27). Resume too (2026-12-08): after an AMS pause RESUME first feeds the
# slot again and purges (about 90 s), and at 30 s the display said "Command refused" while the print went on.
# Other calls keep PR_CALL_WAIT.
PR_LONG_WAIT = 360.0
PR_CALL_WAIT = 30.0
PR_WAIT_NOTE = {'printer.print.pause': 'pr_wait_pause_b', 'printer.print.cancel': 'pr_wait_stop_b'}
PR_LONG_CALLS = frozenset(PR_WAIT_NOTE) | {'printer.print.resume'}
# Pause / Resume on its way from the tap until the print state moved or the call failed (pr_inflight): the button
# label and the status line it shows meanwhile (2026-12-14)
PR_FLIGHT = {'printer.print.resume': ('pr_resuming', 'pr_state_resuming'),
             'printer.print.pause': ('pr_pausing', 'pr_state_pausing')}
# (2026-12-14) a print call waits this long for the connection to Moonraker, then says it is lost: mr.call waited for
# it as long as the call's own limit (360 s), the page said "Resuming" with nothing sent, and a Moonraker back within
# that time got the command minutes after the tap
PR_CONNECT_WAIT = 5.0
# below this the nozzle has to heat before a resume can go on (pr_resume_slow): the pause's idle timeout switched it off
RESUME_HOT = 170
# failures of one slot: another slot, loaded on the AMS page during the pause, is the way out (resume_fail_body)
WAY_OUT_KEYS = ('cut', 'no_feed', 'slot_empty')
START_WAIT = 45.0                    # s for the answer to a print start: Klipper reads the file first
                                     # (unbound_filecheck.py, some seconds for a large one)
FILECHECK_CUT = 'File check: the end of this file is missing'      # its refusal, said here in the panel's language
START_HOLD = 10.0                    # s: after a print start went through, Start does nothing until the print state
                                     # changes (its status update lags), at most this long
RE_AMS_CHANGE = re.compile(r'^arco_ams: change to channel (\d+)')           # a T<n> change starts
RE_AMS_DONE = re.compile(r'^\+T:1,(\d+)')                                   # ... and is done
# adaptive mesh: its own point count -- Klipper's "Adapted probe count", or the RESPOND of the Orca profile
# "UNBOUND (adaptive + tower)", which hands Klipper the area itself (ADAPTIVE=0) and so gets no such line
RE_ADAPTED = re.compile(r'^(?:echo:\s*)?(?:Adapted|Mesh) probe count: \((\d+),\s*(\d+)\)')
RE_PROBE_LINE = re.compile(r'^probe:? at -?[\d.]+,\s*-?[\d.]+', re.I)        # one per probe sample
PCT_LABEL = ' \r \r \r \r \r'               # Home tile label prefix (as the home preinit sets it, 5 lines)
PAUSE_LABEL = ' \r \r'                        # b_pause: icon above, host label below (font 4, simulator-checked)
BODY_W = own_hmi.SIZES['confirm']['t_body'][0] - 2      # the confirm page's body: 6 lines of the host font
BODY_LINES = own_hmi.SIZES['confirm']['t_body'][1] // 25


def fit_body(text):
    """the text in the confirm body's lines; when it needs more, the last line ends with an ellipsis after a whole
    word (Chinese: after any character). For the printer's own message, which was cut at 80 characters in the middle
    of a word and without an ellipsis (2026-12-14)."""
    font = textfit.DEFAULT_FONT
    lines = textfit.wrap(text, BODY_W, font).split('\r')
    if len(lines) <= BODY_LINES:
        return '\r'.join(lines)
    last = lines[BODY_LINES - 1].rstrip()
    while last and textfit.width(font, last + textfit.ELLIPSIS) > BODY_W:
        if textfit.wide(last[-1]) or ' ' not in last:
            last = last[:-1].rstrip()
        else:
            last = last.rsplit(' ', 1)[0].rstrip()
    return '\r'.join(lines[:BODY_LINES - 1] + [last + textfit.ELLIPSIS])


def figure(value):
    """a whole number, from 10 000 on with a gap before the thousands; a dash when it is not known"""
    if value is None:
        return '–'
    n = int(round(max(0, value)))
    return '%d %03d' % divmod(n, 1000) if n >= 10000 else '%d' % n


def hms(seconds):
    if seconds is None:
        return '–'
    seconds = int(max(0, seconds))
    h, m = divmod(seconds // 60, 60)
    return '%d:%02d h' % (h, m) if h else '%d min' % m


class PrintMixin(object):
    """needs from OwnScreen: panel, mr, state, msg(), confirm(), spawn(), printing, theme, PICS, gcodes"""

    def init_print(self):
        self.pr_meta = {}                      # metadata of the file being printed
        self.pr_meta_file = None
        self.pr_thumb = {}                     # filename -> fill commands (or [] when it has no preview)
        self.pr_thumb_at = None                # and the place on the page they are for
        self.pr_thumb_task = None
        self.pr_bands = {}                     # (file, size, time) -> its colours by height (bands.py), the last few
        self.pr_bands_task = None
        self.pr_bands_key = None               # the file being read
        self.pr_pause_at = -PAUSE_OWN          # monotonic time of our own Pause press; none yet
        self.pr_dialog = False                 # the pause dialog is up
        self.pr_sent = set()                   # print calls on their way (pause / cancel: one at a time each)
        self.pr_fail_seen = None               # arco_ams fail_seq already shown or from before this print (None: not
                                               # known yet); a newer one is the reason of the pause (pause_dialog)

    # ------------------------------------------------------------------ state
    def pr_state(self):
        return self.state.get('print_stats', {}).get('state') or 'standby'

    def pr_progress(self):
        p = self.state.get('display_status', {}).get('progress')
        if p is None:
            p = self.state.get('virtual_sdcard', {}).get('progress')
        return max(0.0, min(1.0, p or 0.0))

    def pr_remaining(self):
        ps = self.state.get('print_stats', {})
        p = self.pr_progress()
        est = self.pr_meta.get('estimated_time')
        dur = ps.get('print_duration') or 0
        if est:
            return est * (1 - p)
        if p > 0.01 and dur:
            return dur * (1 - p) / p
        return None

    def pr_heating(self):
        if self.pr_state() != 'printing' or self.pr_progress() > 0:
            return False
        for obj in ('extruder', 'heater_bed'):
            d = self.state.get(obj, {})
            if (d.get('target') or 0) > 0 and (d.get('temperature') or 0) < d['target'] - 3:
                return True
        return False

    def pr_motion(self):
        """(speed of the head now, acceleration limit now) as text, in mm/s and mm/s²; new values once a second only"""
        now, (at, shown) = time.monotonic(), getattr(self, 'pr_moved', (0.0, None))
        if shown is None or now - at >= MOTION_EVERY:
            speed = (self.state.get('motion_report') or {}).get('live_velocity')
            accel = (self.state.get('toolhead') or {}).get('max_accel')
            shown = tuple(figure(v) for v in (speed, accel))
            self.pr_moved = now, shown
        return shown

    def pr_motion_line(self):
        return '%s mm/s · %s mm/s²' % self.pr_motion()

    # ------------------------------------------------------------------ rendering
    def render_printing(self):
        p = self.panel
        ps = self.state.get('print_stats', {})
        p.set('printing.t_file.txt', self.pr_name())
        prog = self.pr_progress()
        p.set('printing.t_pct.txt', '%d %%' % int(prog * 100))
        p.set('printing.j_prog.val', int(prog * 100))
        p.set('printing.t_state.txt', self.pr_state_line())
        rem = self.pr_remaining()
        p.set('printing.t_i1.txt', self.msg('pr_time', hms(ps.get('print_duration')), hms(rem)))
        eta = time.strftime('%H:%M', time.localtime(time.time() + rem)) if rem is not None else '–'
        p.set('printing.t_i2.txt', self.msg('pr_eta', eta))
        cur, total = self.pr_layers()
        p.set('printing.t_i3.txt', self.msg('pr_layer', cur if cur is not None else '–',
                                            total if total is not None else '–'))
        p.set('printing.t_i4.txt', self.msg('pr_temps', self.temp_short('extruder'), self.temp_short('heater_bed')))
        gm = self.state.get('gcode_move', {})
        p.set('printing.t_i5.txt', self.msg('pr_speed', round((gm.get('speed_factor') or 1) * 100), self.pr_motion_line()))
        p.set('printing.b_pause.txt', PAUSE_LABEL + self.msg(self.pr_pause_label()))

    def pr_name(self):
        name = os.path.basename(self.state.get('print_stats', {}).get('filename') or self.pr_meta_file or '')
        return name[:-6] if name.lower().endswith('.gcode') else name

    def pr_state_line(self):
        state = 'heating' if self.pr_heating() else self.pr_state()
        chg, flight = getattr(self, 'ams_change', None), PR_FLIGHT.get(self.pr_inflight())
        if chg and self.pr_state() == 'printing':        # an AMS colour change runs: say so instead of "Printing"
            return self.msg('pr_state_purge' if chg[1] == 'purge' else 'pr_state_change', chg[0])
        if flight:                                       # Pause / Resume on its way (2026-12-14)
            slow = flight[0] != 'pr_resuming' or getattr(self, 'pr_flight_slow', True)   # judged at the tap
            return self.msg(flight[1] if slow else flight[0])
        return self.msg('pr_state_' + state) if ('pr_state_' + state) in MSG else state

    def pr_pause_label(self):
        flight = PR_FLIGHT.get(self.pr_inflight())
        return flight[0] if flight else 'pr_resume' if self.pr_state() == 'paused' else 'pr_pause'

    def pr_layers(self):
        """(layer, layers of the file), None for what is not known"""
        info = self.state.get('print_stats', {}).get('info') or {}
        cur, total = info.get('current_layer'), info.get('total_layer') or self.pr_meta.get('layer_count')
        return self.pr_layer_guess(total) if cur is None else cur, total

    def pr_layer_guess(self, total):
        """The layer from the height of the print, for a file that does not report its layers (2026-11-27): the
        slicer's own profile for this printer has its SET_PRINT_STATS_INFO line commented out, so print_stats knew
        no layer and the page showed a dash. arco_ams keeps the highest Z the job has laid material at
        (print_max_z: travel moves, hops and the way to the chute do not count); with the file's layer heights
        that is the layer. None when either is not known -- the dash stays. With variable layer heights it is an
        estimate, never above the file's layer count."""
        m = self.pr_meta or {}
        try:
            height = float(m.get('layer_height') or 0)
            first = float(m.get('first_layer_height') or height)
            top = float((self.state.get('arco_ams') or {}).get('print_max_z') or 0)
        except (TypeError, ValueError):
            return None
        if height <= 0 or top <= 0:
            return None
        n = max(1, int(round((top - first) / height)) + 1)
        return min(n, int(total)) if total else n

    def temp_short(self, obj):
        d = self.state.get(obj, {})
        if d.get('temperature') is None:
            return '–'
        return '%d/%d°' % (round(d['temperature']), round(d.get('target') or 0))

    def render_print_tile(self):
        """the Home Print tile shows the progress while a print runs"""
        if self.printing:
            self.panel.set('home.b_print.txt', PCT_LABEL + '%d %%' % int(self.pr_progress() * 100))
        else:
            self.panel.set('home.b_print.txt', PCT_LABEL + self.msg('home_print'))

    # ------------------------------------------------------------------ status changes (from merge)
    def print_status(self, status, before, after):
        if 'print_stats' in status and (status['print_stats'] or {}).get('filename'):
            self.spawn(self.load_print_meta(self.state['print_stats']['filename']))
        if getattr(self, 'ams_obj', None) and 'fail_seq' in (self.state.get('arco_ams') or {}):
            # a failure counts for the pause it brought: what came before the print, or before a resume, is old
            if getattr(self, 'pr_fail_seen', None) is None or (after != before and after != 'paused'):
                self.pr_fail_seen = self.fail_seq_now()
        self.pr_notes_tidy(before, after)           # first: a dialog opened below is not one of them
        if after != before:
            self.job_start_hold = 0.0               # the start arrived (or the print ended at once): Start is free
            if after != 'paused':                   # resumed or ended: the question and the named change are over
                self.manual_ask, self.manual_next = False, None
            if after not in ('printing', 'paused'):
                self.ams_change = None              # an AMS change cut short by the end of the print
                self.start_end(goto=False)
            if after == 'printing' and before not in ('printing', 'paused') and not self.saver:
                if self.start_fresh():
                    self.start_begin()              # homing, heating, mesh, AMS load: the start page first
                else:
                    self.panel.goto('printing')
            elif after == 'paused' and before == 'printing':
                own = 'printer.print.pause' in getattr(self, 'pr_sent', ())      # ours, after a colour change
                if time.monotonic() - self.pr_pause_at > PAUSE_OWN and not own:
                    self.pause_dialog()
            elif after in ('complete', 'cancelled', 'error') and before in ('printing', 'paused'):
                self.pr_dialog = False
                if getattr(self, 'ams_obj', None):
                    self.spawn(self.tune_gcode('ARCO_AMS_MAP RESET=1'))      # the job page's map was for that print
                self.finish_dialog(after)
            elif before == 'paused' and self.pr_dialog and self.panel.current_page == 'confirm':
                self.pr_dialog = False                  # resumed or cancelled elsewhere: the question is gone
                self.pending = None
                self.panel.goto('printing' if after == 'printing' else 'home')
        self.start_update()
        if 'gcode_macro M600' in status:
            self.m600_view()                        # the next step of a manual colour change
        if 'unbound_filecheck' in status:
            self.filecheck_status()                 # a file that does not fit: asked before anything heats
        if 'arco_ams' in status:
            self.ams_hot_view()                     # too warm to print: wait for the AMS to cool down
            if (self.pr_state() == 'paused' and self.pr_dialog and self.panel.current_page == 'confirm'
                    and getattr(self, 'pr_plain_seq', None) == getattr(self, 'confirm_seq', 0)
                    and self.fail_new(getattr(self, 'pr_fail_seen', None))):
                self.pause_dialog()                 # the reason came a moment after the pause: say it now
        if self.panel.current_page == 'printing':
            self.render_printing()
        elif self.panel.current_page == 'tune':
            self.render_tune()
        if any(k in status for k in ('print_stats', 'display_status', 'virtual_sdcard')):
            self.render_print_tile()

    async def load_print_meta(self, filename):
        if filename == self.pr_meta_file:
            return
        self.pr_meta_file = filename
        try:
            self.pr_meta = await self.mr.call('server.files.metadata', {'filename': filename}) or {}
        except Exception as e:
            log.info('metadata %s: %s', filename, e)
            self.pr_meta = {}
        if self.panel.current_page == 'printing':
            self.render_printing()
            self.draw_thumb()

    # ------------------------------------------------------------------ the model preview
    def thumb_commands(self, filename, meta=None):
        self.thumb_build(filename, meta)
        cmds, items = self.pr_thumb[filename]
        return cmds + self.panel.store.commands(items)

    @property
    def fine(self):
        """the display has the font for pictures dot by dot (mosaic.py)"""
        return self.free and self.panel_fw_at_least(mosaic.SINCE)

    def thumb_place(self, page):
        """(x, y, size) of the preview on a page"""
        return self.PICS['thumb_box']

    def thumb_build(self, filename, meta=None):
        """into pr_thumb: (commands, texts for the panel's store); may run in a worker thread"""
        place = self.thumb_place(self.panel.current_page)
        if filename in self.pr_thumb and self.pr_thumb_at == place:
            return
        self.pr_thumb_at = place
        meta = self.pr_meta if meta is None else meta
        x, y, size = place
        cmds, items = [], []
        try:
            png = thumb.from_metadata(self.gcodes, filename, meta, size) if meta else None
            if png is None:
                png = thumb.from_gcode(os.path.join(self.gcodes, filename), size)
            if png:
                picture, card = self.coloured(filename, png), self.real('card')
                if self.fine:
                    items = mosaic.picture(picture, x, y, size, card)
                else:
                    cmds = thumb.commands(picture, x, y, size, THUMB_CELLS, card, THUMB_LEVELS)
                cmds.insert(0, 'fill %d,%d,%d,%d,%d' % (x, y, size, size, self.colour('card')))
        except Exception as e:
            # (2026-12-14) the file and its metadata come from outside: a cut PNG (struct.error, zlib.error), a
            # palette without PLTE (TypeError) or a width that is no number got past the old list and stopped
            # the job page before its slot buttons and note were drawn
            log.warning('preview of %s: %r', filename, e)
            cmds, items = [], []
        self.pr_thumb = {filename: (cmds, items)}      # keep only the current file

    async def thumb_ready(self, filename, meta=None):
        """the preview's fill commands, decoded in a worker thread: the pure-Python decoder held the whole service
        (panel and Moonraker) for as long as a thumbnail took"""
        if filename not in self.pr_thumb or self.pr_thumb_at != self.thumb_place(self.panel.current_page):
            await asyncio.get_event_loop().run_in_executor(None, self.thumb_build, filename, meta)
        self.bands_begin(filename)
        return self.thumb_commands(filename, meta)

    # ------------------------------------------------------------------ colours that change with the height
    def bands_key(self, filename):
        try:
            st = os.stat(os.path.join(self.gcodes, filename))
        except (OSError, TypeError, ValueError):
            return None
        return filename, st.st_size, st.st_mtime_ns

    def coloured(self, filename, png):
        """the decoded preview, in the colours the file prints as soon as that is known (in a worker thread)"""
        picture = thumb.decode_png(png)
        known = self.pr_bands.get(self.bands_key(filename))
        try:
            return bands.colour(picture, *known) if known else picture
        except Exception as e:                           # the file comes from outside: rather one colour than none
            log.warning('colours of %s: %r', filename, e)
            return picture

    def bands_begin(self, filename):
        """read the file for its colours, once, after its preview was shown without them"""
        key = self.bands_key(filename)
        if key is None or key in self.pr_bands:
            return
        if self.pr_bands_task and not self.pr_bands_task.done():
            if self.pr_bands_key == key:
                return
            self.pr_bands_task.cancel()                  # another file is looked at now
        self.pr_bands_key = key
        self.pr_bands_task = self.spawn(self.bands_read(filename, key))

    async def bands_read(self, filename, key):
        path, found = os.path.join(self.gcodes, filename), {}
        colours = await asyncio.get_event_loop().run_in_executor(None, bands.tones, path)
        if colours:
            try:
                found = await bands.look(path)
            except OSError as e:
                log.warning('colours of %s: %r', filename, e)
        self.pr_bands = dict(list(self.pr_bands.items())[-3:])
        self.pr_bands[key] = (found, colours)
        if found:
            log.info('preview of %s: coloured by height', filename)
            await self.bands_show(filename)

    def bands_page(self, filename):
        """the page that shows this file's preview now, or None"""
        page = self.panel.current_page
        shown = {'printing': self.state.get('print_stats', {}).get('filename') or self.pr_meta_file,
                 'job': (getattr(self, 'job', None) or {}).get('file')}.get(page)
        return page if shown == filename else None

    async def drawn(self):
        """the preview on its way is on the page"""
        task = self.pr_thumb_task
        if task and not task.done() and task is not asyncio.current_task():
            await asyncio.wait([task])

    async def bands_show(self, filename):
        """the preview again, now with its colours: over the old one, whose outline it has, so nothing flickers"""
        await self.drawn()
        self.pr_thumb.pop(filename, None)
        page = self.bands_page(filename)
        if page:
            cmds = await self.thumb_ready(filename, self.job['meta'] if page == 'job' else None)
            await self.send_cmds(cmds[1:], page)

    def draw_thumb(self):
        filename = self.state.get('print_stats', {}).get('filename') or self.pr_meta_file
        if not filename:
            return
        if self.pr_thumb_task and not self.pr_thumb_task.done():
            self.pr_thumb_task.cancel()
        self.pr_thumb_task = self.spawn(self.send_thumb(filename, 'printing'))

    async def send_thumb(self, filename, page):
        cmds = await self.thumb_ready(filename)
        # one line per drawing: "1 fills" (only the card) is what told an empty preview apart from one not drawn
        log.info('preview of %s: %d fills', filename, len(cmds))
        await self.send_cmds(cmds, page)

    # ------------------------------------------------------------------ events
    def home_print(self):
        self.panel.goto('printing' if self.printing else 'files')

    def print_event(self, action, arg):
        if action == 'open':
            self.render_printing()
            self.draw_thumb()
        elif action == 'pause':
            if self.pr_toggle_busy():                 # the last Pause / Resume is still on its way
                self.pr_wait_note(self.pr_toggle_on_way() or 'printer.print.pause', again=True)
                return
            state = self.pr_state()
            if state == 'paused':
                self.pr_toggle(state, 'printer.print.resume')
            elif state == 'printing':
                self.pr_pause_at = time.monotonic()
                self.pr_toggle(state, 'printer.print.pause')
        elif action == 'stop':
            if not self.printing:
                return
            if 'printer.print.cancel' in self.pr_sent:     # the cancel is on its way: no second one
                self.pr_wait_note('printer.print.cancel')
                return
            self.confirm(self.msg('pr_stop_t'), self.msg('pr_stop_b'),
                         action=lambda: self.print_call('printer.print.cancel', back='printing'), worm='think',
                         yes_label=self.msg('pr_stop_yes'))
            self.confirm_back = 'printing'
        elif action == 'lock':
            self.lock_screen()
        elif action == 'tune':
            if 'tune' in self.panel.pages:
                self.panel.goto('tune')
            else:
                self.confirm(self.msg('pr_no_tune_t'), self.msg('pr_no_tune_b'), yes=False)
                self.confirm_back = 'printing'

    def pr_toggle(self, state, method):
        """Pause / Resume from the button, once: until the call is answered and then until the print state moved
        on (TOGGLE_HOLD at most), another tap does nothing -- a double tap gave "Command refused" (audit 2026-11-26)"""
        if method in self.pr_sent:
            # (2026-12-14) the same call is already out by another way: print_call would return False at once, and
            # that counted as a failure without a word
            self.pr_busy_notice(method)
            return None
        self.pr_toggle_from, self.pr_toggle_until = state, float('inf')
        self.pr_toggle_method, self.pr_flight_hold, self.pr_toggle_m600 = method, False, self.m600_vars()
        # in flight from here: the label and the status line say so at once (pr_inflight, 2026-12-14)
        self.pr_flight = (method, state)
        self.pr_flight_slow = method != 'printer.print.resume' or self.pr_resume_slow()
        self.pr_rerender()

        async def call():
            ok, raised = False, True
            try:
                ok = await self.print_call(method)
                raised = False
            finally:
                # (2026-12-14) in a finally: an exception in print_call's error path left the hold at infinity and
                # the flight set, and Pause / Resume answered "already on its way" until the service restarted
                err = None if ok or raised else getattr(self, 'pr_call_error', None)
                # a resume past its time limit may still run (refeed, purge, a change owed): the label stays
                # "Resuming" while Klipper works and the state has not moved (pr_toggle_busy), so a second Resume does
                # not queue up behind it (2026-12-14)
                self.pr_flight_hold = method == 'printer.print.resume' and timed_out(err)
                self.pr_toggle_until = time.monotonic() + TOGGLE_HOLD if ok else 0.0
                if not ok and not self.pr_flight_hold:
                    self.pr_flight = None                # failed: label and status follow the state again
                elif ok:                                 # taken, the state not moved: the hold's end shows it
                    asyncio.get_event_loop().call_later(TOGGLE_HOLD + 0.1, self.pr_rerender)
                # once this task is done: until then pr_toggle_busy counts it as running (the label, the notices)
                asyncio.get_event_loop().call_soon(self.pr_rerender)
        self.pr_toggle_task = self.spawn(call())
        return self.pr_toggle_task

    def pr_toggle_busy(self):
        task = getattr(self, 'pr_toggle_task', None)
        if task is not None and not task.done():
            return True
        # moved on: the print state, or the step of a manual colour change -- its load step ends paused, and the
        # Continue of the next step is a new resume, not a second tap (2026-12-14)
        stayed = (self.pr_state() == getattr(self, 'pr_toggle_from', None)
                  and self.m600_vars() == getattr(self, 'pr_toggle_m600', self.m600_vars()))
        if getattr(self, 'pr_flight_hold', False):
            if stayed and (self.state.get('idle_timeout') or {}).get('state') == 'Printing':
                return True
            self.pr_flight_hold = False                  # the state moved, or Klipper is idle: the step is over
        return stayed and time.monotonic() < getattr(self, 'pr_toggle_until', 0.0)

    def pr_toggle_on_way(self):
        """the Pause / Resume of the button that is still busy (pr_toggle_busy), also once the print state moved
        while its call is open: the label follows the state then, and a tap in that window did nothing (2026-12-14)"""
        return self.pr_inflight() or (getattr(self, 'pr_toggle_method', None) if self.pr_toggle_busy() else None)

    def pr_resume_slow(self):
        """a resume that heats or feeds, and so takes minutes (2026-12-14): the AMS feeds the toolhead again (work
        mode 1 / 2, head empty), a change arco_ams still owes (change_owed, when the driver reports it), the nozzle
        has cooled down in the pause, or the load step of a manual colour change. Any other resume goes on in
        seconds, and its status line says only "Resuming"."""
        a = self.state.get('arco_ams', {}) if getattr(self, 'ams_obj', None) else {}
        mode = (a.get('filament_watch') or {}).get('mode')
        if a.get('connected') and mode in (1, 2) and (a.get('filament_present') is False or a.get('change_owed')):
            return True
        noz = self.state.get('extruder') or {}
        temp, target = noz.get('temperature'), noz.get('target') or 0
        if temp is not None and (temp < RESUME_HOT or (target > 0 and temp < target - 10)):
            return True
        fc, st = self.m600_vars()
        return bool(fc) and st == 0

    def pr_inflight(self):
        """the Pause / Resume call on its way from the button or the pause dialog, None without one. It ends when the
        print state left the one it was tapped in, when the call failed (pr_toggle), or when it was taken and the
        state did not move within TOGGLE_HOLD -- a call that never returns runs into PR_LONG_WAIT and fails. Every
        render asks here, so a status update during the wait does not bring the old label back (2026-12-14)."""
        flight = getattr(self, 'pr_flight', None)
        if not flight:
            return None
        if self.pr_state() != flight[1] or not self.pr_toggle_busy():
            self.pr_flight = None
            return None
        return flight[0]

    def pr_rerender(self):
        self.pr_notes_tidy()
        if self.panel.current_page == 'printing':
            self.render_printing()

    def pr_resume_dialog(self):
        """Resume from a dialog of the paused print: over to the printing page, which shows "Resuming" at once; a
        Resume still on its way gets the notice instead of a second call (2026-12-14). Also the two steps of a manual
        colour change (m600_view): they called print_call directly, the page said "Paused" / "Resume" through the
        whole heating and loading, and a tap on Resume then did nothing (2026-12-14)."""
        self.pr_dialog = False
        self.panel.goto('printing')
        if self.pr_toggle_busy():
            self.pr_wait_note(self.pr_toggle_on_way() or 'printer.print.resume', again=True)
            return None
        return self.pr_toggle(self.pr_state(), 'printer.print.resume')

    def pr_wait_note(self, method, again=False):
        """while an AMS colour change runs and `method` is on its way: say that it comes after the change. again: a
        second tap on Pause / Resume while the first is in flight -- without a colour change it says "already on its
        way" (before, the tap did nothing at all, 2026-12-14). True when a notice is shown"""
        if method in PR_WAIT_NOTE and method in self.pr_sent and getattr(self, 'ams_change', None):
            self.confirm(self.msg('pr_wait_t'), self.msg(PR_WAIT_NOTE[method]), yes=False, worm='idea')
            self.confirm_back = 'printing'
            self.pr_note = (self.confirm_seq, method)    # shown again by a second tap: print_call still closes it
            return True
        if again and method in PR_FLIGHT and self.pr_toggle_on_way() == method:
            self.pr_busy_notice(method)
            return True
        return False

    def pr_busy_notice(self, method):
        """"already on its way": goes by itself once the call is over (pr_notes_tidy, 2026-12-14) -- it stood there
        until Close, also long after the print was running again"""
        self.confirm(self.msg(PR_FLIGHT.get(method, ('pr_resuming',))[0]), self.msg('pr_busy_b'), yes=False,
                     worm='idea')
        self.confirm_back = 'printing'
        self.pr_busy_note = self.confirm_seq

    def pr_notes_tidy(self, before=None, after=None):
        """close the notices that are over (2026-12-14): "already on its way" once Pause / Resume is no longer busy,
        and the failure notice of a Pause / Resume once the print left the state it was tapped in (resumed from the
        web page after "Resume failed", or a resume past its time limit that went through after all). Only while the
        notice is still the one up (confirm_seq)."""
        if self.panel.current_page != 'confirm':
            return
        seq = getattr(self, 'confirm_seq', 0)
        close = getattr(self, 'pr_busy_note', None) == seq and not self.pr_toggle_busy()
        note = getattr(self, 'pr_fail_note', None)
        if note and note[0] == seq and after != before and before == note[1]:
            close = True
        if close:
            self.pr_busy_note = self.pr_fail_note = None
            self.pending = None
            self.panel.goto('printing' if self.printing else 'home')
            if self.pr_state() == 'paused':
                self.m600_shown = None           # a step of a manual change the notice covered: shown again
                self.m600_view()

    async def pr_connected(self):
        """the connection to Moonraker, waited for PR_CONNECT_WAIT at most (2026-12-14); ConnectionError without it:
        nothing has been sent, and the notice says the connection is lost"""
        ev = getattr(self.mr, 'connected', None)
        if isinstance(ev, asyncio.Event) and not ev.is_set():
            try:
                await asyncio.wait_for(ev.wait(), PR_CONNECT_WAIT)
            except TIMEOUTS:
                raise ConnectionError('moonraker not connected') from None

    def pr_call_error_text(self, err):
        """the body of a failed print call: a timeout points to the print page (the step may still run there); the
        sentence every other page uses is neutral (call_error_text, 2026-12-14)"""
        if timed_out(err):
            return textfit.clip(self.msg('pr_timeout_b'), BODY_W, textfit.DEFAULT_FONT, BODY_LINES)
        return self.call_error_text(err)

    async def print_call(self, method, back=None):
        """True when Moonraker took it. back: the page to go to afterwards -- only while the question that asked is
        still up: the end of the print opens its summary on `confirm` before the answer to the cancel arrives, and
        that summary must stay (audit 2026-11-26). Pause and Cancel go out once at a time and wait PR_LONG_WAIT;
        sent during an AMS colour change, a notice says they follow after it and stays until the answer comes."""
        self.pr_call_error = None
        if method in self.pr_sent:
            return False                                 # already on its way: a second PAUSE / CANCEL would follow it
        self.pr_sent.add(method)
        if self.pr_wait_note(method):
            back = 'printing'                            # the notice goes once the answer is there
        seq = getattr(self, 'confirm_seq', 0)
        state = self.pr_state()
        before = self.fail_seq_now() if method == 'printer.print.resume' else None
        try:
            await self.pr_connected()
            await self.mr.call(method, timeout=PR_LONG_WAIT if method in PR_LONG_CALLS else PR_CALL_WAIT)
        except Exception as e:
            self.pr_call_error = e
            log.warning('%s: %s', method, e)
            body = await self.resume_fail_body(before, e) if before is not None else None
            if body:
                self.confirm(self.msg('pr_resume_fail_t'), body, yes=False, worm=True)
            else:
                # a call past its time limit was not refused: "No answer", and the step may still run (2026-12-14);
                # nor was a call whose connection broke (2026-12-14: it said "Command refused" above "connection lost")
                unsure = timed_out(e) or isinstance(e, ConnectionError)
                self.confirm(self.msg('pr_noanswer_t' if unsure else 'pr_fail_t'), self.pr_call_error_text(e),
                             yes=False, worm=True)
            self.confirm_back = 'printing'
            self.pr_fail_note = (self.confirm_seq, state)     # goes when the print leaves that state (pr_notes_tidy)
            return False
        finally:
            self.pr_sent.discard(method)
        if method == 'printer.print.pause':
            self.pr_pause_at = time.monotonic()          # the pause it brings is ours: no pause dialog for it
        now = getattr(self, 'confirm_seq', 0)
        ours = now == seq or getattr(self, 'pr_note', None) == (now, method)
        if back and self.panel.current_page == 'confirm' and ours:
            self.panel.goto(back)
        return True

    async def resume_fail_body(self, before, err):
        """the body of the notice for a RESUME that arco_ams tried and that failed (a new fail_seq since `before`):
        the translated sentence for its key, with the slot, and "the print stays paused" when that still fits; None
        without such a failure (the "Command refused" notice with the driver's text stays). The print was paused
        all along, so the pause dialog, which says the same, never opened for it, and the owner got the driver's
        English line under "Command refused" (2026-12-14). The status update with the new fail_seq can come after
        the call's error: fail_after asks Klipper once and waits FAIL_WAIT at most when that had no answer."""
        fail = await self.fail_after(before, wait=from_ams(str(err)))
        if not fail:
            return None
        self.fail_seen(fail)                     # said here: a later pause dialog does not say it again
        text = self.fail_sentence(fail)
        if not text:
            return None
        # one slot failed: the line names the way out, another slot loaded on the AMS page (2026-12-14); it gives
        # way to the short line, and that to the sentence alone, when the body has no room for it
        added = ['pr_resume_fail_way'] if fail.get('key') in WAY_OUT_KEYS else []
        for key in added + ['pr_resume_fail_b']:
            more = textfit.wrap(text + '\r' + self.msg(key), BODY_W, textfit.DEFAULT_FONT)
            if len(more.split('\r')) <= BODY_LINES:
                return more
        return textfit.clip(text, BODY_W, textfit.DEFAULT_FONT, BODY_LINES)    # the advice before the added line

    # ------------------------------------------------------------------ job page (before the print starts)
    def open_job(self, path, meta, back='files', slots=None):
        colours = meta_list(meta.get('filament_colors') or meta.get('extruder_colors'))
        types = meta_list(meta.get('filament_type'))
        tools = min(JOB_TOOLS, max(len(colours), 1))
        self.job = {'file': path, 'meta': meta, 'colours': colours, 'types': types, 'tools': tools,
                    'map': list(slots) if slots and len(slots) == JOB_TOOLS else list(range(1, JOB_TOOLS + 1)),
                    'back': back}
        self.panel.goto('job')

    def job_multi(self):
        # an AMS that is connected, not only the object: [arco_ams] stays in printer.cfg without an AMS, and the page
        # offered slots for an AMS that was not there (2026-12-14). The start macro asks the same (UNBOUND_PRINT_START:
        # printer.arco_ams.connected) and takes such a file as multicolour without AMS. And answering (ams_usable,
        # 2026-12-14): an AMS switched off with its cable in keeps the port open; the start macro takes it as none.
        return bool(self.ams_usable()) and bool(self.job) and self.job['tools'] > 1

    def job_double(self):
        """(slot, 'T1 + T2') for the first slot that two rows of the page are set to, None without one. Such a print
        does not start (the owner's rule of 2026-12-23): a tap moves a colour one slot on, onto the slot the next
        row still has, and a print meant to be black came out white. Every row shown counts, also a colour this
        plate does not use."""
        if not self.job_multi():
            return None
        slots = self.job['map'][:self.job['tools']]
        for slot in sorted(set(slots)):
            if slots.count(slot) > 1:
                return slot, ' + '.join('T%d' % (i + 1) for i, s in enumerate(slots) if s == slot)
        return None

    def render_job(self):
        j = getattr(self, 'job', None)
        if not j:
            return
        p, meta = self.panel, j['meta']
        name = os.path.basename(j['file'])
        p.set('job.t_jfile.txt', name[:-6] if name.lower().endswith('.gcode') else name)
        p.set('job.t_ji1.txt', self.msg('j_time', hms(meta.get('estimated_time'))))
        metres, grams = (meta.get('filament_total') or 0) / 1000.0, meta.get('filament_weight_total') or 0
        # no weight in the file: the length alone, not "· 0 g" (audit 2026-11-12)
        p.set('job.t_ji2.txt', self.msg('j_fil', metres, grams) if grams else self.msg('j_fil_m', metres))
        kinds = [t for t in j['types'] if t] or ['–']
        layer = meta.get('layer_height')
        p.set('job.t_ji3.txt', self.msg('j_mat', ' · '.join(sorted(set(kinds))[:3]),
                                        ('%.2f mm' % layer) if layer else '–'))
        multi = self.job_multi()
        # the note is drawn by job_drawing over the covered slot buttons: the text component would paint its
        # background from the page picture, slot shapes included (audit 2026-11-12). Hidden first: it lies under them
        p.vis('job', 't_jnote', False)
        for i in range(JOB_TOOLS):
            show = multi and i < j['tools']
            p.vis('job', 'b_m%d' % (i + 1), show)
            if show:
                kind = j['types'][i] if i < len(j['types']) and j['types'][i] else ''
                p.set('job.b_m%d.txt' % (i + 1), self.msg('j_map', i + 1, kind, j['map'][i]))

    def job_single_slot(self):
        """(how, slot) a single-colour print takes its filament with a usable AMS (2026-12-14): ('head', n) the slot
        on record is in the head, ('load', n) the start loads slot n, ('unknown', 0) filament of an unknown slot is in
        the head (the start is refused until it is named), None when the head sensor is not known.
        This mirrors the rule of arco_ams `_motion` with `_slot_on_record_fits` (T<n> of a single-colour job, P0 M2,
        as narrowed on 2026-12-14):
        the slot on record when the toolhead sensor sees filament, or when the head is empty and that slot has
        filament at the AMS; otherwise slot 1. Change it together with the driver."""
        a = self.state.get('arco_ams') or {}
        present = a.get('filament_present')
        if present is None:
            return None
        loaded = int(a.get('loaded') or 0)
        if present:
            return ('head', loaded) if loaded else ('unknown', 0)
        slots = list(a.get('slots') or [])
        if loaded and loaded <= len(slots) and slots[loaded - 1]:
            return 'load', loaded
        return 'load', 1

    def job_file_material(self):
        """the material the file is sliced for (its first filament type, upper case), '' when it names none"""
        j = getattr(self, 'job', None) or {}
        kinds = [t.strip() for t in j.get('types') or [] if t and t.strip()]
        return kinds[0].upper() if kinds else ''

    def job_material_differs(self, slot):
        """the file's material, when it clearly differs from what is known for the slot, else ''. Clearly: both are
        known, the file's material is one the load buttons name (so it has a class), and the slot's answer does not
        name it. An unknown material on either side is no difference -- nothing is guessed (2026-12-14)."""
        want = self.job_file_material()
        v = (self.settings.get('ams_mat') or {}).get(str(slot))
        if not want or not v or not v[1] or not v[0]:
            return ''

        def names(label):
            return {p.strip().upper() for p in str(label).replace('/', '·').split('·') if p.strip()}
        known = set()
        for _, label in list(self.load_choices()) + list(TEMP_CHOICES):
            known |= names(label)
        return want if want in known and want not in names(v[0]) else ''

    def job_note(self):
        """the note of a job page without slot buttons, in lines that fit the note's place (JOB_NOTE)"""
        if not self.ams_usable():
            return self.msg('j_noams')
        how = self.job_single_slot()
        if how is None:
            return self.msg('j_single')
        kind, slot = how
        if kind == 'unknown':
            return self.msg('j_s_unknown')
        key = 'j_s_head' if kind == 'head' else 'j_s_load'
        mat = self.slot_mat_name(slot)
        first = [self.msg(key, '%d (%s)' % (slot, mat) if mat else '%d' % slot)]
        if mat:
            first.append(self.msg(key, '%d' % slot))          # shorter, for when both lines do not fit
        differs = self.job_material_differs(slot)
        w, high = self.job_note_box[2] - 8, self.job_note_box[3] // 30
        for line in first:
            text = line + ('\r' + self.msg('j_s_diff', differs) if differs else '')
            if len(textfit.wrap(text, w, textfit.DEFAULT_FONT).split('\r')) <= high:
                return text
        return first[-1]

    job_note_box = JOB_NOTE

    def job_places(self):
        """slot buttons and colour squares (x, y, w, h each), the colour under a button not used"""
        return [(x, y, 170, 60) for x, y in JOB_BTN], [(x, y, 28, 28) for x, y in JOB_SWATCH], 'card'

    def job_preview(self):
        return self.thumb_commands(self.job['file'], self.job['meta'])

    def job_drawing(self):
        """the model preview and one colour swatch per tool (slicer colours)"""
        j = self.job
        cmds = list(self.job_preview())
        keys, squares, under = self.job_places()
        multi = self.job_multi()
        # the slot buttons' shapes are part of the page picture: hidden ones get the card colour over them
        for i, (x, y, w, h) in enumerate(keys):
            if not (multi and i < j['tools']):
                cmds.append('fill %d,%d,%d,%d,%d' % (x - 2, y - 2, w + 4, h + 4, self.colour(under)))
        if not multi:                                      # the note on the card, in lines that fit
            x, y, w, h = self.job_note_box
            lines = textfit.wrap(self.job_note(), w - 8, textfit.DEFAULT_FONT).split('\r')[:h // 30]
            top = y + (h - 30 * len(lines)) // 2
            cmds += [views.xstr(x, top + 30 * k, w, 30, line, self.colour('text'), xcen=1)
                     for k, line in enumerate(lines)]
        if multi:
            for i in range(j['tools']):
                x, y = squares[i][:2]
                cmds.append('fill %d,%d,28,28,%d' % (x, y, hex565(j['colours'][i]) if i < len(j['colours'])
                                                      else self.colour('muted')))
        return cmds

    async def job_send(self):
        await self.thumb_ready(self.job['file'], self.job['meta'])      # decoded off the event loop
        await self.send_cmds(self.job_drawing(), 'job')

    def job_event(self, action, arg):
        j = getattr(self, 'job', None)
        if action == 'open':
            self.render_job()
            if j:
                if self.pr_thumb_task and not self.pr_thumb_task.done():
                    self.pr_thumb_task.cancel()
                self.pr_thumb_task = self.spawn(self.job_send())
        elif action == 'map' and j:
            try:
                i = int(arg) - 1
            except ValueError:
                return
            if 0 <= i < j['tools']:
                j['map'][i] = j['map'][i] % AMS_SLOTS + 1
                self.render_job()
        elif action == 'cancel':
            self.panel.goto(j.get('back', 'files') if j else 'files')
        elif action == 'start' and j:
            self.spawn(self.job_start())

    def start_free(self):
        """a print may start: none runs or is paused -- asked at the tap and again at the Yes of a start question"""
        if self.printing:
            self.confirm(self.msg('f_busy_t'), self.msg('f_busy_b'), yes=False)
            return False
        return True

    async def job_start(self):
        j = self.job
        # A second tap on Start while the first is on its way, or right after it: the printer's state says
        # "printing" only once its status update came in, and two printer.print.start went out (audit 2026-11-26).
        # job_starting covers the calls, START_HOLD the time until that update.
        if getattr(self, 'job_starting', False) or time.monotonic() < getattr(self, 'job_start_hold', 0.0):
            return
        if not self.start_free():
            return
        double = self.job_double()
        if double:
            slot, tools = double
            self.confirm(self.msg('j_dbl_t', slot), self.msg('j_dbl_b', tools, slot), yes=False)
            self.confirm_back = 'job'
            return
        self.job_starting = True
        self.job_start_label(True)
        mapped = False
        try:
            # with the object but no AMS connected only RESET=1 goes out: it clears a map left from before and talks
            # to no AMS (arco_ams cmd_ARCO_AMS_MAP), so T<n> keeps its default (2026-12-14); the same for an AMS that
            # is connected but not answering (job_multi asks ams_usable, 2026-12-14)
            if getattr(self, 'ams_obj', None):
                maps = ' '.join('T%d=%d' % (i, j['map'][i]) for i in range(j['tools'])) if self.job_multi() else ''
                await self.gcode(('ARCO_AMS_MAP RESET=1 ' + maps).strip(), timeout=10)
                mapped = bool(maps)
            await self.mr.call('printer.print.start', {'filename': j['file']}, timeout=START_WAIT)
            # the file check may ask first (filecheck_status): then nothing has started, and Start stays free
            if not self.filecheck_pending():
                self.job_start_hold = time.monotonic() + START_HOLD
            self.last_job = {'file': j['file'], 'map': list(j['map'])}    # for "Print again" at the end
        except Exception as e:
            log.warning('job start %s: %s', j['file'], e)
            if mapped and start_refused(e):
                # (2026-12-14) the start was refused: the map sent for it ends here. Kept, it led the next print
                # started from the web page to the slots of this one. arco_ams clears a map at the end of a job it
                # saw, and drops one no job used within MAP_STALE (120 s): this reset makes it at once, and the map
                # goes out right before printer.print.start so a slow start is not past that limit. Not after a
                # timeout, nor when the connection to Moonraker broke with the call on its way (the rule of
                # ams_run): the start may have gone through, and then the map is its own.
                try:
                    await self.gcode('ARCO_AMS_MAP RESET=1', timeout=10)
                except Exception as e2:
                    log.warning('tool map reset after the failed start: %s', e2)
            self.confirm(self.msg('f_start_fail'), self.start_error_text(e), yes=False, worm=True)
            self.confirm_back = 'job'
            return
        finally:
            self.job_starting = False
            if time.monotonic() < getattr(self, 'job_start_hold', 0.0):    # started: the page of the print comes next
                self.panel.forget('job.b_jstart.txt')
                asyncio.get_event_loop().call_later(START_HOLD, self.job_start_label)
            else:
                self.job_start_label()
        self.files.selected = set()

    def job_start_label(self, busy=False):
        """the Start key says "Starting" while Klipper reads and checks the file: some seconds for a large one, and the
        key seemed dead (2027-01-02). Not held beyond that: on its next entry the page shows its own word"""
        if not busy and getattr(self, 'job_starting', False):
            return                                                # the late call of an earlier start
        self.panel.set('job.b_jstart.txt', PAUSE_LABEL + self.msg('j_starting' if busy else 'home_print'))
        if not busy:
            self.panel.forget('job.b_jstart.txt')

    # ------------------------------------------------------------------ tune
    def render_tune(self):
        p = self.panel
        gm = self.state.get('gcode_move', {})
        p.set('tune.t_spd.txt', self.msg('tu_spd', round((gm.get('speed_factor') or 1) * 100)))
        p.set('tune.t_flw.txt', self.msg('tu_flw', round((gm.get('extrude_factor') or 1) * 100)))
        # the z_offset saving would store, as on the Calibrate card (ownpages.z_offset_now); not known -> a dash.
        # While a - / + is on its way the value it will give is shown (tune_z_shown, 2026-12-03).
        z = getattr(self, 'probe_z', None)
        off = None if z is None else z - self.tune_z_shown()
        p.set('tune.t_z.txt', self.msg('tu_z0') if off is None else self.msg('tu_z', off))
        # fixed 0.01 mm steps, nothing to choose: the step field says so (hidden, it left an empty frame on the card,
        # which read like a fault -- as calib.b_ast, 2026-12-03); its touch is off (tune:open)
        p.set('tune.b_zst.txt', '0.01 mm')
        p.set('tune.b_zst.vis', 1)
        p.set('tune.t_fanv.txt', self.msg('tu_fan', self.fan_pct(self.part_fan())))   # [fan] or cooling_fan

        def target(obj):
            d = self.state.get(obj, {})
            return '%d°' % round(d.get('target') or 0) if d else '–'
        p.set('tune.t_tmp.txt', self.msg('tu_tmp', target('extruder'), target('heater_bed')))

    @staticmethod
    def step_value(arg, current, lo, hi):
        """'=50' sets, '+10' / '-10' steps; clamped"""
        try:
            v = int(arg[1:]) if arg.startswith('=') else current + int(arg)
        except ValueError:
            return None
        return max(lo, min(hi, v))

    def tune_event(self, action, arg):
        gm = self.state.get('gcode_move', {})
        if action == 'open':
            self.panel.command('tsw b_zst,0')          # the step field only shows its fixed 0.01 mm
            self.render_tune()
        elif action == 'speed':
            v = self.step_value(arg, round((gm.get('speed_factor') or 1) * 100), *SPEED)
            if v is not None:
                self.spawn(self.tune_gcode('M220 S%d' % v))
        elif action == 'flow':
            v = self.step_value(arg, round((gm.get('extrude_factor') or 1) * 100), *FLOW)
            if v is not None:
                self.spawn(self.tune_gcode('M221 S%d' % v))
        elif action == 'z':                            # minus raises the nozzle (z_offset terms, ownpages.z_adjust)
            adj = self.z_adjust(arg)
            self.tune_z_expect = round(self.tune_z_shown() + adj, 4)
            self.tune_z_inflight = getattr(self, 'tune_z_inflight', 0) + 1
            if self.panel.current_page == 'tune':
                self.render_tune()                     # at once: the command waits behind the buffered moves
            self.spawn(self.tune_z_gcode('SET_GCODE_OFFSET Z_ADJUST=%+.3f MOVE=1' % adj))
        elif action == 'zstep':                        # the step button is hidden: the step stays 0.01 mm
            pass
        elif action == 'fan':
            v = self.step_value(arg, self.fan_pct(self.part_fan()), 0, 100)
            if v is not None:
                self.spawn(self.tune_gcode('M106 S%d' % int(v * 255 / 100.0 + 0.5)))
        elif action == 'temp':
            args = arg.split()
            if len(args) == 2 and args[0] in self.HEATER:
                self.temps_event('step', arg)

    async def tune_gcode(self, script):
        try:
            await self.gcode(script, timeout=30)
        except Exception as e:
            log.warning('tune %r: %s', script, e)

    # The Z babystep as the tune page shows it (2026-12-03). During a print SET_GCODE_OFFSET ... MOVE=1 waits behind
    # the buffered moves, and the value changed seconds after the tap -- the owner tapped on, unsure whether it took.
    # A tap now shows the value it will give at once (tune_z_expect); once every tap is through and Klipper reports
    # that value, or TUNE_Z_SETTLE s later (a refused command, another client), Klipper's own value counts again.
    TUNE_Z_SETTLE = 2.0

    def tune_z_shown(self):
        """the babystep (homing_origin z) the tune page shows"""
        actual = self.z_babystep()
        expect = getattr(self, 'tune_z_expect', None)
        if expect is None:
            return actual
        if getattr(self, 'tune_z_inflight', 0) <= 0 and (
                abs(actual - expect) < 5e-4 or time.monotonic() >= getattr(self, 'tune_z_settle', 0.)):
            self.tune_z_expect = None
            return actual
        return expect

    async def tune_z_gcode(self, script):
        try:
            await self.tune_gcode(script)
        finally:
            self.tune_z_inflight = max(0, getattr(self, 'tune_z_inflight', 1) - 1)
            if self.tune_z_inflight == 0:
                self.tune_z_settle = time.monotonic() + self.TUNE_Z_SETTLE
                # what Klipper has, if no status update brought it (a timer, not a sleeping task)
                asyncio.get_running_loop().call_later(self.TUNE_Z_SETTLE + 0.1, self.tune_z_rerender)

    def tune_z_rerender(self):
        if self.panel.current_page == 'tune':
            self.render_tune()

    # ------------------------------------------------------------------ end of a print
    def finish_dialog(self, state):
        ps = self.state.get('print_stats', {})
        filename = ps.get('filename') or self.pr_meta_file or ''
        name = os.path.basename(filename)
        if name.lower().endswith('.gcode'):
            name = name[:-6]
        body = self.msg('fin_body', name, hms(ps.get('print_duration')), (ps.get('filament_used') or 0) / 1000.0)
        if state == 'error' and ps.get('message'):
            # the whole message fitted into the body's lines, an ellipsis only when it needs more: [:80] cut it in
            # the middle of a word without one (2026-12-14)
            body = fit_body(body + '\r' + ps['message'].strip())

        async def again():
            # 2026-11-20: not straight away -- the job page of the same file, with the slots of the last
            # start set again (the map was reset at the end); Start there is the look at the plate
            if 'job' in self.panel.pages:
                try:
                    meta = await self.mr.call('server.files.metadata', {'filename': filename}) or {}
                except Exception as e:
                    log.info('metadata %s: %s', filename, e)
                    meta = {}
                last = getattr(self, 'last_job', None) or {}
                self.open_job(filename, meta, back='home',
                              slots=last.get('map') if last.get('file') == filename else None)
                return
            if not self.start_free():                  # started elsewhere while "Print again?" stood
                return
            try:
                if getattr(self, 'ams_obj', None):
                    # (2026-12-14) no job page here to choose slots: a map left from before is cleared right before
                    # the start, as job_start does, so the print takes T<n>'s default slots
                    await self.gcode('ARCO_AMS_MAP RESET=1', timeout=10)
                await self.mr.call('printer.print.start', {'filename': filename}, timeout=START_WAIT)
            except Exception as e:
                log.warning('reprint %s: %s', filename, e)
                self.confirm(self.msg('pr_fail_t'), self.start_error_text(e), yes=False, worm=True)
                self.confirm_back = 'home'

        self.confirm(self.msg('fin_' + state), body, action=again if filename else None, yes=bool(filename),
                     worm=state == 'error', yes_label=self.msg('fin_again'), no_label=self.msg('pr_close'))
        self.confirm_back = 'home'

    # ------------------------------------------------------------------ pause dialog
    def runout(self):
        det = self.sensor_state()
        ams = self.state.get('arco_ams', {}) if getattr(self, 'ams_obj', None) else {}
        return det is False or ams.get('filament_present') is False

    def runout_slot(self):
        """the AMS slot to put a new spool into when the toolhead ran empty in an AMS print (work mode 1 / 2): Resume
        feeds it then (arco_ams); 0 when that is not the case"""
        ams = self.state.get('arco_ams', {}) if getattr(self, 'ams_obj', None) else {}
        mode = (ams.get('filament_watch') or {}).get('mode')
        if not self.runout() or not ams.get('connected') or mode not in (1, 2):
            return 0
        return int(ams.get('loaded') or 0)

    def pause_fail_text(self):
        """the reason of this pause when arco_ams reported a failure for it (a newer fail_seq than the one seen):
        its sentence, or for a G-code error inside the change the console line arco_ams wrote for it; None without
        one. The failure counts as shown from here on.

        Runout or failure, one dialog: a sequence that failed (a colour change, a feed) is the cause even when the
        toolhead reads empty afterwards, so its sentence wins. A stop the AMS reported by itself (+PAUSE, outside a
        sequence) while the toolhead is empty is the spool running out: the runout dialog says how to go on."""
        fail = self.fail_new(getattr(self, 'pr_fail_seen', None))
        self.fail_seen(fail)
        if not fail or (fail['cmd'] == '+PAUSE' and self.runout()):
            return None
        text = self.fail_sentence(fail)
        if not text:
            line = self.fail_console(fail)
            text = ams_fail_message(line) if line else None
        return textfit.clip(text, BODY_W, textfit.DEFAULT_FONT, BODY_LINES) if text else None

    def pause_dialog(self):
        self.wake_saver()
        reason = self.pause_fail_text()          # first: a failure is used up here, whichever dialog shows
        if getattr(self, 'manual_ask', False):
            self.manual_question()               # the pause is the start question of a multicolour print
            return
        if self.m600_view():                     # a manual colour change: its own two steps
            return
        if self.ams_hot():                       # the AMS is too warm: wait, it goes on by itself
            self.ams_hot_shown = False
            self.ams_hot_view()
            return
        slot = self.runout_slot()
        if reason:
            body = reason                        # why the AMS failed and what to do (2026-11-27)
        else:
            body = (self.msg('pr_runout_ams_b', slot, slot) if slot else
                    self.msg('pr_runout_b' if self.runout() else 'pr_paused_b'))
            message = (self.state.get('print_stats', {}).get('message') or '').strip()
            if message and not self.runout():     # fitted as a whole, not cut at 80 characters (2026-12-14)
                body = fit_body(body + '\r' + message)

        async def resume():
            task = self.pr_resume_dialog()        # the printing page says "Resuming" from here on (2026-12-14)
            if task is not None:
                await task

        def close():
            self.pr_dialog = False
        self.pr_dialog = True
        self.confirm(self.msg('pr_paused_t'), body, action=resume, no=close, worm=True,
                     yes_label=self.msg('pr_resume'), no_label=self.msg('pr_close'))
        self.confirm_back = 'printing'
        # the plain "the print is waiting": a failure reported a moment later takes its place (print_status)
        self.pr_plain_seq = self.confirm_seq if not reason and not self.runout() else None

    def ams_hot(self):
        ams = self.state.get('arco_ams', {}) if getattr(self, 'ams_obj', None) else {}
        return bool(ams.get('hot')) and self.pr_state() in ('printing', 'paused')

    def ams_hot_view(self):
        """the AMS is above 45 °C (+PAUSE:e/f): a note to wait instead of a Resume button (2026-11-19);
        arco_ams resumes by itself once the AMS takes the work mode, and the resume closes the note"""
        hot = self.ams_hot()
        if hot == getattr(self, 'ams_hot_shown', False):
            return
        self.ams_hot_shown = hot
        if not hot:
            return
        self.wake_saver()
        self.pr_dialog = True

        def close():
            self.pr_dialog = False
        self.confirm(self.msg('ah_t'), self.msg('ah_b'), yes=False, no=close, worm='idea',
                     no_label=self.msg('pr_close'))
        self.confirm_back = 'printing'

    # ------------------------------------------------------------------ manual colour change (M600 without AMS)
    # M600 unloads and pauses (stage 0); the first RESUME loads and pauses again (stage 1); the second wipes and
    # prints on. Before, the display had a note for the first pause only, and the second one came without a word
    # (2026-11-18). The macro's variables say which step it is.
    def m600_vars(self):
        v = self.state.get('gcode_macro M600', {}) or {}
        return int(v.get('filament_change') or 0), int(v.get('stage') or 0)

    def m600_view(self):
        """show the step a manual change waits at; True while one is running (paused in the M600 flow)"""
        fc, st = self.m600_vars()
        if not fc or self.pr_state() != 'paused':
            self.m600_shown = None
            return False
        if getattr(self, 'm600_shown', None) == st:
            return True
        self.m600_shown = st
        self.wake_saver()
        self.pr_dialog = True

        def close():
            self.pr_dialog = False
        if st == 0:
            nxt = getattr(self, 'manual_next', None)
            body = self.msg('m6_load_b') + ('\r' + self.msg('m6_next', nxt) if nxt else '')

            async def load():                    # RESUME, stage 0: heat, load, prime -- and pause again
                task = self.pr_resume_dialog()   # "Resuming" from the tap on, a second tap is told (2026-12-14)
                if task is not None:
                    await task
            self.confirm(self.msg('m6_t'), body, action=load, no=close, worm=True,
                         yes_label=self.msg('m6_load'), no_label=self.msg('pr_close'))
        else:
            async def go():                      # RESUME, stage 1: wipe and print on
                task = self.pr_resume_dialog()
                if task is not None:
                    await task

            def more():                          # purge more, then the same question again
                self.pr_dialog = False
                self.m600_shown = None
                self.spawn(self.m600_purge())
            self.confirm(self.msg('m6_t'), self.msg('m6_check_b'), action=go, no=more, worm=True,
                         yes_label=self.msg('m6_go'), no_label=self.msg('m6_more'))
        self.confirm_back = 'printing'
        return True

    async def m600_purge(self):
        try:
            await self.gcode('_ARCO_M600_PURGE', timeout=120)
        except Exception as e:
            log.warning('M600 purge: %s', e)
        self.m600_view()

    # ------------------------------------------------------------------ AMS colour change in the status line
    # arco_ams says "arco_ams: change to channel n" when a T<n> change starts, "arco_ams: purge ..." when it purges
    # and "+T:1,n" when it is done. Printing: the status line says so; at the start of a print the start page.
    def print_response(self, text):
        if text.startswith('!! arco_ams: '):
            self.ams_fail_line = text           # the driver's own words, for a failure without a sentence
        m = RE_AMS_CHANGE.match(text)
        if m:
            self.ams_change = (int(m.group(1)), 'change')
        elif text.startswith('arco_ams: purge') and getattr(self, 'ams_change', None):
            self.ams_change = (self.ams_change[0], 'purge')
        elif RE_AMS_DONE.match(text):
            self.ams_change = None
        else:
            self.start_response(text)
            return
        self.start_update()
        if self.panel.current_page == 'printing':
            self.render_printing()

    # ------------------------------------------------------------------ the print start page
    # Before, a print opened the printing page at once, which only knew "Heating" (2026-11-18). Now a
    # progress page follows the start G-code: homing, heating (bed and nozzle), the bed mesh (adaptive or full,
    # point by point) and the AMS loading the first slot, and gives way to the printing page as soon as the first
    # layer runs. "Hide" goes there at once.
    def start_begin(self):
        self.ps_prog = {'mesh': False, 'adaptive': False, 'points': 0, 'samples': 1, 'n': 0, 'frac': 0.0,
                        'shown': None}
        self.prog_start()
        self.prog_show(self.msg('ps_t'), self.msg('ps_prep'), 0.0, back='printing')
        self.spawn(self.start_counts())

    async def start_counts(self):
        """probe samples and the full mesh's points, from Klipper's config"""
        pp = getattr(self, 'ps_prog', None)
        try:
            res = await self.mr.call('printer.objects.query', {'objects': {'configfile': ['settings']}})
            cfg = res.get('status', {}).get('configfile', {}).get('settings', {}) or {}
        except Exception as e:
            log.warning('print start counts: %s', e)
            return
        if not pp or pp is not getattr(self, 'ps_prog', None):
            return
        pp['samples'] = max(1, int((cfg.get('probe') or {}).get('samples') or 1))
        cnt = (cfg.get('bed_mesh') or {}).get('probe_count')
        if isinstance(cnt, (list, tuple)) and cnt and not pp['adaptive']:
            pp['points'] = int(cnt[0]) * int(cnt[-1])

    def start_response(self, text):
        pp = getattr(self, 'ps_prog', None)
        if not pp:
            return
        # What Klipper answers (test printer, 2026-11-20): an adaptive mesh "Adapted probe count: (3,3)", then one
        # "probe: at x,y bed will contact at z=.." per sample, "Probe samples exceed tolerance. Retrying..." when a
        # point is measured again, "Mesh Bed Leveling Complete". A full mesh starts with the probe lines alone.
        m = RE_ADAPTED.match(text)
        if m:
            pp['adaptive'], pp['points'] = True, int(m.group(1)) * int(m.group(2))
            pp['mesh'], pp['n'] = True, 0
        elif RE_PROBE_LINE.match(text):
            if not pp['mesh']:
                pp['mesh'], pp['n'] = True, 0
            pp['n'] += 1
        elif pp['mesh'] and text.startswith('Probe samples exceed tolerance'):
            pp['n'] -= pp['n'] % pp['samples'] or pp['samples']    # that point's samples are thrown away
            pp['n'] = max(0, pp['n'])
        elif text.startswith('Mesh Bed Leveling Complete'):
            pp['mesh'] = False
        elif text.startswith(('Making the following Z adjustments', 'Retries:')):
            pp['mesh'], pp['n'] = False, 0                          # those probes were a Z tilt, not the mesh
        else:
            return
        self.start_update()

    # The file progress says nothing here: a slicer thumbnail in the header puts it at 1 % before the first line of
    # start G-code runs (test printer, 2026-11-19: no start page at all). Klipper's print_duration counts from the first
    # extrusion, the slicer's SET_PRINT_STATS_INFO gives the layer.
    # A file that gives its layer count (the kit's profiles: SET_PRINT_STATS_INFO TOTAL_LAYER) is judged by the layer
    # alone (2026-12-01): its start loads and purges BEFORE the mesh now, so the first extrusion comes minutes before
    # the first layer, and print_duration counted from it would have ended the start page before the mesh.
    @staticmethod
    def layer_known(ps):
        return ((ps.get('info') or {}).get('total_layer') or 0) > 0

    def start_fresh(self):
        ps = self.state.get('print_stats', {})
        layer = (ps.get('info') or {}).get('current_layer') or 0
        if self.layer_known(ps):
            return layer < 1
        return (ps.get('print_duration') or 0) < 1 and layer < 1

    def start_over(self, chg, pp):
        ps = self.state.get('print_stats', {})
        if ((ps.get('info') or {}).get('current_layer') or 0) >= 1:
            return True
        if self.layer_known(ps):
            return False
        # without layer info: the first extrusion -- unless it is the AMS purging the first slot or a mesh still runs
        return (ps.get('print_duration') or 0) > 0 and not chg and not pp['mesh']

    def start_update(self):
        pp = getattr(self, 'ps_prog', None)
        if not pp:
            return
        chg = getattr(self, 'ams_change', None)
        if self.start_over(chg, pp):
            self.start_end(goto=True)            # the first layer runs: over to the printing page
            return
        bed, noz = self.state.get('heater_bed', {}), self.state.get('extruder', {})
        heating = [d for d in (bed, noz) if (d.get('target') or 0) > 0
                   and (d.get('temperature') or 0) < d['target'] - 3]
        soak = self.soak_rest()
        if chg:
            line, frac = self.msg('ps_ams', chg[0]), 0.9
        elif soak:                                       # after the bed is there: the soak, before homing / mesh
            line, frac = soak[0], 0.3 + 0.15 * soak[1]
        elif pp['mesh']:
            total = max(1, (pp['points'] or 1) * pp['samples'])
            pts = max(1, pp['points'])
            point = min((max(pp['n'], 1) - 1) // pp['samples'] + 1, pts)
            line = self.msg('ps_mesh', self.msg('ps_adaptive' if pp['adaptive'] else 'ps_full'), point, pts)
            frac = 0.45 + 0.35 * min(pp['n'], total) / float(total)
        elif heating:
            part = min(max(0.0, min(1.0, (d.get('temperature') or 0) / d['target'])) for d in heating)
            line = self.msg('pj_calib_heat', bed.get('temperature') or 0, int(bed.get('target') or 0),
                            noz.get('temperature') or 0, int(noz.get('target') or 0))
            frac = 0.1 + 0.2 * part
        elif 'xyz' not in (self.state.get('toolhead', {}).get('homed_axes') or ''):
            line, frac = self.msg('pj_home'), 0.05
        else:
            line, frac = self.msg('ps_prep'), pp['frac']
        pp['frac'] = frac = max(pp['frac'], frac)        # the bar never runs backwards
        shown = (line, int(frac * 100))
        if shown != pp['shown']:
            pp['shown'] = shown
            self.prog_show(self.msg('ps_t'), line, frac, back='printing')

    def start_end(self, goto=True):
        if not getattr(self, 'ps_prog', None):
            return
        self.ps_prog = None
        page = 'progress' if self.panel_has('progress') else 'confirm'
        shown = getattr(self, 'prog_shown', False) and self.panel.current_page == page
        self.prog_end()
        if goto and shown:
            if page == 'confirm':
                self.panel.drop('confirm')
                self.pending = self.pending_no = None
            self.panel.goto('printing')

    # ------------------------------------------------------------------ the file check before a print starts
    # unbound_filecheck.py looks at a file at SDCARD_PRINT_FILE, wherever the start came from, and asks before
    # anything heats (2026-12-22). `pending` is the number of the open question, 0 when there is none: it comes with
    # the status, so a panel that connects while a question stands shows it too.
    def filecheck_pending(self):
        return int((self.state.get('unbound_filecheck') or {}).get('pending') or 0)

    def filecheck_status(self):
        number = self.filecheck_pending()
        shown = getattr(self, 'fc_shown', 0)
        if number == shown:
            return
        self.fc_shown = number
        if number:
            self.filecheck_question(number)
        elif self.panel.current_page == 'confirm' and getattr(self, 'fc_seq', None) == getattr(self, 'confirm_seq', 0):
            self.pending = self.pending_no = None          # answered in Mainsail / Fluidd: the question is gone
            self.panel.drop('confirm')
            self.panel.goto(self.confirm_back)

    def filecheck_question(self, number):
        lines = []
        for reason, detail in (self.state['unbound_filecheck'].get('reasons') or []):
            if 'fc_' + reason in MSG:
                lines.append(self.msg('fc_unknown', detail) if reason == 'unknown' else self.msg('fc_' + reason))

        async def go():
            self.panel.goto(self.confirm_back)
            try:
                await self.gcode('_UNBOUND_FILECHECK ANSWER=GO ID=%d' % number, timeout=START_WAIT)
            except Exception as e:
                log.warning('file check, print anyway: %s', e)
                self.confirm(self.msg('f_start_fail'), self.start_error_text(e), yes=False, worm=True)

        def cancel():
            self.spawn(self.gcode('_UNBOUND_FILECHECK ANSWER=CANCEL ID=%d' % number))
        self.job_start_hold = 0.0                          # nothing has started: Start on the job page is free
        self.wake_saver()
        self.confirm(self.msg('fc_t'), fit_body('\r'.join(lines)), action=go, no=cancel, worm='think',
                     yes_label=self.msg('fc_go'), no_label=self.msg('mm_cancel'), guard=self.start_free)
        self.fc_seq = self.confirm_seq

    def start_error_text(self, err):
        """why a print did not start; the file check's refusal in the panel's language"""
        return fit_body(self.msg('fc_cut')) if FILECHECK_CUT in str(err) else self.call_error_text(err)

    # ------------------------------------------------------------------ multicolour without AMS
    # UNBOUND_PRINT_START asks before the first layer when a multicolour file starts without an AMS
    # (2026-11-17): print with a manual change at every colour (M600), or cancel. The macros say what happens with
    # RESPOND PREFIX=arcoscreen-manual: "ask" (the question, the print pauses next), "done" (answered, here or in
    # Mainsail / Fluidd), "change <n>" (M600: filament n comes next, 1-based).
    MANUAL_TRIGGER = 'arcoscreen-manual '

    def manual_command(self, what):
        parts = what.split()
        if not parts:
            return
        if parts[0] == 'ask':
            self.manual_ask, self.manual_next = True, None
            if self.pr_state() == 'paused':
                self.manual_question()
        elif parts[0] == 'done':
            self.manual_ask = False
        elif parts[0] == 'change' and len(parts) > 1 and parts[1].isdigit():
            self.manual_next = int(parts[1]) or None

    def manual_question(self):
        async def go():
            self.pr_dialog = False
            self.panel.goto('printing')
            await self.gcode('_ARCO_MANUAL_MULTI ANSWER=GO')

        def cancel():
            self.pr_dialog = False
            self.spawn(self.gcode('_ARCO_MANUAL_MULTI ANSWER=CANCEL'))
        self.wake_saver()
        self.pr_dialog = True
        self.confirm(self.msg('mm_t'), self.msg('mm_b'), action=go, no=cancel, worm='think',
                     yes_label=self.msg('mm_go'), no_label=self.msg('mm_cancel'))
        self.confirm_back = 'printing'
