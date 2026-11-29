"""The systemd user units the daemon deals with: its own, and the old cooling monitor."""
import os
import subprocess

from .settings import SERVICE

UNIT_FILE = os.path.expanduser(f"~/.config/systemd/user/{SERVICE}")
COOLING_MONITOR = "cooling-monitor.service"     # wrote the whole hub state before the daemon did


def installed():
    return os.path.exists(UNIT_FILE)


def _systemctl(*args, unit=SERVICE, check=True):
    result = subprocess.run(["systemctl", "--user", *args, unit], capture_output=True, text=True, timeout=30)
    if check and result.returncode != 0:
        raise OSError(result.stderr.strip() or f"systemctl {args[0]} failed")
    return result.returncode == 0


def active():
    """Whether the daemon runs under the unit."""
    return _systemctl("is-active", "--quiet", check=False)


def enabled():
    """Whether the unit starts at login."""
    return _systemctl("is-enabled", "--quiet", check=False)


def enable():
    _systemctl("enable")


def disable():
    _systemctl("disable")


def start():
    _systemctl("start")


def restart():
    _systemctl("restart")


# -- the old cooling monitor -----------------------------------------------------
# Every report to the hub is its complete state, so two programs must never write
# to it at once. The monitor keeps its files: enabling its unit again rolls back.

def cooling_monitor_active():
    """Whether the old cooling monitor runs (and owns the hub while it does)."""
    return _systemctl("is-active", "--quiet", check=False, unit=COOLING_MONITOR)


def retire_cooling_monitor():
    """Stops the old cooling monitor for good. True when its unit existed."""
    return _systemctl("disable", "--now", check=False, unit=COOLING_MONITOR)
