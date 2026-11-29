"""Offline checks of the packet framing against values taken from the vendor addon."""
import struct
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from spartacus_screen import protocol as p  # noqa: E402
from spartacus_screen import session  # noqa: E402


class FakeDevice:
    """Records writes and answers commands the way the real screen does."""

    def __init__(self):
        self.writes = []
        self.reply = None

    def bulk_write(self, endpoint, data, timeout_ms):
        assert endpoint in (p.IMAGE_ENDPOINT, p.CMD_ENDPOINT)
        self.writes.append((endpoint, bytes(data), timeout_ms))
        if endpoint == p.CMD_ENDPOINT:
            self.reply = bytes((0x55, 0x2E, data[2], 0)) + bytes(38) + struct.pack("<H", 0x55 + 0x2E + data[2] + 1)
        return len(data)

    def bulk_read(self, endpoint, length, timeout_ms):
        assert endpoint == p.REPLY_ENDPOINT
        reply, self.reply = self.reply, None
        return reply


def hexs(b):
    return b.hex(" ")


def check(name, got, want):
    assert got == want, f"{name}:\n  got  {got!r}\n  want {want!r}"
    print(f"ok  {name}")


# --- control command -------------------------------------------------------
# 0xAA 0x2E, 42 zero-padded bytes, u16 checksum of the 44 preceding bytes
check("command [5,1] prefix", hexs(p.command_packet(b"\x05\x01")[:3]), "aa 2e 05")
check("command length", len(p.command_packet(b"\x05\x01")), 46)
check("command [5,1] checksum", hexs(p.command_packet(b"\x05\x01")[-2:]), hexs(struct.pack("<H", 0xAA + 0x2E + 0x05 + 0x01)))
check("command [5,0] checksum", hexs(p.command_packet(b"\x05\x00")[-2:]), hexs(struct.pack("<H", 0xAA + 0x2E + 0x05)))
check("command body zero-padded", p.command_packet(b"\x05\x01")[3:-2], b"\x01" + bytes(40))
for bad in (b"", b"\x01" * 43):
    try:
        p.command_packet(bad)
    except ValueError:
        pass
    else:
        raise AssertionError(f"command of {len(bad)} bytes should be rejected")

# --- image stream ----------------------------------------------------------
image = bytes(range(256)) * 3            # 768 bytes = 1 full chunk + 263 remainder
check("start magic/version", hexs(p.start_packet(image)[:6]), "53 74 61 72 74 01")            # "Star" + u16 0x0174
check("start length", hexs(p.start_packet(image)[6:10]), hexs(struct.pack("<I", len(image))))
check("start checksum", hexs(p.start_packet(image)[10:12]), hexs(struct.pack("<H", sum(image) & 0xFFFF)))
check("start packet count", hexs(p.start_packet(image)[12:14]), hexs(struct.pack("<H", 2)))   # ceil(768/505)
check("start reserved", hexs(p.start_packet(image)[14:16]), "00 00")
check("start size", len(p.start_packet(image)), 512)
check("start padding", p.start_packet(image)[16:], bytes(496))

packets = list(p.data_packets(image))
check("data packet count", len(packets), 2)
check("packet sizes", sorted({len(x) for x in packets}), [512])
check("packet 1 header", hexs(packets[0][:7]), hexs(b"trans" + struct.pack("<H", 1)))
check("packet 1 payload", packets[0][7:], image[:505])
check("packet 2 header", hexs(packets[1][:7]), hexs(b"trans" + struct.pack("<H", 2)))
check("packet 2 payload", packets[1][7:], image[505:] + bytes(505 - 263))
check("finish", p.finish_packet(), b"DCLdfinish" + bytes(502))

# exact multiple of the chunk: the trailing packet is all zeros with seq = count + 1
exact = bytes([7]) * (505 * 2)
packets = list(p.data_packets(exact))
check("exact: packet count", len(packets), 3)
check("exact: header count", p.start_packet(exact)[12:14], struct.pack("<H", 2))
check("exact: last packet", packets[2], b"trans" + struct.pack("<H", 3) + bytes(505))

# --- full frame through the fake device ------------------------------------
fake = FakeDevice()
screen = session.Session()
screen.dev = fake
screen.send(exact)
check("stream order", [w[1][:7] for w in fake.writes],
      [b"\xaa\x2e\x05\x01\x00\x00\x00",                      # enter image mode
       b"Star\x74\x01" + struct.pack("<I", len(exact))[:1], b"trans\x01\x00",
       b"trans\x02\x00", b"trans\x03\x00", b"DCLdfin"])
check("stream endpoints", sorted({w[0] for w in fake.writes[1:]}), [p.IMAGE_ENDPOINT])
screen.zen()
check("zen goes to the command endpoint", (fake.writes[-1][0], fake.writes[-1][1][:3]), (p.CMD_ENDPOINT, b"\xaa\x2e\x05"))

# --- acknowledgements, exactly as captured from the real screen ------------
for captured, want in (
    (bytes.fromhex("55 2e 05 00" + " 00" * 38 + " 89 00"), (0x05, 0)),
    (bytes.fromhex("55 2e 01 00" + " 00" * 38 + " 85 00"), (0x01, 0)),
):
    check(f"reply to {want[0]:#04x}", p.parse_reply(captured), want)
    check(f"reply to {want[0]:#04x} with a bad checksum", p.parse_reply(captured[:-1] + b"\x8a"), None)
check("truncated reply", p.parse_reply(bytes.fromhex("55 2e 05 00" + " 00" * 30)), None)
print("all protocol checks passed")
