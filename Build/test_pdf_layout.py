from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile
import xml.etree.ElementTree as ET
import re
from io import BytesIO
from pathlib import PurePosixPath
from PIL import Image, ImageChops
import pymupdf as fitz
from sota_folio.convert.kfx.writer import _run
from sota_folio.convert.pipeline import convert_book
from sota_folio.pdf.converter import convert, page_artwork, page_lines, scanned_artwork
from sota_folio.pdf.illustrations import caption_kind, line_rect, scan_illustrations, source_notes
from sota_folio.pdf.text import pdf_lines, _span_text


def chapter_figures(book):
    with ZipFile(book) as archive:
        for name in archive.namelist():
            if re.search(r'/s\d+\.xhtml$', name):
                chapter = ET.fromstring(archive.read(name))
                for figure in chapter.findall('.//{*}figure'):
                    src = figure.find('{*}img').get('src')
                    data = archive.read(str(PurePosixPath(name).parent / src))
                    with Image.open(BytesIO(data)) as image:
                        yield figure.findtext('{*}figcaption'), image.convert('RGB')


def test_single_column_chart(root):
    source = root / 'chart.pdf'
    with fitz.open() as document:
        document.new_page().insert_text((70, 100), 'Introduction to the study.')
        page = document.new_page()
        page.insert_text((70, 100), 'The measurements are shown in the figure below.')
        page.draw_line((70, 310), (310, 310))
        page.draw_line((70, 310), (70, 180))
        page.draw_polyline([(70, 300), (150, 240), (240, 250), (310, 185)], color=(0, 0, 1), width=3)
        page.insert_text((70, 330), 'Figure 1. Example measurements.')
        page.insert_text((70, 343), 'Source: original measurements.', fontsize=8)
        page.insert_text((70, 398), 'These results support the conclusion.')
        document.save(source)
    output = root / 'chart.epub'
    convert(source, output, {'ocr': 'off', 'ocr_language': 'en-US', 'columns': 'single'})
    [(caption, image)] = list(chapter_figures(output))
    assert caption == 'Figure 1. Example measurements.'
    assert any(b > 160 and r < 80 and g < 80 for r, g, b in image.get_flattened_data())
    with ZipFile(output) as archive:
        sections = [ET.fromstring(archive.read(n)) for n in archive.namelist() if re.search(r'/s\d+\.xhtml$', n)]
        credit = next(c for s in sections for c in s.findall('.//{*}figcaption'))
        assert 'Source: original measurements.' in ''.join(credit.itertext())


def test_indexed_jpx(root):
    source, output = root / 'indexed.pdf', root / 'indexed.epub'
    palette_indices = Image.new('L', (180, 60), 0)
    palette_indices.paste(1, (90, 0, 180, 60))
    buffer = BytesIO()
    palette_indices.save(buffer, 'JPEG2000', irreversible=False)
    with fitz.open() as document:
        document.new_page().insert_text((70, 100), 'Introduction.')
        page = document.new_page()
        page.insert_text((70, 100), 'One channel holds indices into a color palette.')
        xref = page.insert_image(fitz.Rect(70, 180, 250, 240), stream=buffer.getvalue())
        document.xref_set_key(xref, 'ColorSpace', '[/Indexed /DeviceRGB 1 <FF00000000FF>]')
        page.insert_text((70, 259), 'Figure 1. Red and blue.')
        document.save(source)
    convert(source, output, {'ocr': 'off', 'ocr_language': 'en-US'})
    [(_, image)] = list(chapter_figures(output))
    assert image.size == (180, 60)
    assert image.getpixel((20, 30)) == (255, 0, 0)
    assert image.getpixel((160, 30)) == (0, 0, 255)


def test_rotated_image_occurrence(root):
    source = root / 'rotated.pdf'
    original = Image.new('RGB', (180, 60), 'red')
    original.paste('blue', (90, 0, 180, 60))
    with BytesIO() as buffer:
        original.save(buffer, 'PNG')
        data = buffer.getvalue()
    with fitz.open() as document:
        document.new_page().insert_text((70, 100), 'Introduction.')
        page = document.new_page()
        page.insert_text((70, 100), 'Two placements of the same picture.')
        xref = page.insert_image(fitz.Rect(70, 180, 250, 240), stream=data)
        page.insert_text((70, 259), 'Figure 1. Horizontal placement.')
        page.insert_image(fitz.Rect(70, 300, 130, 480), xref=xref, rotate=90)
        page.insert_text((70, 499), 'Figure 2. Vertical placement.')
        document.save(source)
    output = root / 'rotated.epub'
    convert(source, output, {'ocr': 'off', 'ocr_language': 'en-US'})
    (_, horizontal), (_, vertical) = list(chapter_figures(output))
    assert horizontal.size == original.size
    assert vertical.height == 3 * vertical.width
    assert horizontal.getpixel((20, 30)) == (255, 0, 0)
    assert vertical.getpixel((vertical.width // 2, vertical.height // 4)) == (0, 0, 255)
    assert vertical.getpixel((vertical.width // 2, vertical.height * 3 // 4)) == (255, 0, 0)


def test_chart_label_margins(root):
    source, output = root / 'label-margins.pdf', root / 'label-margins.epub'
    with fitz.open() as document:
        document.new_page().insert_text((66, 100), 'Introduction to the survey.')
        for number, caption_y in [(1, 152), (2, 347)]:
            page = document.new_page()
            page.insert_text((90, caption_y), f'Figure {number}. Survey results.')
            page.draw_rect(fitz.Rect(95, 188, 335, 300), fill=(0.94, 0.94, 0.94), color=None)
            page.draw_rect(fitz.Rect(122, 224, 146, 300), fill=(0, 0, 1), color=None)
            page.draw_rect(fitz.Rect(220, 248, 244, 300), fill=(0, 0.6, 0), color=None)
            page.draw_rect(fitz.Rect(108, 172, 115, 179), fill=(0.7, 0, 0), color=None)
            page.insert_text((120, 178), 'Legend: response group', fontsize=8)
            page.insert_text((82, 265), 'Y axis', fontsize=8, rotate=90)
            page.insert_text((109, 312), 'Long category', fontsize=8)
            page.insert_text((111, 321), 'with a second', fontsize=8)
            page.insert_text((113, 330), 'and third line', fontsize=8)
            page.insert_text((218, 312), 'Other label', fontsize=8)
            page.insert_text((95, 349 if number == 1 else 390), 'Separate prose stays searchable.', fontsize=11)
        document.save(source)
    convert(source, output, {'ocr': 'off', 'ocr_language': 'en-US'})
    figures = list(chapter_figures(output))
    assert len(figures) == 2
    with fitz.open(source) as document:
        for page, (caption, image) in zip(list(document)[1:], figures):
            assert caption == f'Figure {page.number}. Survey results.'
            [(crop, cells)] = page_artwork(page, {}, page_lines(page, {}))
            assert cells is None and fitz.Rect(108, 172, 115, 179) in crop
            for line in pdf_lines(page):
                bounds = fitz.Rect(line["x"], line["y"], line["right"], line["bottom"])
                if line['text'].startswith(('Figure', 'Separate prose')):
                    assert not crop.intersects(bounds), (line['text'], crop, bounds)
                else:
                    assert bounds in crop, (line['text'], crop, bounds)
            raster = page.get_pixmap(matrix=fitz.Matrix(2.5, 2.5), clip=crop)
            expected = Image.frombytes('RGB', (raster.width, raster.height), raster.samples)
            assert image.size == expected.size and ImageChops.difference(image, expected).getbbox() is None
    with ZipFile(output) as archive:
        text = '\n'.join(archive.read(n).decode() for n in archive.namelist() if re.search(r'/s\d+\.xhtml$', n))
    assert text.count('Separate prose stays searchable.') == 2
    assert 'and third line' not in text


def test_cmyk_jpeg2000_image(root):
    source, output = root / 'cmyk.pdf', root / 'cmyk.epub'
    with BytesIO() as buffer:
        Image.new('CMYK', (100, 80), (0, 180, 180, 0)).save(buffer, format='JPEG2000', no_jp2=True)
        with fitz.open() as document:
            document.new_page().insert_text((70, 100), 'Introduction to the print edition.')
            page = document.new_page()
            page.insert_text((70, 100), 'This section includes a CMYK illustration.')
            xref = page.insert_image(fitz.Rect(100, 140, 300, 300), stream=buffer.getvalue())
            document.xref_set_key(xref, 'ColorSpace', '/DeviceCMYK')
            document.save(source)
    convert(source, output, {'ocr': 'off', 'ocr_language': 'en-US'})
    [(_, raster)] = list(chapter_figures(output))
    with fitz.open(source) as document:
        [image] = document[1].get_image_info(xrefs=True)
        pix = fitz.Pixmap(document, image['xref'])
        assert pix.colorspace.n == 4
        rgb = fitz.Pixmap(fitz.csRGB, pix)
    assert raster.size == (rgb.width, rgb.height) and raster.tobytes() == rgb.samples


def test_mixed_scan_illustrations(root):
    """Retain graphic pixels, wrapped credits, and surrounding prose in both exports."""
    source = root / "mixed raster.pdf"
    before = "This paragraph before the table remains searchable and uses reader typography."
    between = "This explanation between the two illustrations remains in reading order."
    after = "This final explanation after the chart is ordinary resizable prose."
    with fitz.open() as reference, fitz.open() as scanned:
        p = reference.new_page(width=600, height=850)
        p.insert_text((55, 49), "Findings", fontsize=17)
        for y, text in [(94, before), (114, "The printed source presents the results of the survey."),
                        (341, between), (361, "The measurements are compared in the following figure."),
                        (687, after), (709, "A separate closing sentence ends the reading section.")]:
            p.insert_text((55, y), text, fontsize=11)
        p.insert_text((142, 151), "Table 1. Recorded values and interpretations.", fontsize=10)
        for y in (162, 188, 260):
            p.draw_line((63, y), (527, y), width=.8)
        for y, a, b, c in [
            (179, "Year", "Values", "Interpretation"),
            (206, "2010", "16.5", "Counts for the largest population grouping"),
            (226, "2015", "18.5", "Counts for an alternative population grouping"),
            (248, "2020", "19.4", "Counts for the final reference population"),
        ]:
            for x, text in ((70, a), (158, b), (225, c)):
                p.insert_text((x, y), text, fontsize=10)
        p.insert_text((63, 275), "Source: original survey and archive", fontsize=8)
        p.insert_text((63, 284), "Reference code 41, tables and statistics.", fontsize=8)
        p.draw_line((106, 554), (405, 554), width=1)
        p.draw_line((106, 554), (106, 412), width=1)
        p.draw_polyline([(106, 547), (169, 516), (227, 497), (310, 460), (405, 426)], color=(0, 0, 1), width=2)
        p.draw_rect(fitz.Rect(418, 451, 428, 458), fill=(0, .5, 0), color=None)
        for xy, label in [((433, 458), "Total respondents"), ((117, 567), "1953"), ((380, 567), "2010")]:
            p.insert_text(xy, label, fontsize=8)
        p.insert_text((94, 492), "Count", fontsize=8, rotate=90)
        p.insert_text((163, 590), "Figure 1. Change over time.", fontsize=10)
        p.insert_text((105, 604), "Source: yearly archive and publication", fontsize=8)
        p.insert_text((105, 614), "Dataset version 2018, series A.", fontsize=8)
        recognized = list(pdf_lines(p))
        page = scanned.new_page(width=p.rect.width, height=p.rect.height)
        page.insert_image(page.rect, stream=p.get_pixmap(matrix=fitz.Matrix(1.7, 1.7)).tobytes("png"))
        scanned.save(source)

    config = {"ocr_language": "en-US", "chapters": [{"page": 1, "title": "Findings", "level": 1}]}
    with fitz.open(source) as doc:
        page = doc[0]
        crops = scan_illustrations(page, recognized, scanned_artwork(page, recognized))
        assert len(crops) == 2, crops
        for start, crop in (("Reference code 41", crops[0]), ("Dataset version 2018", crops[1]),
                            ("Count", crops[1]), ("Total respondents", crops[1])):
            row = next(row for row in recognized if row["text"] == start or
                       (start != "Count" and row["text"].startswith(start)))
            assert line_rect(row) in crop.rect, (row["text"], crop)
        assert not any(crop.rect.intersects(line_rect(row)) for crop in crops for row in recognized
                       if row["text"] in (before, between, after))
    for suffix in ("epub", "kfx"):
        destination = root / f"mixed.{suffix}"
        with patch("sota_folio.pdf.converter.local_ocr", return_value={1: recognized}):
            report = convert_book(source, destination, {**config, "kfx_grayscale": False})
        assert report["cropped_scan_illustrations"] == {1: 2}, report
        assert report["skipped_scan_pages"] == [1]
        if suffix == "kfx":
            unpacked = root / "mixed-kfx.epub"
            _run("convert", "--quiet", destination, unpacked)
            destination = unpacked
        with ZipFile(destination) as z:
            bodies = [ET.fromstring(z.read(name)).find("{*}body") for name in z.namelist()
                      if name.endswith(".xhtml")]
            reading = next(body for body in bodies if body is not None and before in "".join(body.itertext()))
            blocks = [(" ".join("".join(n.itertext()).split()), n.find(".//{*}img")) for n in reading]
            pictures = [i for i, (_, im) in enumerate(blocks) if im is not None]
            assert len(pictures) == 2, blocks
            i, j, k = (next(i for i, (s, _) in enumerate(blocks) if phrase in s)
                       for phrase in (before, between, after))
            assert i < pictures[0] < j < pictures[1] < k
            content = "".join(s for s, _ in blocks)
            assert "largest population grouping" not in content and "Dataset version 2018" not in content
            source_image = blocks[pictures[1]][1].get("src")
            name = next(n for n in z.namelist() if n.endswith("/" + PurePosixPath(source_image).name))
            with Image.open(BytesIO(z.read(name))) as image:
                assert image.height < 640
                assert any(g > r * 1.4 and g > b * 1.4 for r, g, b in image.convert("RGB").get_flattened_data())


def test_pdf_wingdings_markers(root):
    from sota_folio.pdf.text import _span_text
    assert _span_text([{"font":"Wingdings-Regular", "text":"z"}]) == ("•", 1, 0)
    assert _span_text([{"font":"Times", "text":"z"}]) == ("z", 0, 0)
    spans = [{"font":"Arial", "text":"1348"}, {"font":"00", "text":" \ue010"},
             {"font":"Arial", "text":"68"}]
    assert _span_text(spans) == ("1348.68", 0, 1)
    spans[1]["font"] = "Other"
    assert _span_text(spans)[0] == "1348 \ue01068"
    assert _span_text([{"font":"00", "text":"J \ue010D \ue010Power “3 \ue01015”"}]) == ("J.D.Power “3·15”", 0, 3)
    assert _span_text([{"font":"00", "text":"a\ue010b"}])[0] == "a\ue010b"

    def marker_pdf(path, font_name):
        with fitz.open() as doc:
            page = doc.new_page(width=420, height=450)
            page.insert_text((70, 70), "A short introduction before the list.", fontname="tiro")
            for y, code, sentence in [
                (90, "A", "The first item."), (105, "B", "The second item."),
                (120, "C", "The third item."),
            ]:
                page.insert_text((70, y), code, fontname="helv")
                page.insert_text((88, y), sentence, fontname="tiro")
            ref = next(row[0] for row in page.get_fonts() if row[3] == "Helvetica")
            unicode_map = doc.get_new_xref()
            doc.update_object(unicode_map, "<<>>")
            doc.update_stream(unicode_map, b"""/CIDInit /ProcSet findresource begin
12 dict begin begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /Test def /CMapType 2 def
1 begincodespacerange <00> <FF> endcodespacerange
3 beginbfchar <41> <F099> <42> <F0A7> <43> <F0D8> endbfchar
endcmap CMapName currentdict /CMap defineresource pop end end""")
            doc.xref_set_key(ref, "ToUnicode", f"{unicode_map} 0 R")
            doc.xref_set_key(ref, "BaseFont", f"/ABCDEF+{font_name}")
            doc.save(path)

    source = root / "legacy-markers.pdf"
    marker_pdf(source, "Wingdings-Regular")
    original = source.read_bytes()
    config = {"ocr": "off", "ocr_language": "en-US",
              "chapters": [{"page": 1, "title": "List markers", "level": 1}]}
    labels = ["• The first item.", "▪ The second item.", "▸ The third item."]
    for extension in ("epub", "kfx"):
        output = root / f"legacy-markers.{extension}"
        result = convert_book(source, output, config)
        assert result["cleanup"]["wingdings_markers_replaced"] == 3
        assert result["validation"]["status"] == "passed", result["validation"]
        if extension == "kfx":
            extracted = root / "legacy-markers-roundtrip.epub"
            _run("convert", "--quiet", output, extracted)
            output = extracted
        with ZipFile(output) as archive:
            paragraphs = ["".join(node.itertext()).strip()
                          for path in archive.namelist() if path.endswith(".xhtml")
                          for node in ET.fromstring(archive.read(path)).findall(".//{*}p")]
        assert all(label in paragraphs for label in labels), paragraphs
        assert not any(re.search(r"[\ue000-\uf8ff]", text) for text in paragraphs)
    assert source.read_bytes() == original
    negative = root / "other-font.pdf"
    marker_pdf(negative, "Other-Symbol")
    with fitz.open(negative) as doc:
        rows = list(pdf_lines(doc[0]))
        assert all(any(char in row["text"] for row in rows) for char in "\uf099\uf0a7\uf0d8")
        assert not any("wingdings_markers_replaced" in row for row in rows)


def test_adjacent_tables_and_prose(root):
    source = root / 'table separation.pdf'
    editorial = 'This sentence explains why the next data table should be read carefully.'
    with fitz.open() as doc:
        page = doc.new_page(width=480, height=600)
        page.insert_text((50, 62), 'First comparison', fontsize=14)
        for y in (98, 207):
            for x in (50, 192, 330):
                page.draw_line((x, y), (x, y + 50), width=.7)
            for row in (y, y + 25, y + 50):
                page.draw_line((50, row), (330, row), width=.7)
            for i, label in enumerate(('Group', 'Value', 'Sample', str(y))):
                page.insert_text((65 + (i % 2) * 140, y + 16 + i // 2 * 25), label, fontsize=11)
        page.insert_text((50, 174), editorial, fontsize=11)
        page.insert_text((50, 195), 'Table B – Comparison', fontsize=11)
        doc.save(source)
    with fitz.open(source) as doc:
        page = doc[0]
        lines = page_lines(page, {})
        matching = next(line_rect(row) for row in lines if row['text'] == editorial)
        tables = page_artwork(page, {}, lines)
        assert len(tables) == 2
        assert all(not box.intersects(matching) for box, _ in tables)
        assert all(cells is not None for _, cells in tables)
    output = root / 'table separation.epub'
    report = convert_book(source, output, {'ocr': 'off', 'ocr_language': 'en-US'})
    assert report["content_check"]["pdf_pages_checked"] == 1
    assert not report["content_check"]["issues"]
    with ZipFile(output) as archive:
        import json
        rows = json.loads(archive.read("OEBPS/source-map.json"))["pages"]["1"]["lines"]
        assert any(row.get("in_figure") and row["text"] == "Group" for row in rows)
        assert any(not row.get("in_figure") and row["text"] == editorial for row in rows)
        texts = '\n'.join(''.join(ET.fromstring(archive.read(name)).itertext())
                          for name in archive.namelist() if name.endswith('.xhtml'))
        assert texts.count(editorial) == 1


def test_vector_tree_and_fraction(root):
    source = root / 'visual math.pdf'
    first = 'Keep this explanatory text above the branching figure searchable.'
    last = 'Keep the following conclusion as a regular paragraph.'
    with fitz.open() as doc:
        doc.set_metadata({'author': 'Author NameName'})
        page = doc.new_page(width=480, height=620)
        page.insert_text((50, 70), first, fontsize=11)
        for end in ((113, 112), (113, 193)):
            page.draw_line((82, 152), end)
            page.draw_line(end, (175, end[1]))
        page.draw_circle((76, 152), 6)
        page.insert_text((189, 115), 'Gain $90', fontsize=10)
        page.insert_text((189, 196), 'Loss $30', fontsize=10)
        page.insert_text((50, 289), 'Compute the quotient:', fontsize=12)
        page.insert_text((54, 335), 'Twice', fontsize=12)
        page.insert_text((103, 327), '3', fontsize=8)
        page.draw_line((102, 330), (109, 330), width=.5)
        page.insert_text((103, 339), '8', fontsize=8)
        page.insert_text((119, 335), '= 0.75.', fontsize=12)
        page.insert_text((50, 391), last, fontsize=11)
        doc.save(source)
    with fitz.open(source) as doc:
        page = doc[0]
        regions = page_artwork(page, {}, page_lines(page, {}))
        assert [(rect.y0 < 300, cells) for rect, cells in regions] == [(True, None), (False, None)]
        tree, fraction = [rect for rect, _ in regions]
        assert fitz.Rect(70, 112, 225, 193) in tree
        assert fitz.Rect(102, 321, 109, 339) in fraction
        assert tree.y0 > 82 and fraction.y1 < 370
    for extension in ('epub', 'kfx'):
        output = root / f'visual math.{extension}'
        result = convert_book(source, output, {'ocr': 'off', 'ocr_language': 'en-US'})
        assert result['cleanup']['repeated_pdf_author_removed'] == 1
        if extension == 'kfx':
            extracted = root / 'visual math reading copy.epub'
            _run('convert', '--quiet', output, extracted)
            output = extracted
        with ZipFile(output) as z:
            path = ET.fromstring(z.read('META-INF/container.xml')).find('.//{*}rootfile').get('full-path')
            assert ET.fromstring(z.read(path)).findtext('.//{*}creator') == 'Author Name'
            bodies = [ET.fromstring(z.read(name)).find('{*}body') for name in z.namelist() if name.endswith('.xhtml')]
            text = ' '.join(' '.join(''.join(body.itertext()) for body in bodies).split())
            assert first in text and last in text
            assert 'Gain $90' not in text and 'Loss $30' not in text
            assert sum(len(body.findall('.//{*}img')) for body in bodies) >= 3


def main():
 assert caption_kind("表 ll 一 3 1990 — 2017 年人类发展指数") == "table"
 assert caption_kind("图5-3）。") is None
 assert caption_kind("Table of Contents") is None
 credit = dict(x=94, y=364, right=510, bottom=373, size=9,
               text="资料来源： Survey office (2019).")
 url = dict(credit, x=74, y=379.5, bottom=389.5, size=10,
            text="Survey data at https ： / / example.org/archive/'")
 tail = dict(credit, x=74, y=396, right=121, bottom=404.8, size=8.8,
             text="Populat ion/.")
 assert source_notes([credit, url, tail], fitz.Rect(60, 100, 510, 359)) == [credit, url, tail]
 with TemporaryDirectory() as tmp:
  assert _span_text([{"text": " \x00"}])[0] == ""
  assert _span_text([{"text": "a\x00b"}])[0] == "a\x00b"
  test_single_column_chart(Path(tmp))
  test_indexed_jpx(Path(tmp))
  test_rotated_image_occurrence(Path(tmp))
  test_chart_label_margins(Path(tmp))
  test_cmyk_jpeg2000_image(Path(tmp))
  test_mixed_scan_illustrations(Path(tmp))
  test_pdf_wingdings_markers(Path(tmp))
  test_adjacent_tables_and_prose(Path(tmp))
  test_vector_tree_and_fraction(Path(tmp))
 with TemporaryDirectory() as tmp:
  root=Path(tmp);source=root/'text.pdf'
  with fitz.open() as d:
   for i in range(4):
    p=d.new_page();p.insert_text((70,80),'REPEATED BOOK HEADER',fontsize=12)
    lines=['First paragraph starts here and continues','through generously spaced text lines with','the final words in the same paragraph.']
    for n,t in enumerate(lines):p.insert_text((70,100+n*32),t,fontsize=12)
    p.insert_text((70,230),'Second paragraph is separate.',fontsize=12)
    p.insert_text((82,260),'Third paragraph with a modest indent.',fontsize=12)
    p.insert_text((70,790),'REPEATED FOOTER',fontsize=9)
    p.insert_text((280,815),str(i+1),fontsize=9)
   d.save(source)
  configs={'ocr_language':'en-US','ocr':'off','chapters':[dict(page=1,title='Reading text',level=1)]}
  for scan in (False,True):
   src=source;recognised={}
   if scan:
    src=root/'scanned.pdf'
    with fitz.open(source) as original,fitz.open() as d:
     for i,p in enumerate(original):
      image=p.get_pixmap(matrix=fitz.Matrix(1.5,1.5));q=d.new_page(width=p.rect.width,height=p.rect.height);q.insert_image(q.rect,stream=image.tobytes('png'))
      rows=[]
      for b in p.get_text('dict')['blocks']:
       if b['type']!=0:continue
       for l in b['lines']:
        x,y,right,bottom=l['bbox'];rows.append(dict(x=x,y=y,right=right,bottom=bottom,text=''.join(s['text'] for s in l['spans']),size=max(s['size'] for s in l['spans'])))
      recognised[i+1]=rows
     d.save(src)
   output=root/('scan.epub' if scan else 'text.epub')
   with patch('sota_folio.pdf.converter.local_ocr',return_value=recognised):convert(src,output,dict(configs,images='omit',ocr='auto' if scan else 'off'))
   with ZipFile(output) as z:
    trees=[ET.fromstring(z.read(n)) for n in z.namelist() if n.endswith('.xhtml') and '/s' in n]
    paras=[''.join(p.itertext()) for t in trees for p in t.findall('.//{*}p')]
    assert sum('First paragraph starts here and continues through generously spaced text lines with the final words in the same paragraph.'==p for p in paras)==4,paras
    assert sum(p=='Second paragraph is separate.' for p in paras)==4,paras
    assert sum(p=='Third paragraph with a modest indent.' for p in paras)==4,paras
    assert 'REPEATED BOOK HEADER' not in ''.join(paras) and 'REPEATED FOOTER' not in ''.join(paras)
 with TemporaryDirectory() as temp:
  root=Path(temp);source=root/'references.pdf'
  with fitz.open() as d:
   page=d.new_page(width=600,height=800)
   rows=[(70,100,20,'Author A. First reference.'),(86,125,10,'A continuation ending the first reference.'),(70,145,32,'Author B. Next reference.'),(86,177,10,'A continuation ending the second reference.'),(70,205,20,'Author C. Final reference.')]
   for x,y,size,text in rows:page.insert_text((x,y),text,fontsize=size)
   d.save(source)
  output=root/'references.epub'
  convert(source,output,{'ocr_language':'en-US','ocr':'off','images':'omit','chapters':[dict(page=1,title='References',level=1)]})
  with ZipFile(output) as z:
   paragraphs=[''.join(p.itertext()) for n in z.namelist() if re.search(r'/s\d+\.xhtml$',n) for p in ET.fromstring(z.read(n)).findall('.//{*}p')]
  assert 'Author A. First reference. A continuation ending the first reference.' in paragraphs,paragraphs
  assert 'Author B. Next reference. A continuation ending the second reference.' in paragraphs,paragraphs
 print('PDF layout passed for text layers and scanned OCR rows: wide-leading lines joined, blank-gap paragraphs separate, repeated headers/footers/folios removed.')
if __name__=='__main__':main()
