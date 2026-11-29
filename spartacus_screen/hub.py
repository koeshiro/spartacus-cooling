"""Driver of the SPARTACUS Linker hub (USB 3633:002d): pump and fan duties, tachometers.

One 64-byte HID report (id 0x10) is the complete control state, and the hub
only answers when asked: every transfer writes that state and reads back a
64-byte status report carrying the tachometers.

    [0]      report id 0x10
    [1:6]    header 68 05 02 20 08
    [6]      lighting effect (01 = motherboard; ARGB is not touched here)
    [7:16]   lighting parameters
    [16]     fan source: 01 software, 00 motherboard
    [17:29]  four channels x (duty %, ramp, source): pump, aio, ext1, ext2
    [29:37]  tachometers, big-endian u16: pump, aio, ext1, ext2
    [37]     sum of bytes [1:37], lower 8 bits
    [38]     marker 16

The layout was reverse engineered. This module sends byte for byte what the
cooling monitor that ran on this hub for days sends; only the duty bytes vary.
The other fields are not to be experimented with: a report is the whole state.
"""
import os
import select

VID, PID = 0x3633, 0x002D
CHANNELS = ("pump", "aio", "ext1", "ext2")
PUMP_MIN = 40                     # percent: the pump cools the CPU and never goes below this
REPORT_LEN = 64
HEADER = bytes((0x68, 0x05, 0x02, 0x20, 0x08))
MARKER = 0x16
SOFTWARE, MOTHERBOARD = 0x01, 0x00
ANSWER_TIMEOUT = 0.5              # seconds to wait for the status report


class HubError(Exception):
    """The hub is not there, did not answer, or answered something that is no status."""


def sum8(data):
    return sum(data) & 0xFF


def build_report(duties, motherboard=False):
    """The control report for `duties` in percent, in CHANNELS order.

    The pump duty is raised to PUMP_MIN whatever was asked for. With
    `motherboard` the channels follow the motherboard's PWM signal instead of
    these duties (the documented way to hand control back; EXT2 stays software
    by design of the protocol).
    """
    if len(duties) != len(CHANNELS):
        raise ValueError(f"need a duty for each of {', '.join(CHANNELS)}")
    buf = bytearray(REPORT_LEN)
    buf[0] = 0x10
    buf[1:6] = HEADER
    buf[6] = 0x01                                  # lighting: motherboard (ARGB is not touched)
    buf[7] = 0x0A
    buf[8:11] = bytes((0xFF, 0x00, 0xFF))
    buf[11] = 0xFA
    buf[12] = 0x0A
    buf[13:16] = bytes((0x00, 0x00, 0xFF))
    buf[16] = MOTHERBOARD if motherboard else SOFTWARE
    for index, duty in enumerate(duties):
        if isinstance(duty, bool) or not isinstance(duty, int) or not 0 <= duty <= 100:
            raise ValueError(f"{CHANNELS[index]} duty must be an integer 0..100, got {duty!r}")
        follows_board = motherboard and index < len(CHANNELS) - 1
        base = 17 + index * 3
        buf[base:base + 3] = bytes((max(PUMP_MIN, duty) if index == 0 else duty, 0,
                                    MOTHERBOARD if follows_board else SOFTWARE))
    buf[37] = sum8(buf[1:37])
    buf[38] = MARKER
    return bytes(buf)


def parse_status(reply, strict=False):
    """The tachometers (rpm, by channel name) of a status report.

    A reply that is not a status report raises HubError. A wrong checksum or
    marker raises too with `strict`; otherwise it is reported under the key
    "unverified" so the caller can tell trusted tachometers from doubtful ones.
    """
    if len(reply) != REPORT_LEN or reply[1:6] != HEADER:
        raise HubError("the hub answered something that is not a status report")
    big_endian = lambda i: (reply[i] << 8) | reply[i + 1]              # noqa: E731
    tachs = dict(zip(CHANNELS, (big_endian(29), big_endian(31), big_endian(33), big_endian(35))))
    problems = []
    if reply[37] != sum8(reply[1:37]):
        problems.append("checksum")
    if reply[38] != MARKER:
        problems.append("marker")
    if problems and strict:
        raise HubError("status report has a wrong " + " and ".join(problems))
    if problems:
        tachs["unverified"] = ", ".join(problems)
    return tachs


def find_hidraw():
    """The hidraw device of the hub, or None when it is not connected.
    hidraw numbering changes between boots, so match by the USB identifiers."""
    base = "/sys/class/hidraw"
    try:
        names = os.listdir(base)
    except OSError:
        return None
    for name in sorted(names):
        # .../hidraw/hidraw6 -> two directories up is the HID dir 0003:3633:002D.0007
        hid_dir = os.path.basename(os.path.dirname(os.path.dirname(
            os.path.realpath(os.path.join(base, name)))))
        parts = hid_dir.split(":")
        if len(parts) < 3:
            continue
        try:
            if int(parts[1], 16) == VID and int(parts[2].split(".")[0], 16) == PID:
                return os.path.join("/dev", name)
        except ValueError:
            continue
    return None


class Hub:
    """An opened hub.

    Every transfer is a full control state, so there must be exactly one
    writer: nothing else may talk to the hub while this object is open.
    """

    def __init__(self, strict_status=False):
        self.fd = None
        self.path = None
        self.strict = strict_status

    def open(self, path=None):
        """Opens the hub; HubError when it is not connected."""
        self.path = path or find_hidraw()
        if self.path is None:
            raise HubError("hub %04x:%04x is not connected" % (VID, PID))
        try:
            self.fd = os.open(self.path, os.O_RDWR | os.O_NONBLOCK)
        except OSError as e:
            raise HubError(f"cannot open {self.path}: {e}") from None
        self._drain()

    def close(self):
        if self.fd is not None:
            try:
                os.close(self.fd)
            finally:
                self.fd = None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def _drain(self):
        """Throw away reports left unread by an earlier timed-out transfer."""
        while self.fd is not None and select.select([self.fd], [], [], 0)[0]:
            if not os.read(self.fd, REPORT_LEN):
                break

    def apply(self, duties, motherboard=False):
        """Sends the control state for `duties` and returns the tachometers read back."""
        if self.fd is None:
            raise HubError("hub is not open")
        report = build_report(duties, motherboard)
        self._drain()
        try:
            if os.write(self.fd, report) != len(report):
                raise HubError("the hub took less than the whole report")
            if not select.select([self.fd], [], [], ANSWER_TIMEOUT)[0]:
                raise HubError("the hub did not answer")
            reply = os.read(self.fd, REPORT_LEN)
        except OSError as e:
            raise HubError(f"transfer failed: {e}") from None
        return parse_status(reply, strict=self.strict)
