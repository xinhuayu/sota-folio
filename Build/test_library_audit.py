"""Exercise audit results, the USB protocol and the real tab without a Kindle."""
import csv
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import tkinter as tk
from unittest.mock import patch, Mock
from zipfile import ZipFile

from PIL import Image
from Build.test_window import make_pdf, pump
from sota_folio.kindle import audit
from sota_folio.convert.pipeline import convert_book
from sota_folio.convert.kfx.images import compress_kfx_images


def check_kfx_repair(base):
    from Build.test_kindle_transfer import make_covered_kfx
    from sota_folio.kindle import repair, kfx_repair as k
    docs = base / "documents"
    docs.mkdir()
    cache = base / "system/thumbnails"
    cache.mkdir(parents=True)
    book = make_covered_kfx(base)
    ids = k.identifiers(book)
    exported = base / "export.epub"
    rebuilt = base / "rebuilt.kfx"
    k._run("convert", "-q", book, exported)
    k._run("convert", "-q", exported, rebuilt)
    k.restore_ids(rebuilt, ids)
    assert ids == k.identifiers(rebuilt)
    data = book.read_bytes()
    entities = k._container(data)[2]
    index, = [i for i, e in enumerate(entities) if e.kind == k.RAW_MEDIA]
    desc = entities[index - 1]
    raw = data[desc.start+len(k.PREFIX):desc.start+desc.length]
    record = raw[:4]+k._sized(0xde, raw[6:raw.index(b"\x03\xa6")]+b"\x01\xa2\x8dimage/svg+xml")
    missing = (b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 1200">'
               b'<image href="missing.jpg"/></svg>')
    damaged = k._rewrite(data, {index-1: record, index: missing})
    target = docs / "Keep this name.kfx"
    target.write_bytes(damaged)
    thumb = cache / "thumbnail_{content_id}_{cde_content_type}_portrait.jpg".format(**ids)
    thumb.write_bytes(b"stale")
    device = dict(kind="folder", path=docs)
    row = audit.inspect(target, target.name)
    assert row["plan"] == k.TITLE_PAGE, row
    other = dict(row, title="Other name", path="Other.kfx", sha256="different")
    audit.duplicates([row, other])
    assert row["duplicate"] == "Same ID" and not repair.eligible(row, device)
    audit.duplicates([row])
    usb_row = dict(row, path="documents/"+target.name)
    def receive(device, work, progress):
        assert device["audit_name"] == usb_row["path"]
        source = work/"000000.kfx"
        source.write_bytes(damaged)
        yield usb_row["path"], source, len(damaged), None, 1, 1
    def send(request):
        assert request["name"] == target.name and request["replace_existing"]
        assert request["previous_sha256"] == row["sha256"]
        assert Path(request["thumbnail"]).name == thumb.name
        assert k.identifiers(Path(request["source"])) == ids
        assert request["thumbnail_book_sha256"] == repair.transfer._hash(Path(request["source"]))
        return dict(kindle_verified=True, kindle_replaced=True, kindle_thumbnail="refreshed")
    with patch.object(audit, "_usb", receive), patch.object(repair.transfer, "_shell", send):
        assert repair.replace(usb_row, dict(kind="mtp", id="mock"), base / "backups")["severity"] == "Passed"
    result = repair.replace(row, device, base / "backups")
    assert result["severity"] == "Passed" and k.identifiers(target) == ids
    assert list(docs.iterdir()) == [target] and list(cache.iterdir()) == [thumb]
    assert next((base / "backups").rglob(target.name)).read_bytes() == damaged
    with Image.open(thumb) as image:
        image.verify()


def main():
    with TemporaryDirectory() as folder, patch.dict(os.environ, LOCALAPPDATA=folder):
        from sota_folio.app import App
        base = Path(folder)
        check_kfx_repair(base)
        library = base / "books"
        library.mkdir()
        make_pdf(library / "pdf.pdf")
        (library / "bad.kfx").write_bytes(b"CONT")
        (library / "protected.kfx").write_bytes(b"\xeaDRMION\xee")
        (library / "notes.sdr").mkdir()
        (library / "notes.sdr" / "skip.azw").touch()
        with ZipFile(library / "a.epub", "w") as z:
            z.writestr("META-INF/container.xml", '<container><rootfile full-path="x.opf"/></container>')
            z.writestr("x.opf", '<package><metadata><title>图书</title><creator>Author</creator></metadata>'
                       '<manifest><item id="x" href="a.xhtml" media-type="application/xhtml+xml"/></manifest>'
                       '<spine><itemref idref="x"/></spine></package>')
            z.writestr("a.xhtml", '<html><body id="ok"><a href="#ok">Good</a><a href="#bad">Bad</a>'
                       '<script src="../js/kobo.js"></script><link href="template.xpgt"/>'
                       '<img src="missing.jpg"/><img src="missing.jpg"/>'
                       '<a href="https://example.org">Outside</a></body></html>')
        shutil.copyfile(library / "a.epub", library / "b.epub")
        shutil.copyfile(library / "a.epub", library / "c.epub")
        with ZipFile(library / "c.epub", "a") as z:
            z.comment = b"Other edition"
        Image.new("RGBA", (320, 160), (255, 0, 0, 128)).save(base / "chart.png", compress_level=0)
        page = base / "book.html"
        page.write_text('<h1>Sample</h1><p>Introduction.</p><img src="chart.png"/>')
        book = library / "test.kfx"
        convert_book(page, book, dict(kfx_grayscale=False, optimize_images=False))
        shrunk = base / "shrunk.kfx"
        compress_kfx_images(book, shrunk, extra_lossless=True)
        saving = book.stat().st_size - shrunk.stat().st_size
        assert saving > 0
        assert audit.inspect(book, book.name, savings="quick")["saved"] > 0
        assert audit.inspect(shrunk, shrunk.name, savings=True)["saved"] == 0
        def snapshot():
            return {p.name:p.read_bytes() for p in library.rglob("*") if p.is_file()}
        before = snapshot()
        root = tk.Tk()
        root.withdraw()
        window = App(root)
        tab = window.audit_tab
        window.tabs.select(tab)
        tab.measure.set(True)
        tab.start(dict(kind="folder", name="Test", path=library))
        pump(root, lambda: window.job is None)
        rows = {r["path"]:r for r in tab.rows}
        print(tab.summary.get(), saving, rows.get("test.kfx"))
        assert len(rows) == 7 and before == snapshot()
        assert rows["test.kfx"]["saved"] == saving
        assert rows["pdf.pdf"]["status"] == "Passed"
        assert rows["protected.kfx"]["status"] == "Protected"
        assert rows["bad.kfx"]["status"] == "Review"
        assert rows["a.epub"]["duplicate"] == "Exact" and rows["c.epub"]["duplicate"] == "Possible"
        assert len(rows["a.epub"]["images"]) == len(rows["a.epub"]["links"]) == 1
        assert "2 references" in rows["a.epub"]["images"][0]
        tab.mode.set("Duplicates")
        tab.sort("size")
        assert len(tab.tree.get_children()) == 3
        tab.tree.selection_set("0")
        tab.detail()
        assert "missing.jpg" in tab.details.get("1.0", "end")
        report = base / "audit.csv"
        with patch("tkinter.filedialog.asksaveasfilename", return_value=str(report)):
            tab.export()
        with report.open(encoding="utf-8-sig", newline="") as stream:
            assert len(list(csv.DictReader(stream))) == 7
        from sota_folio.kindle import repair
        sample = library / "repair.epub"
        def example(body):
            with ZipFile(library / "a.epub") as src, ZipFile(sample, "w") as out:
                for n in src.namelist():
                    data = src.read(n).replace("图书".encode(), b"Example")
                    if n == "a.xhtml":
                        data = f'<html><body id="note1">{body}</body></html>'.encode()
                    out.writestr(n, data)
            return audit.inspect(sample, sample.name)
        assert example('<a href="cover.xhtml">Cover</a>')["severity"] == "Minor"
        assert example('<a href="001_Cover.xhtml#cover">Cover</a>')["severity"] == "Minor"
        assert example('<a href="001_Cover.xhtml#cover">Table 2</a>')["severity"] == "Problem"
        assert example('<p>【缺文说明】本电子版在此处中断。</p>')["severity"] == "Problem"
        assert example('<p>正文</p><img src="unlabelled.png"/><p>后文</p>')["severity"] == "Check"
        assert example('<img role="doc-cover" src="book.jpg"/>')["severity"] == "Minor"
        assert example('<img src="a.png" width="36"/><p>下一节</p>')["severity"] == "Minor"
        assert example('<p>表 3-1</p><img src="a.png" width="36"/>')["severity"] == "Problem"
        assert example('<img src="cover.jpg"/><img src="diagram.jpg"/>')["severity"] == "Problem"
        assert example('<a href="cover.xhtml">Cover</a><a href="gone.xhtml">Chapter 7</a>')["severity"] == "Problem"
        assert example('<p>正文</p><img src="art.jpg" width="600"/><p>后文</p>')["severity"] == "Problem"
        assert example('<p>前文���不可读的正文</p>')["severity"] == "Problem"
        assert example('<p>【缺文说明】后文遗失。</p><a href="cover.xhtml">Cover</a>')["severity"] == "Problem"
        assert example('<p>正文</p><img src="cover.jpg"/><p>Figure 2.1</p>')["severity"] == "Problem"
        assert example('<p>第一节</p><img src="art.png"/><p>第二节</p>')["severity"] == "Check"
        assert example('<p>【缺文说明】遗失</p>')["reasons"]
        dangling = example('<a id="fnref_2" href="#fn_2">[2]</a>')
        assert dangling["optional"] and dangling["plan"]
        assert not example('<a id="fnref_2" href="#chapter_2">[2]</a>')["plan"]
        existing = example('<a id="noteBack_1" href="#missingNotes">[1]</a><div id="missingNotes">缺注</div>')
        assert existing["severity"] == "Check" and not existing["plan"]
        from sota_folio.kindle.editorial import metadata
        import xml.etree.ElementTree as ET
        pages = [("a", ET.fromstring("<body><p>河流与城市的四季</p><p>甲甲 著</p><p>乙乙 译</p></body>")),
                 ("b", ET.fromstring("<body><p>河流与城市的四季/甲甲著；乙乙译</p></body>"))]
        wrong = dict(title="河流与城市的季",author="乙乙")
        assert metadata(pages,wrong) == dict(title="河流与城市的四季",author="甲甲")
        assert not metadata(pages[:1],wrong)
        optional = example('<a id="noteBack_1" href="XXXXXXXX">[1]</a>')
        assert optional["severity"] == "Check" and optional["optional"]
        fixed, _, result = repair.prepare(sample, optional, base)
        with ZipFile(fixed) as z:
            assert b"[1]</span>" in z.read("a.xhtml") and b"XXXXXXXX" not in z.read("a.xhtml")
        assert result["severity"] == "Passed"
        assert not example('<a id="noteBack_2" href="XXXXXXXX">Appendix</a>')["plan"]
        assert example('<a id="fnref_1" href="#bad">1</a><a id="fn_1" href="#fnref_1">1</a>')["plan"]
        assert example('<p>这是一个普通的测试段落。。其余文字应当保留。</p>')["optional"]
        assert not example('<p>这是一个普通的测试段落。。。其余文字应当保留。</p>')["plan"]
        assert not example('<p>这是一个普通的测试段落。□其余文字应当保留。</p>')["plan"]
        assert example('<a id="noteBack_1" href="XXXXXXXX">[1]</a><p id="note_1">Note</p>')["plan"]
        assert example('<a id="annot" href="XXXXXXXX">1-1</a> A readable note follows.')["severity"] == "Minor"
        from sota_folio.kindle import recovery
        from io import BytesIO
        url = "https://res.weread.qq.com/wrepub/CB_table.png"
        for unsafe in (url+"?token=1", url+"/../a.png", url.replace("qq.com", "qq.com.invalid"),
                       url.replace("res.weread.qq.com", "127.0.0.1")):
            assert not recovery.address(unsafe)
        broken = '<img src="https:/res.weread.qq.com/wrepub/CB_&lt;span style="x"/><a href="https://t.me/test">EPUB...</a>table.png"/&gt;'
        with patch.object(recovery, "fetch") as fetch:
            row = example(broken+f'<img src="{url}"/>')
            assert row["hosts"] == ["res.weread.qq.com"] and row["plan"]
            try:
                repair.prepare(sample, row, base)
                raise AssertionError("Missing permission")
            except ValueError as exc:
                assert "confirmation" in str(exc)
            fetch.assert_not_called()
            original = sample.read_bytes()
            fetch.return_value = b"<html>Error</html>"
            try:
                repair.prepare(sample, row, base, row["hosts"])
                raise AssertionError("Invalid download accepted")
            except OSError:
                assert sample.read_bytes() == original
            fetch.reset_mock()
            image = BytesIO()
            Image.new("RGB", (80, 90)).save(image, "PNG")
            fetch.return_value = image.getvalue()
            fixed, _, after = repair.prepare(sample, row, base, row["hosts"])
            fetch.assert_called_once_with(url)
            assert after["severity"] == "Passed"
            with ZipFile(fixed) as z:
                assert z.read("a.xhtml").count(b"folio-recovered-0.png") == 2
        assert not example('<img src="figure.jpg"/>')["plan"]
        assert not example('<a href="old.xhtml#note1">1</a><img src="https://example.org/art"/>')["plan"]
        row = example('<a href="old.xhtml#note1">1</a><a href="#note1" type="noteref"><img src="note.png"/></a>')
        assert row["plan"] and not repair.eligible(dict(row, duplicate="Possible"), tab.device)
        original = sample.read_bytes()
        sample.write_bytes(b"changed")
        try:
            repair.replace(row, tab.device, base / "backup")
        except ValueError:
            assert sample.read_bytes() == b"changed"
        else:
            raise AssertionError("Changed file accepted")
        sample.write_bytes(original)
        tab.start(tab.device)
        pump(root, lambda: window.job is None)
        tab.mode.set("Repairable")
        tab.refresh()
        assert len(tab.tree.get_children()) == 1
        real_replace = repair.replace
        with patch("tkinter.messagebox.askyesno", return_value=True), patch.object(
                repair, "replace", side_effect=lambda r, dev: real_replace(r, dev, base / "backup")):
            tab.repair_books()
            pump(root, lambda: window.job is None)
        assert "1 of 1 replaced" in tab.summary.get(), tab.summary.get()
        assert next((base / "backup").rglob(sample.name)).read_bytes() == original
        assert audit.inspect(sample, sample.name)["severity"] == "Passed"
        assert len(list(library.glob("*.epub"))) == 4
        window.close()

        def device(args, **kwargs):
            work = Path(args[1]).parent
            assert json.loads(Path(args[1]).read_text())["action"] == "audit"
            records = [dict(total=2)]
            for i in range(2):
                local = f"{i:06d}.txt"
                (work / local).write_bytes(b"abc")
                records.append(dict(local=local, path=f"documents/{i}.txt", size=3+i, error=None))
            (work / "books.jsonl").write_text("".join(json.dumps(r)+"\n" for r in records))
            Path(args[2]).write_text(json.dumps(records[0]))
            return Mock(returncode=0, **{"poll.return_value":0})
        results = []
        with patch.object(audit.subprocess, "Popen", side_effect=device):
            audit.scan(dict(kind="mtp", id="Test"), False,
                       lambda k, v: results.append(v["status"]) if k == "row" else None)
        assert results == ["Limited", "Review"]
        print("Library audit passed")


if __name__ == "__main__":
    main()
