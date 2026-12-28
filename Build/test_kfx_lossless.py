"""Verify KFX conversion and Shrink with the offline lossless pass."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PIL import Image
from Build.test_kfx_fit_screen import media
from sota_folio.convert.kfx.images import _compact_image, compress_kfx_images
from sota_folio.convert.pipeline import convert_book


def pixels(book):
    return [(im.size, im.convert("RGBA").tobytes()) for _, im in media(book)]


def main():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        chart = Image.new("RGBA", (320, 160), (255, 0, 0, 128))
        chart.paste((0, 100, 240, 255), (40, 30, 130, 90))
        chart.save(root / "chart.png", compress_level=0)
        raw = (root / "chart.png").read_bytes()
        wrong = BytesIO()
        Image.new("RGBA", chart.size, "blue").save(wrong, "PNG")
        with patch("sota_folio.convert.kfx.images.optimize_image", return_value=raw), \
                patch("oxipng.optimize_from_memory", return_value=wrong.getvalue()):
            assert _compact_image(raw) == raw
        assert _compact_image(b"broken") == b"broken"
        Image.effect_noise((320, 240), 90).convert("RGB").save(root / "cover.jpg", quality=90)
        page = root / "book.html"
        page.write_text('<h1>Sample</h1><p>Introduction.</p><img src="cover.jpg"/>'
                        '<p>Color chart.</p><img src="chart.png"/>', encoding="utf8")
        options = dict(kfx_grayscale=False, optimize_images=False)
        base, output, shrunk = (root / name for name in ("base.kfx", "new.kfx", "shrunk.kfx"))
        convert_book(page, base, options)
        original = base.read_bytes()
        result = convert_book(page, output, dict(options, kfx_extra_lossless=True))
        stats = result["validation"]["image_optimization"]
        assert stats["extra_lossless_bytes"] > 0, stats
        report = compress_kfx_images(base, shrunk, extra_lossless=True, standard_jpegs=True)
        assert report["extra_lossless_bytes"] == len(original) - shrunk.stat().st_size > 0
        assert base.read_bytes() == original and len(pixels(base)) >= 2
        assert pixels(base) == pixels(output) == pixels(shrunk)
        print("Lossless KFX conversion and Shrink passed")


if __name__ == "__main__":
    main()
