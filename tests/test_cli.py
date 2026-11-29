"""End-to-end CLI tests on a fake USB device, with an independent stream decoder."""
import io
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PIL import Image  # noqa: E402

from fake_usb import FakeUsb, decode, fake_usb, is_command, run_cli  # noqa: E402
from spartacus_screen import cli, dashboard, protocol  # noqa: E402


def make_image(path, color, size=(640, 400)):
    Image.new("RGB", size, color).save(path)


def main():
    tmp = tempfile.mkdtemp()
    red, blue = os.path.join(tmp, "red.png"), os.path.join(tmp, "blue.jpg")
    make_image(red, (200, 30, 30))
    make_image(blue, (30, 30, 200), (100, 100))

    # show: image mode command, exactly one frame, zen on exit
    code, fake = run_cli(["show", red, "--zen-on-exit"])
    assert code == 0
    commands, images = decode(fake.writes)
    assert len(commands) == 2 and is_command(commands[0], b"\x05\x01") and is_command(commands[1], b"\x05\x00"), commands
    assert len(images) == 1
    frame = Image.open(io.BytesIO(images[0]))
    assert frame.size == protocol.PANEL_SIZE and frame.format == "JPEG"
    # "contain" letterboxes a 640x400 picture: black bars top and bottom, red in the middle
    px = frame.convert("RGB").load()
    assert px[10, 10] == (0, 0, 0) and px[240, 240][0] > 150 and px[240, 240][1] < 60
    print("ok  show (one still frame, commands 5,1 then 5,0)")

    # two pictures and batching: two frames, packets stay 512-byte aligned
    code, fake = run_cli(["show", red, blue, "--batch", "16", "--fit", "cover"])
    assert code == 0
    commands, images = decode(fake.writes)
    assert len(commands) == 1 and is_command(commands[0], b"\x05\x01") and len(images) == 2
    assert any(len(data) > 512 for _, data in fake.writes), "batching did not join packets"
    print("ok  show two pictures with --batch 16")

    # text, zen
    code, fake = run_cli(["text", "Hello", "world", "--title", "Test"])
    assert code == 0
    commands, images = decode(fake.writes)
    assert len(commands) == 1 and is_command(commands[0], b"\x05\x01")
    assert Image.open(io.BytesIO(images[0])).size == (480, 480)
    fake.writes.clear()
    code, fake = run_cli(["zen"])
    assert code == 0 and decode(fake.writes) == ([b"\x05\x00".ljust(42, b"\0")], [])
    print("ok  text and zen")

    # sensors: zen mode command, then the 28-byte sensor message (0x01, nine 3-byte values)
    sampler = dashboard.Sampler()
    sampler.sample()
    stats = sampler.sample()
    real_samples = dashboard.samples
    dashboard.samples = lambda interval: [(stats, 0)]
    try:
        code, fake = run_cli(["sensors"])
    finally:
        dashboard.samples = real_samples
    assert code == 0
    commands, _ = decode(fake.writes)
    assert len(commands) == 2 and is_command(commands[0], b"\x05\x00"), commands
    sensor = commands[1]
    assert sensor[:1] == b"\x01"
    assert protocol.zen_command(**dict.fromkeys(protocol.ZEN_FIELDS, 0)) == b"\x01" + bytes(27)
    assert len(sensor) == 42 and sensor[28:] == bytes(14), "28 command bytes, then padding"
    print("ok  sensors (zen mode + sensor message)")

    # acknowledgements: a refusal is an error, a few missing ones are tolerated
    with fake_usb(FakeUsb(ack="refuse")) as fake:
        assert cli.main(["zen"]) == 4
    assert fake.replies == [], "the refusal was read"
    with fake_usb(FakeUsb(ack="silent")) as fake:
        assert cli.main(["zen"]) == 0 and len(fake.writes) == 1
    dashboard.samples = lambda interval: [(stats, 0)] * 3
    try:
        with fake_usb(FakeUsb(ack="silent")) as fake:
            assert cli.main(["sensors"]) == 4        # zen + 2 sensor commands, none acknowledged
    finally:
        dashboard.samples = real_samples
    print("ok  acknowledgements (refused -> error, silent tolerated up to three)")

    # no write permission: exit code 2, nothing sent
    with fake_usb(FakeUsb(writable=False)) as fake:
        assert cli.main(["show", red]) == 2
    assert fake.writes == []
    print("ok  permission error is reported cleanly")

    # an animation goes straight to the screen when no daemon runs
    gif = os.path.join(tmp, "anim.gif")
    frames = [Image.new("RGB", (64, 64), (i * 40, 0, 0)) for i in range(3)]
    frames[0].save(gif, save_all=True, append_images=frames[1:], duration=100)
    code, fake = run_cli(["show", gif])
    assert code == 0
    commands, images = decode(fake.writes)
    assert len(images) == 3
    print("ok  animation without the daemon")
    print("all CLI checks passed")


if __name__ == "__main__":
    main()
