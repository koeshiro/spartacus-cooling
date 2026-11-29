"""Cooling control: pump and fan duties follow the CPU temperature, with fail-safes and alerts.

The rules that matter when something goes wrong:
  * no temperature, or none for a few seconds      -> every channel to 100 %
  * emergency temperature                          -> every channel to 100 %
  * the pump is never driven below hub.PUMP_MIN   -> enforced in the hub driver
  * another program is talking to the hub         -> this controller keeps off it
"""
import json
import os
import subprocess
import threading
import time

from . import hub

CHANNELS = hub.CHANNELS
MODES = ("fixed", "curve")          # a fixed duty, or a curve by CPU temperature
CYCLE = 2.0                         # seconds between hub transfers
LOG_EVERY = 15                      # seconds between routine log lines
LOG_LIMIT = 5 * 1024 * 1024
ALERT_EVERY = 60                    # seconds between repeated desktop alerts
TEMP_STALE = 6.0                    # seconds without a temperature before the fail-safe comes on
FALL_DELAY = 15.0                   # seconds a lower target must hold before a duty comes down
FALL_STEP = 3                       # percent a duty may drop per cycle; rising is immediate
HYSTERESIS = 2                      # percent
WRITER_CHECK = 10.0                 # seconds between looks for another program on the hub

MONITOR_CURVE = [[0, 40], [50, 40], [65, 70], [75, 85], [80, 100]]     # the curve of the old monitor
QUIET_CURVE = [[40, 40], [60, 40], [70, 80], [80, 100]]
STATE_DIR = os.path.expanduser("~/.local/state/cooling-monitor")         # the same log the old monitor kept
LOG_PATH = os.path.join(STATE_DIR, "cooling.log")
STATUS_PATH = os.path.join(STATE_DIR, "status.json")
HWMON = "/sys/class/hwmon"

PRESETS = {
    "max": "Всегда максимум",
    "quiet": "Тише",
    "monitor": "Как у монитора",
}


def _channel(mode, duty, curve=MONITOR_CURVE):
    return {"mode": mode, "duty": duty, "curve": [list(point) for point in curve]}


DEFAULTS = {
    "enabled": False,               # off until switched on: the old cooling monitor may still own the hub
    "channels": {
        "pump": _channel("fixed", 100),            # the pump cools the CPU: full on unless told otherwise
        "aio": _channel("curve", 40),
        "ext1": _channel("curve", 40),
        "ext2": _channel("curve", 40),
    },
    "warn_temp": 80,                # °C: warning
    "emergency_temp": 90,           # °C: everything to 100 %
    "pump_min_rpm": 500,            # below this the pump counts as failing
}


def preset(name):
    """The channel settings of a preset, for all four channels."""
    if name == "max":
        return {channel: _channel("fixed", 100) for channel in CHANNELS}
    if name == "quiet":
        return {channel: _channel("curve", 40, QUIET_CURVE) for channel in CHANNELS}
    if name == "monitor":
        return {channel: _channel("curve", 40, MONITOR_CURVE) for channel in CHANNELS}
    raise ValueError(f"preset must be one of {', '.join(PRESETS)}")


# -- settings -------------------------------------------------------------------
def check_config(value):
    """The valid parts of the cooling settings in `value`, or ValueError."""
    if not isinstance(value, dict):
        raise ValueError("cooling must be an object")
    unknown = set(value) - {"enabled", "channels", "warn_temp", "emergency_temp", "pump_min_rpm"}
    if unknown:
        raise ValueError(f"unknown cooling setting {sorted(unknown)[0]!r}")
    clean = {}
    if "enabled" in value:
        if not isinstance(value["enabled"], bool):
            raise ValueError("enabled must be true or false")
        clean["enabled"] = value["enabled"]
    for key, low, high in (("warn_temp", 50, 100), ("emergency_temp", 60, 100), ("pump_min_rpm", 0, 5000)):
        if key in value:
            number = value[key]
            if isinstance(number, bool) or not isinstance(number, (int, float)) or not low <= number <= high:
                raise ValueError(f"{key} must be a number between {low} and {high}")
            clean[key] = number
    if "channels" in value:
        if not isinstance(value["channels"], dict):
            raise ValueError("channels must be an object")
        clean["channels"] = {}
        for channel, settings in value["channels"].items():
            if channel not in CHANNELS:
                raise ValueError(f"channel must be one of {', '.join(CHANNELS)}")
            if not isinstance(settings, dict):
                raise ValueError(f"settings of {channel} must be an object")
            floor = hub.PUMP_MIN if channel == "pump" else 0
            part = {}
            if "mode" in settings:
                if settings["mode"] not in MODES:
                    raise ValueError(f"mode must be one of {', '.join(MODES)}")
                part["mode"] = settings["mode"]
            if "duty" in settings:
                duty = settings["duty"]
                if isinstance(duty, bool) or not isinstance(duty, (int, float)) or not floor <= duty <= 100:
                    raise ValueError(f"duty of {channel} must be a number between {floor} and 100")
                part["duty"] = int(round(duty))
            if "curve" in settings:
                part["curve"] = _curve(settings["curve"], floor)
            if set(settings) - set(part):
                raise ValueError(f"unknown setting for {channel}: {sorted(set(settings) - set(part))[0]!r}")
            clean["channels"][channel] = part
    return clean


def _curve(points, floor):
    if not isinstance(points, list) or not 2 <= len(points) <= 12:
        raise ValueError("a curve must be a list of 2..12 [temperature, duty] points")
    clean = []
    for point in points:
        if not isinstance(point, (list, tuple)) or len(point) != 2:
            raise ValueError("each point of a curve must be [temperature, duty]")
        temperature, duty = point
        for number, low, high in ((temperature, 0, 100), (duty, floor, 100)):
            if isinstance(number, bool) or not isinstance(number, (int, float)) or not low <= number <= high:
                raise ValueError(f"curve points must have a temperature 0..100 and a duty {floor}..100")
        if clean and temperature <= clean[-1][0]:
            raise ValueError("temperatures in a curve must increase")
        clean.append([temperature, int(round(duty))])
    return clean


def merged(config, changes):
    """`config` with the valid parts of `changes` applied (ValueError when a part is not valid)."""
    changes = check_config(changes)
    result = dict(config)
    result.update({key: value for key, value in changes.items() if key != "channels"})
    channels = {channel: dict(settings) for channel, settings in config["channels"].items()}
    for channel, settings in changes.get("channels", {}).items():
        channels[channel].update(settings)
    result["channels"] = channels
    return result


# -- pure logic -----------------------------------------------------------------
def curve_duty(points, temperature):
    """Duty in percent at `temperature` on a piecewise-linear curve, clamped at both ends."""
    if temperature <= points[0][0]:
        return points[0][1]
    for (t0, d0), (t1, d1) in zip(points, points[1:]):
        if temperature <= t1:
            return d0 + (d1 - d0) * (temperature - t0) / (t1 - t0)
    return points[-1][1]


class DutySmoother:
    """Keeps a duty from jumping up and down: it rises at once and only comes down slowly."""

    def __init__(self, start=100.0):
        self.value = float(start)
        self.lower_since = None

    def step(self, target, now):
        target = float(target)
        if target >= self.value - HYSTERESIS:
            self.value = max(self.value, target)
            self.lower_since = None
        else:
            self.lower_since = self.lower_since if self.lower_since is not None else now
            if now - self.lower_since >= FALL_DELAY:
                self.value = max(target, self.value - FALL_STEP)
        return self.value

    def reset(self, value=100.0):
        self.value, self.lower_since = float(value), None


def duties_for(config, temperature, smooth, now):
    """Duty in percent for every channel; with no temperature, or at the emergency
    temperature, every channel goes to 100 % and stays there until it comes down."""
    if temperature is None or temperature >= config["emergency_temp"]:
        for smoother in smooth.values():
            smoother.reset()
        return {channel: 100 for channel in CHANNELS}
    duties = {}
    for channel in CHANNELS:
        settings = config["channels"][channel]
        if settings["mode"] == "fixed":
            duties[channel] = settings["duty"]
        else:
            duties[channel] = round(smooth[channel].step(curve_duty(settings["curve"], temperature), now))
    return duties


# -- the machine ----------------------------------------------------------------
def cpu_temperature():
    """Tctl from k10temp, found by chip name because hwmon numbering is not stable; None if unreadable."""
    try:
        for name in os.listdir(HWMON):
            try:
                with open(os.path.join(HWMON, name, "name")) as f:
                    if f.read().strip() != "k10temp":
                        continue
                with open(os.path.join(HWMON, name, "temp1_input")) as f:
                    return int(f.read()) / 1000
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return None


def load1():
    try:
        with open("/proc/loadavg") as f:
            return float(f.read().split()[0])
    except (OSError, ValueError):
        return None


def other_writer_running():
    """True while the old cooling monitor, which writes the whole hub state, is running."""
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                cmdline = f.read()
        except OSError:
            continue
        if b"cooling_monitor.py" in cmdline and b"python" in cmdline:
            return True
    return False


def notify(title, body):
    """A desktop notification; failures are not worth stopping for."""
    try:
        subprocess.run(["notify-send", "-u", "critical", "-t", "10000", title, body], timeout=5,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def read_status(max_age=10.0):
    """What the status file says about the hub when it is no older than `max_age` seconds.
    It is written by this controller, or by the old cooling monitor while that one is on duty."""
    try:
        with open(STATUS_PATH, encoding="utf-8") as f:
            status = json.load(f)
        if time.time() - os.path.getmtime(STATUS_PATH) > max_age or not isinstance(status, dict) or "pump" not in status:
            return None
        return status
    except (OSError, ValueError):
        return None


# -- the running controller -----------------------------------------------------
class Cooling:
    """Drives the hub from a thread of its own; `status` is what the window and the panel show.

    `config` is the cooling part of the saved settings. The daemon replaces it
    with one assignment when settings change and calls wake() to apply them now.
    """

    def __init__(self, config, notifier=notify):
        self.config = config
        self.notifier = notifier
        self.hub = hub.Hub(strict_status=True)   # readings from a reply with a wrong checksum are not trusted
        self.state = "stopped"      # stopped, off, ok, no-hub, busy, error
        self.status = {"state": self.state}
        self.wakeup = threading.Event()
        self.stopping = threading.Event()
        self.thread = None
        self.smooth = {channel: DutySmoother() for channel in CHANNELS}
        self.temperature = None
        self.read_at = 0.0
        self.duties = {channel: 100 for channel in CHANNELS}
        self.last_alert = {}
        self.last_log = 0.0
        self.logged_state = "stopped"
        self.last_state_log = 0.0
        self.writer_checked = 0.0
        self.other_writer = False

    # -- life cycle
    def start(self):
        self.thread = threading.Thread(target=self._run, name="cooling", daemon=True)
        self.thread.start()

    def close(self):
        self.stopping.set()
        self.wakeup.set()
        if self.thread:
            self.thread.join(timeout=6)
        self.hub.close()
        self.state = "stopped"
        self.status = {**self.status, "state": "stopped", "detail": ""}

    def wake(self):
        """Run the next cycle now instead of waiting for the timer."""
        self.wakeup.set()

    def configure(self, config):
        """New cooling settings: one assignment, so a cycle never sees them half applied."""
        self.config = config
        self.wake()

    def _run(self):
        self._log(f"{self._time()} cooling controller started (pid {os.getpid()})")
        while not self.stopping.is_set():
            try:
                self._cycle()
            except Exception as e:                          # noqa: BLE001 - the loop must not die
                self._log(f"{self._time()} ERROR cooling cycle: {e!r}")
                self._set_state("error", repr(e))
            self.wakeup.wait(CYCLE)
            self.wakeup.clear()
        self._log(f"{self._time()} cooling controller stopped")

    # -- one cycle
    def _cycle(self):
        now = time.monotonic()
        config = self.config
        temperature = cpu_temperature()             # read even while off: the window shows it
        if temperature is not None:
            self.temperature, self.read_at = temperature, now
        if not config["enabled"]:
            if self.hub.fd is not None:
                self._hand_to_board()
            if self.state != "off":
                self._set_state("off")
                self._write_status()
            else:
                self.status = {**self.status, "tctl": self.temperature}
            return
        stale = self.temperature is None or now - self.read_at > TEMP_STALE
        self.duties = duties_for(config, None if stale else self.temperature, self.smooth, now)
        emergency = self.temperature is not None and self.temperature >= config["emergency_temp"]

        if self.hub.fd is None:
            if self._another_writer(now):
                self._give_up("busy", "", stale, emergency, now)
                return
            try:
                self.hub.open()
            except hub.HubError as e:
                self._give_up("no-hub", str(e), stale, emergency, now)
                return
        try:
            tachs = self.hub.apply([self.duties[channel] for channel in CHANNELS])
        except hub.HubError as e:
            self.hub.close()
            self._log(f"{self._time()} ERROR hub transfer: {e}")
            self._give_up("error", str(e), stale, emergency, now)
            return

        # a whole new dictionary: other threads never see it half up to date
        self.status = {
            **tachs, "state": "ok", "detail": "", "alert": "", "ts": self._time(),
            "tctl": self.temperature, "load1": load1(), "hidraw": self.hub.path,
            "duties": dict(self.duties), "duty_pump": self.duties["pump"], "duty_fans": self.duties["aio"],
            "modes": {channel: config["channels"][channel]["mode"] for channel in CHANNELS},
            "failsafe": stale, "emergency": emergency,
        }
        self.state = "ok"
        self._note_state("ok", now)
        self._alert(tachs["pump"], stale, emergency, now)
        self._write_status()
        if now - self.last_log >= LOG_EVERY:
            self.last_log = now
            self._rotate()
            self._log(f"{self._time()} Tctl={self.temperature if self.temperature is None else round(float(self.temperature), 1)} "
                      f"pump={tachs['pump']} aio={tachs['aio']} ext1={tachs['ext1']} ext2={tachs['ext2']} "
                      f"duty=p{self.duties['pump']}/f{self.duties['aio']} load1={self.status.get('load1')}")

    def _hand_to_board(self):
        """One last report that lets the hub follow the motherboard instead of this controller."""
        try:
            self.hub.apply([self.duties[channel] for channel in CHANNELS], motherboard=True)
        except hub.HubError:
            pass
        self.hub.close()

    def _another_writer(self, now):
        if now >= self.writer_checked:
            self.writer_checked = now + WRITER_CHECK
            self.other_writer = other_writer_running()
        return self.other_writer

    def _set_state(self, state, detail=""):
        """Ends a cycle without new readings; the last good ones stay in the status.
        Returns True when the state was noted (a change, or the periodic reminder)."""
        self.state = state
        self.status = {**self.status, "state": state, "detail": detail, "alert": "", "tctl": self.temperature}
        return self._note_state(state, time.monotonic())

    def _give_up(self, state, detail, stale, emergency, now):
        """Keeps off the hub this cycle; the CPU temperature is still worth an alert."""
        noted = self._set_state(state, detail)
        raised = state != "busy" and self._alert(None, stale, emergency, now)   # the other program alerts by itself
        if noted or raised:                       # no steady trickle of writes while nothing changes
            self._write_status()

    def _note_state(self, state, now):
        """Logs a state when it changes, and every LOG_EVERY seconds while it is not `ok`."""
        if state == self.logged_state and (state == "ok" or now - self.last_state_log < LOG_EVERY):
            return False
        self.logged_state, self.last_state_log = state, now
        reason = {"off": "control is off", "no-hub": "hub not connected", "busy": "another program is on the hub",
                  "error": "hub transfer failed", "ok": "hub under control"}[state]
        self._log(f"{self._time()} STATE {state}: {reason}" + (f" ({self.status['detail']})" if self.status["detail"] else ""))
        return True

    def _write_status(self):
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(STATUS_PATH, "w", encoding="utf-8") as f:
                json.dump(self.status, f)
        except OSError:
            pass

    # -- alerts
    def _alert(self, pump, stale, emergency, now):
        """The alert of this cycle, if there is one; the pump alert needs fresh tachometers.
        Returns True when it went out as a notification."""
        config = self.config
        kind = title = body = ""
        if stale:
            kind, title, body = "failsafe", "Нет температуры CPU", "температура не читается, на все каналы задано 100 %"
        elif emergency:
            kind, title, body = "temperature", f"Перегрев CPU: {self.temperature:.0f}°C", "все каналы на 100 % — снимите нагрузку"
        elif self.temperature is not None and self.temperature >= config["warn_temp"]:
            kind, title, body = "temperature", f"Высокая температура CPU: {self.temperature:.0f}°C", f"помпа {pump} об/мин" if pump is not None else ""
        elif pump is not None and 0 < pump < config["pump_min_rpm"]:
            kind, title, body = "pump", "Помпа почти остановилась!", f"{pump} об/мин"
        if not kind:
            return False
        self.status = {**self.status, "alert": title}
        if now - self.last_alert.get(kind, -1e9) >= ALERT_EVERY:
            self.last_alert[kind] = now
            self._log(f"{self._time()} ALERT {kind}: {body}")
            self.notifier(title, body)
            return True
        return False

    # -- the log
    @staticmethod
    def _time():
        return time.strftime("%Y-%m-%d %H:%M:%S")

    def _log(self, line):
        """One line, flushed and synced: it has to survive a power cut."""
        try:
            os.makedirs(STATE_DIR, exist_ok=True)
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
        except OSError:
            pass

    def _rotate(self):
        try:
            if os.path.getsize(LOG_PATH) > LOG_LIMIT:
                os.replace(LOG_PATH, LOG_PATH + ".1")
        except OSError:
            pass
