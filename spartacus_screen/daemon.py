"""The daemon that owns the screen and the cooler's hub; it takes orders over HTTP.

It listens on localhost only. The desktop window, the CLI commands and the web
page all go through it, so the screen and the hub each have exactly one owner.
"""
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from PIL import Image

from . import cooling, dashboard, render, service, session, settings, usb
from .web import PAGE

log = logging.getLogger("spartacus")

STILL_REFRESH = 10.0     # seconds: a still frame is sent again this often, and right after a replug
SENSOR_INTERVAL = 1.0
TICK = 0.2               # seconds between the worker's checks
RETRY_EVERY = 1.0        # seconds between attempts to open a screen that is not there (yet)


class NotInstalled(Exception):
    """The daemon is not run from its systemd user unit, so there is nothing to control."""


class Daemon:
    MODES = settings.MODES

    def __init__(self, serial=None, batch=1, controller=cooling.Cooling, retire_monitor=None):
        """`controller` makes the cooling controller (None for none, in tests); `retire_monitor`
        is what switches the old cooling monitor off when cooling is switched on here."""
        self.config = settings.load()
        self.screen = session.Session(serial=serial, batch=batch)
        self.lock = threading.RLock()
        self.stop = threading.Event()
        self.worker = None
        self.mode = self.config["mode"]
        self.still = None           # panel-sized picture or text frame, before the turn
        self.still_kind = None      # "picture" or "text": which of the two `still` is
        self.frame = None           # last frame sent as JPEG (turned); None while the device draws itself
        self.frame_no = 0           # counts frames sent, so clients can tell new frames from old
        self.due = 0.0              # monotonic time of the next send
        self.last_error = ""
        self._closed = False
        self._service_checked = 0.0
        self._service_state = {}
        self.controller = controller(self.config["cooling"]) if controller else None
        self.retire_monitor = retire_monitor or service.retire_cooling_monitor
        self.sampler = dashboard.Sampler(self.config["gpu_card"])

    # -- life cycle -----------------------------------------------------------
    def start(self):
        """Shows what the saved settings say and keeps the screen updated until close()."""
        if self.mode == "picture":
            try:
                with Image.open(self.config["picture"]) as image:
                    self.still = render.fit(image, self.config["fit"])
                self.still_kind = "picture"
            except (OSError, ValueError) as e:
                log.warning("saved picture cannot be shown (%s); showing the dashboard instead", e)
                self._set_mode("dashboard")
        elif self.mode == "text":
            self.still, self.still_kind = self._text_frame(self.config["text"]), "text"
        self.worker = threading.Thread(target=self._run, name="screen", daemon=True)
        self.worker.start()
        if self.controller:
            self.controller.start()

    def close(self):
        if self.controller:
            self.controller.close()                # the hub keeps the duties it was last given
        self._closed = True
        self.stop.set()
        if self.worker:
            self.worker.join(timeout=5)
        with self.lock:
            self.screen.close()

    # -- the worker: keeps the screen current -----------------------------------
    def _run(self):
        sampler = self.sampler
        sampler.sample()                           # rates need a second sample
        retry_at = 0.0
        while not self.stop.is_set():
            now = time.monotonic()
            if self.screen.dev is None:
                if now >= retry_at:
                    retry_at = now + RETRY_EVERY
                    self._reopen()
            if self.screen.dev is not None and now >= self.due:
                try:
                    with self.lock:
                        self._show(sampler, time.monotonic())
                except session.DeviceLost as e:
                    log.warning("screen lost: %s", e)
                    self.last_error = "Связь с экраном потеряна; показ продолжится после подключения"
                except session.ProtocolError as e:
                    log.error("%s; nothing more is sent until the mode or the settings change", e)
                    self.last_error = str(e)
                    return
            self.stop.wait(TICK)

    def _reopen(self):
        try:
            with self.lock:
                self.screen.open()
        except usb.LibusbError:                    # not plugged in (yet)
            self.last_error = "Экран не подключён"
        except PermissionError as e:
            self.last_error = str(e)
        else:
            self.due = 0.0                         # whatever is on show goes out again

    def _show(self, sampler, now):
        """Sends what is due in the current mode. Called with the lock held."""
        stats = sampler.sample()
        stats["pump"] = self._pump()               # (rpm, duty) while the hub answers, else None
        if self.mode == "dashboard":
            frame = render.encode_jpeg(dashboard.draw(stats), self.config["quality"], self.config["rotate"])
            self.screen.send(frame)
            self._sent(frame, now + self.config["interval"])
        elif self.mode == "sensors":
            self.screen.send_sensors(dashboard.zen_command(stats))
            self._sent(None, now + SENSOR_INTERVAL)
        elif self.mode == "zen":
            self.screen.zen()
            self._sent(None, float("inf"))
        else:                                      # picture or text: a still frame
            frame = render.encode_jpeg(self.still, self.config["quality"], self.config["rotate"])
            self.screen.send(frame)
            self._sent(frame, now + STILL_REFRESH)

    def _pump(self):
        """(rpm, duty %) of the pump for the panel: from this daemon's controller, or from the
        status file while the old cooling monitor is the one that talks to the hub."""
        status = self.controller.status if self.controller else {}
        if status.get("state") == "ok":
            return status.get("pump"), status["duties"]["pump"]
        filed = cooling.read_status()
        return (filed["pump"], filed.get("duty_pump")) if filed else None

    def _sent(self, frame, due):
        self.frame, self.due, self.last_error = frame, due, ""
        self.frame_no += 1

    def _kick(self):
        """Sends the current content now; revives the worker if a refusal stopped it."""
        if self._closed:
            return
        self.due = 0.0
        if self.worker is None or not self.worker.is_alive():
            self.stop.clear()
            self.worker = threading.Thread(target=self._run, name="screen", daemon=True)
            self.worker.start()

    @staticmethod
    def _text_frame(text):
        return render.text_card([(line, text["size"], False) for line in text["lines"]], text.get("title") or None)

    def _set_mode(self, mode):
        self.mode = mode
        self.config = settings.update(mode=mode)
        self.frame = None               # what was on show is gone; the preview must not keep it
        self.frame_no += 1

    # -- what the clients ask for ---------------------------------------------
    def set_mode(self, mode):
        if mode not in self.MODES:
            raise ValueError(f"mode must be one of {', '.join(self.MODES)}")
        with self.lock:
            if mode == "picture" and self.still_kind != "picture":
                raise LookupError("картинка не выбрана")
            if mode == "text" and self.still_kind != "text":
                raise LookupError("текст не введён")
            self._set_mode(mode)
            self._kick()

    def show_picture(self, image, path="", fit=None):
        """Shows `image` (any Pillow image); `path` is remembered to show it again after a restart."""
        fit = fit or self.config["fit"]
        frame = render.fit(image, fit)
        with self.lock:
            self.still, self.still_kind = frame, "picture"
            self.config = settings.update(mode="picture", picture=str(path), fit=fit)
            self.mode = "picture"
            self._kick()

    def show_text(self, text):
        text = settings.check("text", text)
        frame = self._text_frame(text)
        with self.lock:
            self.still, self.still_kind = frame, "text"
            self.config = settings.update(mode="text", text=text)
            self.mode = "text"
            self._kick()

    def set_settings(self, changes):
        changes = {key: settings.check(key, value) for key, value in changes.items()}
        with self.lock:
            if ("fit" in changes and self.still_kind == "picture" and self.config["picture"]
                    and changes["fit"] != self.config["fit"]):
                with Image.open(self.config["picture"]) as image:
                    self.still = render.fit(image, changes["fit"])
            self.config = settings.update(**changes)
            if "gpu_card" in changes:
                self.sampler.gpu_card = changes["gpu_card"]
            if "cooling" in changes and self.controller:
                self.controller.configure(self.config["cooling"])
            self._kick()

    def set_cooling(self, changes):
        """A partial change of the cooling settings, or {"preset": name}; the hub follows
        within a cycle. Switching cooling on here switches the old cooling monitor off."""
        if isinstance(changes, dict) and set(changes) == {"preset"}:
            changes = {"channels": cooling.preset(changes["preset"])}
        changes = {"cooling": settings.check("cooling", changes)}
        if changes["cooling"].get("enabled"):
            self._one_writer()
        self.set_settings(changes)
        return self.cooling_status()

    def _one_writer(self):
        """The old cooling monitor wrote the whole hub state: it has to be off before this daemon writes."""
        try:
            if self.retire_monitor():
                log.info("cooling monitor switched off: the daemon owns the hub from now on")
        except OSError as e:
            log.warning("could not switch the cooling monitor off: %s", e)

    def cooling_status(self):
        """What the hub reports right now, the cooling settings and the names of the presets."""
        with self.lock:
            presets = {name: {"label": label, "channels": cooling.preset(name)} for name, label in cooling.PRESETS.items()}
            return {"status": self._cooling(), "settings": self.config["cooling"], "presets": presets}

    def _cooling(self):
        """The controller's readings, plus whether cooling is switched on; None without a controller.
        A copy that does not change under the reader. While the old cooling monitor is the one on
        the hub, its readings from the status file stand in."""
        with self.lock:
            if not self.controller:
                return None
            status = {**self.controller.status, "enabled": self.config["cooling"]["enabled"]}
        if status.get("state") != "ok" and (filed := cooling.read_status()):
            status["monitor"] = {key: filed[key] for key in ("pump", "aio", "ext1", "ext2", "duty_pump") if key in filed}
        return status

    def status(self):
        service_state = self._service_state_now()            # asks systemd; kept out of the lock
        with self.lock:
            dev = self.screen.dev
            return {
                "connected": dev is not None,
                "serial": dev.serial if dev else None,
                "firmware": usb.firmware_version(dev.bcd_device) if dev else None,
                "mode": self.mode,
                "frame": self.frame is not None,
                "frames": self.frame_no,
                "error": self.last_error,
                "service": service_state,
                "cooling": self._cooling(),
                "gpu_cards": dashboard.gpu_cards(),      # for the card picker in the window and the page
            }

    def _service_state_now(self):
        if time.monotonic() >= self._service_checked:        # asking systemd is slow; do it rarely
            self._service_checked = time.monotonic() + 3.0
            try:
                self._service_state = {"installed": service.installed(), "active": service.active(),
                                       "enabled": service.enabled(), "monitor": service.cooling_monitor_active()}
            except OSError:                                  # no systemd user session around
                self._service_state = {"installed": False, "active": False, "enabled": False, "monitor": False}
        return self._service_state

    def current_settings(self):
        with self.lock:
            return dict(self.config)

    def current_frame(self):
        """(JPEG bytes or None, frame number) of the last frame sent."""
        with self.lock:
            return self.frame, self.frame_no


# -- HTTP ---------------------------------------------------------------------
def make_server(daemon, host="127.0.0.1", port=0):
    """A ThreadingHTTPServer for `daemon` on localhost; port 0 picks a free one."""
    import io

    class Handler(BaseHTTPRequestHandler):
        server_version = "spartacus/2.0"

        def log_message(self, fmt, *args):
            log.debug("%s %s", self.client_address[0], fmt % args)

        # -- plumbing
        def _body(self):
            return self.rfile.read(int(self.headers.get("Content-Length") or 0))

        def _json_body(self):
            data = json.loads(self._body() or b"{}")
            if not isinstance(data, dict):
                raise ValueError("expected a JSON object")
            return data

        def _reply(self, code, body=b"", content_type="text/plain; charset=utf-8", headers=()):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code, obj):
            self._reply(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _from_elsewhere(self):
            """True for requests that a page on another site made the browser send (or a rebinding trick)."""
            port = self.server.server_address[1]
            host = self.headers.get("Host")
            allowed = {f"127.0.0.1:{port}", f"localhost:{port}"} if self.server.loopback_only else set()
            if not host or (self.server.loopback_only and host not in allowed):
                return True
            origins = {f"http://{name}" for name in allowed | {host}}
            if self.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
                return True
            origin = self.headers.get("Origin")
            return origin is not None and origin not in origins

        # -- routes
        def do_GET(self):
            path = urlsplit(self.path).path
            if self._from_elsewhere():
                return self._json(403, {"error": "only pages served from here may talk to the screen"})
            if path == "/":
                self._reply(200, PAGE.encode("utf-8"), "text/html; charset=utf-8")
            elif path in ("/api/status", "/status"):
                self._json(200, daemon.status())
            elif path == "/api/settings":
                self._json(200, daemon.current_settings())
            elif path == "/api/cooling":
                self._json(200, daemon.cooling_status())
            elif path == "/api/frame":
                frame, number = daemon.current_frame()
                if frame is None:
                    return self._json(404, {"error": "the screen is drawing by itself; there is no frame"})
                tag = f'"{number}"'
                if self.headers.get("If-None-Match") == tag:
                    self.send_response(304)
                    self.end_headers()
                else:
                    self._reply(200, frame, "image/jpeg", [("ETag", tag)])
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            if self._from_elsewhere():
                return self._json(403, {"error": "only pages served from here may talk to the screen"})
            url = urlsplit(self.path)
            try:
                self._post(url)
            except NotInstalled as e:
                self._json(409, {"error": str(e)})
            except LookupError as e:
                self._json(409, {"error": str(e)})
            except (ValueError, OSError) as e:                 # bad JSON, bad file, bad value
                self._json(400, {"error": str(e) or type(e).__name__})
            except session.ProtocolError as e:
                self._json(503, {"error": f"screen: {e}"})
            except (session.DeviceLost, usb.LibusbError, PermissionError) as e:
                self._json(503, {"error": str(e)})
            except Exception as e:                             # anything else the request provoked
                log.debug("request %s failed: %s", self.path, repr(e))
                self._json(400, {"error": f"{type(e).__name__}: {e}"})

        def _post(self, url):
            path, query = url.path, parse_qs(url.query)
            if path in ("/api/settings", "/settings"):
                daemon.set_settings(self._json_body())
                self._json(200, daemon.current_settings())
            elif path in ("/api/mode", "/mode"):
                daemon.set_mode(self._json_body().get("mode"))
                self._json(200, daemon.status())
            elif path == "/api/picture":
                data = self._json_body()
                if not data.get("path"):
                    raise ValueError("path is required")
                with Image.open(data["path"]) as image:
                    daemon.show_picture(image, data["path"], data.get("fit"))
                self._json(200, daemon.status())
            elif path == "/frame":                             # the original "push a picture" request
                image = Image.open(io.BytesIO(self._body()))
                image.load()
                daemon.show_picture(image, "", query.get("fit", [None])[0])
                self._json(200, daemon.status())
            elif path in ("/api/text", "/text"):
                daemon.show_text(self._json_body())
                self._json(200, daemon.status())
            elif path == "/api/cooling":
                self._json(200, daemon.set_cooling(self._json_body()))
            elif path == "/zen":
                daemon.set_mode("zen")
                self._json(200, daemon.status())
            elif path == "/api/autostart":
                enabled = self._json_body().get("enabled")
                if not isinstance(enabled, bool):
                    raise ValueError("enabled must be true or false")
                self._need_service()
                if enabled:
                    service.enable()
                else:
                    service.disable()
                self._json(200, daemon.status())
            elif path == "/api/restart":
                self._need_service()
                if not service.active():
                    raise NotInstalled("служба не запущена: перезапускать нечего")
                self._json(200, {"ok": True})
                threading.Thread(target=self._restart_later, daemon=True).start()
            else:
                self._json(404, {"error": "not found"})

        @staticmethod
        def _need_service():
            if not service.installed():
                raise NotInstalled("служба не установлена: запустите install.sh --service")

        @staticmethod
        def _restart_later():
            time.sleep(0.5)                                    # let the answer get out first
            try:
                service.restart()
            except OSError as e:
                log.error("cannot restart the service: %s", e)

    server = ThreadingHTTPServer((host, port), Handler)
    server.loopback_only = host in ("127.0.0.1", "localhost", "::1")   # with another host the caller asked for LAN access
    return server
