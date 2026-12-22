"""Chinese conversion is optional, per book, and preserves link targets."""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from sota_folio.books import Book, Settings, conversion_config, SHARED_FIELDS
from sota_folio.convert.pipeline import convert_book


def check_script_coverage(simplify):
    import json
    from sota_folio.convert.checks import compare_epub, source_section

    lines = [
        "舊時圖書館還收藏許多關於傳統藝術的歷史記錄",
        "讀者對於這些著作與詩詞的來源經過詳細調查",
        "後來學者們將觀察到的現象寫成說明傳給後人",
    ]
    mapping = {
        "image_only_pages": [],
        "pages": {"1": {"lines": [{"text": v} for v in lines]}},
    }
    report = {"pdf_cleanup": {}, "cleanup": {"simplified_characters": 30}}
    with TemporaryDirectory() as folder:
        path = Path(folder) / "scan.epub"
        for indices in ((0, 1, 2), (0, 2), (1,)):
            text = simplify("".join(lines[i] for i in indices))
            body = f'<html><body><p data-source-pages="1">{text}</p></body></html>'
            with ZipFile(path, "w") as z:
                z.writestr(
                    "META-INF/container.xml",
                    '<container><rootfile full-path="book.opf"/></container>',
                )
                z.writestr(
                    "book.opf",
                    '<package><manifest><item id="a" href="a.xhtml" media-type="application/xhtml+xml"/></manifest><spine><itemref idref="a"/></spine></package>',
                )
                z.writestr("a.xhtml", body)
                z.writestr("OEBPS/source-map.json", json.dumps(mapping))
            result = compare_epub({"a.xhtml": source_section(ET.fromstring(body))}, path, report)
            assert result["pdf_pages_checked"] == 1, result
            assert result["low_coverage_pages"] == ([1] if len(indices) == 1 else []), result
            assert result["possible_gap_pages"] == ([1] if len(indices) == 2 else []), result


def main():
    assert "simplify_chinese" not in SHARED_FIELDS
    if sys.platform != "win32":
        return
    from sota_folio.convert.epub.chinese import convert_tree, simplify

    assert simplify("詩人眞爲藝術幷") == "诗人真为艺术并"
    assert simplify("對於後來的著作，什麽時候？") == "对于后来的著作，什么时候？"
    assert (
        simplify("於菟、於右任、https://example.org/後") == "於菟、於右任、https://example.org/後"
    )
    assert simplify("顯著，著名，讀著") == "显著，著名，读着"
    check_script_coverage(simplify)
    html = ET.fromstring(
        '<html lang="zh-TW"><body><a href="書.xhtml#詩">藝術</a>體<code>詩</code><span lang="ja">國</span></body></html>'
    )
    assert convert_tree(html, "html") == 3
    assert html.get("lang") == "zh-CN"
    assert html.find(".//a").get("href") == "書.xhtml#詩"
    assert "".join(html.itertext()) == "艺术体詩國"
    ncx = ET.fromstring('<navPoint><text>導論</text><content src="#導論"/></navPoint>')
    convert_tree(ncx, "ncx")
    assert ncx[0].text == "导论" and ncx[1].get("src") == "#導論"
    with TemporaryDirectory() as folder:
        root = Path(folder)
        src = root / "input.md"
        src.write_text("# 導論\n\n傳統藝術與歷史。\n", encoding="utf-8")
        for mode, term in ((False, "傳統藝術"), (True, "传统艺术")):
            book = Book(src, Settings(simplify_chinese=True) if mode else Settings())
            dest = root / f"{mode}.epub"
            convert_book(src, dest, conversion_config(book, ".epub"))
            with ZipFile(dest) as z:
                assert any(term.encode() in z.read(p) for p in z.namelist() if p.endswith(".xhtml"))
    print("Chinese script checks passed")


if __name__ == "__main__":
    main()
