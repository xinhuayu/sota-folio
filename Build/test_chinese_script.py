"""Chinese conversion is optional, per book, and preserves link targets."""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from sota_folio.books import Book, Settings, conversion_config, SHARED_FIELDS
from sota_folio.convert.pipeline import convert_book


def main():
    assert "simplify_chinese" not in SHARED_FIELDS
    if sys.platform != "win32":
        return
    from sota_folio.convert.epub.chinese import convert_tree, simplify

    assert simplify("詩人眞爲藝術幷") == "诗人真为艺术并"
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
