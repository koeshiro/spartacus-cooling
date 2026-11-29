"""Frame preparation: fitting images to the panel, fonts, JPEG encoding."""
import io
import os

from PIL import Image, ImageDraw, ImageFont, ImageOps

from . import protocol

FONT_FILES = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans{}.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans{}.ttf",
    "/usr/share/fonts/truetype/ubuntu/Ubuntu{}.ttf",
    "/usr/share/fonts/TTF/DejaVu/DejaVuSans{}.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans{}.ttf",
)
_fonts = {}


def font(size, bold=False):
    """Truetype font of the given size; falls back to Pillow's bitmap font."""
    key = (int(size), bold)
    if key not in _fonts:
        suffix = "-Bold" if bold else ""
        path = next((p.format(suffix) for p in FONT_FILES if os.path.exists(p.format(suffix))), None)
        try:
            _fonts[key] = ImageFont.truetype(path, size) if path else ImageFont.load_default(size)
        except OSError:
            _fonts[key] = ImageFont.load_default(size)
    return _fonts[key]


def fit(image, mode="contain", background=(0, 0, 0)):
    """RGB image of exactly the panel size.

    contain: letterbox, cover: center-crop, stretch: distort.
    """
    image = ImageOps.exif_transpose(image)
    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        base = Image.new("RGBA", image.size, tuple(background) + (255,))
        base.alpha_composite(image.convert("RGBA"))
        image = base
    image = image.convert("RGB")
    size = protocol.PANEL_SIZE
    if mode == "stretch":
        return image.resize(size, Image.LANCZOS)
    if mode == "cover":
        return ImageOps.fit(image, size, Image.LANCZOS)
    if mode != "contain":
        raise ValueError(f"unknown fit mode {mode!r}")
    canvas = Image.new("RGB", size, background)
    inner = ImageOps.contain(image, size, Image.LANCZOS)
    canvas.paste(inner, ((size[0] - inner.width) // 2, (size[1] - inner.height) // 2))
    return canvas


# Pillow's ROTATE_n is counter-clockwise, so a clockwise quarter turn is ROTATE_270
_CLOCKWISE = {90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180, 270: Image.Transpose.ROTATE_90}


def turn(image, degrees):
    """Turns a frame clockwise by 90, 180 or 270 degrees, for a panel mounted sideways."""
    if degrees == 0:
        return image
    return image.transpose(_CLOCKWISE[degrees])


def encode_jpeg(image, quality=protocol.JPEG_QUALITY, rotate=0):
    """The frame as it goes over USB: turned by `rotate` clockwise degrees, then a
    baseline JPEG, as the vendor app gets from canvas.toBuffer('jpg', 100)."""
    out = io.BytesIO()
    turn(image.convert("RGB"), rotate).save(out, "JPEG", quality=quality, optimize=False, progressive=False)
    return out.getvalue()


def text_card(lines, title=None, background=(0, 0, 0), foreground=(235, 235, 235), accent=(70, 200, 255)):
    """A simple text slide sized to the panel; `lines` is a list of (text, size, bold)."""
    width, height = protocol.PANEL_SIZE
    image = Image.new("RGB", (width, height), background)
    draw = ImageDraw.Draw(image)
    margin = 28
    y = margin
    if title:
        draw.text((margin, y), title, font=font(30, True), fill=accent)
        y += 44
        draw.line((margin, y - 10, width - margin, y - 10), fill=(70, 70, 70), width=2)
    for text, size, bold in lines:
        f = font(size, bold)
        while draw.textlength(text, font=f) > width - 2 * margin and len(text) > 1:
            text = text[:-2] + "…"
        draw.text((margin, y), text, font=f, fill=foreground)
        y += size + 10
    return image


def load_frames(path):
    """Yields (RGB image, duration in seconds) for every frame; 0 for a still image."""
    animated = False
    with Image.open(path) as src:
        animated = getattr(src, "n_frames", 1) > 1
        for index in range(getattr(src, "n_frames", 1)):
            src.seek(index)
            duration = src.info.get("duration", 100) / 1000.0 if animated else 0.0
            yield fit(src), max(duration, 0.02)
