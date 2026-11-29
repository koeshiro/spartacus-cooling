"""Wire protocol of the DeepCool SPARTACUS screen (USB 3633:0027).

Recovered statically from the vendor's native addon `resources/L086/index.node`
(Rust + rusb) in DeepCool 1.2.16, and from the app's own JavaScript for the
device-specific commands. The screen is write-only: nothing is ever read back.

Image stream, endpoint 0x02, every transfer exactly 512 bytes:
    "Star" 0x0174 <len:u32> <checksum:u16> <packet_count:u16> 0x0000, zero padding
    "trans" <seq:u16> 505 bytes of JPEG (zero padded), seq starts at 1
    "DCLdfinish", zero padding
Control commands, endpoint 0x04, 46 bytes:
    0xAA 0x2E <command, zero padded to 42 bytes> <checksum:u16>
Each one is acknowledged on endpoint 0x83 within a few milliseconds (a command
with a wrong checksum is dropped silently):
    0x55 0x2E <command> <status: 0 = accepted> 38 zero bytes <checksum + 1:u16>
Image packets are not acknowledged.
"""
import math
import struct

VID = 0x3633
PID = 0x0027

IMAGE_ENDPOINT = 0x02   # first bulk OUT endpoint: image stream
CMD_ENDPOINT = 0x04     # second bulk OUT endpoint: control commands
REPLY_ENDPOINT = 0x83   # bulk IN: the screen acknowledges every control command
IMAGE_TIMEOUT_MS = 30_000
CMD_TIMEOUT_MS = 1_000
REPLY_TIMEOUT_MS = 300  # acknowledgements come within ~5 ms

PACKET_SIZE = 512       # wMaxPacketSize of both OUT endpoints
CHUNK = 505             # JPEG bytes per data packet (7 + 505 = one packet)
MAX_COMMAND = 42
MAX_IMAGE = CHUNK * 0xFFFF   # the packet count is a 16-bit field

START_MAGIC = b"Star"
START_VERSION = 0x0174
DATA_MAGIC = b"trans"
FINISH_MAGIC = b"DCLdfinish"
COMMAND_MAGIC = b"\xAA\x2E"
REPLY_MAGIC = b"\x55\x2E"
REPLY_SIZE = 44

# What the vendor app sends (DeepCool 1.2.16, services for the "L086" screen)
CMD_ENTER_IMAGE_MODE = b"\x05\x01"   # show the JPEG stream that follows
CMD_ENTER_ZEN_MODE = b"\x05\x00"     # built-in animation; stops the image stream

# Zen mode: the screen draws its own info page from the numbers the app feeds it
# once a second: command 0x01 followed by nine values of three bytes each.
CMD_SENSOR_DATA = 0x01
ZEN_FIELDS = ("cpu_temperature", "cpu_usage", "ram_usage", "volt_3_3", "volt_5", "volt_12",
              "cpu_clock", "fan_rpm", "pump_rpm")

PANEL_SIZE = (480, 480)  # the app renders into a 480x480 canvas
JPEG_QUALITY = 100       # canvas.toBuffer("jpg", 100)


def _checksum(data):
    return sum(data) & 0xFFFF


def start_packet(image):
    """Header packet: magic, total size, checksum and packet count of the image."""
    count = -(-len(image) // CHUNK)
    header = START_MAGIC + struct.pack("<HIHHH", START_VERSION, len(image), _checksum(image), count, 0)
    return header.ljust(PACKET_SIZE, b"\0")


def data_packets(image):
    """Yields 512-byte packets: 'trans', 1-based sequence number, JPEG chunk zero-padded.

    As in the vendor code, the stream always ends with one padded packet: when
    the image size is a multiple of CHUNK (or empty) that packet is all zeros
    and carries sequence number packet_count + 1.
    """
    full, remainder = divmod(len(image), CHUNK)
    for seq in range(1, full + 1):
        yield DATA_MAGIC + struct.pack("<H", seq) + image[(seq - 1) * CHUNK:seq * CHUNK]
    yield (DATA_MAGIC + struct.pack("<H", full + 1) + image[full * CHUNK:]).ljust(PACKET_SIZE, b"\0")


def finish_packet():
    return FINISH_MAGIC.ljust(PACKET_SIZE, b"\0")


def command_packet(command):
    """46 bytes: 0xAA 0x2E, command zero-padded to 42 bytes, checksum."""
    if not 1 <= len(command) <= MAX_COMMAND:
        raise ValueError(f"command must contain 1..{MAX_COMMAND} bytes, got {len(command)}")
    body = COMMAND_MAGIC + bytes(command).ljust(MAX_COMMAND, b"\0")
    return body + struct.pack("<H", _checksum(body))


def parse_reply(data):
    """(command, status) of an acknowledgement, or None if `data` is not a valid one."""
    if len(data) != REPLY_SIZE or not data.startswith(REPLY_MAGIC):
        return None
    if struct.unpack("<H", data[-2:])[0] != (_checksum(data[:-2]) + 1) & 0xFFFF:
        return None
    return data[2], data[3]


def encode_zen_value(value):
    """Three bytes as the app's decToByte3Array(value): integer part as u16 LE,
    then the first two decimal digits (48.37 -> 30 00 25)."""
    hundredths = math.floor(value * 100 + 0.5)        # toFixed(2) rounds half up
    whole, decimals = divmod(hundredths, 100)
    return bytes((whole & 0xFF, (whole >> 8) & 0xFF, decimals))


def zen_command(**values):
    """The 28-byte sensor command of zen mode, in the order of ZEN_FIELDS (pass it to command_packet)."""
    missing = [name for name in ZEN_FIELDS if name not in values]
    if missing:
        raise ValueError(f"missing sensor values: {', '.join(missing)}")
    return bytes((CMD_SENSOR_DATA,)) + b"".join(encode_zen_value(values[n]) for n in ZEN_FIELDS)
