"""Offline discovery and opt-in retrieval of embedded ebook graphics."""
import http.client
import io
import posixpath
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

from PIL import Image
from sota_folio.cancellation import checkpoint

PATHS = {
    "res.weread.qq.com": r"/wrepub/CB_[\w-]+",
    "staticcdn1-5.umiwi.com": r"/epms_ebook/[\w-]+",
    "upload.yunpub.cn": r"/ei/\d{6}/[\w-]+/[\w-]+",
}
LIMIT = 16 * 1024**2


def address(value):
    m = re.fullmatch(r"(?:https?:)?/{1,2}([a-zA-Z0-9.-]+)(/[a-zA-Z0-9_./-]+)", value)
    if not m or value.startswith("/") and not value.startswith("//"):
        return None
    host, path = m[1].lower(), m[2]
    if host in PATHS and re.fullmatch(PATHS[host]+r"\.(?:jpe?g|png)", path, re.I):
        return "https://"+host+path


def fetch(url):
    if not url or address(url) != url:
        raise ValueError("Unsupported image address.")
    u = urlsplit(url)
    conn = http.client.HTTPSConnection(u.hostname, timeout=12)
    try:
        conn.request("GET", u.path)
        with conn.getresponse() as response:
            if response.status != 200 or (response.length or 0) > LIMIT:
                raise ValueError(f"{u.hostname} · image unavailable or too large ({response.status})")
            return response.read(LIMIT+1)
    finally:
        conn.close()


def embed(remote, allowed_hosts, package, opf, names, changed):
    if not all(urlsplit(url).hostname in allowed_hosts for url in remote):
        raise ValueError("Image download requires confirmation.")
    manifest = package.find("{*}manifest")
    used = {item.get("id") for item in package.iter()}
    files = {}
    total = 0
    for url, occurrences in remote.items():
        checkpoint()
        data = fetch(url)
        total += len(data)
        if len(data) > LIMIT or total > 128 * 1024**2:
            raise ValueError("Image download limit exceeded.")
        with Image.open(io.BytesIO(data), formats=["JPEG", "PNG"]) as im:
            if im.width * im.height > 32_000_000 or getattr(im, "is_animated", False):
                raise ValueError("Unsupported image dimensions or animation.")
            im.load()
            fmt = im.format.lower()
        key = "folio-recovered-"+str(len(files))
        href = key+"."+fmt
        path = posixpath.join(posixpath.dirname(opf), href)
        if key in used or path in names:
            raise ValueError("Conflicting resource name.")
        files[path] = data
        for item in list(manifest):
            if address(item.get("href", "")) == url and item.get("media-type","").startswith("image/"):
                item.set("href", href)
                item.set("media-type", "image/"+fmt)
                break
        else:
            ET.SubElement(manifest, manifest.tag[:-8]+"item",
                          {"id": key, "href": href, "media-type": "image/"+fmt})
        for name, node, attr in occurrences:
            node.set(attr, posixpath.relpath(path, posixpath.dirname(name)))
            changed.add(name)
    return files


# Kindle exports can contain an injected link inside a split tag or attribute.
AD = r'<a href="https://t\.me/[^"]+"[^>]*>EPUB\.\.\.</a>'


def mend(data):
    if b"EPUB...</a>" not in data or b"/&gt;" not in data and b"&lt;span" not in data:
        return data
    s = data.decode("utf-8")
    s = re.sub(r'(<img [^>]*?src="https?[^"<>]*?)&lt;span style="[^>]*?/>'+AD+
               r'([^"<>]+)"([^<>]*?)/&gt;', r'\1\2"\3/>', s)
    s = re.sub(r'<img [^>]+/>'+AD+r'[^<>]*?src="(https://res\.weread[^"]+)"(?: style="width:(\d+%);")?/&gt;',
               lambda m: '<img alt="" style="width:'+(m[2] or '1.2em')+';" src="'+m[1]+'"/>', s)
    s = re.sub(r' (?:sty|s)="" class="content-hpic"/>'+AD+r'(?:le|tyle)="width:100%;"/&gt;',
               ' style="width:100%;"/>', s)
    icons = set(re.findall(r'<a type="noteref" [^>]+><img [^>]*src="(\.\./Images/[\w.-]+\.png)"', s))
    if len(icons) == 1:
        s = re.sub(r'(<a type="noteref" [^>]+><img alt="[^<>"]*)(?:&lt;span style=" opacity_="" font-size_="" class="calibre\d+"|(") c="" class="content-hpic")/></a>'+AD+
                   r'([^<>]*?)(?: c)?lass="qqreader-footnote" src="\.\./Images/note.png"/&gt;',
                   lambda m: m[1]+(m[2] or "")+m[3]+' src="'+next(iter(icons))+'"/></a>', s)
    s = re.sub(r'id="foo&lt;span style=" opacity_="" font-size_=""></a>'+AD+
               r'tnote_ref_(\d+)"&gt;(<img [^>]*>)', r'id="footnote_ref_\1">\2</a>', s)
    s = re.sub(r'class="&lt;span">'+AD+r'"(\w+)"&gt;', r'class="\1">', s)
    if s.encode("utf-8") != data and ("/&gt;" in s or "&lt;span" in s):
        raise ValueError("Partially damaged markup needs manual review.")
    return s.encode("utf-8")
