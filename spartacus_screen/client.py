"""Client of the daemon's HTTP API, used by the desktop window and by the CLI commands."""
import json
import urllib.error
import urllib.request

from . import settings


class Error(Exception):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


class Client:
    def __init__(self, port=None):
        self.port = port or settings.load()["port"]
        self.base = f"http://127.0.0.1:{self.port}"

    def _call(self, method, path, body=None, content_type="application/json", timeout=4.0):
        headers = {"Content-Type": content_type} if body is not None else {}
        request = urllib.request.Request(self.base + path, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as e:
            try:
                message = json.loads(e.read() or b"{}").get("error")
            except ValueError:
                message = None
            raise Error(e.code, message or f"HTTP {e.code}") from None

    def _get(self, path):
        return json.loads(self._call("GET", path)[1])

    def _post(self, path, payload):
        return json.loads(self._call("POST", path, json.dumps(payload).encode("utf-8"))[1])

    def reachable(self):
        """True when the daemon answers (it may still be waiting for the screen)."""
        try:
            return self._call("GET", "/api/status", timeout=1.0)[0] == 200
        except (urllib.error.URLError, OSError, Error):
            return False

    def status(self):
        return self._get("/api/status")

    def settings(self):
        return self._get("/api/settings")

    def set_settings(self, **changes):
        return self._post("/api/settings", changes)

    def cooling(self):
        """{"status": what the hub reports, "settings": cooling settings, "presets": names}."""
        return self._get("/api/cooling")

    def set_cooling(self, **changes):
        """A partial change of the cooling settings, or preset=name."""
        return self._post("/api/cooling", changes)

    def set_mode(self, mode):
        return self._post("/api/mode", {"mode": mode})

    def picture(self, path, fit=None):
        return self._post("/api/picture", {"path": path, "fit": fit})

    def text(self, title, lines, size):
        return self._post("/api/text", {"title": title, "lines": lines, "size": size})

    def frame(self):
        """The last frame as JPEG bytes, or None while the screen draws by itself."""
        try:
            return self._call("GET", "/api/frame")[1]
        except Error as e:
            if e.status == 404:
                return None
            raise

    def autostart(self, enabled):
        return self._post("/api/autostart", {"enabled": bool(enabled)})

    def restart(self):
        return self._post("/api/restart", {})
