"""Conservative JPEG recompression; keep KF8 text and navigation records intact."""
from io import BytesIO
from pathlib import Path
import math
import struct
from PIL import Image, ImageChops, ImageOps, ImageStat
from sota_folio.convert.azw3.images import _read_record_table, PALM_HEADER_SIZE, RECORD_ENTRY_SIZE
from sota_folio.images import optimize_image, JPEG, PNG
from sota_folio.files import staged_book


def _psnr(a, b):
    histogram = ImageChops.difference(a, b).histogram()
    mse = sum((i % 256) ** 2 * n for i, n in enumerate(histogram)) / (a.width * a.height * len(a.getbands()))
    return 99.0 if mse == 0 else 10 * math.log10(255 ** 2 / mse)


def _edge_error(a, b):
    w, h = a.size
    worst = 0.0
    for x, y in {(0, 0), (max(0, w-512), 0), (max(0, (w-512)//2), max(0, (h-512)//2)),
                 (0, max(0, h-512)), (max(0, w-512), max(0, h-512))}:
        box = (x, y, min(w, x+512), min(h, y+512))
        aa, bb = a.crop(box).convert('L'), b.crop(box).convert('L')
        mask = Image.new('L', aa.size)
        if aa.width > 1:
            edge = ImageChops.difference(aa.crop((1, 0, aa.width, aa.height)), aa.crop((0, 0, aa.width-1, aa.height)))
            mask.paste(edge.point(lambda v: 255 if v > 24 else 0), (1, 0))
        if aa.height > 1:
            edge = ImageChops.difference(aa.crop((0, 1, aa.width, aa.height)), aa.crop((0, 0, aa.width, aa.height-1)))
            vertical = Image.new('L', aa.size)
            vertical.paste(edge.point(lambda v: 255 if v > 24 else 0), (0, 1))
            mask = ImageChops.lighter(mask, vertical)
        if mask.getbbox():
            worst = max(worst, ImageStat.Stat(ImageChops.difference(aa, bb), mask).rms[0])
    return worst


def _candidate(data, *, cover=False):
    with Image.open(BytesIO(data)) as image:
        if (len(data) < 24000 or not 150000 <= image.width * image.height <= 20000000
                or image.mode not in ('RGB', 'L') or getattr(image, 'is_animated', False)):
            return data, False
        thumb = image.convert('RGB')
        thumb.thumbnail((384, 384))
        channels = thumb.split()
        minimum = ImageChops.darker(ImageChops.darker(channels[0], channels[1]), channels[2])
        white = sum(minimum.histogram()[243:]) / (thumb.width * thumb.height)
        gray = thumb.convert('L')
        histogram = gray.histogram()
        extreme = (sum(histogram[:25]) + sum(histogram[241:])) / (thumb.width * thumb.height)
        fractions = []
        if gray.width > 1:
            diff = ImageChops.difference(gray.crop((1, 0, gray.width, gray.height)), gray.crop((0, 0, gray.width-1, gray.height)))
            fractions.append(sum(diff.histogram()[:3]) / (diff.width * diff.height))
        if gray.height > 1:
            diff = ImageChops.difference(gray.crop((0, 1, gray.width, gray.height)), gray.crop((0, 0, gray.width, gray.height-1)))
            fractions.append(sum(diff.histogram()[:3]) / (diff.width * diff.height))
        flat = sum(fractions) / len(fractions) if fractions else 1
        colors = ImageOps.posterize(thumb, 3).getcolors(100)
        if not cover and (white > .40 or (colors is not None and flat > .65) or (extreme > .65 and flat > .65)):
            return data, False
        mixed = white > .18 or flat > .70
        rgb = image.copy()
        options = {k: image.info[k] for k in ('icc_profile', 'exif', 'dpi') if k in image.info}
        for quality in ((95, 97, 99) if cover else ((97, 98, 99) if mixed else (92, 95, 98))):
            with BytesIO() as buffer:
                rgb.save(buffer, 'JPEG', quality=quality, subsampling=0, optimize=True, progressive=False, **options)
                encoded = buffer.getvalue()
            if len(encoded) >= len(data) * .99 or len(data) - len(encoded) < 1024:
                continue
            with Image.open(BytesIO(encoded)) as candidate:
                if (_psnr(rgb, candidate) >= (44 if cover else (42 if mixed else 39))
                        and _edge_error(rgb, candidate) <= (2.5 if cover else (3 if mixed else 4.5))):
                    return encoded, True
    return data, False


def recompress_azw3_jpegs(source, destination, *, only_smaller=True):
    source, destination = Path(source), Path(destination)
    if source.suffix.lower() != '.azw3' or destination.suffix.lower() != '.azw3':
        raise ValueError('Choose AZW3 input and output files.')
    if source.resolve() == destination.resolve() or source.parent.resolve() == destination.parent.resolve():
        raise ValueError('Choose a separate output folder to preserve the original books.')
    if destination.exists():
        raise FileExistsError('The output filename already exists; it was not replaced.')
    with source.open('rb') as book:
        size = book.seek(0, 2)
        book.seek(0)
        table, boundaries, first = _read_record_table(book, size)
        book.seek(boundaries[0])
        records = [book.read(b-a) for a, b in zip(boundaries, boundaries[1:])]
    from sota_folio.convert.azw3.jpeg import _exth_integer_offset
    offset = _exth_integer_offset(records[0], 201)
    cover_record = first + struct.unpack_from('>I', records[0], offset)[0] if offset is not None else None
    changes = {}
    jpeg_count = lossless_count = preserved = 0
    for index in range(first, len(records)) if first != 0xFFFFFFFF else ():
        data = records[index]
        candidate, lossy = data, False
        if data.startswith(JPEG):
            try:
                candidate, lossy = _candidate(data, cover=index == cover_record)
            except (OSError, ValueError, Image.DecompressionBombError):
                candidate = data
            if not lossy:
                preserved += 1
        if not lossy and data.startswith((JPEG, PNG)):
            try:
                candidate = optimize_image(data)
            except (OSError, ValueError, Image.DecompressionBombError):
                candidate = data
        if len(candidate) < len(data):
            changes[index] = candidate
            jpeg_count += int(lossy)
            lossless_count += int(not lossy)
    output_size = len(table) + sum(len(changes.get(i, r)) for i, r in enumerate(records))
    report = dict(output=str(destination), original_bytes=size, output_bytes=output_size,
                  jpeg_images=jpeg_count, optimized_images=lossless_count,
                  preserved_jpeg_images=preserved, warnings=[])
    if only_smaller and output_size >= size:
        report['skipped'] = 'No smaller copy passed the image-quality checks.'
        return report
    with staged_book(destination, False, report['warnings']) as staged:
        with staged.open('wb') as output:
            output.write(table)
            for i, record in enumerate(records):
                struct.pack_into('>I', table, PALM_HEADER_SIZE + i * RECORD_ENTRY_SIZE, output.tell())
                output.write(changes.get(i, record))
            output.seek(0)
            output.write(table)
    return report
