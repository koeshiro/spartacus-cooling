"""Checks of the Linker hub report against the report of the cooling monitor
that ran on the real hub for days, without touching any device."""
import importlib.util
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spartacus_screen import hub  # noqa: E402

MONITOR = os.path.expanduser("~/.local/share/cooling-monitor/cooling_monitor.py")
FAILED = []


def check(name, got, want):
    if got != want:
        FAILED.append(name)
    print(f"{'FAIL' if got != want else 'ok  '} {name}" + ("" if got == want else f": got {got!r}, want {want!r}"))


def status_like(report, pump=2583, aio=0, ext1=0, ext2=0):
    """A status report built the way the hub's answers are laid out."""
    reply = bytearray(report)
    for index, rpm in enumerate((pump, aio, ext1, ext2)):
        reply[29 + index * 2:31 + index * 2] = rpm.to_bytes(2, "big")
    reply[37] = hub.sum8(reply[1:37])
    return bytes(reply)


def main():
    # captured from the monitor's build_report(40, 100) on this machine
    monitor_report = bytes.fromhex(
        "10 68 05 02 20 08 01 0a ff 00 ff fa 0a 00 00 ff 01 64 00 01 28 00 01 28 00 01 28 00 01 "
        "00 00 00 00 00 00 00 00 84 16" + " 00" * 25)
    check("size", len(monitor_report), 64)
    check("report equals the monitor's report", hub.build_report((100, 40, 40, 40)), monitor_report)

    if os.path.exists(MONITOR):                     # the monitor itself, when it is still installed
        spec = importlib.util.spec_from_file_location("cooling_monitor", MONITOR)
        monitor = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(monitor)
        for pump, fans in ((40, 40), (85, 73), (100, 0), (40, 100)):
            check(f"report equals the monitor's for pump {pump}, fans {fans}",
                  hub.build_report((pump, fans, fans, fans)), monitor.build_report(fans, pump))
    else:
        print("skip monitor comparison (cooling_monitor.py is not installed)")

    report = hub.build_report((55, 70, 0, 100))
    check("duty bytes in channel order", [report[17 + 3 * i] for i in range(4)], [55, 70, 0, 100])
    check("ramp stays zero", [report[18 + 3 * i] for i in range(4)], [0, 0, 0, 0])
    check("all channels follow software", [report[19 + 3 * i] for i in range(4)], [1, 1, 1, 1])
    check("software fan source", report[16], 1)
    check("checksum in byte 37", report[37], sum(report[1:37]) & 0xFF)
    check("marker in byte 38", report[38], 0x16)
    check("tail is zero", report[39:], bytes(25))
    check("pump never below the floor", hub.build_report((0, 50, 50, 50))[17], 40)
    check("fan channels may be switched off", [hub.build_report((60, 0, 0, 0))[17 + 3 * i] for i in (1, 2, 3)], [0, 0, 0])

    handed = hub.build_report((60, 40, 40, 40), motherboard=True)
    check("motherboard: fan source byte", handed[16], 0)
    check("motherboard: pump, aio, ext1 follow the board, ext2 stays software",
          [handed[19 + 3 * i] for i in range(4)], [0, 0, 0, 1])
    check("motherboard: duties and floor are kept", [handed[17 + 3 * i] for i in range(4)], [60, 40, 40, 40])
    check("motherboard: checksum follows", handed[37], sum(handed[1:37]) & 0xFF)

    for bad in ((40, -1, 0, 0), (40, 101, 0, 0), (40, 50.5, 0, 0), (40, True, 0, 0), (40, 50, 0)):
        try:
            hub.build_report(bad)
        except ValueError:
            pass
        else:
            FAILED.append(f"duties {bad} should be rejected")
            print(f"FAIL duties {bad} should be rejected")
    check("bad duties are rejected", len(FAILED), 0)

    good = status_like(report, pump=2586, aio=1234, ext1=300, ext2=65535)
    check("tachometers by channel", hub.parse_status(good), {"pump": 2586, "aio": 1234, "ext1": 300, "ext2": 65535})
    check("nothing to doubt", "unverified" in hub.parse_status(good), False)
    check("checksum error is reported, not fatal", hub.parse_status(_with(report, 37, 0))["unverified"], "checksum")
    check("checksum error is fatal when strict", raises(lambda: hub.parse_status(_with(report, 37, 0), strict=True)), True)
    check("marker error is reported", hub.parse_status(_with(report, 38, 0))["unverified"], "marker")
    both = bytearray(report)
    both[37] = both[38] = 0
    check("both at once", hub.parse_status(bytes(both))["unverified"], "checksum, marker")
    check("wrong header is fatal", raises(lambda: hub.parse_status(_with(report, 5, 0))), True)
    check("short reply is fatal", raises(lambda: hub.parse_status(good[:63])), True)
    check("noise is fatal", raises(lambda: hub.parse_status(bytes(64))), True)

    if FAILED:
        raise SystemExit(f"{len(FAILED)} check(s) failed: {', '.join(FAILED)}")
    print("all hub checks passed")


def _with(report, offset, value):
    """`report` with the byte at `offset` replaced by `value`."""
    reply = bytearray(report)
    reply[offset] = value
    return bytes(reply)


def raises(function):
    try:
        function()
    except hub.HubError:
        return True
    return False


if __name__ == "__main__":
    main()
