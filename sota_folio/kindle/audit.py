"""Local, read-only library checks. Never apply repairs to the audited book."""
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import posixpath
import re
from contextlib import closing
import struct
import subprocess
import tempfile
import time
import unicodedata
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from PIL import Image
from sota_folio.cancellation import checked, checkpoint, ConversionCancelled
from sota_folio.paths import RUNTIME_DIR
from sota_folio.convert.epub.repair import parse_book_xml

FORMATS = set("kfx azw azw1 azw2 azw3 azw4 azw5 azw6 azw7 azw8 azw9 mobi prc epub txt pdf kpf cbz cbr doc docx html htm rtf fb2 tpz pobi djvu".split())


def _usb(device, work, progress):
    request, response = work / "request.json", work / "response.json"
    request.write_text(json.dumps(dict(action="audit", device=device["id"], name=device.get("audit_name"))), encoding="utf8")
    log = work / "books.jsonl"
    proc = subprocess.Popen([str(RUNTIME_DIR / "kindle_usb.exe"), str(request), str(response)],
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    offset = count = 0
    total = None
    try:
        while True:
            checkpoint()
            finished = proc.poll() is not None
            if log.exists():
                with log.open("rb") as stream:
                    stream.seek(offset)
                    while True:
                        line = stream.readline()
                        if not line.endswith(b"\n"):
                            break
                        offset = stream.tell()
                        item = json.loads(line)
                        if "total" in item:
                            total = item["total"]
                            progress("status", f"Found {total} books. Reading over USB…")
                            continue
                        count += 1
                        suffix = Path(item["path"]).suffix.lower()
                        if (item["local"] != f"{count-1:06d}{suffix}"
                                or suffix[1:] not in FORMATS):
                            raise ValueError("Unexpected USB inventory entry.")
                        yield item["path"], work / item["local"], item["size"], item["error"], count, total
            if finished:
                result = json.loads(response.read_text("utf-8-sig")) if response.exists() else {}
                if proc.returncode or total is None or count != total or result.get("total") != count:
                    raise OSError(result.get("error") or "Incomplete USB scan. Reconnect the Kindle.")
                return
            time.sleep(.15)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def _folder(root):
    paths = []
    def fail(error):
        raise error
    for directory, folders, names in checked(os.walk(root, onerror=fail)):
        folders[:] = [n for n in folders if not n.startswith(".") and not n.lower().endswith(".sdr")
                      and not (Path(directory) / n).is_junction()]
        paths.extend(Path(directory) / n for n in names if Path(n).suffix.lower()[1:] in FORMATS
                     and not n.startswith(".") and not (Path(directory) / n).is_symlink())
    for i, path in enumerate(sorted(paths), 1):
        yield path.relative_to(root).as_posix(), path, None, None, i, len(paths)


def _epub(path, row, imported=False, output=None, allowed_hosts=()):
    with ZipFile(path) as z:
        if z.testzip():
            raise ValueError("Failed archive checksum.")
        names = set(z.namelist())
        if len(names) != len(z.infolist()):
            raise ValueError("Duplicate ZIP members.")
        opf = ET.fromstring(z.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
        package = ET.fromstring(z.read(opf))
        meta = package.find("{*}metadata")
        row["title"] = (meta.findtext("{*}title") or "").strip() or row["title"]
        row["author"] = ", ".join(n.text for n in meta.findall("{*}creator") if n.text)
        docs, ids, items = {}, {}, {}
        from . import recovery
        mended = set()
        images, missing = set(), set()
        def resolve(name, href):
            u = urlsplit(href)
            if u.scheme or u.netloc:
                return None, ""
            target = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(u.path))) if u.path else name
            return target, unquote(u.fragment)
        for item in checked(package.findall("{*}manifest/{*}item")):
            name, _ = resolve(opf, item.attrib["href"])
            if not name:
                continue
            items[item.attrib["id"]] = name
            media = item.get("media-type", "")
            if media == "application/octet-stream" and name in names:
                with z.open(name) as stream:
                    if re.search(br"<(?:[\w.-]+:)?svg[\s>]", stream.read(1024)):
                        media = "image/svg+xml"
            if media.startswith("image/"):
                images.add(name)
            if name not in names:
                if name not in images:
                    row["issues"].append("Missing resource · " + name)
                continue
            if media in ("application/xhtml+xml", "text/html", "application/x-dtbncx+xml", "image/svg+xml"):
                stats = {}
                data = z.read(name)
                clean = recovery.mend(data)
                if data != clean:
                    mended.add(name)
                    row["links"].append(name+" → split markup")
                tree = parse_book_xml(clean, name, stats, html=media in ("application/xhtml+xml", "text/html"))
                if stats and not imported:
                    row["issues"].append("Check markup · " + name)
                docs[name] = tree
                anchors = {}
                warned = False
                for node in tree.iter():
                    key = node.get("id")
                    if not key:
                        continue
                    prior = anchors.setdefault(key, node)
                    if prior is node or warned:
                        continue
                    if (node.tag == prior.tag == "{http://www.w3.org/2000/svg}path"
                            and node.attrib == prior.attrib and not len(node) and not len(prior)):
                        continue
                    row["issues"].append("Duplicate anchor · " + name)
                    warned = True
                ids[name] = set(anchors) | {n.get("name") for n in tree.findall(".//{*}a[@name]")}
        spine = package.findall("{*}spine/{*}itemref")
        if not spine:
            raise ValueError("Empty reading order.")
        for ref in spine:
            name = items.get(ref.get("idref"))
            if name not in docs and name not in images:
                row["issues"].append(f"Missing reading section · {name or ref.get('idref')}")
        row["sections"] = len(spine)
        first = items.get(spine[0].get("idref"))
        opening = {first}
        if first in docs:
            for element in docs[first].iter():
                if str(element.tag).split("}")[-1] == "img" and element.get("src"):
                    opening.add(resolve(first, element.get("src"))[0])
        from .repair import Plan
        plan = Plan(docs, ids, resolve, names)
        from . import editorial, impact
        evidence = impact.Evidence(docs,[items.get(ref.get("idref")) for ref in spine],z)
        row.update(impact=0,reasons=[],damaged_text=[])
        if mended:
            evidence.add(3,"Broken markup interrupts a resource")

        editorial.inspect(plan, [items.get(ref.get("idref")) for ref in spine], meta, row)
        from sota_folio.authors import recover, pictures, unknown
        if row.get("format") in ("EPUB", "KFX", "AZW3") and unknown(row["author"]) and not row.get("correction"):
            row["unknown_author"] = True
            order = [items.get(ref.get("idref")) for ref in spine]
            pages = [(n, docs[n].find("{*}body")) for n in order if n in docs]
            pages = [(n, b) for n, b in pages if b is not None]
            name, credit_source = recover(meta, pages, Path(row["path"]).stem, lambda: pictures(
                package, pages, items, lambda n,h: resolve(n,h)[0], z.read))
            if name:
                row["correction"] = dict(title=row["title"], author=name)
                row["editorial"].insert(0, f"Author from {credit_source} · {name}")
            elif credit_source:
                row["cautions"].append(credit_source)
        mended.update(plan.edited)
        for name, tree in checked(docs.items()):
            fallback = set()
            for switch in tree.findall(".//{*}switch"):
                if any(resolve(name, im.get("src"))[0] in names
                       for im in switch.findall("{*}default//{*}img[@src]")):
                    fallback.update(switch.findall("{*}case//{*}image"))
            for node in tree.iter():
                tag = str(node.tag).split("}")[-1]
                if tag in ("p","div","span","aside") and node.text and ("缺文" in node.text or "中断" in node.text or "[" in node.text) and impact.NOTICE.search(node.text):
                    evidence.add(3,"Explicit missing passage notice · "+name)
                if tag in ("link", "script"):
                    continue
                for attr in ("src", "href", "{http://www.w3.org/1999/xlink}href"):
                    value = node.get(attr)
                    if not value:
                        continue
                    try:
                        target, anchor = resolve(name, value)
                    except ValueError:
                        evidence.add(3,"Invalid link address")
                        plan.blocked = True
                        row["links"].append(f"{name} → {value}")
                        continue
                    if not target and tag in ("img", "image") and value.lower().startswith(("http:", "https:", "//")):
                        if node in fallback:
                            continue
                        row["images"].append(f"{name} → {value}")
                        evidence.images.append((name,node,value))
                        url = recovery.address(value)
                        if url:
                            plan.remote.setdefault(url, []).append((name, node, attr))
                        else:
                            plan.blocked = True
                    if not target or (node in fallback and target not in names):
                        continue
                    if tag in ("img", "image"):
                        images.add(target)
                    if target not in names and tag in ("img", "image"):
                        minor = plan.minor
                        plan.image(name, node, target)
                        if plan.minor>minor:
                            evidence.add(1,"Sharing graphic")
                        else:
                            evidence.images.append((name,node,value))
                        missing.add(target)
                        row["images"].append(f"{name} → {value}")
                    elif target not in names or (anchor and target in ids and anchor not in ids[target]
                                                 and not anchor.startswith("epubcfi(")):
                        minor, inactive = plan.minor, len(plan.inactive)
                        secondary = plan.secondary
                        plan.secondary = False
                        plan.link(name, node, target, anchor, attr)
                        if plan.minor>minor:
                            evidence.add(1,"Cover shortcut")
                        elif plan.secondary:
                            evidence.add(1,"Front matter or note return with readable text")
                        elif len(plan.inactive)>inactive:
                            evidence.add(2,"Missing note destination")
                        else:
                            evidence.shortcut(name,node,target,plan)
                        plan.secondary |= secondary
                        row["links"].append(f"{name} → {value}")
        for name in checked(sorted(images)):
            if name not in names:
                if name not in missing:
                    plan.blocked = True
                    evidence.add(3 if name in evidence.order else 2,"Missing manifest image")
                    row["images"].append(name)
            elif name not in docs:
                try:
                    with Image.open(io.BytesIO(z.read(name))) as image:
                        image.load()
                except Exception as exc:
                    plan.blocked = True
                    evidence.add(3,"Unreadable embedded image")
                    row["images"].append(f"{name} · {exc}")
        plan.finish(row, z, output, mended, opf, package, allowed_hosts)
        if row.get("format") == "KFX" and not plan.remote and not row["editorial"]:
            from .kfx_repair import opening as check_opening
            check_opening(row, docs, first, resolve)
            if row.get("opening_resource"):
                evidence.images.clear()
        evidence.finish(row)
        if row.get("format") in ("AZW3", "KFX"):
            content = hashlib.sha256()
            art = links = nav = 0
            for tree in docs.values():
                nav += len(tree.findall(".//{*}navPoint"))
                art += len(tree.findall(".//{*}img")) + (0 if tree.tag.endswith("}svg") else len(tree.findall(".//{*}image")))
                links += sum(not urlsplit(el.get("href")).scheme for el in tree.findall(".//{*}a[@href]"))
            for ref in spine:
                tree = docs.get(items.get(ref.get("idref")))
                body = tree.find("{*}body") if tree is not None else None
                if body is not None:
                    content.update("".join("".join(body.itertext()).split()).encode())
            row.update(text_digest=content.hexdigest(), artwork=art, navigation=nav, internal_links=links)
        group_references(row)
        if row["images"] and all(i.split(" → ")[0] in opening for i in row["images"]):
            row["opening_images"] = True
        row["checks"] = "Archive, reading order, internal links and image decoding"


def _pdf(path, row):
    import pymupdf
    with pymupdf.open(path) as doc:
        if doc.needs_pass:
            row["status"] = "Protected"
            return
        if not len(doc):
            raise ValueError("Empty PDF.")
        if doc.is_repaired:
            row["issues"].append("PDF required structural recovery.")
        row.update(sections=len(doc), title=doc.metadata.get("title") or row["title"],
                   author=doc.metadata.get("author") or "")
        from sota_folio.authors import unknown, pdf_credit
        if unknown(row["author"]):
            name, evidence = pdf_credit(doc, row["title"], Path(row["path"]).stem)
            row["unknown_author"] = True
            if name or evidence:
                row["cautions"] = [f"PDF author · {name} ({evidence})" if name else evidence]
        seen = set()
        for page in checked(doc):
            page.get_displaylist()
            for link in page.get_links():
                if link["kind"] == pymupdf.LINK_GOTO and not 0 <= link.get("page", -1) < len(doc):
                    row["links"].append(f"Page {page.number + 1} · invalid destination")
            for image in page.get_images():
                xref = image[0]
                if xref and xref not in seen:
                    seen.add(xref)
                    try:
                        if not doc.extract_image(xref):
                            raise ValueError("Missing image")
                    except Exception as exc:
                        row["images"].append(f"Page {page.number + 1} · {exc}")
        row["checks"] = "PDF pages, internal destinations and image resources"


def _protected(path, ext):
    with path.open("rb") as f:
        h = f.read(78)
        if ext == "kfx":
            if h.startswith(b"\xeaDRMION\xee"):
                return True
            if not h.startswith(b"CONT"):
                raise ValueError("Invalid KFX header.")
            return False
        if len(h) != 78 or h[60:68] not in (b"BOOKMOBI", b"TEXtREAd"):
            raise ValueError("Unrecognized Kindle header.")
        count = int.from_bytes(h[76:78], "big")
        table = f.read(count * 8)
        offsets = [a for a, _ in struct.iter_unpack(">II", table)]
        if (not count or len(offsets) != count or offsets[0] < f.tell()
                or offsets[-1] > path.stat().st_size or offsets != sorted(offsets)):
            raise ValueError("Invalid record boundaries.")
        f.seek(offsets[0])
        header = f.read(16)
        if len(header) < 16:
            raise ValueError("Truncated Kindle header.")
        return header[12:14] != b"\0\0"


def quick_png(data):
    """Try a bounded lossless pass for library estimates, preserving display metadata."""
    import oxipng
    from sota_folio.images import VISUAL_METADATA
    try:
        with Image.open(io.BytesIO(data)) as src:
            if (src.width * src.height > 16_000_000 or src.is_animated or data[24] == 16
                    or src.mode not in ("1", "L", "LA", "P", "RGB", "RGBA")):
                return data
            alt = oxipng.optimize_from_memory(data, level=1, deflate=oxipng.Deflaters.libdeflater(6))
            if len(alt) < len(data):
                with Image.open(io.BytesIO(alt)) as im:
                    if (im.size == src.size and all(im.info.get(k) == src.info.get(k) for k in VISUAL_METADATA)
                            and im.convert("RGBA").tobytes() == src.convert("RGBA").tobytes()):
                        return alt
    except (oxipng.PngError, OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        pass
    return data


def estimate(path):
    from sota_folio.convert.kfx.images import _container, _compact_image, RAW_MEDIA, UNENCRYPTED_ENTITY, JPEG, PNG
    data = path.read_bytes()
    total = 0
    for e in checked(_container(data)[2]):
        start = e.start + len(UNENCRYPTED_ENTITY)
        end = e.start + e.length
        if e.kind != RAW_MEDIA or end - start < 8192 or not data.startswith((PNG, JPEG), start):
            continue
        image = data[start:end]
        candidate = quick_png(image) if image.startswith(PNG) else _compact_image(image)
        total += len(image) - len(candidate)
    return total


def inspect(path, display, expected=None, error=None, savings=False, notify=lambda text: None):
    ext = path.suffix.lower()[1:]
    row = dict(path=display, title=Path(display).stem, author="", format=ext.upper(), size=0,
               sha256="", sections=0, status="Passed", checks="File size and SHA-256",
               links=[], images=[], issues=[], saved=None, duplicate="", hosts=[], plan="", result="")
    try:
        if error:
            raise OSError(error)
        size = row["size"] = path.stat().st_size
        if expected is not None and size != expected:
            raise ValueError("Incomplete USB read.")
        digest = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in checked(iter(lambda: f.read(1024 * 1024), b"")):
                digest.update(chunk)
        row["sha256"] = digest.hexdigest()
        if not size:
            raise ValueError("Empty file.")
        if ext == "pdf":
            _pdf(path, row)
        elif ext == "epub":
            _epub(path, row)
        elif ext in ("azw", "azw3", "mobi", "prc", "kfx"):
            if _protected(path, ext):
                row["status"] = "Protected"
                row["severity"] = "Protected"
                return row
            with tempfile.TemporaryDirectory(prefix="folio-check-") as folder:
                temp = Path(folder)
                epub = temp / "check.epub"
                eligible = False
                if ext == "kfx":
                    from sota_folio.convert.kfx.images import _container, UnsupportedKfx
                    from sota_folio.convert.kfx.writer import _run
                    try:
                        _container(path.read_bytes())
                        eligible = True
                    except UnsupportedKfx:
                        pass
                    _run("convert", "--quiet", path, epub)
                else:
                    from sota_folio.convert.mobi.reader import convert_mobi
                    convert_mobi(path, epub, remove_watermark=False, optimize_images=False)
                _epub(epub, row, imported=True)
                if ext == "kfx":
                    from .kfx_repair import identifiers, TITLE_PAGE, REUSE
                    try:
                        meta = identifiers(path)
                    except (ValueError, RuntimeError, OSError):
                        meta = {}
                    row["kindle_id"] = meta.get("content_id")
                    if not eligible or not meta:
                        row["plan"] = ""
                    elif row.get("opening_resource"):
                        row["plan"] = (TITLE_PAGE if meta.get("cover_image") in
                                       (None, Path(row["opening_resource"]).name) else REUSE)
                    elif not meta.get("cover_image"):
                        row["plan"] = ""
                if ext == "azw3":
                    from .repair import identity
                    try:
                        row["kindle_id"] = identity(path)[0]["asin"]
                    except (Exception, SystemExit):
                        row["plan"] = ""
                if eligible:
                    row["checks"] += ", KFX payload checksum"
                if eligible and savings == "quick":
                    notify("Estimating lossless savings")
                    row["saved"] = estimate(path)
                    row["checks"] += ", quick lossless estimate"
                elif eligible and savings:
                    from sota_folio.convert.kfx.images import compress_kfx_images
                    notify("Testing lossless compression")
                    result = compress_kfx_images(path, temp / "smaller.kfx", extra_lossless=True)
                    if "extra_lossless_bytes" in result:
                        row["saved"] = result["original_bytes"] - result["output_bytes"]
        else:
            row["status"] = "Limited"
    except ConversionCancelled:
        raise
    except (Exception, SystemExit) as exc:
        row["issues"].append(str(exc) or type(exc).__name__)
        if not row["sha256"]:
            row["checks"] = "Read failed"
    if row["issues"] or row["links"] or row["images"] or row.get("editorial") or row.get("cautions") or row.get("impact"):
        row["status"] = "Review"
    row["severity"] = row["status"]
    if row["issues"]:
        row["plan"] = ""
        row["severity"] = "Check" if row.get("impact") != 3 and all(i.startswith("Check markup") for i in row["issues"]) and not (row["links"] or row["images"]) else "Problem"
    elif row.get("impact"):
        row["severity"] = {1:"Minor",2:"Check",3:"Problem"}[row["impact"]]
        if row.get("damaged_text") or any(s.startswith("Explicit missing passage") for s in row["reasons"]):
            row["plan"] = ""
        if row["plan"] and row["impact"]<3:
            row["optional"] = True
    elif row.get("optional") and row.get("plan"):
        row["severity"] = "Check"
    elif row.get("editorial") and row.get("plan"):
        row["severity"] = "Problem"
    elif (row.get("cautions") or row.get("editorial")) and not (row["links"] or row["images"]):
        row["severity"] = "Check"
    elif row["status"] == "Review":
        row["severity"] = "Check" if row.get("secondary_only") else "Minor" if row.get("minor_only") else "Problem"
    return row


def scan(device, savings, emit):
    with tempfile.TemporaryDirectory(prefix="folio-audit-") as folder:
        local = device["kind"] == "folder"
        stream = _folder(Path(device["path"])) if local else _usb(device, Path(folder), emit)
        with closing(stream):
            for display, path, size, error, index, total in checked(stream):
                def notify(stage):
                    emit("status", f"{stage} {index} of {total} · {Path(display).name[:55]}")
                notify("Checking")
                row = inspect(path, display, size, error, savings, notify)
                emit("row", row)
                if not local:
                    path.unlink(missing_ok=True)


def group_references(row):
    """Keep the first location and the number of occurrences of each missing asset."""
    counts = {}
    for text in row["images"]:
        if " → " in text:
            name, value = text.split(" → ", 1)
            target = value if "://" in value else posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(value)))
        else:
            target = text
        counts.setdefault(target, []).append(text)
    row["images"] = [v[0] + (f" ({len(v)} references)" if len(v)>1 else "") for v in counts.values()]


def category(row):
    if row["status"] != "Review":
        return row["status"]
    if row["issues"]:
        return "File or markup"
    if row.get("impact")==3 and not row["links"] and not row["images"]:
        return "Missing or damaged text"
    if row.get("editorial") or row.get("cautions"):
        return "Text, notes or metadata"
    if row.get("minor_only") and not row["images"]:
        return "Cover links"
    if any("cover" not in link.split(" → ")[-1].lower() for link in row["links"]):
        return "Reading links"
    if row["images"]:
        if row.get("opening_images") or all("part0000.xhtml → " in image for image in row["images"]):
            return "Opening images"
        return "Image references"
    return "Cover links"


def duplicates(rows):
    from sota_folio.authors import unknown

    def key(text):
        return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())
    hashes, titles, identifiers = {}, {}, {}
    for row in rows:
        row.update(duplicate="", matches=[], finding=category(row))
        if row["size"] and row["sha256"]:
            hashes.setdefault(row["sha256"], []).append(row)
        if row.get("kindle_id"):
            identifiers.setdefault(row["kindle_id"].casefold(), []).append(row)
        # Some publishers append an endorsement to only one edition.
        title = re.sub(r"[（(【][^（(【]*(?:联袂推荐|重磅推荐|诚意推荐|联合推荐).*$",
                       "", row["title"], flags=re.S)
        title, author = key(title), key(row["author"])
        if title and author and not unknown(row["author"]):
            titles.setdefault((title, author), []).append(row)
        if row.get("correction"):
            pair = tuple(key(row["correction"][field]) for field in ("title", "author"))
            if pair != (title,author):
                titles.setdefault(pair, []).append(row)
    for label, groups in (("Exact", hashes), ("Same ID", identifiers), ("Possible", titles)):
        for group in groups.values():
            for row in group:
                for other in group:
                    if row is other or (label == "Possible" and other["sha256"] == row["sha256"]):
                        continue
                    row["duplicate"] = row["duplicate"] or label
                    row["matches"].append(f"{label} · {other['path']}")


def export(path, rows):
    fields = "path title author format size status severity reasons plan optional hosts editorial cautions result finding checks sections duplicate saved links images issues matches sha256".split()
    def cell(value):
        if isinstance(value, list):
            value = "\n".join(value)
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            return "'" + value
        return value
    with open(path, "w", encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(["size_bytes" if k == "size" else "lossless_bytes" if k == "saved" else k for k in fields])
        for row in rows:
            writer.writerow([cell(row.get(k)) for k in fields])
