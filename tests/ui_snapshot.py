"""Render the window to PNG files with GTK's own snapshot.

Needs a graphical session and the daemon (the preview shows the live frame).
The window appears on screen for a few seconds. Take one mode per run.

    python3 tests/ui_snapshot.py OUTDIR dashboard|picture|text|zen|banner|cooling
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import gi  # noqa: E402
gi.require_version("Gsk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, GLib, Gsk, Graphene, Gtk  # noqa: E402

from spartacus_screen import settings, ui  # noqa: E402

WIDTH, HEIGHT = 540, 700
SHOTS = ("dashboard", "picture", "text", "zen", "banner", "cooling")
COOLING_SIZE = (640, 820)          # the cooling window has its own default size


def later(ms, function):
    """Runs `function` once on the GTK thread after `ms` milliseconds."""
    GLib.timeout_add(ms, lambda: (function(), GLib.SOURCE_REMOVE)[-1])


def snapshot(window, path, size=(WIDTH, HEIGHT)):
    graph = Gtk.Snapshot()
    Gtk.WidgetPaintable(widget=window).snapshot(graph, *size)
    renderer = Gsk.CairoRenderer()
    renderer.realize(window.get_surface())
    try:
        texture = renderer.render_texture(graph.to_node(), Graphene.Rect().init(0, 0, *size))
    finally:
        renderer.unrealize()
    texture.save_to_png(path)
    return texture.get_width(), texture.get_height()


def main():
    out, mode = sys.argv[1], (sys.argv[2:3] or SHOTS[:1])[0]
    if mode not in SHOTS:
        raise SystemExit(__doc__)
    os.makedirs(out, exist_ok=True)
    app = Adw.Application(application_id=settings.APP_ID + ".Snapshot")
    held = []

    def stage(window):
        if mode == "banner":
            window._unreachable("connection refused")
            window._unreachable("connection refused")
        elif mode == "cooling":
            held.append(ui.CoolingWindow(window))           # the settings window, over the main one
            held[-1].present()
            ui.select(held[-1].channel_row, 1)                # the AIO channel: a curve with its points on show
        else:
            window._sync_mode(mode)
        active = [m for m, b in window.mode_buttons.items() if b.get_active()]
        print(f"staged {mode}: pane={window.panes.get_visible_child_name()} toggles={active}")

    def shoot():
        window = held[-1]
        try:
            size = snapshot(window, os.path.join(out, f"{mode}.png"), COOLING_SIZE if mode == "cooling" else (WIDTH, HEIGHT))
            print(f"{mode}.png {size[0]}x{size[1]}")
        except Exception as e:                          # noqa: BLE001 - report, never hang
            print(f"{mode}: {e!r}", file=sys.stderr)
        app.quit()

    def activate(_app):
        window = ui.Window(app)
        held.append(window)
        window.present()                               # GTK renders only a mapped window
        window.frozen = True                           # the regular poll would follow the daemon's real mode
        later(1500, window._poll_once)                 # one look at the daemon: preview and settings
        later(2600, lambda: stage(window))
        later(5500, shoot)

    app.connect("activate", activate)
    app.run([sys.argv[0]])


if __name__ == "__main__":
    main()
