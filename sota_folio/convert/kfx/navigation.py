"""Prepare and verify Kindle reading positions and contents links."""

from collections import Counter, defaultdict
from sota_folio.cancellation import checkpoint
from pathlib import PurePosixPath
import re
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from sota_folio.convert.epub.repair import COVER_LABELS, MISSING_SECTION_ID, OPF, XHTML
from sota_folio.convert.azw3.writer import navigation_label, read_navigation, read_xhtml, resource


EPUB_TYPE = "{http://www.idpf.org/2007/ops}type"
START_TYPES = {"bodymatter", "text", "start"}
MEDIA = {"img", "image", "svg", "math", "table", "audio", "video", "object", "canvas", "iframe"}
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
FRONT = re.compile(
    r"^(?:cover(?: page)?|title page|copyright(?: page)?|contents|table of contents|dedication"
    r"|Front matter|前置[内內]容|封面|扉[页頁]|版[权權](?:信息)?|(?:全[书書])?目[录錄]|[献獻][词詞])(?:$|[\s:：])", re.I,
)
START = re.compile(
    r"^(?:preface|foreword|prologue|introduction|chapter\s+(?:1|one|i)(?!\w)"
    r"|第[一二三四五六七八九十0-9]+版(?:自序|前言)|[编編]者的[话話]|[导導]言|第[一壹1]章|[绪緒导導]论|緒論|導論|序言|前言|引言|楔子|序章)(?:$|[\s:：.、—-]|(?<=[章论論言子]))",
    re.I,
)
INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))


def kind(node):
    return node.tag.rsplit("}", 1)[-1]


def fold(text):
    return "".join(char for char in unicodedata.normalize("NFKC", text).casefold() if char.isalnum())


def reading_text(text):
    """Preserve punctuation, operators and digits while ignoring presentation differences."""
    return "".join(unicodedata.normalize("NFKC", text).translate(INVISIBLE).replace("\u00ad", "").split())


def table_shape(nodes):
    return tuple(sum(kind(cell) in {"td", "th"} for cell in row)
                 for row in nodes if kind(row) == "tr")


def label(node):
    return " ".join("".join(node.itertext()).split())


def hidden(node):
    return (kind(node) in {"head", "script", "style", "template"}
            or "hidden" in node.attrib
            or re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", node.get("style", ""), re.I))


def visible_nodes(body):
    if body is None or hidden(body):
        return
    yield body
    for child in body:
        yield from visible_nodes(child)


def visible_text(node):
    if node is None or hidden(node):
        return
    yield node.text or ""
    for child in node:
        yield from visible_text(child)
        yield child.tail or ""


REFERENCE_TITLES = {
    "notes", "endnotes", "footnotes", "chapternotes", "notestothechapters",
    "references", "bibliography", "selectedbibliography", "workscited",
    "notesandreferences", "notesandbibliography", "注释", "註釋", "注釋", "附注",
    "附註", "尾注", "尾註", "参考文献", "參考文獻", "参考书目", "參考書目",
}


def chapter_headings(tree, toc_labels=None):
    """Yield possible chapter titles, excluding subheads that group citations."""
    body = tree.find("{*}body")
    if body is None:
        return
    reference = bool(set(body.get(EPUB_TYPE, "").split()) & {"endnotes", "footnotes", "bibliography"}
                     or body.get("role") in {"doc-endnotes", "doc-bibliography"})
    opening = []
    first = True
    for node in visible_nodes(body):
        tag = kind(node)
        if tag not in HEADINGS and tag != "p":
            continue
        title = label(node)
        key = fold(title)
        if not key:
            continue
        if first and (reference or key in REFERENCE_TITLES):
            # Keep the section's own heading available for navigation. A
            # citation subheading must never redirect a main chapter link.
            if tag in HEADINGS or key in REFERENCE_TITLES:
                yield node, title
            return
        first = False
        if tag in HEADINGS or (toc_labels is None and len(title) <= 100 and START.match(title)):
            yield node, title
        # A chapter number, title and date may occupy separate opening blocks.
        # Only join a bounded prefix when the entire contents label agrees.
        if toc_labels and len(opening) < 4:
            opening.append((node, title))
            if len(opening) > 1 and any(kind(n) in HEADINGS for n, _ in opening):
                combined = " ".join(t for _, t in opening)
                if fold(combined) in toc_labels:
                    yield opening[0][0], combined


def prepare_image_descriptions(tree):
    """Carry hidden image descriptions as alt text in the KFX input only."""
    body = tree.find("{*}body")
    if body is None:
        return False
    ids = defaultdict(list)
    for node in body.iter():
        if node.get("id"):
            ids[node.get("id")].append(node)
    def description_text(node):
        if kind(node) in {"br", "p"}:
            yield " "
        yield node.text or ""
        for child in node:
            yield from description_text(child)
            yield child.tail or ""
        if kind(node) == "p":
            yield " "

    descriptions = {}
    for image in visible_nodes(body):
        if kind(image) != "img" or not image.get("aria-describedby"):
            continue
        remaining = []
        alt = image.get("alt", "").strip()
        for ref in image.get("aria-describedby").split():
            matches = ids.get(ref, ())
            node = matches[0] if len(matches) == 1 else None
            # Restrict this to plain descriptions. Preserve figures, linked
            # notes, nested anchors and navigation even when hidden.
            if (node is None or kind(node) not in {"aside", "div", "span", "p", "figcaption"}
                    or not hidden(node) or node.get(EPUB_TYPE) or node.get("role", "").startswith("doc-")
                    or any(child is not node and (child.get("id") or kind(child) not in
                           {"p", "span", "em", "strong", "i", "b", "br", "small", "sup", "sub"})
                           for child in node.iter()) or not label(node)):
                remaining.append(ref)
                continue
            description = descriptions.setdefault(node, " ".join("".join(description_text(node)).split()))
            if description not in alt:
                alt = (alt + " " + description).strip()
        if len(remaining) != len(image.get("aria-describedby").split()):
            image.set("alt", alt)
            if remaining:
                image.set("aria-describedby", " ".join(remaining))
            else:
                del image.attrib["aria-describedby"]
    # Keep IDs and tails intact. Shared descriptions must reach every image
    # before clearing their block, otherwise Boko emits them as visible prose.
    for node in descriptions:
        node.text = None
        del node[:]
    return bool(descriptions)


def kindle_math_variants(tree):
    """Express explicit MathML alphabet styles as glyphs understood by KFX."""
    variants = {
        "italic": "ITALIC", "bold": "BOLD", "bold-italic": "BOLD ITALIC",
        "script": "SCRIPT", "bold-script": "BOLD SCRIPT", "fraktur": "FRAKTUR",
        "bold-fraktur": "BOLD FRAKTUR", "double-struck": "DOUBLE-STRUCK",
        "sans-serif": "SANS-SERIF", "bold-sans-serif": "SANS-SERIF BOLD",
        "sans-serif-italic": "SANS-SERIF ITALIC", "sans-serif-bold-italic": "SANS-SERIF BOLD ITALIC",
        "monospace": "MONOSPACE",
    }

    def styled(character, variant):
        name = unicodedata.name(character, "")
        if re.fullmatch("[A-Za-z]", character):
            slot = ("CAPITAL " if character.isupper() else "SMALL ") + character.upper()
        elif name.startswith("DIGIT "):
            slot = name
        elif re.fullmatch(r"GREEK (?:CAPITAL|SMALL) LETTER [A-Z]+", name):
            slot = name.removeprefix("GREEK ").replace(" LETTER", "")
        else:
            return character
        for alias in (f"MATHEMATICAL {variant} {slot}", f"{variant} {slot}"):
            try:
                return unicodedata.lookup(alias)
            except KeyError:
                pass
        if variant == "ITALIC" and character == "h":
            return "\u210e"
        return character

    changed = False

    def apply(node, inherited=None):
        nonlocal changed
        variant = node.get("mathvariant", inherited)
        tag = kind(node)
        if tag in {"mi", "mn", "mo"} and node.text and not len(node):
            if variant in variants:
                text = "".join(styled(character, variants[variant]) for character in node.text)
                if text != node.text:
                    node.text = text
                    changed = True
            elif variant == "normal" and tag == "mi":
                node.tag = node.tag.removesuffix("mi") + "mtext"
                changed = True
        for child in node:
            apply(child, variant)

    for math in tree.findall(".//{http://www.w3.org/1998/Math/MathML}math"):
        if math.get("alttext", "").casefold() == "mathml":
            del math.attrib["alttext"]
            changed = True
        apply(math)
    return changed


def illustration_count(nodes):
    """An object fallback can repeat the same Kindle image in one figure."""
    fallback = set()
    for figure in nodes:
        if kind(figure) != "figure":
            continue
        direct = {n.get("src") for n in figure if kind(n) == "img" and n.get("src")}
        if direct:
            fallback.update(n for obj in figure.iter() if kind(obj) == "object"
                            for n in obj.iter() if kind(n) == "img" and n.get("src") in direct)
    return sum(kind(n) in {"img", "svg"} and n not in fallback for n in nodes)


def chapter_state(tree):
    body = tree.find("{*}body")
    nodes = list(visible_nodes(body))
    text = " ".join(visible_text(body))
    visible = text.translate(INVISIBLE).strip()
    media = any(kind(node) in MEDIA for node in nodes)
    placeholder = any(node.get("id") == MISSING_SECTION_ID for node in nodes)
    anchors = {node.get("id") or node.get("name") for node in nodes} - {None, ""}
    return visible, media, placeholder, anchors


def book_parts(package_path, package):
    manifest = {item.get("id"): item for item in package.findall("{*}manifest/{*}item")}
    paths = {ident: resource(package_path, item.get("href", ""))[0] for ident, item in manifest.items()}
    spine = package.find("{*}spine")
    nav = next((paths[ident] for ident, item in manifest.items()
                if "nav" in item.get("properties", "").split()), None)
    return manifest, paths, spine, nav, paths.get(spine.get("toc"))


def add_start_landmark(archive, package_path, package, nav, nav_tree, path, fragment, title, relative):
    if nav_tree is None:
        manifest = package.find("{*}manifest")
        ident = "kindle-navigation"
        directory = PurePosixPath(package_path).parent
        reserved = {item.get("id") for item in manifest}
        while ident in reserved or (directory / f"{ident}.xhtml").as_posix() in archive.NameToInfo:
            ident += "-new"
        nav = (directory / f"{ident}.xhtml").as_posix()
        ET.SubElement(manifest, f"{{{OPF}}}item", {
            "id": ident, "href": f"{ident}.xhtml", "properties": "nav",
            "media-type": "application/xhtml+xml",
        })
        nav_tree = ET.Element(f"{{{XHTML}}}html")
        head = ET.SubElement(nav_tree, f"{{{XHTML}}}head")
        ET.SubElement(head, f"{{{XHTML}}}title").text = "Navigation"
        ET.SubElement(nav_tree, f"{{{XHTML}}}body")
    body = nav_tree.find("{*}body")
    landmark = next((node for node in body.findall(".//{*}nav")
                     if "landmarks" in node.get(EPUB_TYPE, "").split()), None)
    if landmark is None:
        landmark = ET.SubElement(body, f"{{{XHTML}}}nav", {
            EPUB_TYPE: "landmarks", "hidden": "hidden", "style": "display:none",
        })
    for link in landmark.findall(".//{*}a"):
        types = link.get(EPUB_TYPE, "").split()
        if START_TYPES.intersection(types):
            remaining = [value for value in types if value not in START_TYPES]
            if remaining:
                link.set(EPUB_TYPE, " ".join(remaining))
            else:
                link.attrib.pop(EPUB_TYPE, None)
    items = landmark.find("{*}ol")
    if items is None:
        items = ET.SubElement(landmark, f"{{{XHTML}}}ol")
    entry = ET.SubElement(items, f"{{{XHTML}}}li")
    ET.SubElement(entry, f"{{{XHTML}}}a", {
        EPUB_TYPE: "bodymatter", "href": relative(nav, path, fragment),
    }).text = title or "Start reading"
    return nav, nav_tree


def prepare_navigation(archive, package_path, package, replacements, relative, cover_paths):
    manifest, paths, spine, nav, ncx = book_parts(package_path, package)
    docs = {}
    references = set()
    for ident, item in manifest.items():
        path = paths[ident]
        if item.get("media-type") in {"application/xhtml+xml", "text/html"} and path in archive.NameToInfo:
            data = replacements[path] if path in replacements else archive.read(path)
            tree = docs[path] = read_xhtml(data)
            descriptions_changed = prepare_image_descriptions(tree)
            if kindle_math_variants(tree) or descriptions_changed:
                replacements[path] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
            for link in tree.findall(".//{*}a[@href]"):
                target, _ = resource(path, link.get("href"))
                if target and target != path:
                    references.add(target)
    nav_tree = docs.get(nav)
    indexes = []
    if ncx and (ncx in replacements or ncx in archive.NameToInfo):
        data = replacements[ncx] if ncx in replacements else archive.read(ncx)
        index = ET.fromstring(data)
        indexes = [(ncx, index)]
    toc = []
    updated = set()
    if nav_tree is not None:
        for node in nav_tree.findall(".//{*}nav"):
            if "toc" in node.get(EPUB_TYPE, "").split():
                for item in node.findall(".//{*}li"):
                    group, link = navigation_label(item, nav)
                    if link is not None and group is not link and label(group):
                        group.tag = f"{{{XHTML}}}a"
                        group.set("href", link.get("href"))
                        updated.add(nav)
                toc.extend((nav, link, "href", label(link)) for link in node.findall(".//{*}a[@href]"))
    for filename, index in indexes:
        for point in index.findall(".//{*}navPoint"):
            content = point.find("{*}content[@src]")
            if content is not None:
                toc.append((filename, content, "src", point.findtext("{*}navLabel/{*}text") or ""))
    spine_paths = [paths.get(ref.get("idref")) for ref in spine]
    states = {path: chapter_state(docs[path]) for path in spine_paths if path in docs}
    readable = {path for path, (text, media, placeholder, _) in states.items() if (text or media) and not placeholder}
    headings = defaultdict(set)
    titles = defaultdict(list)
    for path in readable:
        for heading, title in chapter_headings(docs[path]):
            headings[fold(title)].add((path, heading.get("id", "")))
            titles[path].append((title, heading.get("id", "")))
    repairs = 0
    label_counts = Counter((filename, fold(title)) for filename, _, _, title in toc)
    for filename, node, attr, title in toc:
        target, fragment = resource(filename, node.get(attr))
        if target is None:
            continue
        references.add(target)
        if target in states and states[target][2]:
            continue
        candidates = headings.get(fold(title), set())
        if target in readable and (not fragment or fragment in states[target][3]):
            # A valid fragment can still be a duplicate of the preceding chapter.
            # Only override an explicit heading with a unique, exact heading match.
            if len(candidates) != 1 or label_counts[filename, fold(title)] != 1:
                continue
            wanted_path, wanted_anchor = next(iter(candidates))
            current_heading = next((h for h in docs[target].iter() if kind(h) in HEADINGS
                                    and (not fragment or h.get("id") == fragment)), None)
            if (current_heading is None or fold(label(current_heading)) == fold(title)
                    or (wanted_path == target and not wanted_anchor)):
                continue
        if title.strip().casefold() in COVER_LABELS:
            cover_candidates = cover_paths & readable
            if len(cover_candidates) == 1:
                candidates = {(next(iter(cover_candidates)), "")}
        local = {candidate for candidate in candidates if candidate[0] == target}
        if len(local or candidates) == 1:
            path, anchor = next(iter(local or candidates))
            node.set(attr, relative(filename, path, anchor))
            references.add(path)
            repairs += 1
            updated.add(filename)
    guide = package.find("{*}guide")
    if guide is not None:
        references.update(resource(package_path, node.get("href", ""))[0] for node in guide)
    # CSS can supply artwork or text even when an XHTML body has no visible nodes.
    generated_content = re.compile(rb"background(?:-image)?\s*:[^;{}]*url\s*\(|\bcontent\s*:\s*(?:url\s*\(|[\x22\x27][^\x22\x27]+)", re.I)
    styled_content = any(generated_content.search(archive.read(name))
                         for name in archive.namelist() if name.lower().endswith(".css"))
    empty = set()
    for path, (text, media, placeholder, anchors) in states.items():
        body = docs[path].find("{*}body")
        if (path != nav and path not in references and not (text or media or placeholder or anchors)
                and body is not None and not styled_content
                and not any(generated_content.search((style.text or "").encode("utf-8"))
                            for style in docs[path].findall("{*}head/{*}style"))
                and all(
                    kind(node) in {"body", "div", "p", "span", "br", "a", "section"}
                    and set(node.attrib) <= {"class"} and not (node.text or "").translate(INVISIBLE).strip()
                    for node in body.iter()
                )):
            empty.add(path)
    if readable:
        for ref in list(spine):
            if paths.get(ref.get("idref")) in empty:
                spine.remove(ref)
    else:
        empty.clear()

    starts = []
    front = cover_paths | {
        path for path in spine_paths if path and
        FRONT.match(PurePosixPath(path).stem.replace("_", " ").replace("-", " "))
    }
    for filename, node, attr, title in toc:
        target, fragment = resource(filename, node.get(attr))
        if FRONT.match(title.strip()):
            front.add(target)
        if START.match(title.strip()):
            starts.append((target, fragment, title.strip()))
    for path, headings_in_chapter in titles.items():
        if headings_in_chapter and FRONT.match(headings_in_chapter[0][0]):
            front.add(path)
        starts.extend((path, anchor, title) for title, anchor in headings_in_chapter if START.match(title))
    current = []
    if nav_tree is not None:
        for section in nav_tree.findall(".//{*}nav"):
            if "landmarks" not in section.get(EPUB_TYPE, "").split():
                continue
            for link in section.findall(".//{*}a[@href]"):
                types = link.get(EPUB_TYPE, "").split()
                path, anchor = resource(nav, link.get("href"))
                if "cover" in types:
                    front.add(path)
                if START_TYPES.intersection(types):
                    current.append((path, anchor, label(link)))
    if guide is not None:
        for node in guide:
            path, _ = resource(package_path, node.get("href", ""))
            if node.get("type", "").casefold() == "cover":
                front.add(path)
    chosen = next((entry for entry in current if entry[0] in readable and entry[0] not in front
                   and (not entry[1] or entry[1] in states[entry[0]][3])), None)
    if chosen is None:
        ordered = list(dict.fromkeys(path for path in spine_paths if path in readable))
        starts = [(path, anchor, title) for path, anchor, title in starts
                  if path in readable and path not in front and (not anchor or anchor in states[path][3])]
        if starts:
            chosen = min(starts, key=lambda entry: ordered.index(entry[0]))
        elif ordered:
            path = next((path for path in ordered if path not in front and states[path][0]),
                        next((path for path in ordered if path not in front), ordered[0]))
            chosen = (path, "", titles[path][0][0] if titles[path] else "")
    opening_changed = chosen is not None and (not current or current[0][:2] != chosen[:2])
    if opening_changed:
        nav, nav_tree = add_start_landmark(archive, package_path, package, nav, nav_tree, *chosen, relative)
        updated.add(nav)
    for filename, tree in [(nav, nav_tree), *indexes]:
        if filename in updated:
            replacements[filename] = ET.tostring(tree, encoding="utf-8", xml_declaration=True)
    math_layout = Counter(
        node.get("display", "unspecified")
        for path in dict.fromkeys(spine_paths) if path in readable
        for node in visible_nodes(docs[path].find("{*}body"))
        if kind(node) == "math"
    )
    report = {
        "blank_spine_items_removed": len(empty),
        "contents_links_retargeted": repairs,
        "opening_label": (chosen[2] or "Start reading") if chosen else None,
        "opening_changed": opening_changed,
        "text_check": "full normalized sections",
        "source_mathml_equations": math_layout.total(),
        "source_mathml_inline": math_layout["inline"],
        "source_mathml_display": math_layout["block"],
    }
    samples = []
    for path in dict.fromkeys(spine_paths):
        if path not in readable:
            continue
        nodes = list(visible_nodes(docs[path].find("{*}body")))
        images = illustration_count(nodes)
        links = sum(kind(n) == "a" and bool(n.get("href")) and resource(path, n.get("href"))[0] is not None
                    for n in nodes)
        samples.append((path, reading_text(states[path][0]), images, links, table_shape(nodes),
                        [reading_text("".join(visible_text(n))) for n in nodes if kind(n) == "p"]))
    report["checked_sections"] = len(samples)
    report["source_paragraphs"] = sum(len(s[-1]) for s in samples)
    return report, samples


def verify_navigation(roundtrip, details, source_samples, *, expected_outline=None, expanded_outline=None,
                      source_mathml_equations=0, source_mathml_inline=0, source_mathml_display=0):
    with ZipFile(roundtrip) as archive:
        package_path = ET.fromstring(archive.read("META-INF/container.xml")).find(".//{*}rootfile").get("full-path")
        package = ET.fromstring(archive.read(package_path))
        _, paths, spine, nav, ncx = book_parts(package_path, package)
        trees = {
            path: read_xhtml(archive.read(path))
            for path in dict.fromkeys(paths.get(ref.get("idref")) for ref in spine)
            if path in archive.NameToInfo
        }
        documents = {path: chapter_state(tree) for path, tree in trees.items()}
        anchors = defaultdict(list)
        for path, (_, _, _, ids) in documents.items():
            for anchor in ids:
                anchors[anchor].append(path)
        start = next((entry for entry in details.get("landmarks", []) if entry["landmark_type"] == "StartReading"), None)
        problems = []
        if source_mathml_equations:
            rendered = Counter(
                node.get("display", "inline")
                for tree in trees.values()
                for node in visible_nodes(tree.find("{*}body"))
                if kind(node) == "math"
            )
            if rendered.total() != source_mathml_equations:
                problems.append(
                    f"The KFX read-back kept {rendered.total()} of {source_mathml_equations} "
                    "MathML equations. Check the equations before copying this book."
                )
            elif rendered["inline"] < source_mathml_inline or rendered["block"] < source_mathml_display:
                problems.append(
                    "The KFX changed the inline or display layout of explicitly marked MathML equations."
                )
        if start:
            href = start.get("href", "")
            # Native KFX landmarks are exported as numeric EPUB fragment IDs.
            matches = anchors.get(href.removeprefix("#"), []) if href.startswith("#") else []
            if len(matches) != 1 or not any(documents[matches[0]][:2]) or documents[matches[0]][2]:
                problems.append("The Kindle opening location does not resolve to readable content.")
        else:
            problems.append("The KFX writer did not emit a start-reading location.")
        bad = []
        entries = read_navigation(archive, nav, ncx)
        actual_outline = [(fold(e.label), e.depth) for e in entries]
        if expected_outline is not None and actual_outline not in (expected_outline, expanded_outline):
            problems.append("The KFX contents order, labels or nesting changed.")
        headings = defaultdict(set)
        label_counts = Counter(fold(e.label) for e in entries)
        for path, tree in trees.items():
            for heading, title in chapter_headings(tree, label_counts):
                headings[fold(title)].add(path)
        for (path, fragment), title, _, _ in entries:
            if path is None:
                continue
            state = documents.get(path)
            # Existing missing-section notices are reported by the shared cleanup.
            if state is None or not any(state[:2]) or fragment and fragment not in state[3]:
                bad.append(title or path)
            elif label_counts[fold(title)] == 1 and len(headings[fold(title)]) == 1 and path not in headings[fold(title)]:
                problems.append(f"Contents destination differs from the unique heading: {title}")
        if bad:
            problems.append("Contents links have empty or unresolved targets: " + ", ".join(bad[:4]))
        from PIL import Image
        from io import BytesIO
        decoded, sections, broken = set(), [], []
        for path, tree in trees.items():
            images = links = 0
            for node in visible_nodes(tree.find("{*}body")):
                if kind(node) == "a" and node.get("href"):
                    target, anchor = resource(path, node.get("href"))
                    if target is not None:
                        links += 1
                        if target not in documents or (anchor and anchor not in documents[target][3]):
                            broken.append(node.get("href"))
                if kind(node) == "img":
                    images += 1
                    image, _ = resource(path, node.get("src", ""))
                    if image not in decoded:
                        decoded.add(image)
                        try:
                            with Image.open(BytesIO(archive.read(image))) as artwork:
                                artwork.load()
                        except (KeyError, OSError, ValueError, Image.DecompressionBombError):
                            problems.append(f"Unreadable KFX illustration in {path}: {image}")
            section = (reading_text(documents[path][0]), images, links,
                       table_shape(visible_nodes(tree.find("{*}body"))))
            if any(section):
                sections.append(section)
        if broken:
            problems.append("Unresolved body links: " + ", ".join(broken[:4]))
        unverified = []
        cursor = 0
        # Boko can prepend a generated, image-only cover outside the source spine.
        if len(sections) > len(source_samples) and sections[0][:3] == ("", 1, 0):
            cursor = 1
        for path, source, *counts in source_samples:
            checkpoint()
            expected_images, expected_links = counts[:2] or (0, 0)
            tables, paragraphs = counts[2:] or ((), [])
            if not source and not expected_images and not expected_links and not tables:
                continue
            # Compare in reading order. Never skip a changed chapter to match a later one.
            if cursor >= len(sections):
                unverified.append(PurePosixPath(path).name)
                continue
            text, images, links, actual_tables = sections[cursor]
            cursor += 1
            if source != text:
                # Locate the first affected paragraph without persisting book text.
                pos = 0
                location = ""
                for number, paragraph in enumerate(paragraphs, 1):
                    found = text.find(paragraph, pos)
                    if found < 0:
                        location = f" First unmatched paragraph: {number}."
                        break
                    pos = found + len(paragraph)
                unverified.append(PurePosixPath(path).name)
                problems.append(f"Text differs in {path}: expected {len(source)} normalized characters, "
                                f"read back {len(text)}.{location}")
            if tables != actual_tables:
                problems.append(f"Table rows or cell counts changed in {path}.")
            if images < expected_images:
                problems.append(f"Illustrations in {path}: kept {images} of {expected_images}.")
            if links < expected_links:
                problems.append(f"Internal links in {path}: kept {links} of {expected_links}.")
        if any(section[0] for section in sections[cursor:]):
            problems.append("Extra text sections appeared during KFX conversion.")
        if unverified:
            problems.append("Some source sections could not be matched after KFX conversion: " + ", ".join(unverified[:4]))
    return problems
