"""AZW3 books get JPEGs that decode quickly, with the same brightness and a color cover."""
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image

from sota_folio.convert.azw3.images import _read_record_table, compress_azw3_images
from sota_folio.convert.pipeline import convert_book
from sota_folio.images import JPEG, PNG
from sota_folio.summary import conversion_summary


def records(path):
    data = path.read_bytes()
    _, bounds, first = _read_record_table(BytesIO(data), len(data))
    parts = [data[a:b] for a, b in zip(bounds, bounds[1:])]
    pictures = {i: r for i, r in enumerate(parts) if i >= first and r.startswith((JPEG, PNG))}
    return pictures, [r for i, r in enumerate(parts) if i not in pictures]


def luma(data):
    image = Image.open(BytesIO(data))
    image.draft("L", image.size)
    return image.convert("L").tobytes()


def progressive(data):
    return bool(Image.open(BytesIO(data)).info.get("progressive"))


def main():
    with TemporaryDirectory() as folder:
        root = Path(folder)
        tones = Image.merge("RGB", (Image.linear_gradient("L").resize((900, 1200)),
                                    Image.radial_gradient("L").resize((900, 1200)),
                                    Image.effect_noise((900, 1200), 9)))
        tones.save(root / "cover.jpg", quality=90, progressive=True)
        tones.transpose(Image.Transpose.ROTATE_180).save(root / "photo.jpg", quality=90, progressive=True)
        page = root / "Pictures.html"
        page.write_text('<h1>One</h1><p>First words.</p><img src="cover.jpg" alt="a"/><p>Middle.</p>'
                        '<img src="photo.jpg" alt="b"/><h1>Two</h1><p>Last words.</p>', encoding="utf-8")
        epub = root / "Book.epub"
        convert_book(page, epub, {"optimize_images": False})
        slow, quick = root / "Slow.azw3", root / "Quick.azw3"
        convert_book(epub, slow, {"optimize_images": False})
        convert_book(epub, quick)
        before, text = records(slow)
        assert sum(map(progressive, before.values())) >= 2
        after, new_text = records(quick)
        assert after and not any(map(progressive, after.values()))

        kept = root / "Color.azw3"
        report = compress_azw3_images(slow, kept, standard_jpegs=True)
        assert report["standard_jpegs"] and "made faster" in conversion_summary(report)
        gray = root / "Gray.azw3"
        compress_azw3_images(slow, gray, standard_jpegs=True, grayscale_jpegs=True)
        for path, modes in ((kept, {"RGB"}), (gray, {"RGB", "L"})):
            pictures, words = records(path)
            assert words[1:] == text[1:] and words[0] == text[0], "Text records changed"
            assert pictures.keys() == before.keys() and not any(map(progressive, pictures.values()))
            assert all(luma(pictures[i]) == luma(before[i]) for i in before)
            assert {Image.open(BytesIO(p)).mode for p in pictures.values()} == modes, path.name
        assert list(before) and Image.open(BytesIO(records(gray)[0][min(before)])).size
        plain = root / "Plain.azw3"
        assert "standard_jpegs" not in compress_azw3_images(slow, plain)
        assert any(map(progressive, records(plain)[0].values())), "Off by default"
    print("AZW3 pictures decode faster; brightness, text and the color cover are kept.")


if __name__ == "__main__":
    main()
