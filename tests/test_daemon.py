"""The daemon's HTTP API on a fake screen, driven through the real client."""
import contextlib
import glob
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PIL import Image  # noqa: E402

from fake_usb import FakeUsb, allow_daemon, decode, fake_usb, is_command, isolated  # noqa: E402
from spartacus_screen import cli, client, cooling, daemon as daemon_module, dashboard, protocol, service, settings  # noqa: E402

FAILED = []
REAL_READ = cooling.read_status            # kept aside while the tests keep the real status file out


def check(name, got, want):
    if got != want:
        FAILED.append(name)
        print(f"FAIL {name}: got {got!r}, want {want!r}")
    else:
        print(f"ok   {name}")


def wait_for(predicate, timeout=6.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("condition not reached in time")


def marker(path, size=(480, 480)):
    """A black picture with a red square in the top-left corner."""
    image = Image.new("RGB", size, (0, 0, 0))
    image.paste((255, 0, 0), (0, 0, 40, 40))
    image.save(path)
    return path


def is_red(image, x, y):
    r, g, b = image.load()[x, y]
    return r > 220 and g < 40 and b < 40


def last_command(fake):
    """The last command field sent to the fake screen, or None before the first one."""
    commands = decode(fake.writes)[0]
    return commands[-1] if commands else None


def was_sent(fake, command):
    """True once `command` is on its way to the fake screen."""
    return last_command(fake) is not None and is_command(last_command(fake), command)


def ink(image, top, bottom):
    """How many pixels are not black between rows `top` and `bottom`."""
    return sum(1 for y in range(top, bottom) for x in range(image.width) if image.getpixel((x, y)) != (0, 0, 0))


class FakeController:
    """Stands in for the cooling controller, so that no test ever talks to the real hub."""

    def __init__(self, config):
        self.config = config
        self.status = {"state": "off"}
        self.told = 0
        self.started = self.closed = False

    def start(self):
        self.started = True

    def close(self):
        self.closed = True

    def configure(self, config):
        self.config, self.told = config, self.told + 1


class Running:
    """A daemon with its HTTP server on a free port, using the fake screen."""

    def __init__(self, fake, controller=None, retire_monitor=None, **config):
        """`fake` is the screen of the enclosing fake_usb() context.
        `controller` None (the default) leaves the hub alone; pass FakeController to test cooling."""
        settings.update(port=8787, rotate=0, interval=0.3, quality=85, fit="contain", mode="dashboard",
                        picture="", text={"title": "", "lines": [], "size": 28})
        settings.update(**config)
        self.fake = fake
        self.daemon = daemon_module.Daemon(controller=controller, retire_monitor=retire_monitor)
        self.server = daemon_module.make_server(self.daemon, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        settings.update(port=self.port)                  # so that CLI commands find this daemon
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.daemon.start()
        self.cli = client.Client(self.port)

    def status(self):
        return self.daemon.status()

    def frames(self):
        return self.status()["frames"]

    def last_image(self):
        images = decode(self.fake.writes)[1]
        return Image.open(io.BytesIO(images[-1])).convert("RGB") if images else None

    def stop(self):
        self.daemon.close()
        self.server.shutdown()
        self.server.server_close()


def raw(port, method, path, body=None, headers=None):
    """A request with full control over the headers; returns (status, parsed body)."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=body, headers=headers or {})
    response = conn.getresponse()
    data = response.getheaders()
    payload = response.read()
    conn.close()
    return response.status, dict((k.lower(), v) for k, v in data), payload


def main():
    tmp = tempfile.mkdtemp()
    real_service = service.installed, service.active, service.enabled, service.cooling_monitor_active
    real_read = REAL_READ
    service.installed = service.active = service.enabled = lambda *a: False   # keep systemd out of the tests
    service.cooling_monitor_active = lambda: True
    cooling.read_status = lambda max_age=10.0: None                            # and the real status file too
    try:
        run_checks(tmp)
    finally:
        service.installed, service.active, service.enabled, service.cooling_monitor_active = real_service
        cooling.read_status = real_read
    if FAILED:
        raise SystemExit(f"{len(FAILED)} check(s) failed: {', '.join(FAILED)}")
    print("all daemon checks passed")


def run_checks(tmp):
    with fake_usb() as fake:
        allow_daemon()                              # the CLI should find this very daemon below
        r = Running(fake)
        try:
            # -- the monitor runs by itself ------------------------------------
            wait_for(lambda: r.frames() >= 2)
            s = r.status()
            check("dashboard: connected", s["connected"], True)
            check("dashboard: serial and firmware", (s["serial"], s["firmware"]), ("FAKE-SERIAL", "2.10"))
            check("dashboard: mode", s["mode"], "dashboard")
            check("dashboard: first command enters image mode", is_command(decode(r.fake.writes)[0][0], b"\x05\x01"), True)
            check("preview frame comes from the screen's input stream", r.cli.frame()[:2], b"\xff\xd8")
            status, headers, jpeg = raw(r.port, "GET", "/api/frame")
            check("frame: JPEG of the panel size", (status, Image.open(io.BytesIO(jpeg)).size), (200, (480, 480)))
            check("frame: ETag is the frame number", headers["etag"], f'"{s["frames"]}"')
            status, _, _ = raw(r.port, "GET", "/api/frame", headers={"If-None-Match": headers["etag"]})
            check("frame: not modified when the tag matches", status, 304)
            check("frame through the client", len(r.cli.frame()) > 100, True)

            # -- a still picture, then turning it -------------------------------
            picture = marker(os.path.join(tmp, "corner.png"))
            before = r.frames()
            r.cli.picture(picture)
            wait_for(lambda: r.frames() > before)
            s = r.status()
            check("picture: mode", s["mode"], "picture")
            frame = r.last_image()
            check("picture: marker kept in the top-left", (is_red(frame, 20, 20), is_red(frame, 459, 20)), (True, False))

            before = r.frames()
            r.cli.set_settings(rotate=90)
            wait_for(lambda: r.frames() > before)
            frame = r.last_image()
            check("rotate 90: marker moved to the top-right", (is_red(frame, 20, 20), is_red(frame, 459, 20)), (False, True))
            check("rotate 90: saved", settings.load()["rotate"], 90)
            check("rotate 90: still a picture, no mode switch", [c[:1] for c in decode(r.fake.writes)[0]].count(b"\x05"), 1)

            wide = os.path.join(tmp, "wide.png")
            Image.new("RGB", (640, 400), (0, 200, 0)).save(wide)
            r.cli.picture(wide, "contain")
            wait_for(lambda: r.frames() > before + 1)
            # the frame is still turned 90 degrees here, so the bars are on the left and right
            check("fit contain: black bars", r.last_image().load()[10, 240], (0, 0, 0))
            before = r.frames()
            r.cli.set_settings(fit="cover")
            wait_for(lambda: r.frames() > before)
            check("fit cover: filled", r.last_image().load()[10, 240], (0, 200, 0))

            # -- the original push-a-picture request ------------------------------
            body = io.BytesIO()
            Image.new("RGB", (300, 300), (0, 0, 255)).save(body, "PNG")
            before = r.frames()
            status, _, _ = raw(r.port, "POST", "/frame?fit=cover", body.getvalue(), {"Content-Type": "image/png"})
            check("legacy /frame accepted", status, 200)
            wait_for(lambda: r.frames() > before)
            r_, g_, b_ = r.last_image().load()[240, 240]        # JPEG is lossy: compare roughly
            check("legacy /frame shows the picture", (r_ < 15, g_ < 15, b_ > 240), (True, True, True))

            # -- text -----------------------------------------------------------
            r.cli.text("Заголовок", ["Первая", "Вторая"], 40)
            wait_for(lambda: r.status()["mode"] == "text")
            check("text: frame is the panel", r.last_image().size, (480, 480))
            check("text: saved", settings.load()["text"], {"title": "Заголовок", "lines": ["Первая", "Вторая"], "size": 40})
            status, _, payload = raw(r.port, "POST", "/api/mode", json.dumps({"mode": "picture"}), {"Content-Type": "application/json"})
            check("text -> picture without a picture: conflict", status, 409)
            check("conflict explains itself", "картинка" in json.loads(payload)["error"], True)

            # -- the screen's own pages -----------------------------------------
            r.cli.set_mode("zen")
            check("zen: no frame of ours, at once", r.status()["frame"], False)
            check("zen: frame endpoint", r.cli.frame(), None)
            wait_for(lambda: was_sent(r.fake, b"\x05\x00"))
            check("zen: command", True, True)
            r.cli.set_mode("sensors")
            wait_for(lambda: (last_command(r.fake) or b"")[:1] == b"\x01")
            check("sensors: sensor message flows", True, True)

            # -- back to the monitor, with new settings -------------------------
            r.cli.set_settings(interval=0.5, rotate=180)
            r.cli.set_mode("dashboard")
            wait_for(lambda: r.status()["frame"])
            check("dashboard again", r.status()["mode"], "dashboard")
            check("settings kept", settings.load()["interval"], 0.5)
            check("settings readable", r.cli.settings()["rotate"], 180)

            # -- bad requests -----------------------------------------------------
            status, _, _ = raw(r.port, "POST", "/api/mode", "{not json", {"Content-Type": "application/json"})
            check("bad JSON: 400", status, 400)
            status, _, _ = raw(r.port, "POST", "/api/mode", '{"mode": "off"}', {"Content-Type": "application/json"})
            check("unknown mode: 400", status, 400)
            status, _, _ = raw(r.port, "POST", "/api/settings", '{"rotate": 45}', {"Content-Type": "application/json"})
            check("bad setting: 400", status, 400)
            check("bad setting changed nothing", settings.load()["rotate"], 180)
            status, _, _ = raw(r.port, "POST", "/api/picture", json.dumps({"path": "/no/such/file.png"}), {"Content-Type": "application/json"})
            check("missing picture file: 400", status, 400)
            status, _, _ = raw(r.port, "GET", "/nope")
            check("unknown path: 404", status, 404)

            # -- only our own pages may give orders --------------------------------
            json_headers = {"Content-Type": "application/json"}
            status, _, _ = raw(r.port, "POST", "/api/mode", '{"mode": "zen"}', {**json_headers, "Origin": "http://evil.example"})
            check("other site's page: 403", status, 403)
            status, _, _ = raw(r.port, "POST", "/api/mode", '{"mode": "zen"}', {**json_headers, "Sec-Fetch-Site": "cross-site"})
            check("cross-site request: 403", status, 403)
            status, _, _ = raw(r.port, "GET", "/api/status", headers={"Host": f"evil.example:{r.port}"})
            check("rebinding host: 403", status, 403)
            status, _, _ = raw(r.port, "POST", "/api/mode", '{"mode": "zen"}', {**json_headers, "Origin": f"http://127.0.0.1:{r.port}"})
            check("our own page: allowed", status, 200)
            check("the allowed request did its job", r.status()["mode"], "zen")

            # -- autostart is only there with the service installed ----------------
            real = service.installed, service.enable, service.disable
            service.installed = lambda: False
            try:
                status, _, _ = raw(r.port, "POST", "/api/autostart", '{"enabled": true}', json_headers)
                check("autostart without the unit: 409", status, 409)
                calls = []
                service.installed = lambda: True
                service.enable = lambda: calls.append("enable")
                service.disable = lambda: calls.append("disable")
                status, _, _ = raw(r.port, "POST", "/api/autostart", '{"enabled": true}', json_headers)
                check("autostart on", (status, calls), (200, ["enable"]))
                status, _, _ = raw(r.port, "POST", "/api/autostart", '{"enabled": false}', json_headers)
                check("autostart off", (status, calls), (200, ["enable", "disable"]))
            finally:
                service.installed, service.enable, service.disable = real

            # -- CLI commands reach the screen through the daemon -------------------
            r.fake.writes.clear()
            check("CLI text goes through the daemon", cli.main(["text", "Привет"]), 0)
            wait_for(lambda: len(decode(r.fake.writes)[1]) >= 1)
            check("CLI text arrived", decode(r.fake.writes)[1][-1][:2], b"\xff\xd8")
            r.fake.writes.clear()
            check("CLI zen through the daemon", (cli.main(["zen"]), r.status()["mode"]), (0, "zen"))
            wait_for(lambda: was_sent(r.fake, b"\x05\x00"))
            check("CLI zen arrived", True, True)
            r.fake.writes.clear()
            check("CLI dashboard through the daemon", cli.main(["dashboard"]), 0)
            wait_for(lambda: len(decode(r.fake.writes)[1]) >= 1)
            check("CLI dashboard arrived", len(decode(r.fake.writes)[1]) >= 1, True)
            gif = os.path.join(tmp, "anim.gif")
            frames = [Image.new("RGB", (64, 64), (i * 40, 0, 0)) for i in range(3)]
            frames[0].save(gif, save_all=True, append_images=frames[1:], duration=100)
            check("CLI animation needs the screen alone", cli.main(["show", gif]), 2)
            check("CLI picture through the daemon", cli.main(["show", picture]), 0)
            check("CLI picture is the mode now", r.status()["mode"], "picture")

            # -- the control page ------------------------------------------------
            status, headers, page = raw(r.port, "GET", "/")
            check("control page served", (status, headers["content-type"].startswith("text/html"), b"/api/status" in page), (200, True, True))
        finally:
            r.stop()

        # -- what was on show comes back after a restart --------------------------
        # (Running seeds the saved settings before the daemon reads them)
        r = Running(fake, mode="text", text={"title": "Снова", "lines": ["после перезапуска"], "size": 36}, rotate=0)
        try:
            wait_for(lambda: r.frames() >= 1)
            check("restart: text mode restored", r.status()["mode"], "text")
            check("restart: text was sent", r.last_image() is not None, True)
        finally:
            r.stop()

        r = Running(fake, mode="picture", picture=marker(os.path.join(tmp, "saved.png")), rotate=270)
        try:
            wait_for(lambda: r.frames() >= 1)
            frame = r.last_image()
            check("restart: picture restored and turned", (r.status()["mode"], is_red(frame, 20, 459)), ("picture", True))
        finally:
            r.stop()

        r = Running(fake, mode="picture", picture="/gone/somewhere.png")
        try:
            wait_for(lambda: r.frames() >= 1)
            check("restart: lost picture falls back to the monitor", (r.status()["mode"], settings.load()["mode"]), ("dashboard", "dashboard"))
        finally:
            r.stop()

        # -- a refusing screen: the error shows, the orders still get through -----
        with fake_usb(FakeUsb(ack="refuse")) as stubborn:
            r = Running(stubborn)
            try:
                wait_for(lambda: r.status()["error"])
                check("refusal reported", "refused" in r.status()["error"], True)
                status, _, _ = raw(r.port, "GET", "/api/status")
                check("refusal: daemon still answers", status, 200)
                status, _, _ = raw(r.port, "POST", "/api/mode", '{"mode": "zen"}', {"Content-Type": "application/json"})
                check("refusal: orders still accepted", status, 200)
            finally:
                r.stop()

        # -- the cooler's hub: settings and readings go through the daemon ----------
        retired = []
        r = Running(fake, controller=FakeController, retire_monitor=lambda: retired.append("monitor") or True)
        controller = r.daemon.controller
        try:
            report = r.cli.cooling()
            check("cooling: off until switched on", (report["settings"]["enabled"], report["status"]["state"]), (False, "off"))
            check("cooling: presets listed", sorted(report["presets"]), ["max", "monitor", "quiet"])
            check("cooling: the old monitor is left alone while off", retired, [])
            check("cooling: the controller runs with the daemon", (controller.started, r.status()["cooling"]), (True, {"state": "off", "enabled": False}))
            check("cooling: the old monitor's state is reported", r.status()["service"]["monitor"], True)

            report = r.cli.set_cooling(enabled=True)
            check("cooling on: the old monitor is switched off", retired, ["monitor"])
            check("cooling on: settings and controller agree", (report["settings"]["enabled"], controller.config["enabled"]), (True, True))
            check("cooling on: the controller was told at once", controller.told, 1)
            check("cooling on: saved", settings.load()["cooling"]["enabled"], True)

            report = r.cli.set_cooling(preset="quiet")
            check("preset quiet: every channel follows the quiet curve", report["settings"]["channels"],
                  {c: {"mode": "curve", "duty": 40, "curve": cooling.QUIET_CURVE} for c in cooling.CHANNELS})
            check("preset quiet: the monitor is not switched off twice", retired, ["monitor"])
            report = r.cli.set_cooling(channels={"pump": {"mode": "fixed", "duty": 100}})
            pump = report["settings"]["channels"]["pump"]
            check("one channel back to a fixed duty", (pump["mode"], pump["duty"]), ("fixed", 100))
            check("the other channels stay as they were", report["settings"]["channels"]["aio"]["curve"], cooling.QUIET_CURVE)
            curve = [[40, 30], [60, 50], [70, 80], [80, 100]]
            report = r.cli.set_cooling(warn_temp=75, channels={"aio": {"curve": curve}})
            check("a threshold and a curve change", (report["settings"]["warn_temp"], report["settings"]["channels"]["aio"]["curve"]), (75, curve))
            check("the other threshold stays", report["settings"]["emergency_temp"], 90)

            for bad in ({"channels": {"pump": {"duty": 20}}}, {"preset": "turbo"}, {"channels": {"cpu": {"duty": 50}}}, {"warn_temp": 200}):
                status, _, _ = raw(r.port, "POST", "/api/cooling", json.dumps(bad), {"Content-Type": "application/json"})
                check(f"cooling: refused {bad}", status, 400)
            check("refused changes changed nothing", settings.load()["cooling"]["channels"]["pump"]["duty"], 100)
            status, _, _ = raw(r.port, "POST", "/api/cooling", '{"enabled": true}', {"Origin": "http://evil.example", "Content-Type": "application/json"})
            check("cooling: other sites may not switch it on", (status, retired), (403, ["monitor"]))

            controller.status = {"state": "ok", "pump": 3300, "aio": 0, "ext1": 0, "ext2": 0, "tctl": 45.5, "load1": 1.25,
                                 "duties": {"pump": 100, "aio": 40, "ext1": 40, "ext2": 40},
                                 "modes": {"pump": "fixed", "aio": "curve", "ext1": "curve", "ext2": "curve"}, "alert": ""}
            check("cooling: readings come back", (r.cli.cooling()["status"]["pump"], r.status()["cooling"]["tctl"]), (3300, 45.5))
            check("panel: the pump comes from the controller", r.daemon._pump(), (3300, 100))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main(["cooling"])
            check("CLI cooling status", (code, "3300 rpm" in out.getvalue(), "hub under control" in out.getvalue()), (0, True, True))
            with contextlib.redirect_stdout(out):
                code = cli.main(["cooling", "--pump", "70"])
            check("CLI cooling --pump", (code, r.cli.cooling()["settings"]["channels"]["pump"]),
                  (0, {"mode": "fixed", "duty": 70, "curve": cooling.QUIET_CURVE}))
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                code = cli.main(["cooling", "--pump", "20"])
            check("CLI cooling: a pump duty below the floor is refused", (code, "between 40 and 100" in out.getvalue()), (5, True))
            with contextlib.redirect_stdout(out):
                code = cli.main(["cooling", "--disable"])
            check("CLI cooling --disable", (code, r.cli.cooling()["settings"]["enabled"]), (0, False))
            check("cooling off again: the monitor stays off", retired, ["monitor"])

            def drawn(pump):
                stats = dashboard.Sampler().sample()
                stats["pump"], stats["fans"] = pump, []
                return dashboard.draw(stats)
            check("panel: the pump line is drawn", ink(drawn((2583, 100)), 455, 480) > 0, True)
            check("panel: nothing there without the pump", ink(drawn(None), 455, 480), 0)
            check("panel: pump first, then the motherboard's fans", dashboard._bottom_line({"pump": (2583, 100), "fans": [("CPU_FAN", 1200), ("CHA1", 800)]}),
                  "Помпа 2583 · 100%   CPU_FAN 1200   CHA1 800")
            sensors = dashboard.Sampler().sample()
            sensors["pump"], sensors["fans"] = (2583, 100), []
            check("device page: gets the pump's speed from the hub",
                  dashboard.zen_command(sensors)[25:27], (2583).to_bytes(2, "little"))     # ninth value: pump_rpm

            # -- two GPU cards: the picked or busiest one is shown, the rest are ignored ----
            check("gpu: an lspci line becomes a readable name",
                  dashboard._tidy_lspci("03:00.0 VGA compatible controller [0300]: Advanced Micro Devices, Inc. [AMD/ATI] "
                                        "Navi 48 [Radeon AI PRO R9700] [1002:7551] (rev c0)"),
                  "AMD Radeon AI PRO R9700 (Navi 48)")
            check("gpu: the iGPU keeps its chip name",
                  dashboard._tidy_lspci("7b:00.0 VGA compatible controller [0300]: Advanced Micro Devices, Inc. [AMD/ATI] "
                                        "Granite Ridge [Radeon Graphics] [1002:13c0] (rev c1)"),
                  "AMD Radeon Graphics (Granite Ridge)")
            check("gpu: another vendor passes through",
                  dashboard._tidy_lspci("01:00.0 VGA compatible controller [0300]: NVIDIA Corporation AD103 "
                                        "[GeForce RTX 4080] [10de:2704] (rev a1)"),
                  "NVIDIA GeForce RTX 4080 (AD103)")
            check("gpu: a name without a bracket is kept",
                  dashboard._tidy_lspci("05:00.0 Display controller [0380]: ASPEED Technology Inc. AST2500 [1a03:2500]"),
                  "ASPEED Technology Inc. AST2500")
            check("gpu: no name stays nameless", dashboard._tidy_lspci(""), None)
            real_glob = dashboard.glob               # the module: restore it, not its .glob function
            gpu_root = os.path.join(tmp, "drm")
            for card, pci, busy, temps in (("card1", "0000:c5:00.0", "87", {"temp1_input": "61000", "fan1_input": "1200"}),
                                           ("card2", "0000:0f:00.0", "0", {"temp1_input": "41000"})):
                device = os.path.join(gpu_root, pci)
                hwmon = os.path.join(device, "hwmon", "hwmon" + pci.split(":")[1])
                os.makedirs(hwmon)
                with open(os.path.join(device, "gpu_busy_percent"), "w") as f:
                    f.write(busy)
                for name, value in temps.items():
                    with open(os.path.join(hwmon, name), "w") as f:
                        f.write(value)
                os.makedirs(os.path.join(gpu_root, card))
                os.symlink(os.path.join("..", pci), os.path.join(gpu_root, card, "device"))
            class _FakeDrm:
                @staticmethod
                def glob(pattern, *a, **k):                      # the drm tree points at the fake,
                    module = real_glob
                    return module.glob(pattern.replace("/sys/class/drm", gpu_root), *a, **k) \
                        if pattern.startswith("/sys/class/drm") else module.glob(pattern, *a, **k)
            dashboard.glob = _FakeDrm
            try:
                sampler = dashboard.Sampler(gpu_card="0000:c5:00.0")
                stats = sampler.sample()
                check("gpu: the picked card is shown with its own readings",
                      (stats["gpu_usage"], stats["gpu_temp"], stats["gpu_fan"]), (87, 61.0, 1200))
                sampler.gpu_card = "auto"
                check("gpu: auto follows the busiest card", sampler.sample()["gpu_usage"], 87)
                sampler.gpu_card = "1111:22:33.4"
                check("gpu: a card that is gone falls back to the busiest", sampler.sample()["gpu_usage"], 87)
                check("gpu: the daemon lists both cards for the picker", [c["pci"] for c in r.status()["gpu_cards"]],
                      ["0000:c5:00.0", "0000:0f:00.0"])
                r.cli.set_settings(gpu_card="0000:0f:00.0")
                check("gpu: the choice is saved", settings.load()["gpu_card"], "0000:0f:00.0")
                check("gpu: the sampler follows the choice without a restart", r.daemon.sampler.gpu_card, "0000:0f:00.0")
                status, _, _ = raw(r.port, "POST", "/api/settings", '{"gpu_card": "nope"}', {"Content-Type": "application/json"})
                check("gpu: a bad address is refused", status, 400)
                r.cli.set_settings(gpu_card="auto")
            finally:
                dashboard.glob = real_glob

            controller.status = {"state": "busy"}
            real_path = cooling.STATUS_PATH
            cooling.STATUS_PATH = os.path.join(tmp, "status.json")
            cooling.read_status = REAL_READ
            try:
                check("another program on the hub: no pump of our own", (r.daemon._pump(), r.status()["cooling"].get("monitor")), (None, None))
                with open(cooling.STATUS_PATH, "w") as f:
                    json.dump({"pump": 2572, "duty_pump": 40, "aio": 0, "ext1": 0, "ext2": 0}, f)
                check("the old monitor's readings serve while it owns the hub", r.daemon._pump(), (2572, 40))
                check("the old monitor's readings are passed on to the window", r.status()["cooling"]["monitor"], {"pump": 2572, "aio": 0, "ext1": 0, "ext2": 0, "duty_pump": 40})
                controller.status = {"state": "ok", "pump": 3300, "duties": {"pump": 100}}
                check("under control: our own readings, not the file's", (r.daemon._pump(), r.status()["cooling"].get("monitor")), ((3300, 100), None))
                controller.status = {"state": "busy"}
                old = time.time() - 60
                os.utime(cooling.STATUS_PATH, (old, old))
                check("a stale file is not trusted", r.daemon._pump(), None)
            finally:
                cooling.STATUS_PATH, cooling.read_status = real_path, (lambda max_age=10.0: None)
        finally:
            r.stop()
        check("cooling: the controller stops with the daemon", controller.closed, True)

        # -- the CLI with no daemon around: readings from the status file, no orders ----
        real_path = cooling.STATUS_PATH
        cooling.STATUS_PATH = os.path.join(tmp, "status.json")
        cooling.read_status = REAL_READ
        out = io.StringIO()
        try:
            with isolated(), contextlib.redirect_stdout(out):
                with open(cooling.STATUS_PATH, "w") as f:
                    json.dump({"pump": 2572, "duty_pump": 40, "tctl": 46.0, "load1": 1.5, "aio": 0, "ext1": 0, "ext2": 0}, f)
                check("CLI without the daemon: reads the old monitor's file", (cli.main(["cooling"]), "2572 rpm" in out.getvalue()), (0, True))
                os.remove(cooling.STATUS_PATH)
                check("CLI without the daemon and without readings", cli.main(["cooling"]), 1)
                check("CLI without the daemon: nothing can be switched on", cli.main(["cooling", "--enable"]), 5)
        finally:
            cooling.STATUS_PATH = real_path

    return


if __name__ == "__main__":
    main()
