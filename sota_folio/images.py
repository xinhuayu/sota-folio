"""Re-encode ebook images only when the decoded pixels are identical."""

import ctypes as ct
import zlib
import struct
import binascii
from functools import lru_cache
from io import BytesIO

from PIL import Image

from sota_folio.paths import RUNTIME_DIR

JPEG = b"\xff\xd8"
PNG = b"\x89PNG\r\n\x1a\n"
VISUAL_METADATA = ("icc_profile", "exif", "gamma", "chromaticity", "srgb", "dpi")


INLINE_SYMBOLS = frozenset("?？!！※*⁎†‡○●□■△▲▽▼◇◆★☆◎◯◊▪▫◦•①②③④⑤⑥⑦⑧⑨⑩")


@lru_cache(maxsize=1)
def _symbol_templates():
    from PIL import ImageDraw
    templates = []
    for chars, method, points in (
        ("○●", "ellipse", (0,0,31,31)),
        ("□■", "rectangle", (0,0,31,31)),
        ("△▲", "polygon", [(0,31),(16,0),(31,31)]),
        ("▽▼", "polygon", [(0,0),(16,31),(31,0)]),
        ("◇◆", "polygon", [(0,16),(16,0),(31,16),(16,31)]),
    ):
        for width in (1,2,3,4,5,0):
            mask = Image.new("L", (32,32))
            getattr(ImageDraw.Draw(mask), method)(points, outline=255, width=width or 1,
                                                   fill=None if width else 255)
            templates.append((chars[int(width == 0)], mask))
    return templates


def marker_symbol(data):
    """Match plain silhouettes only. A badge containing a glyph is not an empty ring."""
    from PIL import ImageChops, ImageOps
    try:
        with Image.open(BytesIO(data)) as im:
            if max(im.size) > 512 or getattr(im, "is_animated", False):
                return None
            rgba = im.convert("RGBA")
            paper = Image.new("RGB", im.size, "white")
            paper.paste(rgba, mask=rgba.getchannel("A"))
            ink = ImageOps.invert(paper.convert("L"))
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    high = ink.getextrema()[1]
    if high < 45:
        return None
    ink = ink.point(lambda v: 255 if v > high * .48 else 0)
    ink = ink.crop(ink.getbbox())
    w, h = ink.size
    # A question mark has a broad curved top, a narrow stem and a detached dot.
    if .34*h < w < .92*h and h >= 12:
        def bounds(y0, y1):
            return ink.crop((0, int(h*y0), w, int(h*y1))).getbbox()
        top, stem, dot = bounds(0,.35), bounds(.54,.72), bounds(.81,1)
        if (top and stem and dot and top[2]-top[0] >= .85*w
                and stem[2]-stem[0] < .55*w and dot[2]-dot[0] < .5*w
                and abs(dot[0]+dot[2]-w) < .35*w and abs(dot[0]-stem[0]) < .25*w
                and any(not ink.crop((0,y,w,y+1)).getbbox() for y in range(int(.68*h),int(.84*h)))):
            return "?"
    if min(w,h) < 6 or not .72*h <= w <= 1.36*h:
        return None
    mask = ink.resize((32,32), Image.Resampling.NEAREST)
    best = (1, None)
    for label, template in _symbol_templates():
        diff = ImageChops.difference(mask, template).histogram()[255]
        score = diff / max(1, ImageChops.lighter(mask, template).histogram()[255])
        if score < best[0]:
            best = score, label
    return best[1] if best[0] <= .14 else None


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
    dll = RUNTIME_DIR / "turbojpeg" / "turbojpeg.dll"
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


def standard_jpeg(data, *, grayscale=False):
    """Turn a progressive JPEG into a standard one, which readers decode much faster.

    The stored coefficients are copied, so brightness never changes. With grayscale
    the color planes are dropped, which a gray screen would decode and discard.
    """
    if not data.startswith(JPEG):
        return data
    try:
        with Image.open(BytesIO(data)) as source:
            source.load()
            gray = grayscale and source.mode == "RGB" and source.info.get("adobe_transform") != 0
            if source.mode not in ("L", "RGB") or not (source.info.get("progressive") or gray):
                return data
            candidate = _jpeg_candidate(data, gray, False)
            if candidate == data:
                return data
            with Image.open(BytesIO(candidate)) as image:
                image.load()
                if (image.format != "JPEG" or image.size != source.size or image.info.get("progressive")
                        or image.mode != ("L" if gray else source.mode)
                        or any(image.info.get(key) != source.info.get(key) for key in VISUAL_METADATA
                               if not (gray and key == "icc_profile"))):
                    return data
                if gray:
                    with Image.open(BytesIO(data)) as luma:
                        luma.draft("L", luma.size)      # the stored brightness plane itself
                        same = luma.mode == "L" and luma.size == image.size and luma.tobytes() == image.tobytes()
                else:
                    same = image.tobytes() == source.tobytes()
                return candidate if same else data
    except OSError as error:
        if getattr(error, "winerror", None) is not None:
            raise
        return data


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
