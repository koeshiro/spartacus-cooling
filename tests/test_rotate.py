"""Rotation of frames for a panel that is mounted sideways, and the saved setting."""
import os
import sys


sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

from spartacus_screen import cli, client, render, settings  # noqa: E402


def check(name, got, want):
    assert got == want, f"{name}: got {got!r}, want {want!r}"
    print(f"ok  {name}")


# a marker in the top-left corner tells where "up" went
size = render.protocol.PANEL_SIZE
image = Image.new("RGB", size, (0, 0, 0))
image.paste((255, 0, 0), (0, 0, 40, 40))
px = lambda im: im.load()  # noqa: E731
check("0: marker stays top-left", px(render.turn(image, 0))[20, 20], (255, 0, 0))
check("90 clockwise: size kept", render.turn(image, 90).size, size)
check("90 clockwise: marker moves to top-right", px(render.turn(image, 90))[size[0] - 20, 20], (255, 0, 0))
check("90 clockwise: top-left is now empty", px(render.turn(image, 90))[20, 20], (0, 0, 0))
check("180: marker bottom-right", px(render.turn(image, 180))[size[0] - 20, size[1] - 20], (255, 0, 0))
check("270: marker bottom-left", px(render.turn(image, 270))[20, size[1] - 20], (255, 0, 0))
check("90 four times is identity", list(px(render.turn(render.turn(render.turn(render.turn(image, 90), 90), 90), 90))[20, 20]), [255, 0, 0])

# encode_jpeg applies the turn (JPEG is lossy, so compare roughly)
decoded = px(Image.open(__import__("io").BytesIO(render.encode_jpeg(image, 95, rotate=90))).convert("RGB"))
check("encode_jpeg turns the frame", [decoded[size[0] - 20, 20][0] > 240, sum(decoded[20, 20]) < 30], [True, True])

# the saved setting: defaults, the `rotate` command, a damaged file
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fake_usb import isolated  # noqa: E402
from spartacus_screen import service  # noqa: E402

with isolated():
    check("no settings yet: rotate 0", settings.load()["rotate"], 0)
    calls = []
    real_active, real_restart = service.active, service.restart
    service.active = lambda: True
    service.restart = lambda: calls.append("restart")
    try:
        check("rotate 90 command (no daemon)", cli.main(["rotate", "90"]), 0)
    finally:
        service.active, service.restart = real_active, real_restart
    check("rotate 90 saved", settings.load()["rotate"], 90)
    check("rotate 90 restarted the service", calls, ["restart"])
    with open(settings.FILE, "w") as f:
        f.write("{not json")
    check("damaged settings file: defaults", settings.load(), settings.DEFAULTS)
    with open(settings.FILE, "w") as f:
        f.write('{"rotate": 45, "interval": "fast", "mode": "picture"}')
    check("invalid fields fall back, valid ones survive", settings.load(), {**settings.DEFAULTS, "mode": "picture"})

    # with the daemon running the turn is applied live, nothing is restarted
    sent, calls = [], []
    real_reachable = client.Client.reachable
    client.Client.reachable = lambda self: True
    real_set, real_active = client.Client.set_settings, service.active
    client.Client.set_settings = lambda self, **kw: sent.append(kw) or {}
    service.active = lambda: calls.append("active") or True
    try:
        check("rotate 270 command (daemon running)", cli.main(["rotate", "270"]), 0)
    finally:
        client.Client.reachable, client.Client.set_settings, service.active = real_reachable, real_set, real_active
    check("rotate 270 went to the daemon", sent, [{"rotate": 270}])
    check("nothing was restarted", calls, [])

    for bad in ({"rotate": 45}, {"interval": 0}, {"quality": True}, {"fit": "squeeze"}, {"mode": "off"}, {"nonsense": 1},
                {"text": {"lines": "one long line"}}, {"port": 80}):
        try:
            settings.check(next(iter(bad)), next(iter(bad.values())))
        except ValueError:
            pass
        else:
            raise AssertionError(f"{bad} should be rejected")
    check("bad values are rejected", True, True)
    check("text is normalized", settings.check("text", {"title": "T", "lines": ["a"], "size": 40}),
          {"title": "T", "lines": ["a"], "size": 40})
print("all rotation and settings checks passed")
