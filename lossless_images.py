"""Re-encode ebook images only when the decoded pixels are identical."""

import ctypes as ct
import zlib
import struct
import binascii
from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import Image

JPEG = b"\xff\xd8"
PNG = b"\x89PNG\r\n\x1a\n"
VISUAL_METADATA = ("icc_profile", "exif", "gamma", "chromaticity", "srgb", "dpi")


class _Transform(ct.Structure):
    _fields_ = [
        ("region", ct.c_int * 4),
        ("operation", ct.c_int),
        ("options", ct.c_int),
        ("context", ct.c_void_p),
        ("filter", ct.c_void_p),
    ]


@lru_cache(maxsize=1)
def _turbojpeg():
    dll = Path(__file__).resolve().parent / "runtime" / "turbojpeg" / "turbojpeg.dll"
    api = ct.CDLL(str(dll))
    api.tj3Init.argtypes = [ct.c_int]
    api.tj3Init.restype = ct.c_void_p
    api.tj3Destroy.argtypes = [ct.c_void_p]
    api.tj3Destroy.restype = None
    api.tj3Free.argtypes = [ct.c_void_p]
    api.tj3Free.restype = None
    api.tj3Transform.argtypes = [
        ct.c_void_p, ct.c_char_p, ct.c_size_t, ct.c_int, ct.POINTER(ct.c_void_p),
        ct.POINTER(ct.c_size_t), ct.POINTER(_Transform),
    ]
    api.tj3Transform.restype = ct.c_int
    return api


def _jpeg_candidate(data, grayscale, progressive):
    api = _turbojpeg()
    # Transform quantized coefficients without decoding and requantizing them.
    options = 1 << 8  # TJXOPT_OPTIMIZE
    if grayscale:
        options |= 1 << 3  # TJXOPT_GRAY
    if progressive:
        options |= 1 << 5  # TJXOPT_PROGRESSIVE
    transform = _Transform(options=options)
    handle = api.tj3Init(2)  # TJINIT_TRANSFORM
    if not handle:
        raise RuntimeError("Could not initialize the JPEG optimizer.")
    output, size = ct.c_void_p(), ct.c_size_t()
    try:
        code = api.tj3Transform(
            handle, data, len(data), 1, ct.byref(output), ct.byref(size), ct.byref(transform)
        )
        return ct.string_at(output, size.value) if code == 0 else data
    finally:
        api.tj3Free(output)
        api.tj3Destroy(handle)


def _png_candidate(image, **options):
    with BytesIO() as buffer:
        image.save(buffer, "PNG", optimize=True, **options)
        return buffer.getvalue()


def _png_candidates(source, pixels, grayscale):
    metadata = {"dpi": source.info["dpi"]} if "dpi" in source.info else {}
    yield _png_candidate(source, **metadata)
    if (
        source.info.get("icc_profile")
        or source.info.get("exif")
        or pixels.getchannel("A").getextrema() != (255, 255)
    ):
        return
    pixels = pixels.convert("L" if grayscale else "RGB")
    if pixels.mode != source.mode:
        yield _png_candidate(pixels, **metadata)
    colors = pixels.getcolors(256)
    if colors:
        values = len(colors)
        if grayscale and all(value in (0, 255) for _, value in colors):
            yield _png_candidate(pixels.convert("1"), **metadata)
        bits = next(depth for depth in (1, 2, 4, 8) if 2**depth >= values)
        yield _png_candidate(pixels.quantize(colors=values), bits=bits, **metadata)


def _deep_png(data):
    """Recompress the existing PNG scanline stream; retain every decoded bit."""
    chunks, cursor = [], 8
    while cursor < len(data):
        if cursor + 12 > len(data):
            return data
        size = struct.unpack_from('>I', data, cursor)[0]
        end = cursor + size + 12
        if end > len(data):
            return data
        chunks.append((data[cursor+4:cursor+8], data[cursor+8:cursor+8+size], data[cursor:end]))
        cursor = end
    compressed = b''.join(payload for kind, payload, _ in chunks if kind == b'IDAT')
    if not compressed:
        return data
    raw, best = zlib.decompress(compressed), compressed
    for strategy in (zlib.Z_DEFAULT_STRATEGY, zlib.Z_FILTERED, zlib.Z_RLE, zlib.Z_HUFFMAN_ONLY):
        codec = zlib.compressobj(9, zlib.DEFLATED, 15, 9, strategy)
        candidate = codec.compress(raw) + codec.flush()
        if len(candidate) < len(best):
            best = candidate
    if best == compressed or zlib.decompress(best) != raw:
        return data
    result, written = bytearray(data[:8]), False
    for kind, payload, original in chunks:
        if kind == b'IDAT':
            if not written:
                result.extend(struct.pack('>I', len(best)) + kind + best
                              + struct.pack('>I', binascii.crc32(kind + best) & 0xFFFFFFFF))
                written = True
        else:
            result.extend(original)
    return bytes(result) if len(result) < len(data) else data


def optimize_image(data):
    """Keep format, dimensions, metadata affecting rendering, and decoded pixels."""
    if not data.startswith((JPEG, PNG)):
        return data
    try:
        with Image.open(BytesIO(data)) as source:
            if getattr(source, "is_animated", False) or source.mode not in ("1", "L", "LA", "P", "RGB", "RGBA"):
                return data
            if source.format == "PNG" and (
                data[24] == 16 or source.text
                or any(key in source.info for key in ("gamma", "chromaticity", "srgb"))
            ):
                return data
            pixels = source.convert("RGBA")
            red, green, blue = (pixels.getchannel(channel).tobytes() for channel in "RGB")
            grayscale = red == green == blue
            progressive = bool(source.info.get("progressive"))
            if source.format == "JPEG":
                candidates = [_jpeg_candidate(data, False, progressive)]
                if grayscale and source.mode != "L":
                    candidates.append(_jpeg_candidate(data, True, progressive))
            else:
                candidates = _png_candidates(source, pixels, grayscale)
            best = data
            reference = pixels.tobytes()
            for candidate in candidates:
                if len(candidate) >= len(best):
                    continue
                with Image.open(BytesIO(candidate)) as image:
                    if (
                        image.format == source.format and image.size == source.size
                        and bool(image.info.get("progressive")) == progressive
                        and all(image.info.get(key) == source.info.get(key) for key in VISUAL_METADATA)
                        and image.convert("RGBA").tobytes() == reference
                    ):
                        best = candidate
            return _deep_png(best) if best.startswith(PNG) else best
    except OSError as error:
        # A corrupt image can remain in the copy. A missing bundled codec should be reported.
        if getattr(error, "winerror", None) is not None:
            raise
        return data
