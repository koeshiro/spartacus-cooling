"""Command line interface: `spartacus <command>`."""
import argparse
import logging
import os
import sys
import time

from PIL import Image

from . import client, cooling, dashboard, protocol, render, service, session, settings, usb
from . import daemon as daemon_module

log = logging.getLogger("spartacus")

HELP_SERIAL = "serial number of the screen, when more than one is connected"
HELP_BATCH = "512-byte packets per USB transfer (default 1, as the vendor software does)"
STOP_SERVICE = "  systemctl --user stop spartacus-dashboard"
CHANNELS = (("pump", "Pump"), ("aio", "AIO fans"), ("ext1", "EXT1"), ("ext2", "EXT2"))
COOLING_STATES = {
    "ok": "hub under control",
    "off": "the hub is left alone",
    "busy": "another program is talking to the hub (the old cooling monitor?); this one keeps off it",
    "no-hub": "waiting: hub not connected",
    "error": "waiting: hub transfer failed",
    "stopped": "controller is not running",
}


def _device_args(parser):
    parser.add_argument("--serial", help=HELP_SERIAL)
    parser.add_argument("--batch", type=int, default=1, help=HELP_BATCH)


def _daemon():
    """The daemon that owns the screen, or None when it is not running."""
    daemon = client.Client()
    return daemon if daemon.reachable() else None


# -- commands -----------------------------------------------------------------
def cmd_devices(args):
    with usb.Context() as ctx:
        found = ctx.list_devices(protocol.VID, protocol.PID)
    if not found:
        print("No SPARTACUS screen (%04x:%04x) is connected" % (protocol.VID, protocol.PID))
        return 1
    for dev in found:
        if os.access(dev.node, os.W_OK):
            access = "writable"
        else:
            access = "read-only: this user may not write to it, run install.sh once"
        print(f"{dev.node}  serial={dev.serial or '?'}  firmware={usb.firmware_version(dev.bcd_device)}  {access}")
    return 0


def _animated(path):
    with Image.open(path) as image:
        return getattr(image, "n_frames", 1) > 1


def _still_frames(args):
    encoded = []
    for path in args.images:
        for image, duration in render.load_frames(path):
            if duration:                       # animation frame: its own timing
                delay = duration
            elif len(args.images) > 1 or args.loop:
                delay = args.interval
            else:
                delay = 0                     # a single still picture: send once
            encoded.append((render.encode_jpeg(render.fit(image, args.fit), args.quality, args.rotate), delay))
    if args.loop:
        while True:
            yield from encoded
    yield from encoded


def _run_stream(args, frames, show=None):
    with session.Session(args.serial, args.batch) as screen:
        screen.stream(frames, show or screen.send)
        if args.zen_on_exit:
            screen.zen()


def cmd_show(args):
    daemon = _daemon()
    if daemon:
        still = len(args.images) == 1 and not args.loop and not args.hold and not _animated(args.images[0])
        if not still:
            print("slideshows, loops and animations need the screen to themselves; stop the service first:\n"
                  + STOP_SERVICE, file=sys.stderr)
            return 2
        if args.rotate_explicit:
            daemon.set_settings(rotate=args.rotate)
        daemon.picture(os.path.abspath(args.images[0]), args.fit)
        return 0
    if args.hold:                              # keep resending a still picture until interrupted
        args.loop, args.interval = True, args.hold
    _run_stream(args, _still_frames(args))
    return 0


def cmd_text(args):
    daemon = _daemon()
    if daemon:
        if args.rotate_explicit:
            daemon.set_settings(rotate=args.rotate)
        daemon.text(args.title or "", args.lines, args.size)
        return 0
    lines = [(line, args.size, False) for line in args.lines]
    jpeg = render.encode_jpeg(render.text_card(lines, args.title), args.quality, args.rotate)
    _run_stream(args, [(jpeg, 0)])
    return 0


def cmd_dashboard(args):
    gpu_card = args.gpu_card
    if gpu_card not in (None, "auto"):
        try:
            gpu_card = settings.check("gpu_card", gpu_card)
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
    if args.save:                              # preview without a device: what the panel will get
        sampler = dashboard.Sampler(gpu_card=gpu_card or settings.load()["gpu_card"])
        sampler.sample()
        render.turn(dashboard.draw(sampler.sample()), args.rotate).save(args.save)
        print(f"wrote {args.save}")
        return 0
    daemon = _daemon()
    if daemon:
        changes = {key: value for key, value in (("interval", args.interval), ("quality", args.quality),
                                                 ("gpu_card", gpu_card))
                   if value is not None}
        if args.rotate_explicit:
            changes["rotate"] = args.rotate
        daemon.set_settings(**changes)
        daemon.set_mode("dashboard")
        return 0
    args.interval = args.interval if args.interval is not None else 1.0
    args.quality = args.quality if args.quality is not None else 85
    gpu_card = gpu_card or settings.load()["gpu_card"]
    _run_stream(args, ((render.encode_jpeg(dashboard.draw(stats), args.quality, args.rotate), interval)
                       for stats, interval in dashboard.samples(args.interval, gpu_card=gpu_card)))
    return 0


def cmd_sensors(args):
    daemon = _daemon()
    if daemon:
        daemon.set_mode("sensors")
        return 0
    with session.Session(args.serial, args.batch) as screen:
        screen.stream(((dashboard.zen_command(stats), interval)
                       for stats, interval in dashboard.samples(args.interval)), screen.send_sensors)
    return 0


def cmd_zen(args):
    daemon = _daemon()
    if daemon:
        daemon.set_mode("zen")
        return 0
    with session.Session(args.serial, args.batch) as screen:
        screen.zen()
    return 0


def cmd_rotate(args):
    """Saves how much every frame is to be turned; applies at once when the daemon runs."""
    daemon = _daemon()
    if daemon:
        daemon.set_settings(rotate=args.degrees)
        print(f"Frames are now turned {args.degrees} degrees clockwise.")
        return 0
    settings.update(rotate=args.degrees)
    print(f"Saved: frames are turned {args.degrees} degrees clockwise.")
    try:
        if service.active():
            service.restart()
            print(f"Restarted {settings.SERVICE}.")
    except OSError as e:
        print(f"could not restart {settings.SERVICE}: {e}", file=sys.stderr)
        return 1
    return 0


def cmd_cooling(args):
    """Shows what the cooler's hub reports; the options change the pump and fan duties."""
    daemon = _daemon()
    channels = {}
    if args.pump is not None:
        channels["pump"] = {"mode": "fixed", "duty": args.pump}
    if args.fans is not None:
        channels["aio"] = {"mode": "fixed", "duty": args.fans}
    changes = {"enabled": True} if args.enable else {"enabled": False} if args.disable else {}
    if args.preset:
        changes["preset"] = args.preset
    if channels:
        changes["channels"] = channels
    if changes:
        if not daemon:
            print("cooling is controlled by the screen service, which is not running:\n"
                  "  systemctl --user start spartacus-dashboard", file=sys.stderr)
            return 5
        daemon.set_cooling(**changes)
        time.sleep(0.7)                                 # a cycle with the hub takes a moment
    own, filed = {}, None
    if daemon:
        report = daemon.cooling()
        own, config = report["status"], report["settings"]
        state = own.get("state")
        where = f" ({own['hidraw']})" if own.get("hidraw") else ""
        print(f"cooling {'on' if config['enabled'] else 'off'}: {COOLING_STATES.get(state, state)}{where}")
        if own.get("detail") and state not in ("ok", "busy"):
            print(f"  {own['detail']}")
        if own.get("pump") is None and cooling.read_status():
            filed = cooling.read_status()                 # the old monitor is the one on the hub
            print("readings of the old cooling monitor, from its status file")
    else:
        filed = cooling.read_status(max_age=365 * 86400)
        if not filed:
            print("cooling: the screen service is not running and nobody has written the status file")
            return 1
        age = max(0, int(time.time() - os.path.getmtime(cooling.STATUS_PATH)))
        print(f"cooling: last readings from {cooling.STATUS_PATH} ({age} s old)")
    status = {**(filed or {}), **{key: value for key, value in own.items() if value is not None}}
    temperature, load = status.get("tctl"), status.get("load1")
    print(f"CPU Tctl    {temperature:.1f} °C" if temperature is not None else "CPU Tctl    unreadable",
          end="")
    print(f"   load {load:.2f}" if load is not None else "")
    duties, modes = status.get("duties") or {}, status.get("modes") or {}
    for channel, name in CHANNELS:
        if channel in duties:
            duty = f"{modes[channel]} {duties[channel]} %"           # this daemon's controller
        else:
            key = "duty_pump" if channel == "pump" else "duty_fans"   # the old monitor wrote only these
            duty = f"{status[key]} %" if channel in ("pump", "aio") and status.get(key) is not None else "not reported"
        print(f"{name:<11} {status.get(channel, '–'):>5} rpm   {duty}")
    if status.get("alert"):
        print(f"alert: {status['alert']}")
    return 0


def cmd_serve(args):
    daemon = daemon_module.Daemon(serial=args.serial, batch=args.batch)
    host = args.host or "127.0.0.1"
    port = args.port or settings.load()["port"]
    try:
        server = daemon_module.make_server(daemon, host, port)
    except OSError as e:
        print(f"cannot listen on {host}:{port}: {e}", file=sys.stderr)
        return 1
    shown = "127.0.0.1" if host == "0.0.0.0" else host
    print(f"Control page: http://{shown}:{port}/  (Ctrl+C to stop)")
    if server.loopback_only is False:
        print("WARNING: bound on all interfaces; anyone on the network can change the screen")
    daemon.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        daemon.close()
    return 0


def cmd_ui(args):
    try:
        from . import ui
    except (ImportError, ValueError) as e:     # no PyGObject, GTK 4 or libadwaita for this Python
        print(f"the window needs PyGObject with GTK 4 and libadwaita "
              f"(packages python3-gi, gir1.2-gtk-4.0, gir1.2-adw-1): {e}", file=sys.stderr)
        return 5
    return ui.main()


# -- entry point --------------------------------------------------------------
def build_parser():
    parser = argparse.ArgumentParser(prog="spartacus", description="Show pictures and system info on a DeepCool "
                                     "SPARTACUS screen under Linux.")
    parser.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    sub = parser.add_subparsers(dest="command", required=True)

    turning = argparse.ArgumentParser(add_help=False)
    turning.add_argument("--rotate", type=int, choices=settings.TURNS, metavar="{0,90,180,270}",
                         help="turn every frame clockwise by this many degrees for a panel mounted sideways "
                              "(default: the saved setting, see `rotate`)")

    p = sub.add_parser("devices", help="list connected screens and the access this user has")
    p.set_defaults(run=cmd_devices)

    p = sub.add_parser("ui", help="the desktop window")
    p.set_defaults(run=cmd_ui)

    p = sub.add_parser("rotate", help="save how much frames are turned clockwise")
    p.add_argument("degrees", type=int, choices=settings.TURNS, metavar="{0,90,180,270}")
    p.set_defaults(run=cmd_rotate)

    p = sub.add_parser("cooling", help="what the cooler's hub reports, and how to drive the pump and the fans")
    p.add_argument("--pump", type=int, metavar="PERCENT", help="pump at a fixed duty (never below 40 %%)")
    p.add_argument("--fans", type=int, metavar="PERCENT", help="fans on the hub's AIO header at a fixed duty")
    p.add_argument("--preset", choices=tuple(cooling.PRESETS), help="duties for every channel at once: %(choices)s")
    p.add_argument("--enable", action="store_true",
                   help="let the screen service drive the hub (the old cooling monitor is switched off)")
    p.add_argument("--disable", action="store_true", help="stop driving the hub: the motherboard takes over")
    p.set_defaults(run=cmd_cooling)

    p = sub.add_parser("show", parents=[turning], help="show a picture (one still picture while the service runs)")
    _device_args(p)
    p.add_argument("images", nargs="+")
    p.add_argument("--fit", choices=settings.FITS, default="contain")
    p.add_argument("--quality", type=int, default=90, help="JPEG quality 1..100 (default 90)")
    p.add_argument("--interval", type=float, default=5.0, help="seconds per picture (default 5)")
    p.add_argument("--loop", action="store_true", help="start over after the last picture")
    p.add_argument("--hold", type=float, metavar="SECONDS",
                   help="resend the still picture this often until interrupted (keeps it on screen)")
    p.add_argument("--zen-on-exit", action="store_true", help="switch to the screen's own page on exit")
    p.set_defaults(run=cmd_show)

    p = sub.add_parser("text", parents=[turning], help="show a title and lines of text")
    _device_args(p)
    p.add_argument("lines", nargs="*")
    p.add_argument("--title")
    p.add_argument("--size", type=int, default=28)
    p.add_argument("--quality", type=int, default=90)
    p.add_argument("--zen-on-exit", action="store_true")
    p.set_defaults(run=cmd_text)

    p = sub.add_parser("dashboard", parents=[turning], help="system monitor: CPU, GPU, memory, network, fans")
    _device_args(p)
    p.add_argument("--interval", type=float, help="seconds between refreshes (default 1)")
    p.add_argument("--quality", type=int, help="JPEG quality of the monitor (default 85)")
    p.add_argument("--gpu-card", metavar="AUTO|PCI", help="which card the panel shows: 'auto' = the busiest, "
                   "or a PCI address like 0000:13:00.0 (default: the saved setting)")
    p.add_argument("--save", metavar="FILE", help="render one frame to a PNG file and exit (no device needed)")
    p.add_argument("--zen-on-exit", action="store_true")
    p.set_defaults(run=cmd_dashboard)

    p = sub.add_parser("sensors", help="the screen's own info page, fed with this machine's sensors")
    _device_args(p)
    p.add_argument("--interval", type=float, default=1.0, help="seconds between updates (default 1)")
    p.set_defaults(run=cmd_sensors)

    p = sub.add_parser("zen", help="switch the screen back to its own info page (last values kept)")
    _device_args(p)
    p.set_defaults(run=cmd_zen)

    p = sub.add_parser("serve", parents=[turning], help="the daemon that owns the screen: control page and HTTP API")
    _device_args(p)
    p.add_argument("--host", default="127.0.0.1", help="0.0.0.0 also answers the local network")
    p.add_argument("--port", type=int, help="default: the saved port (8787)")
    p.set_defaults(run=cmd_serve)
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    args.rotate_explicit = getattr(args, "rotate", None) is not None
    if getattr(args, "rotate", None) is None:      # not given on the command line
        args.rotate = settings.load()["rotate"]
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    try:
        return args.run(args)
    except KeyboardInterrupt:
        return 130
    except PermissionError as e:
        print(f"{e}", file=sys.stderr)
        return 2
    except usb.LibusbError as e:
        print(e, file=sys.stderr)
        return 2
    except session.DeviceLost as e:
        print(f"screen lost, giving up: {e}", file=sys.stderr)
        return 3
    except session.ProtocolError as e:
        print(f"screen: {e}", file=sys.stderr)
        return 4
    except client.Error as e:
        print(f"screen service: {e}", file=sys.stderr)
        return 5
    except FileNotFoundError as e:
        print(f"cannot read {e.filename}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
