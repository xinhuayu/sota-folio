"""Fit oversized KFX pictures to the Kindle screen and keep fine detail readable."""
from io import BytesIO
import re

from PIL import Image, ImageChops, ImageStat

from sota_folio.images import JPEG, PNG

# Largest current Paperwhite panel. A wide picture may use the screen sideways.
SCREEN = (1264, 1680)
# Text, maps and line art keep twice the screen resolution for zooming.
DETAIL_SCALE = 2
WORTHWHILE = .9
MAX_PIXELS = 150_000_000
TILE = 96
DETAIL_RMS = 14

# The bundled writer's short Ion resource record: name, path, format, width,
# height and MIME type. Anything else is left alone.
_RECORD = re.compile(
    rb"\xe0\x01\x00\xea\xde([\x80-\xff])\x01\xaf[\x71-\x74].{1,4}?"
    rb"\x01\xa5[\x89-\x8e]resource/(e[0-9A-Fa-f]{1,5})"
    rb"\x01\xa1\x72\x01(?:\x1c|\x1d)"
    rb"(\x03\xa6([\x21-\x24])(.{1,4}?)\x03\xa7([\x21-\x24])(.{1,4}?))"
    rb"\x01\xa2(?:\x89image/png|\x8aimage/jpeg|\x89image/jpg)", re.S)


def matched_quality(tables):
    """Estimate a JPEG's quality from its brightness table, within 75 to 91.

    Saving at a higher quality than the source only stores its artifacts.
    """
    scale = sum(tables[0]) / 36.88       # The standard table at quality 50 adds up to 3688.
    return max(75, min(91, round(100 - scale / 2 if scale < 100 else 5000 / scale)))


def _integer(value):
    data = value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")
    return bytes([0x20 | len(data)]) + data


def read_record(body):
    """Return (resource name, width, height, match) or None for another layout."""
    match = _RECORD.fullmatch(body)
    if (not match or match[1][0] - 128 != len(body) - 6
            or match[4][0] - 32 != len(match[5]) or match[6][0] - 32 != len(match[7])):
        return None
    return match[2].decode(), int.from_bytes(match[5], "big"), int.from_bytes(match[7], "big"), match


def resized_record(body, size):
    found = read_record(body)
    if found is None:
        return None
    match = found[3]
    dimensions = b"\x03\xa6" + _integer(size[0]) + b"\x03\xa7" + _integer(size[1])
    result = body[:match.start(3)] + dimensions + body[match.end(3):]
    result = result[:5] + bytes([128 + len(result) - 6]) + result[6:]
    check = read_record(result)
    return result if check and check[:3] == (found[0], *size) else None


def _target(size, multiple=1):
    """Size within the screen box, or None when shrinking would gain little."""
    width, height = size
    box = sorted(SCREEN, reverse=width > height)
    scale = min(box[0] * multiple / width, box[1] * multiple / height)
    if scale > WORTHWHILE:
        return None
    return max(1, round(width * scale)), max(1, round(height * scale))


def _loses_detail(image, size):
    """Shrink and enlarge again. Blurred labels leave large local differences."""
    gray = image.convert("L")
    diff = ImageChops.difference(gray, gray.resize(size, Image.Resampling.LANCZOS)
                                 .resize(gray.size, Image.Resampling.BICUBIC))
    for top in range(0, gray.height, TILE):
        for left in range(0, gray.width, TILE):
            tile = diff.crop((left, top, min(left + TILE, gray.width), min(top + TILE, gray.height)))
            if tile.width * tile.height >= TILE * TILE // 4 and ImageStat.Stat(tile).rms[0] > DETAIL_RMS:
                return True
    return False


def _pixels(source):
    """Full tones without a palette. Lanczos cannot blend palette indexes."""
    if source.mode in {"L", "RGB"} and "transparency" not in source.info:
        return source.copy()
    if "A" in source.getbands() or "transparency" in source.info:
        image = source.convert("RGBA")
        r, g, b, alpha = image.split()
        if not ImageChops.difference(r, g).getbbox() and not ImageChops.difference(g, b).getbbox():
            return Image.merge("LA", (r, alpha))
        return image
    if source.mode == "1":
        return source.convert("L")
    image = source.convert("RGB")
    r, g, b = image.split()
    return r if not ImageChops.difference(r, g).getbbox() and not ImageChops.difference(g, b).getbbox() else image


def _shrink(image, size):
    premultiplied = {"RGBA": "RGBa", "LA": "La"}.get(image.mode)
    if premultiplied:
        return image.convert(premultiplied).resize(size, Image.Resampling.LANCZOS).convert(image.mode)
    return image.resize(size, Image.Resampling.LANCZOS)


def fit_picture(data):
    """Return (smaller picture, size) in the same file format, or None."""
    if not data.startswith((JPEG, PNG)):
        return None
    with Image.open(BytesIO(data)) as source:
        size = _target(source.size)
        source_pixels = source.width * source.height
        if (size is None or source.format not in {"JPEG", "PNG"} or getattr(source, "is_animated", False)
                or source.mode not in {"1", "L", "LA", "P", "RGB", "RGBA"}
                or source.width * source.height > MAX_PIXELS or source.getexif().get(274, 1) != 1):
            return None
        image = _pixels(source)
        opaque = image.convert("RGB") if image.mode in {"RGBA", "LA"} else image
        if _loses_detail(opaque, size):
            size = _target(source.size, DETAIL_SCALE)
            if size is None:
                return None
        result = _shrink(image, size)
        options = {"optimize": True}
        if source.info.get("icc_profile") and result.mode == source.mode:
            options["icc_profile"] = source.info["icc_profile"]
        stream = BytesIO()
        if source.format == "JPEG":
            result.save(stream, "JPEG", quality=min(90, matched_quality(source.quantization)), progressive=False, **options)
        else:
            # Keep the resized gray values. A fixed palette can erase chart boundaries.
            result.save(stream, "PNG", **options)
    candidate = stream.getvalue()
    # Decoding time follows the pixel count, so a very large picture may gain some bytes.
    huge = source_pixels > 4_000_000 and size[0] * size[1] <= source_pixels // 2
    if len(candidate) >= len(data) * (2 if huge else 1):
        return None
    with Image.open(BytesIO(candidate)) as decoded:
        decoded.load()
        if decoded.size != size:
            raise ValueError("A resized picture did not pass its check.")
    return candidate, size
