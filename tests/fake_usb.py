"""A stand-in for the screen and its USB layer, so tests touch no hardware,
no real daemon and no real settings file."""
import contextlib
import os
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spartacus_screen import cli, client, protocol, settings, usb  # noqa: E402


class FakeUsb:
    """Stands in for usb.Context / usb.Device; records what would go over the wire.

    `ack` emulates what the real screen does with control commands:
    "ok" acknowledges with status 0, "refuse" with status 1, "silent" never answers.
    """

    def __init__(self, writable=True, ack="ok"):
        self.writes = []
        self.writable = writable
        self.serial = "FAKE-SERIAL"
        self.bcd_device = 0x0210
        self.ack = ack
        self.replies = []

    # -- Context ---------------------------------------------------------------
    def list_devices(self, vid, pid):
        return [usb.DeviceInfo("FAKE-SERIAL", 0x0210, "/dev/bus/usb/001/002")]

    def open(self, vid, pid, serial=None):
        if not self.writable:
            raise PermissionError("/dev/bus/usb/001/002 is not writable by this user")
        return "handle", None

    def device(self, ctx, vid, pid, serial=None):
        return self.open(vid, pid, serial) and self

    def _read_serial(self, handle, index):
        return "FAKE-SERIAL"

    def close(self):
        pass

    # -- Device ----------------------------------------------------------------
    def bulk_write(self, endpoint, data, timeout_ms):
        self.writes.append((endpoint, bytes(data)))
        if endpoint == protocol.CMD_ENDPOINT and self.ack != "silent":
            # as captured from the real screen: 44 bytes, checksum is the byte sum plus one
            status = 1 if self.ack == "refuse" else 0
            body = bytes((0x55, 0x2E, data[2], status)) + bytes(38)
            self.replies.append(body + struct.pack("<H", sum(body) + 1))
        return len(data)

    def bulk_read(self, endpoint, length, timeout_ms):
        return self.replies.pop(0) if self.replies else None


def is_command(field, command):
    """The 42-byte command field holds `command` followed by zero padding."""
    return field == command.ljust(42, b"\0")


def decode(writes):
    """Independent decoder of what went to the screen: (commands, images); checks every invariant."""
    commands, images, pending = [], [], None
    for endpoint, data in writes:
        if endpoint == protocol.CMD_ENDPOINT:
            assert len(data) == 46, f"command is {len(data)} bytes"
            assert data[:2] == b"\xAA\x2E" and data[-2:] == struct.pack("<H", sum(data[:-2]) & 0xFFFF)
            commands.append(data[2:-2])                  # the zero-padded 42-byte command field
        else:
            assert endpoint == protocol.IMAGE_ENDPOINT
            assert len(data) % 512 == 0, f"image transfer of {len(data)} bytes is not whole packets"
            for pos in range(0, len(data), 512):
                packet = data[pos:pos + 512]
                if packet.startswith(b"Star"):
                    assert pending is None, "start inside an unfinished image"
                    magic, version, length, checksum, count, reserved = struct.unpack("<4sHIHHH", packet[:16])
                    assert magic == b"Star" and version == 0x0174 and reserved == 0
                    assert packet[16:] == bytes(496), "start packet padding"
                    pending = {"length": length, "checksum": checksum, "count": count, "data": b"", "packets": 0}
                elif packet.startswith(b"trans"):
                    assert pending is not None, "data before start"
                    seq = struct.unpack("<H", packet[5:7])[0]
                    assert seq == pending["packets"] + 1, f"sequence {seq} after {pending['packets']} packets"
                    pending["data"] += packet[7:]
                    pending["packets"] += 1
                elif packet.startswith(b"DCLdfinish"):
                    assert pending is not None, "finish without start"
                    assert packet == b"DCLdfinish" + bytes(502), "finish packet padding"
                    body = pending["data"][:pending["length"]]
                    assert len(body) == pending["length"]
                    assert struct.pack("<H", sum(body) & 0xFFFF) == struct.pack("<H", pending["checksum"]), "checksum"
                    assert pending["count"] == -(-pending["length"] // protocol.CHUNK), "packet count"
                    assert pending["packets"] in (pending["count"], pending["count"] + 1), "packets sent"
                    assert set(pending["data"][pending["length"]:]) <= {0}, "padding is not zero"
                    images.append(body)
                    pending = None
                else:
                    raise AssertionError(f"unexpected packet {packet[:10]!r}")
    assert pending is None, "image stream not finished"
    return commands, images


_REAL_REACHABLE = client.Client.reachable


@contextlib.contextmanager
def isolated():
    """Keeps a test away from the real screen, the real daemon and the real settings file."""
    real = usb.Context, usb.Device, client.Client.reachable, settings.FILE
    settings.FILE = os.path.join(tempfile.mkdtemp(), "config.json")
    client.Client.reachable = lambda self: False           # no daemon out there as far as the CLI knows
    try:
        yield
    finally:
        usb.Context, usb.Device, client.Client.reachable, settings.FILE = real


def allow_daemon():
    """For tests that run a daemon of their own: lets the CLI look for one again.
    The isolated settings point it at the test daemon's port, never at a real one."""
    client.Client.reachable = _REAL_REACHABLE


@contextlib.contextmanager
def fake_usb(fake=None):
    """Routes the USB layer to `fake` (a new FakeUsb by default), isolated from the outside."""
    fake = fake or FakeUsb()
    real_context, real_device = usb.Context, usb.Device
    with isolated():
        usb.Context = lambda: fake                        # one object plays both roles
        usb.Device = fake.device
        try:
            yield fake
        finally:
            usb.Context, usb.Device = real_context, real_device


def run_cli(argv):
    with fake_usb() as fake:
        code = cli.main(argv)
    return code, fake
