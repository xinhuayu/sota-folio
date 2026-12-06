from PIL import Image, ImageDraw, ImageChops
from io import BytesIO
from sota_folio.convert.azw3.high_quality import _candidate, _psnr, _edge_error
from sota_folio.images import optimize_image


def main():
    drawing = Image.new('RGB', (800, 600), 'white')
    pen = ImageDraw.Draw(drawing)
    for row in range(15):
        pen.text((10, row*35), 'Small labels: x=2.345, 0.01, Legend A/B', fill='black')
        pen.line((300, row*35, 750, row*35), fill='black', width=1)
    stream = BytesIO()
    drawing.save(stream, 'JPEG', quality=100, subsampling=0)
    data = stream.getvalue()
    assert _candidate(data)[0] == data, 'Text-heavy diagram changed'
    stream = BytesIO()
    drawing.save(stream, 'PNG', compress_level=1)
    original = stream.getvalue()
    encoded = optimize_image(original)
    with Image.open(BytesIO(encoded)) as output:
        assert output.convert('RGBA').tobytes() == drawing.convert('RGBA').tobytes()
    photo = Image.effect_noise((768, 512), 25).convert('RGB')
    stream = BytesIO()
    photo.save(stream, 'JPEG', quality=100, subsampling=0)
    original = stream.getvalue()
    encoded, changed = _candidate(original)
    if changed:
        with Image.open(BytesIO(original)) as before, Image.open(BytesIO(encoded)) as after:
            assert after.size == before.size
            assert _psnr(before, after) >= 39
            assert _edge_error(before, after) <= 4.5
            assert len(encoded) < len(original)
    print('Image checks: text-heavy diagram preserved, PNG pixels identical, JPEG quality thresholds retained.')


if __name__ == '__main__':
    main()
