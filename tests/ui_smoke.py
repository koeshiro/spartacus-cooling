"""Drive the real window against the running daemon, without clicking.

Needs a graphical session and the daemon (`systemctl --user start spartacus-dashboard`).
It changes what the screen shows for a few seconds and restores the monitor. It adds and
removes a point of a fan curve, which never reaches the hub while cooling is switched off.

    python3 tests/ui_smoke.py [--keep]
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import gi  # noqa: E402
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib  # noqa: E402

from spartacus_screen import client, settings, ui  # noqa: E402

FAILED = []


def check(name, got, want):
    if got != want:
        FAILED.append(name)
    print(f"{'FAIL' if got != want else 'ok  '} {name}: {got!r}" + ("" if got == want else f" (want {want!r})"))


class Script:
    """Runs `steps` one after another, each after `pause` seconds on the GTK thread."""

    def __init__(self, app, window, steps, pause=1.6):
        self.app, self.window, self.steps, self.pause = app, window, list(steps), pause
        self.client = client.Client()

    def start(self):
        GLib.timeout_add_seconds(2, self._next)
        return GLib.SOURCE_REMOVE

    def _next(self):
        if not self.steps:
            self.app.quit()
            return GLib.SOURCE_REMOVE
        step = self.steps.pop(0)
        try:
            step(self.window, self.client)
        except Exception as e:                    # noqa: BLE001 - report and go on to the next step
            FAILED.append(f"exception in {step.__name__}: {e!r}")
            print(f"FAIL exception in {step.__name__}: {e!r}")
        GLib.timeout_add_seconds(int(self.pause), self._next)
        return GLib.SOURCE_REMOVE


def main():
    keep = "--keep" in sys.argv
    before = settings.load()
    before_cooling = client.Client().cooling()["settings"]
    app = Adw.Application(application_id=settings.APP_ID + ".Smoke")
    holder = {}

    def built(w):
        check("window: daemon reached", w.title.get_subtitle().startswith("Экран подключён"), True)
        check("window: preview shows a frame", type(w.picture.get_paintable()).__name__, "MemoryTexture")
        check("window: pane follows the mode", w.panes.get_visible_child_name(), "dashboard")

    def text(w, c):
        w.text_title.set_text("Проверка окна")
        w.lines.get_buffer().set_text("Строка из окна\nВторая строка")
        w.text_size.set_value(44)
        w._show_text(None)

    def after_text(w, c):
        check("text: mode", c.status()["mode"], "text")
        check("text: saved", c.settings()["text"]["title"], "Проверка окна")
        check("text: pane switched", w.panes.get_visible_child_name(), "text")

    def turn(w, c):
        ui.select(w.rotate, 3)                     # 270: the "notify::selected" handler sends it

    def after_turn(w, c):
        check("turn: applied live", c.settings()["rotate"], 270)

    def page(w, c):
        w.sensors.set_active(True)                 # the device's page fed with sensors

    def after_page(w, c):
        s = c.status()
        check("page: mode", s["mode"], "sensors")
        check("page: no frame of ours in the preview", w.picture.get_visible(), False)

    def monitor(w, c):
        w.mode_buttons["dashboard"].set_active(True)

    def after_monitor(w, c):
        s = c.status()
        check("monitor: back", s["mode"], "dashboard")
        check("monitor: preview again", w.picture.get_visible(), True)
        check("monitor: no error", s["error"], "")

    def cooling_open(w, c):
        w._open_cooling(None)                      # the settings window over the main one

    def after_cooling_open(w, c):
        report = c.cooling()
        check("cooling window: switch follows the daemon", w.cooling_switch.get_active(), report["settings"]["enabled"])
        check("cooling window: CPU temperature shown", w.cpu_row.get_subtitle().endswith("°C"), True)
        pump = report["settings"]["channels"]["pump"]
        check("cooling window: the pump is on show first", (w.cooling.channel, ui.selected(w.cooling.mode_row)), ("pump", 1 if pump["mode"] == "curve" else 0))

    def cooling_channel(w, c):
        ui.select(w.cooling.channel_row, 1)        # the AIO channel: a curve with its points
        holder["curve"] = c.cooling()["settings"]["channels"]["aio"]["curve"]

    def after_cooling_channel(w, c):
        check("cooling window: the points of the curve are on show",
              [[int(t.get_value()), int(d.get_value())] for t, d, _ in w.cooling.points], holder["curve"])
        w.cooling._point_added(None)

    def after_point_added(w, c):
        curve = c.cooling()["settings"]["channels"]["aio"]["curve"]
        check("cooling window: a point reached the daemon", len(curve), len(holder["curve"]) + 1)
        check("cooling window: its row came up", len(w.cooling.points), len(curve))
        w.cooling._point_removed(None, 1)          # the new point sits in the widest gap: first

    def after_point_removed(w, c):
        check("cooling window: the point is gone again", c.cooling()["settings"]["channels"]["aio"]["curve"], holder["curve"])
        check("cooling window: no complaint", w.cooling.banner.get_revealed(), False)
        w.cooling.close()

    def activate(_app):
        w = ui.Window(app)
        holder["w"] = w
        if keep:
            w.present()
            return
        GLib.timeout_add_seconds(2, lambda: (built(w), Script(app, w, [text, after_text, turn, after_turn, page, after_page,
                                                                      monitor, after_monitor, cooling_open, after_cooling_open,
                                                                      cooling_channel, after_cooling_channel, after_point_added,
                                                                      after_point_removed]).start())[-1])

    app.connect("activate", activate)
    app.run([sys.argv[0]])
    if not keep:
        client.Client().set_settings(rotate=before["rotate"], text=before["text"])
        client.Client().set_mode("dashboard")
        check("restored: rotation", client.Client().settings()["rotate"], before["rotate"])
        if client.Client().cooling()["settings"] != before_cooling:
            client.Client().set_cooling(**before_cooling)
        check("restored: cooling settings", client.Client().cooling()["settings"], before_cooling)
    if FAILED:
        raise SystemExit(f"{len(FAILED)} check(s) failed: {', '.join(FAILED)}")
    print("all window checks passed")


if __name__ == "__main__":
    main()
