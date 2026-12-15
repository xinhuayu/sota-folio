"""Conservative palette compression for grayscale ink drawings on light paper."""
from bisect import bisect_right
from io import BytesIO
import re

from PIL import Image, ImageChops, ImageFilter, ImageStat

PALETTES = (
    (0, 40, 84, 127, 169, 205, 233, 255),
    (0, 23, 46, 69, 92, 115, 136, 156, 175, 192, 207, 220, 231, 240, 248, 255),
)


def compress_drawing(data):
    """Return a verified, smaller palette PNG or None. Never resize."""
    with Image.open(BytesIO(data)) as image:
        pixels = image.width * image.height
        if (image.format != "JPEG" or image.mode not in {"L", "RGB"} or pixels > 16_000_000
                or image.getexif().get(274, 1) != 1 or image.info.get("icc_profile")):
            return None
        if image.mode == "RGB":
            r, g, b = image.split()
            if ImageChops.difference(r, g).getbbox() or ImageChops.difference(r, b).getbbox():
                return None
            ink = r
        else:
            ink = image
        histogram = ink.histogram()
        if sum(histogram[240:]) < pixels * .55 or sum(histogram[32:224]) > pixels * .27:
            return None
        mean = ink.filter(ImageFilter.BoxBlur(3))
        if sum(ImageChops.difference(mean, ink).histogram()[20:]) < pixels * .025:
            return None
        # Keep faint strokes that are darker than adjacent paper. Suppress
        # small JPEG fluctuations only in the brightest background.
        darker = ImageChops.subtract(mean, ink)
        strokes = ImageChops.multiply(ink.point(lambda x: 255 if 235 < x < 249 else 0),
                                     darker.point(lambda x: 255 if x > 9 else 0))
        paper = ImageChops.multiply(ink.point(lambda x: 255 if x >= 241 else 0),
                                   darker.point(lambda x: 255 if x < 8 else 0))
        reference = ink.filter(ImageFilter.BoxBlur(2))
        for palette in PALETTES:
            boundaries = [(a + b) / 2 for a, b in zip(palette, palette[1:])]
            indexes = ink.point([bisect_right(boundaries, x) for x in range(256)])
            last = len(palette) - 1
            indexes.paste(indexes.point(lambda x: min(x, last - 1)), mask=strokes)
            indexes.paste(last, mask=paper)
            candidate = Image.frombytes("P", ink.size, indexes.tobytes())
            candidate.putpalette([v for v in palette for _ in range(3)])
            shading = candidate.convert("L").filter(ImageFilter.BoxBlur(2))
            error = ImageChops.difference(reference, shading)
            if ImageStat.Stat(error).rms[0] > 3.6 or sum(error.histogram()[14:]) > pixels * .001:
                continue
            stream = BytesIO()
            candidate.save(stream, "PNG", bits=4, optimize=True)
            result = stream.getvalue()
            if len(result) >= len(data):
                continue
            with Image.open(BytesIO(result)) as decoded:
                if decoded.size == ink.size and decoded.convert("L").tobytes() == candidate.convert("L").tobytes():
                    return result
    return None


# Accept only the bundled writer's short Ion resource descriptor. The format
# symbol and MIME type must change together when a JPEG becomes a PNG.
_DESCRIPTOR = re.compile(
    rb"\xe0\x01\x00\xea\xde[\x80-\xff]\x01\xaf[\x71-\x74].{1,4}"
    rb"\x01\xa5([\x89-\x8d])resource/(e[0-9A-Fa-f]{1,5})"
    rb"\x01\xa1\x72\x01\x1d(\x03\xa6[\x21-\x24].{1,4}\x03\xa7[\x21-\x24].{1,4})"
    rb"\x01\xa2\x8aimage/jpeg", re.S)


def png_descriptor(body, identifier, cover):
    match = _DESCRIPTOR.fullmatch(body)
    if not match or body[5] - 128 != len(body) - 6:
        return None
    if body[8] - 112 != match.start(1) - 11 or int.from_bytes(body[9:match.start(1)-2], "big") != identifier:
        return None
    if match[1][0] - 128 != len(match[2]) + 9 or match[2].decode() == (cover or "e0"):
        return None
    return (body[:5] + bytes([body[5]-1]) + body[6:match.start(3)-1] + b"\x1c"
            + match[3] + b"\x01\xa2\x89image/png")
