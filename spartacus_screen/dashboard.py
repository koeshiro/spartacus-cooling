"""System information dashboard for the SPARTACUS screen, drawn with Pillow.

Reads only /proc and /sys, so it needs no sensor or GPU tools installed.
"""
import glob
import os
import re
import subprocess
import time

from PIL import Image, ImageDraw

from . import protocol, render

BG = (0, 0, 0)
FG = (232, 232, 232)
DIM = (130, 130, 135)
TRACK = (48, 48, 52)
CPU_COLOR = (60, 190, 255)
GPU_COLOR = (255, 150, 60)
RAM_COLOR = (120, 220, 130)
HOT = (255, 70, 60)


def _read_int(path):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def _hwmon():
    """{chip: {"temp1": (label, °C), "fan1": (label, rpm), ...}} for every hwmon chip."""
    chips = {}
    for base in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            with open(os.path.join(base, "name")) as f:
                chip = f.read().strip()
        except OSError:
            continue
        inputs = {}
        for entry in sorted(glob.glob(f"{base}/temp[0-9]_input") + glob.glob(f"{base}/fan[0-9]_input")):
            value = _read_int(entry)
            if not value or value < 0:
                continue
            key = os.path.basename(entry).split("_")[0]
            try:
                with open(entry.replace("_input", "_label")) as f:
                    label = f.read().strip()
            except OSError:
                label = key
            inputs[key] = (label, value / (1000.0 if "temp" in key else 1.0))
        if inputs:
            chips[chip] = inputs
    return chips


def _cpu_times():
    """(total jiffies, idle jiffies) of the whole system, or None."""
    try:
        with open("/proc/stat") as f:
            fields = [int(x) for x in f.readline().split()[1:]]
    except (OSError, ValueError):
        return None
    idle = fields[3] + (fields[4] if len(fields) > 4 else 0)
    return sum(fields), idle


def _net_bytes():
    rx = tx = 0
    for base in glob.glob("/sys/class/net/*"):
        if os.path.basename(base) != "lo":
            rx += _read_int(base + "/statistics/rx_bytes") or 0
            tx += _read_int(base + "/statistics/tx_bytes") or 0
    return rx, tx


def _voltages():
    """{"3.3": V, "5": V, "12": V} from hwmon inputs labelled with the rail (if the board exposes them)."""
    rails = {"+3.3v": "3.3", "+5v": "5", "+12v": "12"}
    volts = {"3.3": None, "5": None, "12": None}
    for entry in glob.glob("/sys/class/hwmon/hwmon*/in[0-9]_input"):
        try:
            with open(entry.replace("_input", "_label")) as f:
                rail = rails.get(f.read().strip().lower())
        except OSError:
            continue
        value = _read_int(entry)
        if rail and value:
            volts[rail] = value / 1000.0
    return volts


def _cpu_freq_ghz():
    values = [v for v in (_read_int(p) for p in glob.glob(
        "/sys/devices/system/cpu/cpu[0-9]*/cpufreq/scaling_cur_freq")) if v]
    return sum(values) / len(values) / 1e6 if values else None


_GPU_NAMES = {}                     # PCI address -> display name; lspci is slow, so ask once


def _tidy_lspci(line):
    """An lspci line becomes a readable name: the marketing name first, the chip in brackets.

    "03:00.0 VGA compatible controller [0300]: Advanced Micro Devices, Inc. [AMD/ATI]
     Navi 48 [Radeon AI PRO R9700] [1002:7551] (rev c0)"  ->  "AMD Radeon AI PRO R9700 (Navi 48)"
    """
    _, _, tail = line.partition(": ")
    if not tail:
        return None
    tail = re.sub(r"\s*\[[0-9a-fA-F]{4}:[0-9a-fA-F]{4}\]", "", tail)        # PCI id
    tail = re.sub(r"\s*\(rev [0-9a-fA-F.]+\)", "", tail)                    # revision
    for long, short in (("Advanced Micro Devices, Inc. [AMD/ATI]", "AMD"),
                        ("Advanced Micro Devices, Inc.", "AMD"),
                        ("NVIDIA Corporation", "NVIDIA"), ("Intel Corporation", "Intel")):
        if tail.startswith(long):
            tail = short + tail[len(long):]
            break
    model = re.fullmatch(r"(.*?) \[(.+?)\]", tail.strip())
    if model:
        head, bracket = model.group(1).strip(), model.group(2).strip()
        vendor, _, chip = head.partition(" ")
        return f"{vendor} {bracket}" + (f" ({chip})" if chip else "")
    return tail.strip() or None


def _gpu_name(pci):
    """The card's name from lspci's database ("AMD Radeon …"), or None if it is unknown."""
    if pci not in _GPU_NAMES:
        try:
            line = subprocess.run(["lspci", "-s", pci], capture_output=True, text=True,
                                  timeout=3).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            line = ""
        _GPU_NAMES[pci] = _tidy_lspci(line)
    return _GPU_NAMES[pci]


def _card_entries():
    """[{pci, name, busy, temp, fan}] of every card that reports gpu_busy_percent.

    `pci` is the PCI address from the device link — the stable identifier for
    the settings (card0/card1 numbering and hwmon numbering are not)."""
    entries = []
    for device in sorted(glob.glob("/sys/class/drm/card[0-9]*/device")):
        busy = _read_int(os.path.join(device, "gpu_busy_percent"))
        if busy is None:
            continue                    # connectors and writeback nodes have no card behind them
        temp = fan = None
        for hw in sorted(glob.glob(os.path.join(device, "hwmon", "hwmon*"))):
            value = _read_int(os.path.join(hw, "temp1_input"))
            temp = value / 1000 if value is not None else None
            fan = _read_int(os.path.join(hw, "fan1_input"))
            if temp is not None or fan is not None:
                break
        pci = os.path.basename(os.path.realpath(device))
        entries.append({"pci": pci, "name": _gpu_name(pci), "busy": busy, "temp": temp, "fan": fan})
    return entries


def gpu_cards():
    """The GPU cards of this machine for the settings list."""
    return _card_entries()


def _gpu_stats(pci=None):
    """(load %, temperature °C, fan rpm) of the chosen GPU card.

    With `auto` (None) the busiest card wins — a machine can have a processor
    iGPU and a discrete one, and the panel should follow the card that does
    the work; a fan breaks the tie while both idle. A card picked by its PCI
    address that is absent right now (replug, boot change) falls back to the
    busiest one."""
    entries = _card_entries()
    chosen = next((entry for entry in entries if entry["pci"] == pci), None)
    if chosen is None:
        chosen = max(entries, key=lambda e: (e["busy"], 1 if e["fan"] else 0), default=None)
    if chosen is None:
        return None, None, None
    return chosen["busy"], chosen["temp"], chosen["fan"]


def human_rate(rate):
    if rate is None:
        return "--"
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if rate < 1000 or unit == "GB/s":
            return f"{rate:.0f} {unit}" if unit == "B/s" else f"{rate:.1f} {unit}"
        rate /= 1000
    return "--"


class Sampler:
    """Rates need two samples, so the first sample has none."""

    def __init__(self, gpu_card="auto"):
        self.gpu_card = gpu_card            # which card the panel follows: "auto" or a PCI address
        self.last_time = time.monotonic()
        self.last_cpu = _cpu_times()
        self.last_net = _net_bytes()

    def sample(self):
        now = time.monotonic()
        dt = max(now - self.last_time, 1e-3)
        cpu, net = _cpu_times(), _net_bytes()
        stats = {"cpu_usage": None, "net_down": None, "net_up": None, "time": time.localtime()}
        if cpu and self.last_cpu:
            total, idle = cpu[0] - self.last_cpu[0], cpu[1] - self.last_cpu[1]
            stats["cpu_usage"] = max(0.0, min(1.0, 1.0 - idle / total)) if total > 0 else 0.0
        stats["net_down"] = max(0, net[0] - self.last_net[0]) / dt
        stats["net_up"] = max(0, net[1] - self.last_net[1]) / dt
        self.last_time, self.last_cpu, self.last_net = now, cpu, net

        chips = _hwmon()
        cpu_chip = chips.get("k10temp") or chips.get("coretemp") or {}
        stats["cpu_temp"] = next((value for key, (_, value) in cpu_chip.items() if "temp" in key), None)
        stats["cpu_freq"] = _cpu_freq_ghz()
        stats["gpu_usage"], stats["gpu_temp"], stats["gpu_fan"] = _gpu_stats(self.gpu_card)
        # board and CPU fans; the GPU fan is shown under the GPU gauge already
        stats["fans"] = [(label, value) for name, chip in chips.items() if name not in ("amdgpu", "nouveau")
                         for key, (label, value) in chip.items() if "fan" in key]
        stats["volts"] = _voltages()
        stats["mem_total"] = stats["mem_used"] = None
        try:
            with open("/proc/meminfo") as f:
                info = dict((line.split(":")[0], int(line.split()[1]) * 1024) for line in f)
            stats["mem_total"], stats["mem_used"] = info["MemTotal"], info["MemTotal"] - info["MemAvailable"]
        except (OSError, ValueError, KeyError, IndexError):
            pass
        return stats


def _temperature(value, hot):
    if value is None:
        return "--°C", DIM
    return f"{value:.0f}°C", HOT if value >= hot else FG


WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _date(now):
    return f"{WEEKDAYS[now.tm_wday]}, {now.tm_mday} {MONTHS[now.tm_mon - 1]}"


def _centered_text(draw, center_x, top, text, f, fill):
    w = draw.textbbox((0, 0), text, font=f)[2]
    draw.text((center_x - w / 2, top), text, font=f, fill=fill)


def _gauge(draw, center, radius, ratio, color, label, value, caption, caption_color):
    """A 270 degree arc with the value inside and a caption below."""
    x, y = center
    box = (x - radius, y - radius, x + radius, y + radius)
    draw.arc(box, 135, 405, fill=TRACK, width=18)
    if ratio:
        draw.arc(box, 135, 135 + 270 * min(ratio, 1.0), fill=color, width=18)
    _centered_text(draw, x, y - 64, label, render.font(20, True), DIM)
    _centered_text(draw, x, y - 28, value, render.font(46, True), FG)
    _centered_text(draw, x, y + 30, caption, render.font(17), caption_color)


def draw(stats):
    """One 480x480 dashboard frame."""
    width, height = protocol.PANEL_SIZE
    image = Image.new("RGB", (width, height), BG)
    draw = ImageDraw.Draw(image)

    _centered_text(draw, width / 2, 22, time.strftime("%H:%M", stats["time"]), render.font(64, True), FG)
    _centered_text(draw, width / 2, 92, _date(stats["time"]), render.font(20), DIM)

    cpu = stats["cpu_usage"]
    temp, color = _temperature(stats["cpu_temp"], hot=85)
    _gauge(draw, (128, 250), 92, cpu, CPU_COLOR, "CPU", f"{cpu * 100:.0f}%" if cpu is not None else "--", temp, color)
    if stats["cpu_freq"]:
        _centered_text(draw, 128, 362, f"{stats['cpu_freq']:.1f} GHz", render.font(18), DIM)

    gpu = stats["gpu_usage"]
    gtemp, gcolor = _temperature(stats["gpu_temp"], hot=90)
    _gauge(draw, (352, 250), 92, gpu / 100.0 if gpu is not None else None, GPU_COLOR, "GPU",
           f"{gpu}%" if gpu is not None else "--", gtemp, gcolor)
    if stats["gpu_fan"]:
        _centered_text(draw, 352, 362, f"{stats['gpu_fan']:.0f} rpm", render.font(18), DIM)

    if stats["mem_total"]:
        used, total = stats["mem_used"], stats["mem_total"]
        _centered_text(draw, width / 2, 386, f"RAM  {used / 2**30:.1f} / {total / 2**30:.0f} GB", render.font(18), FG)
        draw.rounded_rectangle((40, 412, width - 40, 426), radius=7, fill=TRACK)
        fill_width = max(14, (width - 80) * used / total)
        draw.rounded_rectangle((40, 412, 40 + fill_width, 426), radius=7, fill=RAM_COLOR)

    _centered_text(draw, width / 2, 434, f"↓ {human_rate(stats['net_down'])}    ↑ {human_rate(stats['net_up'])}",
                   render.font(18), DIM)
    line = _bottom_line(stats)
    if line:
        _centered_text(draw, width / 2, 460, line, render.font(16), DIM)
    return image


def _bottom_line(stats):
    """The pump of the cooler first, then the fans the motherboard reports."""
    parts = []
    pump = stats.get("pump")                       # (rpm, duty) while the hub answers; None otherwise
    if pump is not None:
        parts.append(f"Помпа {pump[0]:.0f} · {pump[1]:.0f}%")
    parts += [f"{label} {rpm:.0f}" for label, rpm in stats["fans"][:3 - len(parts)]]
    return "   ".join(parts)


def zen_command(stats):
    """The sensor command for the screen's own info page, from one sample.

    Values this machine does not expose (rail voltages without a Super I/O
    driver, cooler fans that are connected to the Linker hub instead of the
    motherboard) are sent as zero.
    """
    pump = stats.get("pump")
    fans = [rpm for _, rpm in stats["fans"] if rpm > 0]
    return protocol.zen_command(
        cpu_temperature=stats["cpu_temp"] or 0,
        cpu_usage=(stats["cpu_usage"] or 0) * 100,
        ram_usage=(stats["mem_used"] or 0) / (stats["mem_total"] or 1) * 100,
        volt_3_3=stats["volts"]["3.3"] or 0,
        volt_5=stats["volts"]["5"] or 0,
        volt_12=stats["volts"]["12"] or 0,
        cpu_clock=(stats["cpu_freq"] or 0) * 1000,      # MHz
        fan_rpm=fans[0] if fans else 0,
        pump_rpm=pump[0] if pump else (fans[1] if len(fans) > 1 else 0),
    )


def samples(interval=1.0, gpu_card="auto"):
    """Yields (stats, interval) at a steady rate until interrupted."""
    sampler = Sampler(gpu_card=gpu_card)
    while True:
        start = time.monotonic()
        yield sampler.sample(), interval
        time.sleep(max(0.0, interval - (time.monotonic() - start)))
