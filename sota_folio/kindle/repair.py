"""Plan deterministic corrections during audit. Commit only a rechecked, same-name copy."""
from pathlib import Path
import io
import posixpath
import re
import tempfile
from urllib.parse import quote
import xml.etree.ElementTree as ET
from zipfile import ZipFile

from PIL import Image
from sota_folio.cancellation import checkpoint
from . import audit, transfer, recovery


class Plan:
    def __init__(self, docs, ids, resolve, names):
        self.docs, self.ids, self.resolve, self.names = docs, ids, resolve, names
        self.edited = set()
        self.changes = []
        self.remote = {}
        self.missing_notes = set()
        self.inactive = []
        self.blocked = False
        self.minor = 0
        self.secondary = False
        self.parents = {}
        self.headings = {}

    def image(self, name, node, target):
        if re.search(r"书籍分享微foufoushu", target, re.I):
            self.minor += 1
            return
        if name not in self.parents:
            self.parents[name] = {child: a for a in self.docs[name].findall(".//{*}a[@href]")
                                  for child in a.iter() if child.tag.split("}")[-1] == "img"}
        a = self.parents[name].get(node)
        if a is not None and re.search("noteref|footnote|(?:^|/)note[.]png$", " ".join(a.attrib.values())+" "+target, re.I):
            dest, key = self.resolve(name, a.get("href"))
            number = re.search(r"\d+$", key)
            if number and key in self.ids.get(dest, ()):
                self.changes.append((name, node, None, "["+number.group()+"]"))
                return
        self.blocked = True

    def link(self, name, node, target, anchor, attr):
        if node.tag.split("}")[-1] == "a":
            text = "".join(node.itertext()).strip()
            if (re.fullmatch(r"(?:[\w.-]+[-_])?(?:(?:front[-_]?|f)?cover(?:page)?\d*|cvi_r\d+)(?:\.x?html?)?",
                             posixpath.basename(target), re.I)
                    and re.fullmatch(r"(?:front\s*)?cover(?:\s*page)?|封面|", text, re.I)):

                self.minor += 1
                return
            placeholder = re.fullmatch("X{8,}", posixpath.basename(target))
            tail = (node.tail or "").strip()
            if (placeholder and len(tail) >= 10 and
                    ((node.get("id") == "annot" and re.fullmatch(r"\d+-\d+", text)) or
                     (re.fullmatch(r"\(\d+\)", text) and re.match(r"(?:译者|编者|作者)注[：:]", tail)))):
                self.secondary = True
                return
            if re.fullmatch(r"(?:[\w.-]+_)?(?:titlepage|copyright|about_the_publisher)\.x?html?",
                            posixpath.basename(target), re.I):
                self.secondary = True
                return
            label = re.fullmatch(r"chapter\s+(\d+)", " ".join("".join(node.itertext()).split()), re.I)
            if (label and not anchor and target not in self.names and
                    re.search(r"chapter0*"+label[1]+r"\.x?html?$", target, re.I)):
                matches = [(p, h) for p, tree in self.docs.items() for h in tree.iter()
                           if ("chapnum" in h.get("class", "").split() or h.tag.split("}")[-1] in ("h1", "h2"))
                           and re.fullmatch(r"(?:\d+\s*)?chapter\s*"+label[1], "".join(h.itertext()).strip(), re.I)]
                if len(matches) == 1:
                    dest, heading = matches[0]
                    key = heading.get("id") or "folio-chapter-"+label[1]
                    if heading.get("id") or key not in self.ids[dest]:
                        self.headings[heading] = (dest, key)
                        href = quote(posixpath.relpath(dest, posixpath.dirname(name)))+"#"+quote(key)
                        self.changes.append((name, node, attr, href))
                        return
            note = re.fullmatch(r"noteBack_(\d+)", node.get("id", ""))
            if note and placeholder:
                key = "note_"+note[1]
                if key in self.ids[name] and text.strip("[]") == note[1]:
                    self.changes.append((name, node, attr, "#"+key))
                    return
                if (text.strip("[]() ") == note[1] and not len(node) and
                        not any(key in keys for keys in self.ids.values())):
                    self.inactive.append((name,node,attr))
                    return
                self.missing_notes.add(name)
            # Accept a damaged local note link only with a reciprocal, numbered anchor.
            key = re.fullmatch(r"(noteBack|note|footnote_ref|footnote|fnref|fn)_(\d+)",node.get("id",""))
            if key and text.strip("[]() ") == key[2]:
                pairs = dict(noteBack="note",note="noteBack",footnote="footnote_ref",
                             footnote_ref="footnote",fn="fnref",fnref="fn")
                other = pairs[key[1]]+"_"+key[2]
                matches = []
                for dest in {target,name}:
                    if other not in self.ids.get(dest,()):
                        continue
                    peer = self.docs[dest].find(".//*[@id='"+other+"']")
                    if peer is not None and peer.get("href") and self.resolve(dest,peer.get("href")) == (name,node.get("id")):
                        matches.append(dest)
                if len(matches)==1:
                    href = quote(posixpath.relpath(matches[0],posixpath.dirname(name)))+"#"+other
                    self.changes.append((name,node,attr,href))
                    return
            if (key and key[1] in ("noteBack","footnote_ref","fnref") and not len(node)
                    and text.strip("[]() ") == key[2] and target == name and anchor
                    and anchor == other and not any(other in keys for keys in self.ids.values())):
                self.inactive.append((name,node,attr))
                return
            if anchor and target not in self.names:
                found = [p for p, keys in self.ids.items() if anchor in keys and self.docs[p].tag.endswith("html")]
                if len(found) == 1:
                    href = quote(posixpath.relpath(found[0], posixpath.dirname(name)))+"#"+quote(anchor)
                    self.changes.append((name, node, attr, href))
                    return
        self.blocked = True

    def finish(self, row, archive, output, mended, opf, package, allowed_hosts):
        row["issues"].extend("Missing note destinations · "+n for n in sorted(self.missing_notes))
        row["hosts"] = sorted({recovery.urlsplit(url).hostname for url in self.remote})
        row["metadata_only"] = False
        row["optional"] = bool((self.inactive or row.get("cosmetic")) and not
            (self.changes or self.remote or row["correction"] or mended-self.edited or
             (row["editorial"] and not row.get("cosmetic"))))
        if self.inactive:
            row["editorial"].append(f"Keep {len(self.inactive)} missing note numbers as plain text")
        if (row["correction"] and (row["format"] == "AZW3" or
                (row["format"] == "KFX" and row["correction"]["title"] == row["title"]))
                and not row["issues"]
                and not mended and not self.changes and not self.remote and not self.inactive
                and not {"META-INF/encryption.xml", "META-INF/signatures.xml"} & self.names):
            row["metadata_only"] = True
            row["plan"] = "Library metadata only · "+row["editorial"][0]
            if row["images"] or row["links"]:
                row["plan"] += " · existing resource warnings remain"
            return
        pending = self.changes or self.inactive or mended or self.remote or row["correction"]
        if (row["format"] == "EPUB" and row["correction"] and not
                (self.changes or self.inactive or mended or self.remote)):
            row["metadata_only"] = True
        if self.secondary:
            row["secondary_only"] = not self.blocked and not pending
            self.blocked = True
        row["minor_only"] = bool(self.minor and not self.blocked and not pending)
        if (self.blocked or len(self.remote) > 200 or not pending or row["issues"] or
                row["format"] not in ("EPUB", "AZW3", "KFX") or
                {"META-INF/encryption.xml", "META-INF/signatures.xml"} & self.names):
            return
        notes = sum(attr is None for _, _, attr, _ in self.changes)
        steps = list(row["editorial"])
        if self.remote:
            steps.append(f"Download and embed {len(self.remote)} images or table panels")
        if mended - self.edited:
            steps.append(f"Repair split markup in {len(mended - self.edited)} sections")
        if self.changes:
            steps.append(f"Restore {len(self.changes)-notes} links and {notes} linked note markers")
        row["plan"] = " · ".join(steps)
        if output is None:
            return
        ET.register_namespace("", "http://www.w3.org/1999/xhtml")
        changed = set(mended)
        files = recovery.embed(self.remote, allowed_hosts, package, opf, self.names, changed)
        row["recovered"] = list(files.values())
        if row["format"] == "AZW3":
            spine = package.find("{*}spine")
            if (len(spine) > 1 and spine[0].get("linear") == "no" and
                    any(it.get("id") == spine[0].get("idref") and it.get("href") == "Text/cover_page.xhtml"
                        for it in package.findall("{*}manifest/{*}item"))):
                spine.remove(spine[0])
        if row["correction"]:
            from .editorial import apply_metadata
            apply_metadata(package, self.docs, row, changed)
        if files or row["correction"] or row["format"] == "AZW3":
            changed.add(opf)
            self.docs[opf] = package
        for name, node, attr in self.inactive:
            changed.add(name)
            node.attrib.pop(attr)
            node.tag = node.tag[:-1]+"span"
        for heading, (dest, key) in self.headings.items():
            heading.set("id", key)
            changed.add(dest)
        for name, node, attr, value in self.changes:
            changed.add(name)
            if attr:
                node.set(attr, value)
            else:
                node.tag = node.tag[:-3]+"span"
                node.attrib.pop("src", None)
                node.attrib.pop("class", None)
                alt = node.attrib.pop("alt", "")
                if alt:
                    node.set("title", alt)
                node.text = value
        with ZipFile(output, "w") as z:
            for info in archive.infolist():
                data = archive.read(info)
                if info.filename in changed:
                    data = ET.tostring(self.docs[info.filename], encoding="utf-8", xml_declaration=True)
                z.writestr(info, data)
            for path, data in files.items():
                z.writestr(path, data)


def identity(path):
    from sota_folio.convert.mobi._mobi.mobi_sectioner import Sectionizer
    from sota_folio.convert.mobi._mobi.mobi_header import MobiHeader
    sec = Sectionizer(str(path))
    header = MobiHeader(sec, 0)
    meta = header.getMetaData()
    asin = meta.get("ASIN", [""])[0]
    cde = meta.get("cdeType", [""])[0]
    if not re.fullmatch("[A-Za-z0-9_-]{1,100}", asin) or cde not in ("EBOK", "PDOC") or not meta.get("CoverOffset"):
        raise ValueError("No reliable Kindle identifier or embedded cover. Manual review needed.")
    raw = sec.loadSection(0)
    return dict(asin=asin, cde=cde, uid=int.from_bytes(raw[32:36], "big"),
                locale=int.from_bytes(raw[92:96], "big"), creators=meta.get("Creator")), sec.loadSection(header.firstresource+int(meta["CoverOffset"][0]))


def prepare(source, row, work, allowed_hosts=()):
    from sota_folio.convert.mobi.reader import convert_mobi
    from sota_folio.convert.azw3.writer import convert_epub
    if transfer._hash(source) != row["sha256"]:
        raise ValueError("File changed since scan. Scan again.")
    if row["format"] == "KFX":
        from . import kfx_repair
        return kfx_repair.prepare(source, row, work, allowed_hosts)
    epub = source
    fixed = work/"fixed.epub"
    thumb = None
    if row["format"] == "AZW3":
        meta, cover = identity(source)
        epub = work/"original.epub"
        convert_mobi(source, epub, remove_watermark=False, optimize_images=False)
    preview = dict(row, issues=[], images=[], links=[], plan="")
    audit._epub(epub, preview, imported=source != epub, output=fixed, allowed_hosts=allowed_hosts)
    if not preview["plan"] or preview["plan"] != row["plan"]:
        raise ValueError("Repair plan changed. Scan again.")
    if source != epub:
        new = work/"fixed.azw3"
        if preview.get("correction"):
            meta["creators"] = [preview["correction"]["author"]]
        if preview.get("metadata_only"):
            from .editorial import update_header
            update_header(source, new, preview["correction"])
            preview.update(preview["correction"], recovered=[])
        else:
            convert_epub(fixed, new, optimize_images=False, kindle_identity=meta)
        payload = new.read_bytes()
        if any(data not in payload for data in preview["recovered"]):
            raise ValueError("Recovered image missing after rebuild.")
        if identity(new) != (meta, cover):
            raise ValueError("Kindle identity or cover changed. Original kept.")
        thumb = work/"thumbnail_{asin}_{cde}_portrait.jpg".format(**meta)
        with Image.open(io.BytesIO(cover)) as image:
            image.thumbnail((360, 540))
            image.convert("RGB").save(thumb, quality=90)
        fixed = new
    after = audit.inspect(fixed, row["path"])
    if source != epub and (preview["text_digest"] != after.get("text_digest") or
            any(preview[k] > after.get(k, 0) for k in ("artwork", "navigation", "internal_links"))):
        raise ValueError("Text or resource checks changed during rebuild. Original kept.")
    if source != epub and preview.get("metadata_only"):
        if (after.get("correction") or any(after.get(k) != preview.get(k) for k in
                ("issues","images","links","title","author","sections","text_digest","navigation","artwork","internal_links"))):
            raise ValueError("Metadata verification failed. Original kept.")
        return fixed, thumb, after
    unchanged_caution = (after["severity"] == "Check" and after.get("cautions") and
                         after["cautions"] == row.get("cautions") and not any(after.get(k) for k in
                         ("links","images","issues","plan","editorial")))
    if ((after["severity"] not in ("Passed", "Minor") and not unchanged_caution) or after["sections"] < row["sections"]
            or any(after[k] != preview[k] for k in ("title", "author"))):
        raise ValueError("Recheck failed. Original kept. "+str(after["issues"][:1]))
    return fixed, thumb, after


BACKUPS = Path.home()/"Documents"/"Sota Folio backups"/"Audit"


def eligible(row, device):
    if not row.get("plan") or row["duplicate"] or (row["severity"] != "Problem" and not row.get("optional")):
        return False
    if device["kind"] == "folder":
        return True
    return row["format"] in ("AZW3", "KFX") and row["path"] == "documents/"+Path(row["path"]).name


def replace(row, device, backups=BACKUPS, allowed_hosts=()):
    if not eligible(row, device):
        raise ValueError("No unambiguous repair available.")
    with tempfile.TemporaryDirectory(prefix="folio-repair-") as folder:
        work = Path(folder)
        local = device["kind"] == "folder"
        if local:
            root = Path(device["path"]).resolve()
            source = root / row["path"]
            if ".." in Path(row["path"]).parts or source.resolve() != source or not source.is_relative_to(root) or not source.is_file():
                raise ValueError("Book moved. Scan again.")
        else:
            entries = list(audit._usb(dict(device, audit_name=row["path"]), work, lambda *_: None))
            if len(entries) != 1 or entries[0][0] != row["path"] or entries[0][3]:
                raise ValueError("Could not verify original on Kindle.")
            source = entries[0][1]
        new, thumb, after = prepare(source, row, work, allowed_hosts)
        checkpoint()
        if local:
            mounted = thumb and source.parent.name.lower() == "documents" and (source.parent.parent/"system").is_dir()
            result = transfer.replace_in_folder(new, source, backups, previous=row["sha256"])
            if mounted:
                try:
                    result["kindle_thumbnail"] = transfer._copy_mounted_thumbnail(thumb, source, after["sha256"], backups)
                except (ValueError, OSError) as exc:
                    result["kindle_thumbnail_warning"] = str(exc)
            else:
                result["kindle_thumbnail"] = "folder only, no device cache"
        else:
            result = transfer._shell(dict(action="copy", device=device["id"], name=Path(row["path"]).name,
                source=str(new), previous_sha256=row["sha256"], replace_existing=True, backup_folder=str(backups),
                thumbnail=str(thumb), thumbnail_book_sha256=after["sha256"]))
        if not result.get("kindle_verified") or not result.get("kindle_replaced"):
            raise OSError("Replacement not confirmed. Rescan before retrying.")
        status = result.get("kindle_thumbnail")
        after["result"] = (row["plan"]+" · replacement verified\nThumbnail · "+
                           (status or result.get("kindle_thumbnail_warning") or "unverified")+
                           "\nBackup · "+str(result.get("kindle_backup")))
        if not status:
            after["severity"] = "Check"
            after["status"] = "Review"
            after["issues"].append("Thumbnail not verified")
        return after
