"""JPEG resources preserve text, links, raster dimensions and SVG drawings."""
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from io import BytesIO
import hashlib, xml.etree.ElementTree as ET
from PIL import Image
from sota_folio.convert.documents import write_document_epub
from sota_folio.convert.epub.jpeg import convert_epub_images
from sota_folio.convert.pipeline import convert_book
from sota_folio.convert.epub.structure import validate_epub


def main():
    with TemporaryDirectory() as temp:
        root = Path(temp)
        image = Image.new('RGBA', (80, 60), (0, 0, 0, 0))
        for x in range(20, 60):
            for y in range(20, 40):
                image.putpixel((x, y), (0, 0, 0, 255))
        image.save(root / 'transparent.png')
        Image.new('P', (20, 10), 1).save(root / 'tiny.gif')
        (root / 'diagram.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="60"><path d="M10 5 V50 H95" stroke="black" fill="none"/><text x="20" y="25">x = 2</text></svg>', encoding='utf-8')
        (root / 'book.html').write_text('<html><head><title>JPEG test</title></head><body><h1 id="one">Chapter One</h1><p>Text and equation x<sup>2</sup>.</p><img src="transparent.png" alt="Diagram"><img src="diagram.svg" alt="Axes"><h2 id="two">Chapter Two</h2><img src="tiny.gif"><svg xmlns="http://www.w3.org/2000/svg" width="80" height="40"><rect x="5" y="5" width="60" height="20" fill="black"/></svg><p><a href="#one">Return to chapter</a></p></body></html>', encoding='utf-8')
        source = root / 'source.epub'
        write_document_epub(root / 'book.html', source)
        # Publisher EPUBs may reference a sibling raster from an SVG wrapper.
        # Exercise this after import, whose HTML resource guard is stricter.
        with ZipFile(source) as archive:
            members = {n: archive.read(n) for n in archive.namelist()}
        svg_name = next(n for n in members if n.endswith('.svg'))
        svg = ET.fromstring(members[svg_name])
        ET.SubElement(svg, '{http://www.w3.org/2000/svg}image', {'href': 'asset0.png', 'x': '55', 'y': '30', 'width': '40', 'height': '30'})
        members[svg_name] = ET.tostring(svg)
        with ZipFile(source, 'w') as archive:
            for name, data in members.items():
                archive.writestr(name, data, compress_type=0 if name == 'mimetype' else 8)
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        compat = root / 'compat.epub'
        assert convert_epub_images(source, compat, svg_only=True)['images_converted'] == 2
        with ZipFile(compat) as z:
            assert z.read(svg_name + '.png').startswith(b'\x89PNG')
            for name in members:
                if name.endswith(('.png', '.gif')):
                    assert z.read(name) == members[name]
        output = root / 'jpeg.epub'
        report = convert_epub_images(source, output)
        assert report['images_converted'] == 4
        assert validate_epub(output)['status'] == 'passed'
        with ZipFile(output) as z:
            pkg = ET.fromstring(z.read('OEBPS/content.opf'))
            images = [i for i in pkg.findall('{*}manifest/{*}item') if i.get('media-type', '').startswith('image/')]
            assert len(images) == 4 and all(i.get('media-type') == 'image/jpeg' for i in images)
            assert not any(n.endswith(('.png', '.svg', '.gif')) for n in z.namelist())
            tree = ET.fromstring(z.read('OEBPS/book.xhtml'))
            assert tree.findall('.//{*}sup') and tree.find('.//{*}a').get('href') == '#one'
            raster = next(i for i in images if i.get('href').endswith('asset0.jpg'))
            with Image.open(BytesIO(z.read('OEBPS/' + raster.get('href')))) as im:
                assert im.size == (80, 60) and im.format == 'JPEG' and not im.info.get('progressive')
                assert min(im.getpixel((0, 0))) > 250 and max(im.getpixel((40, 30))) < 5
            assert 'Text and equation' in ''.join(tree.itertext()) and len(tree.findall('.//{*}img')) == 4
        assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
        try:
            convert_epub_images(source, source)
        except ValueError:
            pass
        else:
            raise AssertionError('Source overwrite allowed')
        result = convert_book(source, root / 'pipeline.epub', {'jpeg_compatibility': True})
        assert result['jpeg_compatibility_images'] == 4
        assert not list(root.glob('.*.tmp'))
    print('EPUB JPEG passed: PNG transparency, GIF, SVG and inline SVG, dimensions, text/equations, navigation, source preservation and shared pipeline.')


if __name__ == '__main__':
    main()
