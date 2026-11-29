"""Cooling logic and the controller's behaviour on a fake hub; no hardware, no real log."""
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spartacus_screen import cooling, hub  # noqa: E402

FAILED = []
TEMPERATURE = {"value": None}             # what the fake machine reports
ON = cooling.merged(cooling.DEFAULTS, {"enabled": True})


def check(name, got, want):
    if got != want:
        FAILED.append(name)
    print(f"{'FAIL' if got != want else 'ok  '} {name}" + ("" if got == want else f": got {got!r}, want {want!r}"))


def raises(function):
    try:
        function()
    except ValueError:
        return True
    return False


class FakeHub:
    """Records the control states it is given and answers with tachometers."""

    def __init__(self, strict_status=False):
        self.fd = None
        self.path = "/dev/hidrawFAKE"
        self.reports = []
        self.rpm = {"pump": 3300, "aio": 0, "ext1": 0, "ext2": 0}
        self.fail_open = False
        self.fail_apply = False

    def open(self, path=None):
        if self.fail_open:
            raise hub.HubError("hub 3633:002d is not connected")
        self.fd = 99

    def close(self):
        self.fd = None

    def apply(self, duties, motherboard=False):
        self.reports.append((tuple(duties), motherboard))
        if self.fail_apply:
            raise hub.HubError("the hub did not answer")
        return dict(self.rpm)


class Controller:
    """A controller driven by hand, one cycle per call, at the temperature last given."""

    def __init__(self, notes):
        self.notes = notes
        self.c = None

    def start(self, temperature, config=ON):
        TEMPERATURE["value"] = temperature
        self.c = cooling.Cooling(config, notifier=lambda title, body: self.notes.append((title, body)))
        self.cycle()

    def cycle(self):
        self.c._cycle()

    def settle(self):
        """Pretends the fan duties already came down to the curve: no real waiting."""
        for smoother in self.c.smooth.values():
            smoother.reset(40)
        self.cycle()


def main():
    # -- curves and smoothing ---------------------------------------------------
    curve = [[40, 30], [60, 50], [80, 100]]
    check("curve below the first point", cooling.curve_duty(curve, 20), 30)
    check("curve on a point", cooling.curve_duty(curve, 60), 50)
    check("curve between points", cooling.curve_duty(curve, 70), 75)
    check("curve above the last point", cooling.curve_duty(curve, 95), 100)

    smooth = cooling.DutySmoother(start=40)
    check("rises at once", smooth.step(90, 0), 90.0)
    check("does not fall before the delay", smooth.step(40, 5), 90.0)
    check("still waiting a second before the delay", smooth.step(40, 19), 90.0)
    check("falls once the delay is over", smooth.step(40, 20), 87.0)
    check("falls step by step", [smooth.step(40, 22), smooth.step(40, 24)], [84.0, 81.0])
    check("a rise resets the fall timer", smooth.step(95, 30), 95.0)
    check("the timer starts again from zero", smooth.step(40, 44), 95.0)
    smooth.reset(60)
    check("reset", smooth.value, 60.0)

    # -- settings ---------------------------------------------------------------
    check("default settings are valid", cooling.check_config(cooling.DEFAULTS) != {}, True)
    check("preset max is the user's choice for the pump", cooling.preset("max")["pump"],
          {"mode": "fixed", "duty": 100, "curve": cooling.MONITOR_CURVE})
    for name in cooling.PRESETS:
        check(f"preset {name} is valid", cooling.check_config({"channels": cooling.preset(name)}) != {}, True)
    check("bad preset", raises(lambda: cooling.preset("turbo")), True)
    check("pump duty below the floor", raises(lambda: cooling.check_config({"channels": {"pump": {"duty": 20}}})), True)
    check("pump curve point below the floor",
          raises(lambda: cooling.check_config({"channels": {"pump": {"curve": [[40, 20], [80, 100]]}}})), True)
    check("fan duty may be zero", cooling.check_config({"channels": {"aio": {"duty": 0}}}), {"channels": {"aio": {"duty": 0}}})
    check("temperatures must increase", raises(lambda: cooling.check_config({"channels": {"aio": {"curve": [[60, 20], [40, 100]]}}})), True)
    check("one point is no curve", raises(lambda: cooling.check_config({"channels": {"aio": {"curve": [[60, 20]]}}})), True)
    check("unknown key", raises(lambda: cooling.check_config({"turbo": True})), True)
    check("unknown channel", raises(lambda: cooling.check_config({"channels": {"cpu": {"duty": 50}}})), True)
    check("unknown channel setting", raises(lambda: cooling.check_config({"channels": {"aio": {"min": 5}}})), True)
    check("threshold ranges", [raises(lambda: cooling.check_config({"warn_temp": k})) for k in (20, 101, "80")], [True, True, True])
    check("a duty is a whole number of percent", cooling.check_config({"channels": {"aio": {"duty": 55.4}}})["channels"]["aio"]["duty"], 55)
    updated = cooling.merged(ON, {"channels": {"pump": {"duty": 70}}})
    check("a partial change keeps the rest", updated["channels"]["pump"], {"mode": "fixed", "duty": 70, "curve": cooling.MONITOR_CURVE})
    check("a partial change leaves other channels", updated["channels"]["aio"], cooling.DEFAULTS["channels"]["aio"])
    check("a partial change leaves thresholds", updated["warn_temp"], 80)
    check("a partial change does not touch the original", cooling.DEFAULTS["channels"]["pump"]["duty"], 100)
    curved = cooling.merged(ON, {"channels": {"pump": {"mode": "curve"}}})
    check("mode switch keeps the curve", curved["channels"]["pump"]["mode"], "curve")

    # -- duties -----------------------------------------------------------------
    config = cooling.DEFAULTS
    smooth = {channel: cooling.DutySmoother(start=40) for channel in cooling.CHANNELS}
    check("duties at 45 °C", cooling.duties_for(config, 45, smooth, 0), {"pump": 100, "aio": 40, "ext1": 40, "ext2": 40})
    check("a curve channel follows the temperature at once", cooling.duties_for(config, 95, smooth, 1)["aio"], 100)
    check("no temperature: fail-safe", cooling.duties_for(config, None, smooth, 2), {c: 100 for c in cooling.CHANNELS})
    check("emergency temperature", cooling.duties_for(config, 91, smooth, 3), {c: 100 for c in cooling.CHANNELS})
    check("fixed channel takes its duty at once", cooling.duties_for(updated, 45, smooth, 4)["pump"], 70)
    quiet = cooling.merged(config, {"channels": cooling.preset("quiet")})
    smooth = {channel: cooling.DutySmoother(start=100) for channel in cooling.CHANNELS}
    check("after a fail-safe the fans stay on full first", cooling.duties_for(quiet, 45, smooth, 0)["aio"], 100)
    for step in range(40):                                   # long enough for the slow fall
        cooling.duties_for(quiet, 45, smooth, step * 2)
    check("and come down to the curve slowly", cooling.duties_for(quiet, 45, smooth, 100)["aio"], 40)
    check("the pump in the quiet preset never goes below the floor",
          min(cooling.duties_for(quiet, 20, smooth, step)["pump"] for step in range(200)), 40)

    # -- the controller on a fake hub --------------------------------------------
    tmp = tempfile.mkdtemp()
    saved = (cooling.hub.Hub, cooling.LOG_PATH, cooling.STATUS_PATH, cooling.STATE_DIR,
             cooling.cpu_temperature, cooling.other_writer_running)
    fake = FakeHub()
    notes = []
    cooling.hub.Hub = lambda strict_status=False: fake
    cooling.STATE_DIR = tmp
    cooling.LOG_PATH = os.path.join(tmp, "cooling.log")
    cooling.STATUS_PATH = os.path.join(tmp, "status.json")
    cooling.cpu_temperature = lambda: TEMPERATURE["value"]
    cooling.other_writer_running = lambda: False
    try:
        check("off until switched on", cooling.DEFAULTS["enabled"], False)
        run = Controller(notes)
        run.start(45, config=cooling.DEFAULTS)
        check("off by default: the hub is never opened", (run.c.state, fake.reports, fake.fd), ("off", [], None))
        run.start(45)
        check("connected: state", run.c.state, "ok")
        check("connected: starts with everything on full", fake.reports[-1], ((100, 100, 100, 100), False))
        run.settle()
        check("connected: fans follow the curve once settled", fake.reports[-1], ((100, 40, 40, 40), False))
        check("connected: pump rpm read back", run.c.status["pump"], 3300)
        check("connected: no alert", run.c.status["alert"], "")
        check("connected: modes reported", run.c.status["modes"],
              {"pump": "fixed", "aio": "curve", "ext1": "curve", "ext2": "curve"})
        check("connected: status file", json.load(open(cooling.STATUS_PATH))["duty_pump"], 100)

        TEMPERATURE["value"] = None
        run.cycle()
        check("one failed read is tolerated", run.c.status["failsafe"], False)
        run.c.read_at -= cooling.TEMP_STALE + 1
        run.cycle()
        check("stale temperature: fail-safe", run.c.status["failsafe"], True)
        check("stale temperature: everything to 100 %", fake.reports[-1][0], (100, 100, 100, 100))

        run.start(95)
        check("emergency: everything to 100 %", fake.reports[-1][0], (100, 100, 100, 100))
        check("emergency: flagged", run.c.status["emergency"], True)
        check("emergency: notified", notes[-1], ("Перегрев CPU: 95°C", "все каналы на 100 % — снимите нагрузку"))
        run.cycle()
        check("emergency: not spammed", sum("Перегрев" in n[0] for n in notes), 1)

        run.start(None)
        check("no temperature: fail-safe to 100 %", fake.reports[-1][0], (100, 100, 100, 100))
        check("no temperature: flagged", run.c.status["failsafe"], True)
        check("no temperature: notified", notes[-1][0], "Нет температуры CPU")

        run.start(45)
        run.settle()
        run.c.config = cooling.merged(ON, {"channels": {"pump": {"duty": 60}}})
        run.cycle()
        check("a new pump duty reaches the hub on the next cycle", fake.reports[-1][0][0], 60)
        run.c.config = cooling.merged(ON, {"channels": {"aio": {"duty": 55}}})     # a duty without the mode
        run.cycle()
        check("a duty alone does not switch a curve channel to fixed", fake.reports[-1][0][1], 40)
        run.c.config = cooling.merged(ON, {"channels": {"aio": {"mode": "fixed", "duty": 55}}})
        run.cycle()
        check("a fixed channel takes its duty at once", fake.reports[-1][0][1], 55)
        run.c.config = cooling.merged(ON, {"channels": cooling.preset("max")})
        run.cycle()
        check("preset max: everything fixed at 100 %", fake.reports[-1][0], (100, 100, 100, 100))

        fake.rpm["pump"] = 300
        run.cycle()
        check("slow pump: alert", run.c.status["alert"], "Помпа почти остановилась!")
        check("slow pump: notified", notes[-1][0], "Помпа почти остановилась!")
        fake.rpm["pump"] = 3300
        run.cycle()
        check("pump back to speed: alert gone", run.c.status["alert"], "")

        run.start(82)
        check("high temperature: notified", notes[-1][0], "Высокая температура CPU: 82°C")
        check("high temperature: stays in the status", run.c.status["alert"], "Высокая температура CPU: 82°C")

        run.start(45)
        fake.rpm["unverified"] = "checksum"
        run.cycle()
        check("doubtful reply is passed on", run.c.status.get("unverified"), "checksum")
        del fake.rpm["unverified"]
        run.cycle()
        check("clean reply has no doubts", "unverified" in run.c.status, False)

        fake.fail_apply = True
        run.cycle()
        check("hub failure: state", run.c.state, "error")
        check("hub failure: hub closed", fake.fd, None)
        check("hub failure: last readings kept", run.c.status["pump"], 3300)
        check("hub failure: says why", "did not answer" in run.c.status["detail"], True)
        fake.fail_apply = False
        run.cycle()
        check("recovers by itself", run.c.state, "ok")

        fake.fail_apply, fake.fail_open = True, True         # and then the hub is gone altogether
        run.cycle()
        check("hub gone: state", run.c.state, "error")
        fake.fail_apply = False
        run.cycle()
        check("no hub: state", run.c.state, "no-hub")
        check("no hub: says why", "not connected" in run.c.status["detail"], True)
        check("no hub: hub closed", fake.fd, None)
        run.start(93)
        check("hub away, CPU hot: still alerted", notes[-1][0], "Перегрев CPU: 93°C")
        fake.fail_open = False

        cooling.other_writer_running = lambda: True
        run.c.writer_checked = 0                             # do not wait for the next look
        run.cycle()
        check("another writer on the hub: keeps off", run.c.state, "busy")
        check("another writer on the hub: the hub stays closed", fake.fd, None)
        cooling.other_writer_running = lambda: False
        run.c.writer_checked = 0                             # do not wait for the next look
        run.cycle()
        check("the other program gone: takes over", run.c.state, "ok")

        run.c.config = cooling.merged(ON, {"enabled": False})
        run.cycle()
        check("switched off: hands the hub to the board", fake.reports[-1][1], True)
        check("switched off: state", run.c.state, "off")
        check("switched off: hub closed", fake.fd, None)
        sent = len(fake.reports)
        run.cycle()
        check("switched off: the hub is left alone", len(fake.reports), sent)

        TEMPERATURE["value"] = 45
        run.c = cooling.Cooling(ON, notifier=lambda *alert: None)
        run.c.start()
        deadline = time.monotonic() + 5
        while run.c.state != "ok" and time.monotonic() < deadline:
            time.sleep(0.05)
        check("thread: runs the cycles", run.c.state, "ok")
        run.c.configure(cooling.merged(ON, {"channels": {"pump": {"duty": 60}}}))
        while run.c.status.get("duty_pump") != 60 and time.monotonic() < deadline:
            time.sleep(0.05)
        check("thread: new settings reach the hub without waiting for the timer", run.c.status.get("duty_pump"), 60)
        run.c.close()
        check("thread: stopped", run.c.state, "stopped")
        check("thread: gone", run.c.thread.is_alive(), False)
        check("thread: hub closed", fake.fd, None)

        with open(cooling.LOG_PATH, encoding="utf-8") as f:
            log = f.read()
        check("log has the routine line", "Tctl=45.0 pump=3300" in log, True)
        check("log has the alerts", all(k in log for k in ("ALERT temperature", "ALERT failsafe", "ALERT pump")), True)
        check("log has the state changes", "STATE busy: another program is on the hub" in log and "STATE ok: hub under control" in log, True)
        check("log has the reason", "STATE no-hub: hub not connected (hub 3633:002d is not connected)" in log, True)
    finally:
        cooling.hub.Hub, cooling.LOG_PATH, cooling.STATUS_PATH, cooling.STATE_DIR, cooling.cpu_temperature, cooling.other_writer_running = saved

    if FAILED:
        raise SystemExit(f"{len(FAILED)} check(s) failed: {', '.join(FAILED)}")
    print("all cooling checks passed")


if __name__ == "__main__":
    main()
