"""User-reviewed replacements for individual raster equations in EPUB sources."""
from hashlib import sha256
from io import BytesIO
import posixpath
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET
from zipfile import ZipFile, BadZipFile

from PIL import Image

MATH = "http://www.w3.org/1998/Math/MathML"
TAGS = set("math mrow mi mo mn mtext msup msub msubsup mfrac msqrt mroot mover munder munderover".split())
ARITY = dict(msup=2, msub=2, msubsup=3, mfrac=2, mroot=2, mover=2, munder=2, munderover=3)


def replacement(value):
    value = value.strip()
    if not value or len(value) > 8192:
        raise ValueError("Enter an expression of up to 8192 characters.")
    if not value.startswith("<"):
        node = ET.Element("{http://www.w3.org/1999/xhtml}span")
        node.text = value
        return node
    if "<!" in value or "<?" in value:
        raise ValueError("Use presentation MathML without declarations.")
    try:
        node = ET.fromstring(value)
    except ET.ParseError as exc:
        raise ValueError(str(exc)) from exc
    if node.tag not in ("math", f"{{{MATH}}}math") or not len(node):
        raise ValueError("Enter a complete <math> expression.")
    def check(el, depth):
        name = el.tag.removeprefix(f"{{{MATH}}}")
        if depth > 32 or name not in TAGS or (depth and name == "math"):
            raise ValueError("Unsupported MathML structure.")
        if set(el.attrib) - ({"display"} if not depth else set()):
            raise ValueError("Only the display attribute on math is supported.")
        if name in ARITY and len(el) != ARITY[name]:
            raise ValueError(f"{name} needs {ARITY[name]} children.")
        if name in {"mi", "mn", "mo", "mtext"}:
            if len(el) or not (el.text or "").strip():
                raise ValueError("Check the MathML token values.")
        elif not len(el) or (el.text or "").strip() or any((x.tail or "").strip() for x in el):
            raise ValueError("Use mi, mn or mo for symbols and numbers.")
        el.tag = f"{{{MATH}}}{name}"
        for child in el:
            check(child, depth + 1)
    check(node, 0)
    if node.get("display", "inline") not in {"inline", "block"}:
        raise ValueError("Choose inline or block display.")
    return node


def resolve(base, path):
    return posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(urlsplit(path).path)))


def candidates(z):
    package = ET.fromstring(z.read("META-INF/container.xml")).find(".//{*}rootfile")
    if package is None:
        raise ValueError("Missing EPUB package.")
    opf = package.attrib["full-path"]
    tree = ET.fromstring(z.read(opf))
    files = {x.get("id"): resolve(opf, x.attrib["href"]) for x in tree.findall(".//{*}manifest/{*}item")
             if x.get("media-type") == "application/xhtml+xml"}
    names = set(z.namelist())
    seen = set()
    for ref in tree.findall(".//{*}spine/{*}itemref"):
        name = files.get(ref.get("idref"))
        if name not in names or name in seen:
            continue
        seen.add(name)
        doc = ET.fromstring(z.read(name))
        for i, img in enumerate(doc.findall(".//{*}img")):
            path = resolve(name, img.get("src", ""))
            if path in names and path.lower().endswith((".jpg", ".jpeg", ".png", ".jfif", ".gif", ".webp")):
                yield (name, i), path


def apply_review(source, destination, review):
    digest, edits = review
    if sha256(source.read_bytes()).digest() != digest:
        raise ValueError("The EPUB changed. Review the images again.")
    selected = {}
    for (name, index), value in edits.items():
        selected.setdefault(name, {})[index] = value
    with ZipFile(source) as z, ZipFile(destination, "x") as out:
        for info in z.infolist():
            data = z.read(info)
            if info.filename in selected:
                doc = ET.fromstring(data)
                images = doc.findall(".//{*}img")
                for i, value in selected.pop(info.filename).items():
                    old = images[i]
                    new = replacement(value)
                    if old.get("id"):
                        new.set("id", old.get("id"))
                    tail = old.tail
                    old.clear()
                    old.tag, old.text, old.tail = new.tag, new.text, tail
                    old.attrib.update(new.attrib)
                    old.extend(new)
                data = ET.tostring(doc, encoding="utf-8", xml_declaration=True)
            out.writestr(info, data)
    if selected:
        raise ValueError("Some reviewed images were missing.")


def review_images(parent, source):
    import tkinter as tk
    from tkinter import ttk, messagebox
    from PIL import ImageTk
    digest = sha256(source.read_bytes()).digest()
    with ZipFile(source) as z:
        items = list(candidates(z))
        if not items:
            raise ValueError("No supported raster images found in the EPUB reading order.")
        panel = tk.Toplevel(parent)
        panel.title("Review equation images")
        panel.transient(parent)
        panel.grab_set()
        label = ttk.Label(panel)
        label.pack(pady=8)
        preview = ttk.Label(panel)
        preview.pack()
        ttk.Label(panel, text="Enter inline text or presentation MathML. Leave blank to keep the image.").pack(padx=16)
        entry = tk.Text(panel, width=72, height=5, wrap="word")
        entry.pack(padx=16, pady=8)
        controls = ttk.Frame(panel)
        controls.pack(pady=10)
        pos = tk.StringVar(value="1")
        edits = {}
        index = 0
        accepted = False
        def change(target, finish=False):
            nonlocal accepted, index
            value = entry.get("1.0", "end").strip()
            key = items[index][0]
            if value:
                try:
                    replacement(value)
                except ValueError as e:
                    messagebox.showerror("Check expression", str(e), parent=panel)
                    return
                edits[key] = value
            else:
                edits.pop(key, None)
            if finish:
                if edits and messagebox.askyesno("Apply reviewed equations", f"Replace {len(edits)} images in the new KFX?", parent=panel):
                    accepted = True
                    panel.destroy()
                elif not edits:
                    messagebox.showinfo("No replacements", "Enter a formula or close this window to cancel.", parent=panel)
                return
            index = max(0, min(len(items)-1, target))
            key, path = items[index]
            pos.set(str(index+1))
            label.configure(text=f"Image {index+1} of {len(items)}   ·   {len(edits)} marked   ·   {path.split('/')[-1][:40]}")
            entry.configure(state="normal")
            entry.delete("1.0", "end")
            entry.insert("1.0", edits.get(key, ""))
            try:
                with Image.open(BytesIO(z.read(path))) as image:
                    image.thumbnail((560, 255))
                    preview.photo = ImageTk.PhotoImage(image, master=panel)
                    preview.configure(image=preview.photo, text="")
                    entry.configure(state="normal")
            except (OSError, ValueError, Image.DecompressionBombError, BadZipFile):
                preview.configure(image="", text="Preview unavailable. The image will be kept.")
                entry.configure(state="disabled")
        ttk.Button(controls, text="Previous", command=lambda: change(index-1)).pack(side="left")
        ttk.Entry(controls, textvariable=pos, width=6).pack(side="left")
        ttk.Button(controls, text="Go", command=lambda: change(int(pos.get())-1) if pos.get().isdecimal() and len(pos.get())<9 else None).pack(side="left")
        ttk.Button(controls, text="Next", command=lambda: change(index+1)).pack(side="left")
        ttk.Button(controls, text="Convert to KFX…", command=lambda: change(index, True)).pack(side="left", padx=12)
        ttk.Button(controls, text="Cancel", command=panel.destroy).pack(side="left")
        change(0)
        parent.wait_window(panel)
        return (digest, edits) if accepted else None
