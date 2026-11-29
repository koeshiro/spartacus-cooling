"""The desktop window: a client of the daemon, built with GTK 4 and libadwaita.

The window never touches the screen itself; it shows what the daemon reports
and hands it orders. Network calls run in worker threads, widgets are updated
on the GTK thread through GLib.idle_add.
"""
import math
import os
import subprocess
import sys
import threading
import time

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gsk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Adw, Gdk, GLib, Gsk, Graphene, Gtk, Pango  # noqa: E402

from . import client, cooling, service, settings  # noqa: E402

LAUNCHER = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "spartacus")
POLL_SECONDS = 1
MODES = (("dashboard", "Монитор"), ("picture", "Картинка"), ("text", "Текст"), ("zen", "Страница устройства"))
FITS = ("contain", "cover", "stretch")
FIT_LABELS = ("Вписать", "Заполнить", "Растянуть")
TURN_LABELS = ("Нет", "90° по часовой", "180°", "270° по часовой")
CHANNELS = (("pump", "Помпа"), ("aio", "Вентиляторы AIO"), ("ext1", "EXT1"), ("ext2", "EXT2"))
CHANNEL_NAMES = tuple(name for name, _ in CHANNELS)
MODE_LABELS = ("Фиксированно", "По кривой")
COOLING_STATES = {
    "ok": "Хаб под управлением. Помпа не опускается ниже 40 %",
    "busy": "Хаб занят другой программой. Пока она работает, управлять отсюда нельзя",
    "no-hub": "Хаб не подключён: проверьте USB-кабель хаба",
    "error": "Не вышло обменяться с хабом; попытки продолжаются",
    "stopped": "Контроллер не запущен",
}

CSS = """
.preview { background: #000; border-radius: 12px; }
.editor { padding: 6px 10px; }
"""


def cooling_state(status, monitor):
    """What the cooling switch says about itself; `status` is what the daemon's controller reports."""
    if not status:
        return "Этому фоновому процессу нужна перезагрузка: в нём ещё нет управления охлаждением"
    if not status.get("enabled"):
        if monitor:
            return "Выключено: хабом управляет старый монитор охлаждения. Включение отключит его"
        return "Выключено: хаб сервис не трогает"
    text = COOLING_STATES.get(status.get("state"), "")
    detail = status.get("detail") if status.get("state") in ("no-hub", "error") else ""
    return text + (f" ({detail})" if detail else "")


def spin_row(title, subtitle, low, high, step, digits=0, suffix=""):
    row = Adw.SpinRow(title=title, subtitle=subtitle,
                      adjustment=Gtk.Adjustment(lower=low, upper=high, step_increment=step, page_increment=step, page_size=0))
    row.set_digits(digits)
    if suffix:
        row.add_suffix(Gtk.Label(label=suffix, margin_end=6))
    return row


def spin_button(low, high):
    """A narrow whole-number spin button, to sit in a row next to others."""
    return Gtk.SpinButton(adjustment=Gtk.Adjustment(lower=low, upper=high, step_increment=1, page_increment=10, page_size=0),
                          climb_rate=1.0, digits=0, snap_to_ticks=True, numeric=True, valign=Gtk.Align.CENTER,
                          width_chars=4, hexpand=False)


def combo_row(title, subtitle, labels):
    return Adw.ComboRow(title=title, subtitle=subtitle, model=Gtk.StringList.new(list(labels)))


def selected(combo):
    return combo.get_selected()


def select(combo, index):
    combo.set_selected(index)


class Link:
    """Calls the daemon from worker threads and delivers the outcome on the GTK thread."""

    def __init__(self):
        self.client = client.Client()

    def call(self, work, done=lambda result: None, failed=lambda message: None):
        def run():
            try:
                result = work(self.client)
            except (client.Error, OSError) as e:            # urllib errors are OSErrors
                GLib.idle_add(failed, str(e))
            else:
                GLib.idle_add(done, result)
        threading.Thread(target=run, daemon=True).start()


class Window(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="DeepCool SPARTACUS", default_width=540, default_height=760)
        self.link = Link()
        self.app = app
        self.shown_frame = -1        # frame number currently in the preview
        self.failures = 0            # polls in a row that could not reach the daemon
        self.busy = False            # a poll thread is running
        self.frozen = False          # set by ui_snapshot.py: keep the state while a shot is taken
        self.syncing = False        # widgets are being set from daemon state, not by the user
        self.child = None            # a daemon this window started itself
        self.cooling = None          # the cooling settings window, once it was opened
        self._build()
        GLib.timeout_add_seconds(POLL_SECONDS, self._poll)
        self._refresh_settings()

    # -- construction ---------------------------------------------------------
    def _build(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        self.title = Adw.WindowTitle(title="DeepCool SPARTACUS", subtitle="Экран SPARTACUS")
        header = Adw.HeaderBar(title_widget=self.title)
        self.banner = Adw.Banner(button_label=None)
        self.banner.connect("button-clicked", self._start_daemon)

        # preview next to the mode buttons
        self.picture = Gtk.Picture(content_fit=Gtk.ContentFit.CONTAIN, can_shrink=True, hexpand=True, vexpand=True)
        self.note = Gtk.Label(label="Рисует\nсамо\nустройство", wrap=True, justify=Gtk.Justification.CENTER,
                              valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, css_classes=["dim-label"])
        overlay = Gtk.Overlay(child=self.picture, css_classes=["preview"])
        overlay.add_overlay(self.note)
        overlay.set_size_request(220, 220)
        preview = Gtk.AspectFrame(ratio=1.0, obey_child=False, child=overlay, valign=Gtk.Align.CENTER)

        self.mode_buttons = {}
        modes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0, css_classes=["linked"], valign=Gtk.Align.CENTER,
                        hexpand=True)
        first = None
        for mode, label in MODES:
            button = Gtk.ToggleButton(label=label)
            button.set_hexpand(True)
            if first is None:
                first = button
            else:
                button.set_group(first)
            button.connect("toggled", self._mode_toggled, mode)
            modes.append(button)
            self.mode_buttons[mode] = button
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        top.append(preview)
        top.append(modes)

        # what each mode needs
        self.interval = spin_row("Обновление", "Как часто перерисовывается монитор", 0.2, 60, 0.5, digits=1, suffix="с")
        self.interval.connect("notify::value", self._changed(lambda: {"interval": self.interval.get_value()}))
        self.quality = spin_row("Качество", "JPEG: выше — красивее, но больше данных", 30, 100, 1, suffix="%")
        self.quality.connect("notify::value", self._changed(lambda: {"quality": int(self.quality.get_value())}))
        self.gpu = combo_row("Видеокарта", "Какую карту показывать: авто — самая загруженная", ["Автоматически"])
        self.gpu.connect("notify::selected", self._gpu_selected)
        self.gpu_choices = [("auto", "Автоматически")]    # (value in the settings, label); kept in sync with the row
        self.gpu_value = "auto"
        monitor = Adw.PreferencesGroup(title="Монитор")
        monitor.add(self.interval)
        monitor.add(self.quality)
        monitor.add(self.gpu)

        self.picture_row = Adw.ActionRow(title="Файл", subtitle="Не выбран")
        choose = Gtk.Button(label="Выбрать…", valign=Gtk.Align.CENTER)
        choose.connect("clicked", self._choose_picture)
        self.picture_row.add_suffix(choose)
        self.fit = combo_row("Как вписать в экран", None, FIT_LABELS)
        self.fit.connect("notify::selected", self._changed(lambda: {"fit": FITS[selected(self.fit)]}))
        picture = Adw.PreferencesGroup(title="Картинка")
        picture.add(self.picture_row)
        picture.add(self.fit)

        self.text_title = Adw.EntryRow(title="Заголовок")
        self.text_size = spin_row("Размер шрифта", None, 12, 80, 1, suffix="пт")
        self.text_size.set_valign(Gtk.Align.CENTER)
        show_text = Gtk.Button(label="Показать", css_classes=["suggested-action"], valign=Gtk.Align.CENTER)
        show_text.connect("clicked", self._show_text)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        buttons.append(self.text_size)
        buttons.append(show_text)
        self.lines = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8, left_margin=10,
                                  right_margin=10, accepts_tab=False)
        editor = Gtk.ScrolledWindow(child=self.lines, height_request=130, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                    css_classes=["card", "editor"])
        text_group = Adw.PreferencesGroup(title="Текст")
        text_group.add(self.text_title)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        text.append(text_group)
        text.append(editor)
        text.append(buttons)

        self.sensors = Adw.SwitchRow(title="Передавать показания системы",
                                     subtitle="Температуру, загрузку и память; остальное рисует само устройство")
        self.sensors.connect("notify::active", lambda row, _p: self._set_mode("sensors" if row.get_active() else "zen"))
        device = Adw.PreferencesGroup(title="Страница устройства")
        device.add(self.sensors)

        self.panes = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, vhomogeneous=False)
        for mode, pane in (("dashboard", monitor), ("picture", picture), ("text", text), ("zen", device)):
            self.panes.add_named(pane, mode)

        self.rotate = combo_row("Поворот", "По часовой стрелке — если панель смонтирована набок", TURN_LABELS)
        self.rotate.connect("notify::selected", self._changed(lambda: {"rotate": settings.TURNS[selected(self.rotate)]}))
        self.autostart = Adw.SwitchRow(title="Запускать при входе в систему", subtitle="Служба spartacus-dashboard")
        self.autostart.connect("notify::active", lambda row, _p: self.link.call(
            lambda c: c.autostart(row.get_active()), self._accepted, self._show_error))
        self.service_row = Adw.ActionRow(title="Фоновый процесс", subtitle="Держит экран и принимает команды этого окна")
        restart = Gtk.Button(label="Перезапустить", valign=Gtk.Align.CENTER)
        restart.connect("clicked", lambda _b: self.link.call(client.Client.restart, lambda _r: None, self._show_error))
        self.service_row.add_suffix(restart)

        # the cooler: what the hub reports, and whether this daemon drives it
        self.cooling_switch = Adw.SwitchRow(title="Управлять охлаждением")
        self.cooling_switch.connect("notify::active", lambda row, _p: self._set_cooling({"enabled": row.get_active()}))
        self.cooling_alert = Adw.ActionRow(css_classes=["error"])
        self.cpu_row = Adw.ActionRow(title="Процессор")
        self.pump_row = Adw.ActionRow(title="Помпа")
        self.headers_row = Adw.ActionRow(title="Разъёмы хаба", subtitle="AIO, EXT1, EXT2")
        self.cooling_row = Adw.ActionRow(title="Кривые, пресеты и пороги",
                                         subtitle="Мощность каналов, кривые по температуре, оповещения")
        edit = Gtk.Button(label="Настроить…", valign=Gtk.Align.CENTER)
        edit.connect("clicked", self._open_cooling)
        self.cooling_row.add_suffix(edit)
        cooler = Adw.PreferencesGroup(title="Охлаждение")
        for row in (self.cooling_switch, self.cooling_alert, self.cpu_row, self.pump_row, self.headers_row, self.cooling_row):
            cooler.add(row)
        common = Adw.PreferencesGroup(title="Настройки")
        common.add(self.rotate)
        common.add(self.autostart)
        common.add(self.service_row)

        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
        column.append(top)
        column.append(self.panes)
        column.append(cooler)
        column.append(common)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True,
                                    child=Adw.Clamp(child=column, margin_top=18, margin_bottom=24,
                                                    margin_start=18, margin_end=18))
        toolbar = Adw.ToolbarView(content=scroll)
        toolbar.add_top_bar(header)
        toolbar.add_top_bar(self.banner)   # a revealed banner slides in above the content
        self.set_content(toolbar)

    # -- the daemon's state -> widgets ----------------------------------------
    def _poll(self, force=False):
        """Once a second: where do things stand, and is there a new frame to show."""
        if not self.busy and (force or not self.frozen):
            self.busy = True

            def fetch(c):
                status = c.status()
                frame = c.frame() if status["frame"] and status["frames"] != self.shown_frame else None
                return status, frame
            self.link.call(fetch, self._apply, self._unreachable)
        return GLib.SOURCE_CONTINUE

    def _unreachable(self, message):
        self.busy = False
        self.failures += 1
        self.title.set_subtitle("Фоновый процесс не запущен")
        if self.failures >= 2:                       # a restart takes a moment; do not flash
            self.banner.set_title("Фоновый процесс не отвечает. Экран продолжает показывать последнее, "
                                  "но команды отсюда не доходят.")
            self.banner.set_button_label("Запустить")
            self.banner.set_revealed(True)

    def _apply(self, result):
        self.busy = False
        status, frame = result
        self.failures = 0
        connected = status["connected"]
        self.title.set_subtitle("Экран подключён · " + status["serial"] if connected else "Экран не подключён")
        self._sync_mode(status["mode"])
        installed = status["service"]["installed"]
        self.autostart.set_visible(installed)
        self.service_row.set_visible(installed)
        self._set(self.autostart, status["service"]["enabled"])
        if status["error"]:
            self.banner.set_title(status["error"])
            self.banner.set_button_label(None)
            self.banner.set_revealed(True)
        else:
            self.banner.set_button_label(None)
            self.banner.set_revealed(False)
        if frame is not None:
            self.shown_frame = status["frames"]
            self.picture.set_paintable(Gdk.Texture.new_from_bytes(GLib.Bytes.new(frame)))
        self.picture.set_visible(status["frame"])
        self.note.set_visible(not status["frame"])
        self._apply_gpu_cards(status.get("gpu_cards"))
        self._apply_cooling(status.get("cooling"), status["service"].get("monitor"))

    def _apply_gpu_cards(self, cards):
        """The card list for the picker: PCI addresses and what each card is doing right now,
        so the two cards can be told apart (one is the processor's, one is discrete)."""
        found = [("auto", "Автоматически")] + [(card["pci"], self._gpu_label(card)) for card in cards or []]
        if [value for value, _ in found] == [value for value, _ in self.gpu_choices]:
            return                                  # nothing new: do not reset the row while it is open
        self.gpu_choices = found
        model = Gtk.StringList.new([label for _, label in found])
        self.syncing = True
        try:
            self.gpu.set_model(model)
            select(self.gpu, next((i for i, (value, _label) in enumerate(found) if value == self.gpu_value), 0))
        finally:
            self.syncing = False

    @staticmethod
    def _gpu_label(card):
        done = card.get("name") or card["pci"]          # a readable name, or the address as a fallback
        if card.get("busy") is not None:
            done += f" · {card['busy']} %"
        if card.get("temp") is not None:
            done += f" · {card['temp']:.0f} °C"
        return done

    def _gpu_selected(self, _row, _param):
        if not self.syncing and selected(self.gpu) < len(self.gpu_choices):
            value = self.gpu_choices[selected(self.gpu)][0]
            if value != self.gpu_value:
                self.link.call(lambda c, value=value: c.set_settings(gpu_card=value),
                               lambda _r: None, self._show_error)

    def _apply_cooling(self, status, monitor):
        """The cooler's readings. Straight from the hub while it is under control; while the old
        cooling monitor is the one on the hub, what that one wrote, marked as such."""
        self._set(self.cooling_switch, bool(status and status.get("enabled")))
        self.cooling_switch.set_subtitle(cooling_state(status, monitor))
        if not status:
            return
        live = status.get("state") == "ok"
        readings = {key: status[key] for key in ("pump", "aio", "ext1", "ext2") if status.get(key) is not None}
        if not live and status.get("monitor"):
            readings.update(status["monitor"])
        temperature = status.get("tctl")
        self.cpu_row.set_subtitle(f"{temperature:.0f} °C" if temperature is not None else "Температура не читается")
        if live:
            self.pump_row.set_subtitle(f"{status['pump']} об/мин · {status['duties']['pump']} %")
        elif "pump" in readings:
            self.pump_row.set_subtitle(f"{readings['pump']} об/мин · по данным старого монитора")
        else:
            self.pump_row.set_subtitle("—")
        if live or all(name in readings for name, _ in CHANNELS[1:]):
            self.headers_row.set_subtitle(" · ".join(f"{label} {readings[name]}" for name, label in CHANNELS[1:]) + " об/мин")
        else:
            self.headers_row.set_subtitle("AIO, EXT1, EXT2")
        alert = status.get("alert") or ""
        self.cooling_alert.set_title(alert)
        self.cooling_alert.set_visible(bool(alert))

    def _set_cooling(self, changes):
        self.link.call(lambda c: c.set_cooling(**changes), lambda _report: None, self._show_error)

    def _open_cooling(self, _button):
        if self.cooling is None or self.cooling.closed:
            self.cooling = CoolingWindow(self)
        self.cooling.present()

    def _refresh_settings(self):
        # an unreachable daemon is reported by the regular poll, with a way to start it
        self.link.call(client.Client.settings, self._apply_settings, lambda _message: None)

    def _apply_settings(self, s):
        self.syncing = True
        try:
            self.interval.set_value(s["interval"])
            self.quality.set_value(s["quality"])
            select(self.fit, FITS.index(s["fit"]))
            select(self.rotate, settings.TURNS.index(s["rotate"]))
            self.gpu_value = s["gpu_card"]
            select(self.gpu, next((i for i, (value, _label) in enumerate(self.gpu_choices)
                                   if value == self.gpu_value), 0))
            self.text_size.set_value(s["text"]["size"])
            self.picture_row.set_subtitle(os.path.basename(s["picture"]) or "Не выбран")
            self.picture_row.set_tooltip_text(s["picture"] or None)
            if not self.text_title.has_focus():
                self.text_title.set_text(s["text"]["title"])
            if not self.lines.has_focus():
                self.lines.get_buffer().set_text("\n".join(s["text"]["lines"]))
        finally:
            self.syncing = False

    def _sync_mode(self, mode):
        self.syncing = True
        try:
            pane = "zen" if mode == "sensors" else mode
            self.mode_buttons[pane].set_active(True)
            self.panes.set_visible_child_name(pane)
            self.sensors.set_active(mode == "sensors")
        finally:
            self.syncing = False

    def _set(self, switch_row, active):
        self.syncing = True
        try:
            switch_row.set_active(active)
        finally:
            self.syncing = False

    # -- the user's wishes -> daemon -------------------------------------------
    def _mode_toggled(self, button, mode):
        if button.get_active() and not self.syncing:
            self._set_mode(mode)

    def _set_mode(self, mode):
        if not self.syncing:
            self.link.call(lambda c: c.set_mode(mode), self._accepted, self._show_error)

    def _changed(self, change):
        """Handler for a settings row: sends what changed, but only when the user changed it."""
        def changed(row, _param):
            if not self.syncing:
                self.link.call(lambda c: c.set_settings(**change()), self._accepted, self._show_error)
        return changed

    def _accepted(self, _result):
        """The daemon took an order: look again shortly, once the new frame is out."""
        self.failures = 0
        self._refresh_settings()
        GLib.timeout_add(400, self._poll_once)

    def _poll_once(self):
        self._poll(force=True)
        return GLib.SOURCE_REMOVE

    def _show_error(self, message):
        self.banner.set_title(message)
        self.banner.set_button_label(None)
        self.banner.set_revealed(True)

    def _choose_picture(self, _button):
        dialog = Gtk.FileDialog(title="Выбрать картинку")
        dialog.open(self, None, self._picture_chosen, None)

    def _picture_chosen(self, dialog, result, _data):
        try:
            path = dialog.open_finish(result).get_path()
        except GLib.Error:                           # the dialog was cancelled
            return
        fit = FITS[selected(self.fit)]
        self.link.call(lambda c: c.picture(path, fit), self._accepted, self._show_error)

    def _show_text(self, _button):
        buffer = self.lines.get_buffer()
        text = buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)
        self.link.call(lambda c: c.text(self.text_title.get_text(), text.splitlines(),
                                        int(self.text_size.get_value())), self._accepted, self._show_error)

    def _start_daemon(self, _banner):
        """Starts the daemon from its service, or by itself when the service is not installed."""
        if self.child and self.child.poll() is None:
            return
        if service.installed():
            self.link.call(lambda c: service.start(), lambda _r: None, self._show_error)
        else:
            self.child = subprocess.Popen([sys.executable, LAUNCHER, "serve"], stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                          start_new_session=True)

    def _stop_own_daemon(self):
        if self.child and self.child.poll() is None:
            self.child.terminate()


class CurveView(Gtk.Widget):
    """The curve of one channel, drawn with GTK's own drawing calls (no Cairo bindings needed):
    temperature across, duty upwards, and a line where the CPU is now."""

    def __init__(self):
        super().__init__(height_request=190, hexpand=True)
        self.curve, self.temperature, self.floor = [], None, 0

    def show(self, curve, temperature, floor):
        self.curve, self.temperature, self.floor = curve, temperature, floor
        self.queue_draw()

    def _point(self, temperature, duty, box):
        left, top, right, bottom = box
        return Graphene.Point().init(left + (right - left) * temperature / 100, bottom - (bottom - top) * duty / 100)

    def _color(self, name):
        found, color = self.get_style_context().lookup_color(name)
        return color if found else Gdk.RGBA(red=0.5, green=0.5, blue=0.5, alpha=1)

    def _text(self, snapshot, text, x, y, color, align=0.0, middle=False):
        layout = self.create_pango_layout(text)
        description = self.get_pango_context().get_font_description()
        description.set_size(10 * Pango.SCALE)
        layout.set_font_description(description)
        width, height = layout.get_pixel_size()
        snapshot.save()
        snapshot.translate(Graphene.Point().init(x - width * align, y - (height / 2 if middle else 0)))
        snapshot.append_layout(layout, color)
        snapshot.restore()

    def _line(self, snapshot, points, color, width, dash=()):
        builder = Gsk.PathBuilder.new()
        builder.move_to(points[0].x, points[0].y)
        for point in points[1:]:
            builder.line_to(point.x, point.y)
        stroke = Gsk.Stroke.new(width)
        if dash:
            stroke.set_dash(list(dash))
        snapshot.append_stroke(builder.to_path(), stroke, color)

    def do_snapshot(self, snapshot):
        if not self.curve:
            return
        left, top, right, bottom = 40, 16, self.get_width() - 18, self.get_height() - 30
        box = (left, top, right, bottom)
        ink = self.get_color()
        faint = Gdk.RGBA(red=ink.red, green=ink.green, blue=ink.blue, alpha=ink.alpha * 0.25)
        strong = Gdk.RGBA(red=ink.red, green=ink.green, blue=ink.blue, alpha=ink.alpha * 0.85)
        accent, hot, warning = self._color("accent_color"), self._color("error_color"), self._color("warning_color")
        corner = Graphene.Point
        for value in range(0, 101, 20):                             # a grid every 20 °C and 20 %
            x = self._point(value, 0, box).x
            y = self._point(0, value, box).y
            self._line(snapshot, [corner().init(x, top), corner().init(x, bottom)], faint, 1)
            self._line(snapshot, [corner().init(left, y), corner().init(right, y)], faint, 1)
            self._text(snapshot, str(value), x, bottom + 6, strong, align=0.5)
            self._text(snapshot, str(value), left - 6, y, strong, align=1, middle=True)
        self._text(snapshot, "°C", right, bottom + 6, strong, align=1)
        self._text(snapshot, "%", left - 6, top, strong, align=1)
        if self.floor:                                              # the pump is never driven below this
            y = self._point(0, self.floor, box).y
            self._line(snapshot, [corner().init(left, y), corner().init(right, y)], warning, 1, (4.0, 4.0))
            self._text(snapshot, f"минимум {self.floor} %", right - 4, y - 18, warning, align=1)
        points = [self._point(temperature, duty, box) for temperature, duty in self.curve]
        self._line(snapshot, points, accent, 2.5)
        for point in points:
            builder = Gsk.PathBuilder.new()
            builder.add_circle(point, 4)
            snapshot.append_fill(builder.to_path(), Gsk.FillRule.WINDING, accent)
        if self.temperature is not None:                            # where the CPU is on this curve
            x = self._point(self.temperature, 0, box).x
            self._line(snapshot, [corner().init(x, top), corner().init(x, bottom)], hot, 2)


class CoolingWindow(Adw.Window):
    """Cooling settings: presets, every channel of the hub with its curve, and the alert thresholds.
    Like the main window it only talks to the daemon and shows what the daemon reports."""

    def __init__(self, parent):
        super().__init__(transient_for=parent, title="Охлаждение", default_width=640, default_height=820)
        self.link = parent.link
        self.report = None                     # the last answer of /api/cooling
        self.channel = "pump"
        self.syncing = False                   # widgets are being set from daemon state, not by the user
        self.closed = False
        self.error_until = 0.0
        self.key = None                        # (mode, number of points) of the channel rows on show
        self.rows, self.points = [], []        # rows below the channel selector; their spin buttons
        self._build()
        self.connect("close-request", self._on_close)
        self._fetch()                                         # at once: the window must not open empty
        GLib.timeout_add_seconds(POLL_SECONDS, self._poll)

    def _build(self):
        self.title = Adw.WindowTitle(title="Охлаждение", subtitle="Хаб SPARTACUS")
        header = Adw.HeaderBar(title_widget=self.title)
        self.banner = Adw.Banner(button_label=None)          # what the daemon refused, until it is over
        self.readings = Gtk.Label(wrap=True, xalign=0, margin_top=4)
        self.alert = Adw.ActionRow(css_classes=["error"])

        self.preset_buttons = {}
        presets = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0, css_classes=["linked"], margin_top=12)
        first = None
        for name, label in cooling.PRESETS.items():
            button = Gtk.ToggleButton(label=label)
            button.set_hexpand(True)
            if first is None:
                first = button
            else:
                button.set_group(first)
            button.connect("toggled", self._preset_toggled, name)
            presets.append(button)
            self.preset_buttons[name] = button
        presets_group = Adw.PreferencesGroup(title="Сразу для всех каналов")
        presets_group.add(presets)

        self.channel_row = combo_row("Канал", None, [label for _, label in CHANNELS])
        self.channel_row.connect("notify::selected", self._channel_selected)
        self.group = Adw.PreferencesGroup(title="Каналы хаба")
        self.group.add(self.channel_row)

        self.thresholds = {
            "warn_temp": spin_row("Предупреждение", "Уведомление, когда процессор нагрелся до", 50, 100, 1, suffix="°C"),
            "emergency_temp": spin_row("Тревога", "Выше этой температуры все каналы получают 100 %", 60, 100, 1, suffix="°C"),
            "pump_min_rpm": spin_row("Помпа почти остановилась", "Уведомление, когда обороты помпы ниже", 0, 5000, 50,
                                     suffix="об/мин"),
        }
        alerts = Adw.PreferencesGroup(title="Оповещения")
        for key, row in self.thresholds.items():
            row.connect("notify::value", self._threshold_changed(key))
            alerts.add(row)

        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        column.append(self.readings)
        column.append(self.alert)
        column.append(presets_group)
        column.append(self.group)
        column.append(alerts)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True,
                                    child=Adw.Clamp(child=column, margin_top=18, margin_bottom=24,
                                                    margin_start=18, margin_end=18))
        toolbar = Adw.ToolbarView(content=scroll)
        toolbar.add_top_bar(header)
        toolbar.add_top_bar(self.banner)
        self.set_content(toolbar)

    # -- the rows of one channel ------------------------------------------------
    def _rebuild(self, mode, count):
        """The rows below the channel selector: the mode, then either one duty or the points of the curve."""
        for row in self.rows:
            self.group.remove(row)
        self.rows, self.points = [], []
        self.mode_row = combo_row("Режим", "Постоянная мощность — или кривая по температуре процессора", MODE_LABELS)
        self.mode_row.connect("notify::selected", self._mode_selected)
        self.group.add(self.mode_row)
        self.rows.append(self.mode_row)
        if mode == "fixed":
            floor = cooling.hub.PUMP_MIN if self.channel == "pump" else 0
            self.duty = spin_row("Мощность", "Доля питания канала", floor, 100, 1, suffix="%")
            self.duty.connect("notify::value", self._duty_changed)
            self.group.add(self.duty)
            self.rows.append(self.duty)
            return
        for index in range(count):
            row = self._point_row(index)
            self.group.add(row)
            self.rows.append(row)
        self.add_point = Adw.ButtonRow(title="Добавить точку", start_icon_name="list-add-symbolic")
        self.add_point.connect("activated", self._point_added)
        self.group.add(self.add_point)
        self.rows.append(self.add_point)
        self.drawing = CurveView()
        self.group.add(self.drawing)
        self.rows.append(self.drawing)

    def _point_row(self, index):
        floor = cooling.hub.PUMP_MIN if self.channel == "pump" else 0
        temperature, duty = spin_button(0, 100), spin_button(floor, 100)
        remove = Gtk.Button(icon_name="list-remove-symbolic", valign=Gtk.Align.CENTER, css_classes=["flat"],
                            tooltip_text="Убрать точку")
        remove.connect("clicked", self._point_removed, index)
        row = Adw.ActionRow(title=f"Точка {index + 1}", activatable=False)
        for widget in (temperature, Gtk.Label(label="°C  →  ", margin_end=8), duty, Gtk.Label(label="%", margin_end=6), remove):
            row.add_suffix(widget)
        temperature.connect("value-changed", self._point_changed)
        duty.connect("value-changed", self._point_changed)
        self.points.append((temperature, duty, remove))
        return row

    def _bound(self, curve):
        """Moves the point spin buttons to `curve`, each temperature held between its neighbours:
        the curve keeps increasing, whatever the user does to a single point."""
        self.syncing = True
        try:
            for index, ((temperature, duty, remove), (value, percent)) in enumerate(zip(self.points, curve)):
                last = len(curve) - 1
                temperature.get_adjustment().set_lower(curve[index - 1][0] + 1 if index else 0)
                temperature.get_adjustment().set_upper(curve[index + 1][0] - 1 if index < last else 100)
                temperature.set_value(value)
                duty.set_value(percent)
                remove.set_sensitive(len(curve) > 2)
        finally:
            self.syncing = False

    # -- the daemon's state -> widgets ----------------------------------------
    def _poll(self):
        if self.closed:
            return GLib.SOURCE_REMOVE
        self._fetch()
        return GLib.SOURCE_CONTINUE

    def _fetch(self):
        self.link.call(client.Client.cooling, self._apply, lambda _message: None)

    def _apply(self, report):
        self.report = report
        status, config = report["status"], report["settings"]
        channel = config["channels"][self.channel]
        mode = channel["mode"]
        key = (mode, len(channel["curve"]) if mode == "curve" else 0)
        self.syncing = True
        try:
            for name, button in self.preset_buttons.items():
                button.set_active(cooling.preset(name) == config["channels"])
            select(self.channel_row, CHANNEL_NAMES.index(self.channel))
            if key != self.key:
                self.key = key
                self._rebuild(mode, key[1])
            select(self.mode_row, 1 if mode == "curve" else 0)
            if mode == "fixed":
                self.duty.set_value(channel["duty"])
            else:
                self._bound(channel["curve"])
            for name, row in self.thresholds.items():
                row.set_value(config[name])
        finally:
            self.syncing = False
        if time.monotonic() >= self.error_until:
            self.banner.set_revealed(False)
        self._refresh_readings()

    def _refresh_readings(self):
        status = self.report["status"]
        self.title.set_subtitle(cooling_state(status, False))
        live = status.get("state") == "ok"
        parts = []
        temperature = status.get("tctl")
        if temperature is not None:
            parts.append(f"Процессор {temperature:.0f} °C")
        if live:
            parts.append(f"помпа {status['pump']} об/мин · {status['duties']['pump']} %")
            parts.append(" · ".join(f"{label} {status[name]}" for name, label in CHANNELS[1:]))
        self.readings.set_text(" · ".join(parts) or "Показаний пока нет")
        self.alert.set_title(status.get("alert") or "")
        self.alert.set_visible(bool(status.get("alert")))
        if self.key and self.key[0] == "curve":
            floor = cooling.hub.PUMP_MIN if self.channel == "pump" else 0
            self.drawing.show(self.report["settings"]["channels"][self.channel]["curve"], status.get("tctl"), floor)

    # -- the user's wishes -> daemon -------------------------------------------
    def _send(self, changes):
        self.link.call(lambda c: c.set_cooling(**changes), self._apply, self._show_error)

    def _show_error(self, message):
        self.error_until = time.monotonic() + 6            # the poll must not wipe it out at once
        self.banner.set_title(str(message))
        self.banner.set_revealed(True)

    def _preset_toggled(self, button, name):
        if button.get_active() and not self.syncing:
            self._send({"preset": name})

    def _channel_selected(self, _row, _param):
        if not self.syncing:
            self.channel = CHANNEL_NAMES[selected(self.channel_row)]
            if self.report:
                self._apply(self.report)                         # the rows of the channel that was picked

    def _mode_selected(self, _row, _param):
        if not self.syncing:
            self._send({"channels": {self.channel: {"mode": ("fixed", "curve")[selected(self.mode_row)]}}})

    def _duty_changed(self, _row, _param):
        if not self.syncing:
            self._send({"channels": {self.channel: {"mode": "fixed", "duty": int(self.duty.get_value())}}})

    def _point_changed(self, _spin):
        if self.syncing:
            return
        curve = [[int(t.get_value()), int(d.get_value())] for t, d, _ in self.points]
        self._bound(curve)
        self._send({"channels": {self.channel: {"curve": curve}}})

    def _point_added(self, _row):
        curve = [list(point) for point in self.report["settings"]["channels"][self.channel]["curve"]]
        gaps = [i for i in range(len(curve) - 1) if curve[i + 1][0] - curve[i][0] >= 2]
        if not gaps or len(curve) >= 12:
            self._show_error("Нет места для ещё одной точки: сузьте диапазон температур соседних")
            return
        widest = max(gaps, key=lambda i: curve[i + 1][0] - curve[i][0])
        (t0, d0), (t1, d1) = curve[widest], curve[widest + 1]
        curve.insert(widest + 1, [(t0 + t1) // 2, (d0 + d1) // 2])
        self._send({"channels": {self.channel: {"curve": curve}}})

    def _point_removed(self, _button, index):
        curve = [point for i, point in enumerate(self.report["settings"]["channels"][self.channel]["curve"]) if i != index]
        self._send({"channels": {self.channel: {"curve": curve}}})

    def _threshold_changed(self, key):
        def changed(_row, _param):
            if not self.syncing:
                self._send({key: int(self.thresholds[key].get_value())})
        return changed

    def _on_close(self, _window):
        self.closed = True
        return False


def main(argv=None):
    app = Adw.Application(application_id=settings.APP_ID)
    windows = []                                  # keep a Python reference to the window while it lives

    def activate(_app):
        window = Window(app)
        windows.append(window)
        window.present()

    app.connect("activate", activate)
    app.connect("shutdown", lambda _app: [window._stop_own_daemon() for window in windows])
    return app.run([sys.argv[0]] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
