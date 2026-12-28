"""Oversized KFX pictures are fitted to the screen without losing text or links."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageDraw, ImageStat

from sota_folio.convert.kfx.images import RAW_MEDIA, _container, compress_kfx_images
from sota_folio.convert.kfx.resize import SCREEN, fit_picture, read_record, resized_record
from sota_folio.convert.kfx.writer import inspect_kfx
from sota_folio.convert.pipeline import convert_book


def media(path):
    """Check every recorded size against its picture."""
    data = path.read_bytes()
    entities = _container(data)[2]
    for before, image in zip(entities, entities[1:]):
        if image.kind == RAW_MEDIA:
            found = read_record(data[before.start+21:before.start+before.length])
            picture = Image.open(BytesIO(data[image.start+21:image.start+image.length]))
            picture.load()
            assert found and found[1:3] == picture.size, (found, picture.size)
            yield found[0], picture


def lettering(size, step):
    page = Image.new("L", size, 255)
    draw = ImageDraw.Draw(page)
    for y in range(20, size[1] - step, step):
        for x in range(20, size[0] - step, step):
            draw.rectangle((x, y, x + step // 2, y + step // 2), outline=0, width=3)
            draw.line((x, y, x + step // 2, y + step // 2), fill=0, width=2)
    return page


def png(image, **options):
    stream = BytesIO()
    image.save(stream, "PNG", **options)
    return stream.getvalue()


def check_gray_chart():
    # Both values used to round to 102 in the fixed 16-shade palette.
    chart = Image.new("L", (2400, 3000), 97)
    chart.paste(107, (1200, 0, 2400, 3000))
    for mode in ("L", "P"):
        raw, size = fit_picture(png(chart.convert(mode)))
        reduced = Image.open(BytesIO(raw)).convert("L")
        assert size == (1264, 1580)
        assert reduced.getpixel((100, 100)) == 97
        assert reduced.getpixel((1100, 100)) == 107

    with TemporaryDirectory() as folder:
        root = Path(folder)
        chart.save(root / "chart.png")
        Image.new("RGB", (250, 350), "red").save(root / "cover.jpg")
        page = root / "sample.html"
        page.write_text('<h1>Test</h1><p>Opening.</p><img src="cover.jpg"/>'
                        '<p>Gray regions.</p><img src="chart.png"/>', encoding="utf8")
        book = root / "Chart.kfx"
        report = convert_book(page, book, dict(kfx_fit_screen=True, kfx_grayscale=True, keep_color_cover=True))
        assert report["status"] == "passed"
        image, = [im.convert("L") for _, im in media(book) if im.size == size]
        assert (image.getpixel((100, 100)), image.getpixel((1100, 100))) == (97, 107)


def main():
    check_gray_chart()
    with TemporaryDirectory() as folder:
        root = Path(folder)
        tones = Image.merge("RGB", (Image.linear_gradient("L").resize((3000, 2000)),
                                    Image.radial_gradient("L").resize((3000, 2000)),
                                    Image.effect_noise((3000, 2000), 9)))
        tones.save(root / "cover.jpg", quality=95)
        tones.transpose(Image.Transpose.ROTATE_90).save(root / "photo.jpg", quality=95)
        tones.save(root / "wide.png")
        lettering((2400, 3200), 40).save(root / "table.png")
        lettering((5200, 7000), 60).save(root / "map.jpg", quality=95)
        tones.resize((600, 400)).save(root / "small.jpg", quality=95)
        names = ("cover.jpg", "photo.jpg", "wide.png", "table.png", "map.jpg", "small.jpg")
        page = root / "Pictures.html"
        page.write_text("<h1>One</h1><p>First words.</p>" + "".join(
            f'<p>Before {name}.</p><img src="{name}" alt="{name}"/>' for name in names)
            + '<h1>Two</h1><p id="end">Last words.</p>', encoding="utf-8")
        book = root / "Original.kfx"
        convert_book(page, book, {"kfx_grayscale": False, "optimize_images": False})
        untouched = book.read_bytes()
        before = dict(media(book))
        cover = inspect_kfx(book)["metadata"].get("cover_image") or "e0"

        fitted = root / "Fitted.kfx"
        report = compress_kfx_images(book, fitted, grayscale=True, keep_color_cover=True, fit_screen=True)
        after = dict(media(fitted))
        assert book.read_bytes() == untouched and before.keys() == after.keys()
        resized = [name for name in before if before[name].size != after[name].size]
        changed = {before[name].size: after[name].size for name in resized}
        assert report["resized_images"] == len(resized) and cover not in resized, (report, changed)
        assert after[cover].size == before[cover].size and after[cover].mode == before[cover].mode
        assert changed.get((2000, 3000)) == (1120, 1680), changed
        assert (2400, 3200) not in changed, "Fine print must keep its size"
        assert (600, 400) not in changed
        width, height = changed[(5200, 7000)]
        assert SCREEN[0] < width <= 2 * SCREEN[0] and height <= 2 * SCREEN[1], changed
        assert fitted.stat().st_size < len(untouched)
        for key in ("spine", "toc", "metadata"):
            assert inspect_kfx(book)[key] == inspect_kfx(fitted)[key]
        for name in before:         # The same picture at another size, not a neighbor
            a, b = (im.convert("L").resize((200, 200), Image.Resampling.BOX) for im in (before[name], after[name]))
            assert ImageStat.Stat(ImageChops.difference(a, b)).rms[0] < 45, name
        again = root / "Again.kfx"
        repeat = compress_kfx_images(fitted, again, fit_screen=True)
        assert repeat["skipped"] and repeat["resized_images"] == 0 and not again.exists()

        direct = root / "Direct.kfx"
        result = convert_book(page, direct, {"kfx_fit_screen": True})
        assert result["validation"]["image_optimization"]["resized_images"], result["validation"]
        assert not result["validation"]["navigation"]["issues"], result["validation"]["navigation"]
        assert result["validation"]["navigation"].get("position_notice") is None
        plain = root / "Plain.kfx"
        result = convert_book(page, plain)
        assert "resized_images" not in result["validation"]["image_optimization"]
        for mode in ({"high_quality": True}, {"adaptive_ink": True}, {"grayscale": True}):
            target = root / (next(iter(mode)) + ".kfx")
            assert compress_kfx_images(book, target, fit_screen=True, **mode)["resized_images"]
            assert len(list(media(target))) == len(before)

        # Near-lossless gray pictures are recompressed once, at the same size.
        Image.effect_noise((900, 900), 12).resize((1200, 1200)).save(root / "gray.jpg", quality=100)
        page.write_text('<h1>One</h1><p>Words.</p><img src="gray.jpg" alt="Gray"/>', encoding="utf-8")
        heavy, light, last = (root / name for name in ("Heavy.kfx", "Light.kfx", "Last.kfx"))
        convert_book(page, heavy, {"kfx_grayscale": False, "optimize_images": False})
        modes = dict(grayscale=True, keep_color_cover=True)
        assert compress_kfx_images(heavy, light, **modes)["grayscale_images"] == 1
        assert light.stat().st_size < heavy.stat().st_size * .8
        assert [im.size for _, im in media(heavy)] == [im.size for _, im in media(light)]
        assert compress_kfx_images(light, last, **modes)["skipped"]

        # Progressive JPEGs become standard ones with the same brightness, and the cover keeps its color.
        from sota_folio.images import standard_jpeg
        for name, target in (("photo.jpg", "slow.jpg"), ("cover.jpg", "cover.jpg")):
            Image.open(root / name).resize((900, 1100)).save(root / target, quality=80, progressive=True)
        page.write_text('<h1>One</h1><p>Words.</p><img src="slow.jpg" alt="Slow"/>', encoding="utf-8")
        slow, quick, gray = (root / name for name in ("Slow.kfx", "Quick.kfx", "Gray.kfx"))
        convert_book(page, slow, {"kfx_grayscale": False, "optimize_images": False})
        assert any(im.info.get("progressive") for _, im in media(slow))
        assert compress_kfx_images(slow, quick, standard_jpegs=True)["standard_jpegs"]
        assert not any(im.info.get("progressive") for _, im in media(quick))
        for (_, a), (_, b) in zip(media(slow), media(quick)):
            assert a.size == b.size and a.convert("RGB").tobytes() == b.convert("RGB").tobytes()
        compress_kfx_images(slow, gray, grayscale=True, keep_color_cover=True, standard_jpegs=True)
        designated = inspect_kfx(slow)["metadata"].get("cover_image") or "e0"
        for name, im in media(gray):
            assert not im.info.get("progressive") and (im.mode == "L" or name == designated)
        assert compress_kfx_images(gray, root / "Same.kfx", standard_jpegs=True)["skipped"]
        color = (root / "slow.jpg").read_bytes()
        luma = Image.open(BytesIO(color))
        luma.draft("L", luma.size)
        assert Image.open(BytesIO(standard_jpeg(color, grayscale=True))).tobytes() == luma.tobytes()
        assert standard_jpeg(b"GIF89a") == b"GIF89a"

    # Yellow paper stays light behind black print; yellow lines on white get darker.
    from sota_folio.convert.kfx.images import _grayscale_image
    for paper, line, light in (("#ffd920", "black", True), ("white", "#ffd920", False)):
        sheet = Image.new("RGB", (600, 600), paper)
        ImageDraw.Draw(sheet).rectangle((100, 100, 200, 500), fill=line)
        gray = Image.open(BytesIO(_grayscale_image(png(sheet))))
        yellow = gray.getpixel((400, 400) if light else (150, 300))
        plain = Image.new("RGB", (1, 1), "#ffd920").convert("L").getpixel((0, 0))
        assert (yellow == plain) if light else (yellow < plain - 30)

    # Transparency, palettes and unusual files
    clear = Image.new("RGBA", (3000, 3000), (0, 0, 0, 0))
    ImageDraw.Draw(clear).ellipse((400, 400, 2600, 2600), fill=(200, 40, 40, 255))
    data, size = fit_picture(png(clear, compress_level=0))
    small = Image.open(BytesIO(data))
    assert small.mode == "RGBA" and small.getpixel((2, 2))[3] == 0
    red = small.getpixel((size[0] // 2, size[1] // 2))
    assert max(abs(a - b) for a, b in zip(red, (200, 40, 40, 255))) < 4
    flat = Image.new("P", (3000, 3000), 1)
    flat.putpalette([0, 0, 0, 10, 200, 30])
    small = Image.open(BytesIO(fit_picture(png(flat, compress_level=0))[0])).convert("RGB")
    assert small.getpixel((9, 9)) == (10, 200, 30)
    turned = BytesIO()
    exif = Image.Exif()
    exif[274] = 6
    Image.new("RGB", (3000, 3000), "navy").save(turned, "JPEG", exif=exif.tobytes())
    assert fit_picture(turned.getvalue()) is None
    assert fit_picture(b"GIF89a") is None and resized_record(b"other", (5, 5)) is None
    print("Oversized KFX pictures fit the screen; fine print, covers, text and links are kept.")


if __name__ == "__main__":
    main()
