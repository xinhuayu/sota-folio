"""Conservative, local recovery of missing creator credits."""

import io
import json
import re
import subprocess
import sys
import tempfile
import unicodedata
from pathlib import Path

from PIL import Image

from .cancellation import run_worker
from .paths import RUNTIME_DIR

HAN = r"[\u3400-\u9fff]"
ORIGIN = r"[\[【〔(（][美英法德日意加澳俄中荷瑞南非印西葡比以奥奧國国]{1,3}[\]】〕)）]"
CREDIT = r"(?:编著|編著|著|撰)"
PERSON = r"(?:[A-ZÀ-ÖØ-Þ][^\W\d_]*(?:[.’'-][^\W\d_]*)?|[A-Z]\.)"
ENGLISH = re.compile(
    PERSON + r"(?: (?:de |van |von |da |del |la )?" + PERSON + r"){1,4}"
)
BLOCK = re.compile(
    r"出版社|出版集团|出版集團|系列|丛书|叢書|编委|委员会|責任|责任|译者|譯者|"
    r"主编|主編|版权所有|作者|著作|修订|增订|插图|第.版|精装|全册|文库|"
    r"\b(?:Press|Publishing|Books|University|Edition|Rights|Foundation|Inc|"
    r"Company|Group|LLC|Ltd|Copyright|Chapter|Foreword|Translated|Editor|The|And|Of|For|This)\b",
    re.IGNORECASE,
)


def unknown(s):
    return (s or "").strip().casefold() in {
        "",
        "unknown",
        "unknown author",
        "author unknown",
        "未知",
        "未知作者",
        "作者未知",
        "作者不详",
        "作者不詳",
        "不详",
        "不詳",
        "n/a",
    }


def key(s):
    return re.sub(r"[\W_]", "", s).casefold()


def person(value):
    value = re.sub(ORIGIN, "", value.strip()).strip().replace("•", "·")
    value = re.sub(r"\s*[(（][A-Za-z .'’-]+[)）]$", "", value).strip()
    if not value or unknown(value) or BLOCK.search(value) or len(value) > 64:
        return ""
    if ENGLISH.fullmatch(value):
        return value
    value = re.sub(r"(?<=" + HAN + r")\s+(?=" + HAN + ")", "", value)
    if re.fullmatch(
        HAN + r"{2,4}|" + HAN + r"{1,8}(?:[·-](?:[A-Z]\.?)?" + HAN + r"{1,8}){1,5}",
        value,
    ):
        return value
    return ""


def names(value):
    parts = re.split(
        r"\s*(?:、|;|；|，|,| & | and )\s*|(?<=\S)\s+(?=" + ORIGIN + ")", value.strip()
    )
    if len(parts) == 1 and re.fullmatch(
        HAN + r"{2,4}(?:\s+" + HAN + r"{2,4})+", value.strip()
    ):
        parts = value.split()
    credits = [person(x) for x in parts]
    if 1 <= len(credits) <= 8 and all(credits):
        return ("、" if re.search(HAN, credits[0]) else "; ").join(credits)
    return ""


def detect(title, pages, filename="", pictures=None):
    """Return (author, evidence). A review message never authorizes a write."""
    strong, hints, bylines, copyrights = {}, {}, set(), set()
    volumes = []
    title_key = key(title)

    def add(value, source, certain=True):
        name = names(value)
        if name and key(name) != title_key and not unknown(name):
            (strong if certain else hints)[name] = source

    for label in (title, filename):
        m = re.search(
            r"(?:^|[|—–,; ]+)(?:by|author:|作者[:：])\s+(.+)$", label, re.IGNORECASE
        )
        if m and not re.search(
            r"(?i)(?:translated|edited|foreword|illustrated|also|introduced|introduction|afterword|preface) by",
            label,
        ):
            add(
                m[1],
                "title byline",
                label == title and not label.lower().startswith("by "),
            )
        for match in re.finditer(
            r"[（(]([^()（）]{2,60})[）)]|》("
            + HAN
            + r"{2,4})$|^("
            + HAN
            + r"{2,4})《",
            label,
        ):
            add(next(g for g in match.groups() if g), "title", False)

    sample = []
    for i, raw in enumerate(pages):
        page = (
            unicodedata.normalize("NFKC", raw[:10000])
            .replace("\u200b", "")
            .replace("\xad", "")
        )
        page = re.sub(r"[^\S\n]+", " ", page)
        catalog = re.search(
            r"版权信息|版權資訊|书名:|書名:|版权页|CIP|ISBN|著者:|出版发行", page[:800]
        )
        if i >= 9 and not catalog and i < len(pages) - 5:
            continue
        sample.append(page[:3000])
        flat = " ".join(page.split())
        for m in re.finditer(r"(?i)\bNames:\s*(.{1,350}?)\s+Title:", flat):
            authors = re.findall(
                r"([A-Z][\w'’-]+), ([A-Z][\w'’. -]*?),? (?:\d{4}[–-] )?author\.", m[1]
            )
            if authors and len(authors) == m[1].lower().count("author."):
                add("; ".join(b + " " + a for a, b in authors), "catalog authors")
        for m in re.finditer(
            r"(?:^|[\s:])(?:作 ?者|著者)\s*(?:[:：]\s*| +(?="
            + ORIGIN
            + r"))([^\n]{2,100})",
            page,
            re.MULTILINE,
        ):
            v = re.split(
                r"\s*(?:译者|譯者|著者|出版(?:社|时间|日期)\s*:|编者|編者|ISBN|字数|责任编辑|译 ?者:)",
                m[1],
            )[0]
            v = re.sub(r"\s*(?:编著|編著|著)$", "", v.strip())
            if catalog or m.start() < 500:
                add(v, "copyright page")
                if names(v) and "版权信息" in page[:50] and i > 1:
                    volumes.append(names(v))
        other = re.search(
            r"(?im)^(?:also by|other books by|foreword|preface|praise for|reviews of|translated by|illustrated by|edited by)\b",
            page[:100],
        )
        for line in page.splitlines()[:55]:
            line = line.strip()
            m = re.fullmatch(r"(?i)(?:by|written by|author:)\s+(.{3,90})", line)
            if m and i < 6 and not other:
                add(m[1], "title-page byline")
            m = re.search(
                r"(?:^|[/／∕])\s*([^/∕;。]{2,65}?)\s*[/—－-]*"
                + CREDIT
                + r"(?:$|[;。.]|出版社)",
                line,
            )
            if m and (catalog or i < 5):
                add(m[1], "catalog" if catalog else "title page")
            m = re.match(
                r"(?i)^(?:copyright\s*)?©\s*(?:\d{4}[ ,–-]*)*(?:by )?(.+?)(?:,? \d{4})?$",
                line,
            )
            if m:
                copyrights.add(names(m[1]))
                add(m[1], "copyright", False)
        if i < 6 and title_key and not other:
            for line in page.splitlines()[:10]:
                if ENGLISH.fullmatch(line.strip()) and title_key[:12] in key(
                    page[:300]
                ):
                    bylines.add(line.strip())
                    add(line.strip(), "possible byline", False)

    combined = "\n".join(sample)
    for name in sorted(bylines & copyrights):
        add(name, "title page and copyright")
    for name, source in list(hints.items()):
        if source == "title" and (
            name + "著" in key(combined) or name + "编著" in key(combined)
        ):
            strong[name] = "title and printed credit"
        if source == "title" and name in bylines:
            strong[name] = "title and printed name"
    if len(strong) == 2:
        for name in list(strong):
            if (
                ENGLISH.fullmatch(name)
                and any(re.search(HAN, n) for n in strong)
                and ("(" + key(name) + ")" in re.sub(r"[ .]", "", combined).casefold())
            ):
                del strong[name]
    if len(strong) > 1:
        if (
            len(volumes) == len(strong)
            and set(volumes) == set(strong)
            and re.search("系列|套装|套裝|合集", title)
            and len(volumes) <= 8
        ):
            return "、".join(volumes), "individual volume credits"
        return "", "Conflicting credits · " + " / ".join(list(strong)[:4])
    if strong:
        return next(iter(strong.items()))
    if pictures:
        for text in pictures():
            if re.search(
                r"(?i)also by|other books by|praise for|foreword by|translated by|illustrated by|edited by",
                text,
            ):
                continue
            for line in text.splitlines():
                m = re.fullmatch(
                    r"(?:[Bb]y |[Aa]uthor: *|作者[:：] *)(.+)|(.{2,42}?)\s*[—－-]*著",
                    line,
                )
                if m:
                    add(m[1] or m[2], "cover or title-page OCR")
            for name, source in hints.items():
                if (
                    name in [line.strip() for line in text.splitlines()]
                    and title_key
                    and title_key[:8] in key(text)
                    and source != "copyright"
                ):
                    strong[name] = "title and cover OCR"
    if len(strong) == 1:
        return next(iter(strong.items()))
    if strong or hints:
        return "", "Check author · " + " / ".join(list(strong or hints)[:3])
    return "", ""


def recognize(images):
    """Only the bundled local model, in a cancellable subprocess."""
    if not (RUNTIME_DIR / "ocr/small_det.onnx").is_file():
        return
    with tempfile.TemporaryDirectory(prefix="folio-credit-") as tmp:
        folder = Path(tmp)
        for i, data in enumerate(images):
            try:
                with Image.open(io.BytesIO(data)) as im:
                    if min(im.size) < 100 or im.width * im.height > 20000000:
                        continue
                    scale = min(3, 1800 / max(im.size))
                    im.convert("RGB").resize(
                        tuple(round(n * scale) for n in im.size)
                    ).save(folder / f"{i}.png")
            except (OSError, ValueError, Image.DecompressionBombError):
                continue
        if not any(folder.glob("*.png")):
            return
        try:
            run_worker(
                [
                    sys.executable,
                    "-B",
                    "-X",
                    "utf8",
                    "-m",
                    "sota_folio.pdf.paddle_worker",
                    tmp,
                    tmp,
                ],
                cwd=RUNTIME_DIR.parent,
                timeout=80,
                capture_output=True,
                check=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            for path in sorted(folder.glob("*.json")):
                yield "\n".join(
                    x["text"].strip()
                    for x in json.loads(path.read_text("utf8"))["rows"]
                    if x.get("confidence", 0) >= 0.90
                )
        except (OSError, subprocess.SubprocessError, ValueError, KeyError):
            return


def pdf_credit(doc, title, filename, ocr=None):
    """Inspect front matter before PDF conversion discards publisher pages."""
    pages = []
    for i in sorted(
        set(range(min(len(doc), 9))) | set(range(max(0, len(doc) - 5), len(doc)))
    ):
        lines = (ocr or {}).get(i + 1)
        pages.append(
            "\n".join(r["text"] for r in lines) if lines else doc[i].get_text()
        )
    return detect(title, pages, filename)


def recover(meta, pages, filename, images=None):
    creators = meta.findall("{*}creator")
    if len(creators) > 1 or any(not unknown(c.text) for c in creators):
        return "", ""
    for c in creators:
        roles = [v for k, v in c.attrib.items() if k.split("}")[-1] == "role"]
        roles.extend(
            m.text
            for m in meta.findall("{*}meta")
            if m.get("property") == "role" and m.get("refines") == "#" + c.get("id", "")
        )
        if any(role not in ("aut", "author") for role in roles):
            return "", ""
    texts = []
    for i, (_, body) in enumerate(pages):
        lines = []
        length = 0
        limit = 10000 if i < 9 or i >= len(pages) - 5 else 600
        for el in body.iter():
            tag = el.tag.split("}")[-1]
            if tag in ("p", "h1", "h2", "h3", "h4", "li") or (
                tag == "div" and not len(el)
            ):
                line = " ".join("".join(el.itertext()).split())
                lines.append(line)
                length += len(line)
                if length >= limit:
                    break
        texts.append("\n".join(lines))
    return detect(
        meta.findtext("{*}title") or "",
        texts,
        filename,
        (lambda: recognize(images())) if images else None,
    )


def set_author(meta, name):
    import xml.etree.ElementTree as ET

    creator = meta.find("{*}creator")
    if creator is None:
        creator = ET.SubElement(meta, "{http://purl.org/dc/elements/1.1/}creator")
    creator.text = name
    for k in list(creator.attrib):
        if k.split("}")[-1] == "file-as" and unknown(creator.get(k)):
            del creator.attrib[k]
    for m in meta.findall("{*}meta"):
        if (
            m.get("refines") == "#" + creator.get("id", "")
            and m.get("property") == "file-as"
            and unknown(m.text)
        ):
            m.text = name


def pictures(package, pages, items, resolve, read):
    cover = package.find("{*}metadata/{*}meta[@name='cover']")
    paths = [items.get(cover.get("content"))] if cover is not None else []
    paths.extend(
        items.get(el.get("id"))
        for el in package.findall("{*}manifest/{*}item")
        if "cover-image" in el.get("properties", "").split()
    )
    for name, body in pages[:3]:
        for el in body.iter():
            if el.tag.split("}")[-1] in ("image", "img"):
                href = (
                    el.get("src")
                    or el.get("{http://www.w3.org/1999/xlink}href")
                    or el.get("href")
                )
                if href:
                    paths.append(resolve(name, href))
    for path in list(dict.fromkeys(p for p in paths if p))[:3]:
        try:
            yield read(path)
        except KeyError:
            continue
