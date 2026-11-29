"""Settings that outlive a single run; the daemon reads them at start."""
import copy
import json
import os
import re

from . import cooling

SERVICE = "spartacus-dashboard.service"           # the user unit that runs the daemon
APP_ID = "io.github.spartacus_screen.SpartacusScreen"
TURNS = (0, 90, 180, 270)                         # clockwise degrees to turn every frame
FITS = ("contain", "cover", "stretch")
MODES = ("dashboard", "sensors", "zen", "picture", "text")

DEFAULTS = {
    "rotate": 0,             # clockwise degrees to turn every frame
    "port": 8787,            # where the daemon listens (localhost only)
    "interval": 1.0,         # seconds between monitor refreshes
    "quality": 85,           # JPEG quality of the monitor frames
    "fit": "contain",        # how a picture is fitted to the panel
    "mode": "dashboard",     # what the daemon shows first
    "picture": "",           # picture file for mode "picture"
    "text": {"title": "", "lines": [], "size": 28},
    "gpu_card": "auto",      # the card the monitor shows: "auto" = the busiest, or a PCI address
    "cooling": cooling.DEFAULTS,       # pump and fan duties of the hub; off until switched on
}

FILE = os.path.expanduser("~/.config/spartacus-screen/config.json")


def check(key, value):
    """The normalized value of setting `key`, or ValueError when it is not valid."""
    def number(low, high, kind):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{key} must be a number")
        if not low <= value <= high:
            raise ValueError(f"{key} must be between {low} and {high}")
        return kind(value)

    if key == "rotate":
        if isinstance(value, bool) or value not in TURNS:
            raise ValueError(f"rotate must be one of {TURNS}")
        return int(value)
    if key == "port":
        return number(1024, 65535, int)
    if key == "interval":
        return number(0.2, 60.0, float)
    if key == "quality":
        return number(30, 100, int)
    if key == "fit":
        if value not in FITS:
            raise ValueError(f"fit must be one of {FITS}")
        return value
    if key == "mode":
        if value not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        return value
    if key == "picture":
        if not isinstance(value, str) or len(value) > 4096:
            raise ValueError("picture must be a file path")
        return value
    if key == "gpu_card":
        if value == "auto":
            return value
        if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]", value.lower()):
            return value.lower()
        raise ValueError("gpu_card must be 'auto' or a PCI address like 0000:13:00.0")
    if key == "text":
        if not isinstance(value, dict):
            raise ValueError("text must be an object with title, lines and size")
        title, lines, size = value.get("title", ""), value.get("lines", []), value.get("size", DEFAULTS["text"]["size"])
        if not isinstance(title, str) or len(title) > 120:
            raise ValueError("title must be text of at most 120 characters")
        if not isinstance(lines, list) or len(lines) > 10 or not all(isinstance(x, str) and len(x) <= 160 for x in lines):
            raise ValueError("lines must be a list of at most 10 strings of at most 160 characters")
        if isinstance(size, bool) or not isinstance(size, int) or not 12 <= size <= 80:
            raise ValueError("size must be an integer between 12 and 80")
        return {"title": title, "lines": list(lines), "size": size}
    if key == "cooling":
        return cooling.check_config(value)         # the valid parts of what was given
    raise ValueError(f"unknown setting {key!r}")


def load():
    """The saved settings merged into the defaults; a missing or damaged file gives the defaults."""
    settings = copy.deepcopy(DEFAULTS)
    try:
        with open(FILE) as f:
            saved = json.load(f)
    except (OSError, ValueError):
        return settings
    for key, value in (saved.items() if isinstance(saved, dict) else ()):
        try:
            if key == "cooling":                   # what was saved is merged into the default channels
                settings["cooling"] = cooling.merged(settings["cooling"], cooling.check_config(value))
            else:
                settings[key] = check(key, value)
        except ValueError:
            continue                    # one damaged field does not take the others down
    return settings


def update(**changes):
    """Checks, saves and returns the settings with `changes` applied (ValueError on a bad value).
    A partial `cooling` change keeps the rest of the cooling settings."""
    changes = {key: check(key, value) for key, value in changes.items()}
    settings = load()
    if "cooling" in changes:
        changes["cooling"] = cooling.merged(settings["cooling"], changes["cooling"])
    settings.update(changes)
    os.makedirs(os.path.dirname(FILE), exist_ok=True)
    with open(FILE, "w") as f:
        json.dump(settings, f, indent=2, ensure_ascii=False)
        f.write("\n")
    return settings
