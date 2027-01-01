# Copyright (C) 2026  Arco Unbound contributors — AGPL-3.0, see LICENSE.
"""Host side of the list page `list` and of numbers typed on the keyboard (mixin for ownpanel.OwnScreen).

The list page shows one of three lists, six rows per screen, chosen by a More tile:
  history   finished prints from Moonraker's job history (name, result, duration, date); a tap opens the file's job
            page (preview, print again), when the file is still there
  macros    the printer's G-code macros (not those starting with "_"); a tap asks, then runs it and shows the console
  power     restart Klipper, restart the firmware, restart the printer (Linux), shut down; each one asks first

Events:
  @list:history|macros|power           load that list and open the page
  @list:open|row <n>|prev|next|back    the page's own events (open: its preinit), back: the start page (2026-12-26, was More)
  @num:<page> <what>                   a value field was tapped and the keyboard opened (digits layer): temps n|b,
                                       tune speed|flow|fan, fans 1..3, calib z (signed decimal: SET_GCODE_OFFSET Z=)
  @fans:open|set <row> <percent>       fans page: the part fan and fan_generic fans (M106 / SET_FAN_SPEED), the
                                       heater / controller / temperature fans as one info line

Numbers: the keyboard's OK writes its text into the (global) field and goes back to the page; that page's preinit
sends @<page>:open, and the host then reads the field (`get`) and applies the value (SET_HEATER_TEMPERATURE, M220,
M221, M106). Closing the keyboard leaves the old text: nothing changes. No change to the keyboard page itself, so a
Wi-Fi password never goes through this path.
"""
import logging
import re
import time

from . import countries, filebrowser

log = logging.getLogger('arcoscreen.ownlist')

LIST_ROWS = 6
HISTORY_LIMIT = 60
NAME_COLS = 30
POWER = ('klipper', 'firmware', 'reboot', 'shutdown', 'mcu')
NUM_FIELDS = {('temps', 'n'): 't_nv', ('temps', 'b'): 't_bv', ('tune', 'speed'): 't_spd',
              ('tune', 'flow'): 't_flw', ('tune', 'fan'): 't_fanv', ('calib', 'z'): 'b_zv',
              ('calib', 'flow'): 'b_zv',         # the Z offset test's flow, typed into the same global field
              ('fans', '1'): 't_fv1', ('fans', '2'): 't_fv2', ('fans', '3'): 't_fv3',
              ('system', 'name'): 't_v5'}
# display 0.6.11: a preset in the edit mode is typed into the nozzle target field too (ownpages.temps_event)
NUM_FIELDS.update({('temps', 'p%s%d' % (k, i)): 't_nv' for k in 'nb' for i in (1, 2, 3)})
NUM_TIMEOUT = 300.0                      # a keyboard left open longer than this is forgotten
RE_NUMBER = re.compile(r'\d+')

MSG = {   # key: (de, en, zh_hans, zh_hant, fr, es)
    'l_history': ('Verlauf', 'History', '打印记录', '列印記錄', 'Historique', 'Historial'),
    'l_macros': ('Makros', 'Macros', '宏', '巨集', 'Macros', 'Macros'),
    'l_power': ('Ein/Aus', 'Power', '电源', '電源', 'Alim.', 'Energía'),
    'l_country': ('Land', 'Country', '国家/地区', '國家/地區', 'Pays', 'País'),
    'l_tz': ('Zeitzone', 'Time zone', '时区', '時區', 'Fuseau horaire', 'Zona horaria'),
    'l_all': ('— alle Länder —', '— all countries —', '— 全部国家/地区 —', '— 全部國家/地區 —',
              '— tous les pays —', '— todos los países —'),
    'l_all_i': ('weiter auf Seite 2', 'from page 2 on', '从第 2 页开始', '從第 2 頁開始', 'à partir de la page 2',
                'desde la página 2'),
    'l_material': ('Material in Slot %d?', 'Material in slot %d?', '槽位 %d 是什么耗材？', '槽位 %d 是什麼線材？',
                   'Matériau du slot %d ?', '¿Material del slot %d?'),
    'l_material0': ('Welches Material?', 'Which material?', '哪种耗材？', '哪種線材？', 'Quel matériau ?', '¿Qué material?'),
    'l_page': ('Seite %d / %d · %d Einträge', 'Page %d / %d · %d entries', '第 %d / %d 页 · %d 项',
               '第 %d / %d 頁 · %d 項', 'Page %d / %d · %d entrées', 'Página %d / %d · %d entradas'),
    'l_loading': ('Wird geladen …', 'Loading …', '加载中 …', '載入中 …', 'Chargement …', 'Cargando …'),
    'l_hist_none': ('Noch keine Drucke', 'No prints yet', '还没有打印记录', '還沒有列印記錄',
                    'Aucune impression', 'Sin impresiones'),
    'l_hist_off': ('Kein Verlauf in Moonraker', 'No history in Moonraker', 'Moonraker 没有打印记录',
                   'Moonraker 沒有列印記錄', "Pas d'historique dans Moonraker", 'Sin historial en Moonraker'),
    'l_mac_none': ('Keine Makros', 'No macros', '没有宏', '沒有巨集', 'Aucune macro', 'Sin macros'),
    'l_missing_t': ('Datei nicht mehr da', 'File is gone', '文件已不存在', '檔案已不存在', 'Fichier introuvable', 'Ya no existe'),
    'l_missing_b': ('%s wurde gelöscht oder verschoben.', '%s was deleted or moved.', '%s 已被删除或移动。',
                    '%s 已被刪除或移動。', '%s a été effacé ou déplacé.', '%s se borró o se movió.'),
    'l_mac_t': ('Makro ausführen?', 'Run macro?', '运行宏？', '執行巨集？', 'Lancer la macro ?', '¿Ejecutar macro?'),
    'l_mac_print': ('%s\rEs läuft gerade ein Druck.', '%s\rA print is running.', '%s\r正在打印。', '%s\r正在列印。',
                    '%s\rImpression en cours.', '%s\rImpresión en curso.'),
    'pw_klipper': ('Klipper neu starten', 'Restart Klipper', '重启 Klipper', '重新啟動 Klipper',
                   'Redémarrer Klipper', 'Reiniciar Klipper'),
    'pw_firmware': ('Firmware neu starten', 'Restart firmware', '重启固件', '重新啟動韌體',
                    'Redémarrer firmware', 'Reiniciar firmware'),
    'pw_reboot': ('Drucker neu starten', 'Reboot printer', '重启打印机', '重新啟動印表機',
                  'Redémarrer imprimante', 'Reiniciar impresora'),
    'pw_shutdown': ('Herunterfahren', 'Shut down', '关机', '關機', 'Éteindre', 'Apagar'),
    'pw_klipper_i': ('Konfiguration neu', 'reload config', '重新加载配置', '重新載入設定',
                     'recharge la config', 'recargar config'),
    'pw_firmware_i': ('Mainboard neu', 'reset mainboard', '重置主板', '重置主機板', 'réinit. carte mère', 'reiniciar placa'),
    'pw_reboot_i': ('Linux, ~1 min', 'Linux, ~1 min', 'Linux，约 1 分钟', 'Linux，約 1 分鐘',
                    'Linux, ~1 min', 'Linux, ~1 min'),
    'pw_shutdown_i': ('dann Strom aus', 'then power off', '然后断电', '然後斷電', 'puis hors tension', 'y luego apagar'),
    'pw_mcu': ('MCU-Firmware flashen', 'Flash MCU firmware', '刷写 MCU 固件', '燒錄 MCU 韌體', 'Flasher le firmware MCU',
               'Flashear firmware MCU'),
    'pw_mcu_i': ('nach Klipper-Update', 'after a Klipper update', 'Klipper 更新后', 'Klipper 更新後',
                 'après MàJ Klipper', 'tras actualizar Klipper'),
    'pw_reboot_b': ('Der Drucker startet neu, der Bildschirm ist etwa eine Minute aus.',
                    'The printer restarts; the screen is off for about a minute.',
                    '打印机将重启，屏幕约一分钟无显示。', '印表機將重新啟動，螢幕約一分鐘無顯示。',
                    "L'imprimante redémarre ; l'écran s'éteint environ une minute.",
                    'La impresora se reinicia; la pantalla queda apagada cerca de un minuto.'),
    'pw_shutdown_b': ('Linux fährt herunter. Danach kann der Drucker ausgeschaltet werden.',
                      'Linux shuts down. Then the printer can be switched off.',
                      'Linux 将关机。之后可以关闭打印机电源。', 'Linux 將關機。之後可以關閉印表機電源。',
                      "Linux s'arrête. Ensuite, l'imprimante peut être éteinte.",
                      'Linux se cierra. Después se puede apagar la impresora.'),
    'pw_busy_b': ('Erst den Druck beenden.', 'Finish the print first.', '请先结束打印。', '請先結束列印。',
                  "Terminer d'abord l'impression.", 'Primero terminar la impresión.'),
    'pw_down_t': ('Fährt herunter …', 'Shutting down …', '正在关机 …', '正在關機 …', 'Arrêt en cours …', 'Apagando …'),
}


# ---------------------------------------------------------------------------------------------- fans page
FAN_ROWS = 3
# the user sets these: [fan], [fan_generic ...] and PWM [output_pin ...] with "fan" in the name. The Arco has no
# [fan]: part fan = fan_generic cooling_fan, aux = output_pin fan_assist (scale 255), chamber = fan_generic
# Chamber_fan (read on the test printer, 2026-11-09). Rows: part fan, aux, others, chamber last
FAN_AUTO = ('heater_fan ', 'controller_fan ', 'temperature_fan ')  # Klipper runs these itself (shown only)
FAN_NAMES = (('cooling', 'fan_part'), ('part', 'fan_part'), ('hotend', 'fan_hotend'), ('heatbreak', 'fan_hotend'),
             ('nozzle', 'fan_hotend'), ('board', 'fan_board'), ('controller', 'fan_board'), ('mcu', 'fan_board'),
             ('chamber', 'fan_chamber'), ('exhaust', 'fan_chamber'), ('aux', 'fan_aux'), ('assist', 'fan_aux'),
             ('side', 'fan_aux'))


def fan_rank(obj):
    """row order: part fan 0, aux 1, others 2, chamber 3"""
    name = obj.split(' ', 1)[-1].lower()
    if obj == 'fan' or 'cooling' in name or 'part' in name:
        return 0
    if any(k in name for k in ('aux', 'assist', 'side')):
        return 1
    if any(k in name for k in ('chamber', 'exhaust')):
        return 3
    return 2
FAN_MSG = {
    'fan_part': ('Bauteillüfter', 'Part fan', '模型风扇', '模型風扇', 'Ventil. pièce', 'Vent. capa'),
    'fan_hotend': ('Hotend', 'Hotend', '热端', '熱端', 'Hotend', 'Hotend'),
    'fan_board': ('Mainboard', 'Mainboard', '主板', '主機板', 'Carte mère', 'Placa base'),
    'fan_chamber': ('Kammer', 'Chamber', '腔体', '腔體', 'Chambre', 'Cámara'),
    'fan_aux': ('Zusatzlüfter', 'Aux fan', '辅助风扇', '輔助風扇', 'Ventil. aux.', 'Vent. aux'),
    'fan_auto': ('Automatisch: %s', 'Automatic: %s', '自动：%s', '自動：%s', 'Automatique : %s', 'Automático: %s'),
    'fan_none': ('Keine weiteren Lüfter', 'No other fans', '没有其他风扇', '沒有其他風扇',
                 'Aucun autre ventilateur', 'Sin más ventiladores'),
}
MSG.update(FAN_MSG)

# chamber temperature source (list mode 'sensors'): Klipper objects with a temperature, Moonraker sensors
SENSOR_KINDS = (('temperature_sensor ', 'sens_k_sensor'), ('temperature_fan ', 'sens_k_fan'),
                ('heater_generic ', 'sens_k_heater'))
MSG.update({
    'l_sensors': ('Kammer-Temperatur von …', 'Chamber temperature from …', '腔体温度来源 …', '腔體溫度來源 …',
                  'Température chambre via …', 'Temp. de cámara según …'),
    'sens_auto': ('Automatisch', 'Automatic', '自动', '自動', 'Automatique', 'Automático'),
    'sens_auto_i': ('Sensor »chamber«', 'sensor “chamber”', 'chamber 传感器', 'chamber 感測器',
                    'capteur « chamber »', 'sensor «chamber»'),
    'sens_none': ('Keine', 'None', '无', '無', 'Aucun', 'Ninguno'),
    'sens_none_i': ('Kachel zeigt »-«', 'the tile shows “-”', '显示“-”', '顯示「-」',
                    'la tuile affiche « - »', 'la casilla muestra «-»'),
    'sens_k_sensor': ('Sensor', 'sensor', '传感器', '感測器', 'capteur', 'sensor'),
    'sens_k_fan': ('Lüfter', 'fan', '风扇', '風扇', 'ventil.', 'ventilador'),
    'sens_k_heater': ('Heizung', 'heater', '加热器', '加熱器', 'chauffage', 'calentador'),
    'sens_k_mr': ('Moonraker', 'Moonraker', 'Moonraker', 'Moonraker', 'Moonraker', 'Moonraker'),
})


def sensor_temperature(sensor):
    """a Moonraker sensor's temperature: its 'temperature' value, else the first number among its values"""
    values = (sensor or {}).get('values') or {}
    if isinstance(values.get('temperature'), (int, float)):
        return values['temperature']
    return next((v for v in values.values() if isinstance(v, (int, float)) and not isinstance(v, bool)), None)


def short(name, cols=NAME_COLS):
    if name.lower().endswith('.gcode'):
        name = name[:-6]
    return name if len(name) <= cols else name[:cols - 1] + '…'


class ListMixin:
    def init_list(self):
        self.lst_mode = 'history'
        self.lst_items = []                  # history: job dicts, macros: names, power: keys
        self.lst_page = 0
        self.lst_note = ''                   # shown in the first row when the list is empty
        self.num_pending = None              # (page, what, since) while the keyboard edits a value

    # ------------------------------------------------------------------ list page
    def list_event(self, action, arg):
        if action in ('history', 'macros', 'power', 'sensors', 'country', 'tz'):
            self.lst_mode, self.lst_page, self.lst_items = action, 0, []
            self.lst_note = self.msg('l_loading')
            self.panel.goto('list')
            self.spawn(self.list_load())
        elif action == 'open':
            self.render_list()
        elif action in ('prev', 'next'):
            pages = self.list_pages()
            if action == 'next' and self.lst_mode == 'updates' and self.lst_page >= pages - 1:
                self.spawn(self.list_pick(None))             # chosen, on with it: as the row that installs
                return
            self.lst_page = (self.lst_page + (-1 if action == 'prev' else 1)) % pages
            self.render_list()
        elif action == 'row':
            try:
                i = self.lst_page * LIST_ROWS + int(arg) - 1
            except ValueError:
                return
            if 0 <= i < len(self.lst_items):
                self.spawn(self.list_pick(self.lst_items[i]))
        elif action == 'back':
            self.panel.goto({'country': 'country', 'tz': 'country', 'updates': 'system'}.get(self.lst_mode, 'home'))

    def list_pages(self):
        return max(1, (len(self.lst_items) + LIST_ROWS - 1) // LIST_ROWS)

    async def list_load(self):
        mode = self.lst_mode
        items, note = [], ''
        if mode == 'history':
            try:
                res = await self.mr.call('server.history.list', {'limit': HISTORY_LIMIT, 'order': 'desc'})
                items = [j for j in (res or {}).get('jobs', []) if j.get('filename')]
                note = self.msg('l_hist_none')
            except Exception as e:
                log.warning('history: %s', e)
                note = self.msg('l_hist_off')
        elif mode == 'sensors':
            items = await self.sensor_items()
        elif mode == 'country':                  # popular first, a divider row, then all (2026-11-09)
            items = countries.entries(self.lang)
        elif mode == 'tz':
            items = countries.zones_for(self.country_code()) or ['UTC']
        elif mode == 'macros':
            names = [o.split(' ', 1)[1] for o in self.objects if o.startswith('gcode_macro ')]
            items = sorted((n for n in names if not n.startswith('_')), key=str.lower)
            note = self.msg('l_mac_none')
        else:
            items = list(POWER)
        if mode != self.lst_mode:                # another list was asked for meanwhile
            return
        self.lst_items, self.lst_note, self.lst_page = items, note, 0
        if self.panel.current_page == 'list':
            self.render_list()

    async def sensor_items(self):
        """[(key, name, kind or None, temperature)] -- auto, none, Klipper temperature objects, Moonraker sensors"""
        objs = [o for o in self.objects if o.startswith(tuple(k for k, _ in SENSOR_KINDS))]
        temps = {}
        if objs:
            try:
                res = await self.mr.call('printer.objects.query', {'objects': {o: ['temperature'] for o in objs}})
                temps = {o: (v or {}).get('temperature') for o, v in (res or {}).get('status', {}).items()}
            except Exception as e:
                log.info('sensor temperatures: %s', e)
        items = [('auto', self.msg('sens_auto'), None, None), ('none', self.msg('sens_none'), None, None)]
        for o in objs:
            kind = next(key for prefix, key in SENSOR_KINDS if o.startswith(prefix))
            items.append((o, o.split(' ', 1)[1], kind, temps.get(o)))
        try:
            sensors = (await self.mr.call('server.sensors.list') or {}).get('sensors', {})
        except Exception:
            sensors = {}                                       # no [sensor] in moonraker.conf
        for sid, sensor in sorted(sensors.items()):
            items.append(('moonraker ' + sid, (sensor or {}).get('friendly_name') or sid, 'sens_k_mr',
                          sensor_temperature(sensor)))
        return items

    def list_row(self, item):
        """(name, info) of one row"""
        if self.lst_mode == 'updates':
            return self.update_pick_row(item)
        if self.lst_mode == 'country':
            if item is None:
                return self.msg('l_all'), self.msg('l_all_i')
            mark = '● ' if item == self.country_code() else '   '
            return short(mark + countries.item(item, self.lang)), ''
        if self.lst_mode == 'tz':
            mark = '● ' if item == self.settings.get('tz') else '   '
            return short(mark + item), ''
        if self.lst_mode == 'sensors':
            key, name, kind, temp = item
            mark = '● ' if key == self.settings.get('chamber_src', 'auto') else '   '
            info = ['%.1f °C' % temp] if isinstance(temp, (int, float)) else []
            if kind:
                info.append(self.msg(kind))
            elif key in ('auto', 'none'):
                info.append(self.msg('sens_%s_i' % key))
            return short(mark + name), '\r'.join(info)
        if self.lst_mode == 'history':
            status = item.get('status') or ''
            word = {'completed': 'pr_state_complete', 'cancelled': 'pr_state_cancelled',
                    'in_progress': 'pr_state_printing'}.get(status, 'pr_state_error')
            secs = item.get('print_duration') or item.get('total_duration') or 0
            when = item.get('end_time') or item.get('start_time')
            date = time.strftime('%d.%m. %H:%M', time.localtime(when)) if when else ''
            return (short(item['filename'].rsplit('/', 1)[-1]),
                    '%s · %s\r%s' % (self.msg(word), filebrowser.human_duration(secs), date))
        if self.lst_mode == 'macros':
            return short(item), ''

        return self.msg('pw_' + item), self.msg('pw_%s_i' % item)

    def render_list(self):
        p = self.panel
        p.set('list.t_ltitle.txt', self.msg('l_' + self.lst_mode))
        self.top_bar_again('list')
        pages = self.list_pages()
        self.lst_page = min(self.lst_page, pages - 1)
        start = self.lst_page * LIST_ROWS
        for r in range(LIST_ROWS):
            i = start + r
            if i < len(self.lst_items):
                name, info = self.list_row(self.lst_items[i])
            else:
                name, info = (self.lst_note if (r == 0 and not self.lst_items) else ''), ''
            p.set('list.b_row%d.txt' % (r + 1), name)
            p.set('list.t_inf%d.txt' % (r + 1), info)
        n = len(self.lst_items)
        foot = self.msg('l_page', self.lst_page + 1, pages, n) if n > LIST_ROWS else ''
        if self.lst_mode == 'updates' and self.lst_page == pages - 1:
            foot = self.update_pick_go()
        p.set('list.t_lpage.txt', foot)

    async def list_pick(self, item):
        if self.lst_mode == 'country':
            if item is None:                                    # the divider: on to the full list
                self.lst_page = 1
                self.render_list()
                return
            self.panel.goto('country')
            await self.set_country(countries.item(item, 'en'))
            return
        if self.lst_mode == 'tz':
            self.panel.goto('country')
            await self.set_timezone(item)
            self.render_country()
            return
        if self.lst_mode == 'sensors':
            self.settings.set('chamber_src', item[0])
            log.info('chamber temperature from %s', item[0])
            self.panel.goto('home')
            await self.subscribe()                              # subscribes the new source, sets self.chamber
            self.render_home()
            return
        if self.lst_mode == 'history':
            await self.history_open(item)
        elif self.lst_mode == 'macros':
            self.macro_ask(item)
        elif self.lst_mode == 'updates':                        # opened by ownsystem.system_update
            self.update_pick_tap(item)
        else:
            self.power_ask(item)
        if self.panel.current_page == 'confirm':
            self.confirm_back = 'list'

    async def history_open(self, job):
        path = job['filename']
        meta = None
        if job.get('exists', True):
            try:
                meta = await self.mr.call('server.files.metadata', {'filename': path}) or {}
            except Exception as e:
                log.info('history %s: %s', path, e)
        if meta is None:
            self.confirm(self.msg('l_missing_t'), self.msg('l_missing_b', short(path.rsplit('/', 1)[-1])),
                         yes=False, worm='think')
            return
        self.open_job(path, meta, back='list')

    def macro_ask(self, name):
        async def run():
            self.panel.goto('console')
            await self.console_send(name)

        warned = self.printing
        body = self.msg('l_mac_print', name) if warned else name

        def still():
            if self.printing and not warned:          # a print started meanwhile: once more, with the warning
                self.macro_ask(name)
                return False
            return True

        self.confirm(self.msg('l_mac_t'), body, action=run, worm='think', guard=still)

    def power_ask(self, key):
        if key == 'mcu':
            self.spawn(self.mcu_open())
            return
        if key in ('klipper', 'firmware'):
            self.ask_restart(firmware=key == 'firmware')
            return
        if not self.power_free():
            return
        method = 'machine.reboot' if key == 'reboot' else 'machine.shutdown'

        async def go():
            self.confirm(self.msg('pw_down_t'), self.msg('pw_%s_b' % key), buttons=False, worm=True)
            log.warning('power: %s', method)
            try:
                await self.mr.call(method)
            except Exception as e:                # the connection drops while Linux goes down
                log.info('%s: %s', method, e)

        self.confirm(self.msg('pw_' + key), self.msg('pw_%s_b' % key), action=go, worm='think',
                     guard=self.power_free)

    def power_free(self):
        """restart / shut down Linux: never with a print running or paused, nor while an MCU flash runs (2026-12-14:
        Linux going down killed the writer in the middle of a board) -- asked at the tap and at the Yes"""
        if self.printing:
            self.confirm(self.msg('f_busy_t'), self.msg('pw_busy_b'), yes=False)
            return False
        return not self.mcu_flash_refused()

    # ------------------------------------------------------------------ fans page
    def fan_objects(self):
        """(settable, automatic) Klipper fan objects, settable at most FAN_ROWS"""
        objs = list(self.objects)
        settable = [o for o in objs if o == 'fan' or o.startswith('fan_generic ')
                    or (o.startswith('output_pin ') and 'fan' in o.lower())]
        settable = sorted(settable, key=lambda o: (fan_rank(o), objs.index(o)))[:FAN_ROWS]
        auto = [o for o in objs if o.startswith(FAN_AUTO)]
        return settable, auto

    def part_fan(self):
        """the part cooling fan object ([fan], or the Arco's fan_generic cooling_fan), None without one"""
        settable, _ = self.fan_objects()
        return next((o for o in settable if fan_rank(o) == 0), 'fan' if 'fan' in self.state else None)

    def fan_label(self, obj):
        if obj == 'fan':
            return self.msg('fan_part')
        name = obj.split(' ', 1)[-1]
        if obj.startswith('heater_fan '):
            return self.msg('fan_hotend')
        for part, key in FAN_NAMES:
            if part in name.lower():
                return self.msg(key)
        return name.replace('_', ' ').capitalize()

    def fan_pct(self, obj):
        d = self.state.get(obj, {}) if obj else {}
        return round((d.get('speed', d.get('value')) or 0) * 100)       # output_pin: value 0..1

    def render_fans(self):
        p = self.panel
        settable, auto = self.fan_objects()
        for i in range(FAN_ROWS):
            obj = settable[i] if i < len(settable) else None
            p.set('fans.t_fn%d.txt' % (i + 1), self.fan_label(obj) if obj else '')
            p.set('fans.t_fv%d.txt' % (i + 1), '%d %%' % self.fan_pct(obj) if obj else '')
            for name in ('t_fn%d' % (i + 1), 't_fv%d' % (i + 1)):     # hidden before the cover is painted
                p.vis('fans', name, obj is not None)
        parts = ['%s %d %%' % (self.fan_label(o), self.fan_pct(o)) for o in auto]
        p.set('fans.t_fauto.txt', self.msg('fan_auto', ' · '.join(parts)) if parts else self.msg('fan_none'))

    def fans_cover(self):
        """rows without a fan: the card colour over their buttons (the shapes are part of the page picture)"""
        settable, _ = self.fan_objects()
        bg = self.colour('bg')
        return ['fill 72,%d,720,116,%d' % (52 + i * 124, bg) for i in range(len(settable), FAN_ROWS)]

    def fans_event(self, action, arg):
        if action == 'open':
            self.render_fans()
            cover = self.fans_cover()
            if cover:
                self.spawn(self.send_cmds(cover, 'fans'))
        elif action == 'set':
            args = arg.split()
            if len(args) == 2 and args[0].isdigit() and args[1].isdigit():
                self.fans_set(int(args[0]), int(args[1]))

    def fans_set(self, row, pct):
        settable, _ = self.fan_objects()
        if not 1 <= row <= len(settable):
            return
        obj, pct = settable[row - 1], max(0, min(100, pct))
        if obj == 'fan':
            script = 'M106 S%d' % int(pct * 255 / 100.0 + 0.5) if pct else 'M107'
        elif obj.startswith('output_pin '):
            self.spawn(self.fans_pin(obj.split(' ', 1)[1], pct))
            return
        else:
            script = 'SET_FAN_SPEED FAN=%s SPEED=%.2f' % (obj.split(' ', 1)[1], pct / 100.0)
        self.spawn(self.fans_gcode(script))

    async def fans_pin(self, name, pct):
        """SET_PIN takes the value in the pin's own scale (the Arco's fan_assist: 0..255): read it once"""
        scale = self.pin_scales.get(name) if hasattr(self, 'pin_scales') else None
        if scale is None:
            try:
                res = await self.mr.call('printer.objects.query', {'objects': {'configfile': ['settings']}})
                cfg = res.get('status', {}).get('configfile', {}).get('settings', {})
                scale = float(cfg.get('output_pin ' + name.lower(), {}).get('scale', 1.0))
            except Exception as e:
                log.info('scale of %s: %s', name, e)
                scale = 1.0
            self.pin_scales = dict(getattr(self, 'pin_scales', {}), **{name: scale})
        value = pct / 100.0 * scale
        await self.fans_gcode('SET_PIN PIN=%s VALUE=%s' % (name, ('%.2f' % value).rstrip('0').rstrip('.')))

    async def fans_gcode(self, script):
        try:
            await self.gcode(script, timeout=10)
        except Exception as e:
            log.warning('fans %r: %s', script, e)

    # ------------------------------------------------------------------ numbers by keyboard
    def num_event(self, page, what):
        if (page, what) in NUM_FIELDS:
            self.num_pending = (page, what, time.monotonic())

    def num_return(self, page):
        """the page came back (its @<page>:open): read the field the keyboard wrote into, if one was being edited"""
        pend, self.num_pending = self.num_pending, None
        if not pend or pend[0] != page or time.monotonic() - pend[2] > NUM_TIMEOUT:
            return
        field = NUM_FIELDS[pend[:2]]
        self.get('%s.%s.txt' % (page, field), lambda text: self.num_apply(page, pend[1], field, text))

    def num_apply(self, page, what, field, text):
        # what the panel shows now is the typed text: send our own text again on the next render
        self.panel.sent.pop((page, field, 'txt'), None)
        if page == 'system':                                   # the printer name (text, not a number)
            text = str(text).strip()
            if text and text != self.panel.desired.get(('system', 't_v5', 'txt'), '').strip('"'):
                self.spawn(self.set_printer_name(text))
            return
        if page == 'calib':
            # The Z offset takes no typed value any more (owner, 2026-11-23): 0.02 mm already shows in the first
            # layer, so it moves in 0.01 mm steps only. The field's touch is switched off on the page; should a
            # panel open the keyboard all the same, the typed text is dropped here and the real value is drawn again.
            shown = self.panel.desired.get((page, field, 'txt'), '')
            self.render_calib()
            if what == 'flow':                                 # the Z offset test's flow question (ownpages)
                self.zt_flow_typed(text, shown)
            return
        if page == 'fans':
            m = RE_NUMBER.search(str(text))
            if m:
                self.fans_set(int(what), int(m.group()))
            self.render_fans()
            return
        m = RE_NUMBER.search(str(text))
        if m:
            value = int(m.group())
            if page == 'temps' and what.startswith('p'):        # a preset in the edit mode (0.6.11)
                self.preset_typed(what[1:], value)
            elif page == 'temps':
                obj = self.HEATER[what]
                if value != round(self.state.get(obj, {}).get('target') or 0):
                    self.temps_event('set', '%s %d' % (what, value), typed=True)   # as typed, no preset mapping
            else:
                current = {'speed': (self.state.get('gcode_move', {}).get('speed_factor') or 1) * 100,
                           'flow': (self.state.get('gcode_move', {}).get('extrude_factor') or 1) * 100,
                           'fan': self.fan_pct(self.part_fan())}[what]
                if value != round(current):
                    self.tune_event(what, '=%d' % value)
        (self.render_temps if page == 'temps' else self.render_tune)()
