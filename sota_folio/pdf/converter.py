"""Local conversion from PDF to EPUB or AZW3, and from EPUB to AZW3."""
from sota_folio.cancellation import checked

import argparse
import hashlib
import html
import io
import json
import math
import re
import shutil
import sys
import tempfile
import unicodedata
import uuid
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import median

import pymupdf as fitz
from PIL import Image, ImageFilter

from sota_folio.images import optimize_image
from sota_folio.convert.epub.repair import clean_xml_text
from sota_folio.convert.epub.structure import XHTML, validate_epub, xhtml
from sota_folio.files import staged_book
from .illustrations import caption_kind, line_rect, prose_line, scan_illustrations, source_notes
from .scanner import (
    OcrLanguageUnavailable, confident_blank_scan, layout_sensitive_scan, local_ocr,
    ocr_candidate, preferred_engine, readable_scan_line, scan_background, scan_sized_region,
    scan_table_rotation, usable_scan_text,
)
from sota_folio.convert.epub.repair import decode_library_field, pdf_title
from .text import LIST_MARKERS, book_vocabulary, join_text, normalize, pdf_author, pdf_lines
from .vector import decision_trees, fraction_crops, segments, stacked_fractions

# A bare number in the page margin is a folio. Roman folios are lowercase
# front-matter numbers below 400; uppercase "IV" alone is usually a heading,
# and words such as "mild" or "civil" are not valid numerals.
FOLIO = re.compile(r"\d+|(?=[ivxlc])c{0,3}(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})")

BIBLIOGRAPHY = {"参考文献", "參考文獻", "references", "bibliography", "selectedbibliography"}
ARTICLE_HEADINGS = BIBLIOGRAPHY | {"abstract"}
IMAGE_FORMATS = {"png", "jpeg", "jpg", "gif", "webp"}
SENTENCE_END = re.compile(r"""[。！？.!?][”’」』）)"']*$""")
CSS = """html,body,p,h1,h2,h3,li,blockquote,figcaption{text-align:justify}body{font-family:serif;line-height:1.7;margin:5%}h1{font-size:1.55em;line-height:1.4;margin:1em 0 1.5em}h2,h3{line-height:1.5}p{text-indent:2em;margin:0 0 .7em;text-align:justify}.note{font-size:.85em;text-indent:0}figure{margin:1em 0;text-align:center}img{max-width:100%;height:auto}.cover{margin:0}.cover img{max-height:90vh}li{margin:.5em 0}.table-wrap{overflow-x:auto}table{border-collapse:collapse;max-width:100%;margin:.8em 0}td{border:1px solid;padding:.25em .4em}caption{text-align:justify}"""
FRONT = re.compile(
    r"^(版权|版權|书名页|書名頁|封面|目\s*[录錄]|出版信息|copyright|(?:table of )?contents$|title page$|cover$)",
    re.I,
)
CHAPTER = re.compile(
    r"^(第[一二三四五六七八九十百零〇两\d]+[章篇部]|\d{1,2}[\s\u3000]+\D)"
)
ENGLISH_CHAPTER = re.compile(r"^Chapter\s+(?:\d+|[IVXLCDM]+)\b", re.IGNORECASE)
DIVIDER_LABEL = re.compile(
    r"^(第[一二三四五六七八九十百零〇两\d]+(?:部分|章|编|篇|部|卷))\s*(.+)$"
)
FIELDS = {
    "remove_watermark",
    "title",
    "author",
    "azw3_text_compression",
    "start_page",
    "end_page",
    "skip_pages",
    "chapters",
    "split_level",
    "top_margin",
    "bottom_margin",
    "drop_text_patterns",
    "images",
    "keep_full_page_scans",
    "columns",
    "figure_regions",
    "ocr",
    "ocr_language",
    "ocr_engine",
    "ocr_start_page",
    "clean_ocr_background",
    "skip_blank_pages",
}


# Common simplified/traditional pairs with distinct written forms.
HAN_VARIANTS = (
    "国國 体體 书書 学學 习習 语語 读讀 写寫 见見 说說 话話 词詞 讲講 识識 认認 议議 论論 "
    "会會 对對 开開 关關 间間 问問 门門 时時 实實 现現 发發 变變 迁遷 传傳 统統 经經 历歷 过過 "
    "进進 运運 还還 选選 择擇 与與 为為 个個 们們 让讓 请請 帮幫 给給 纸紙 线線 练練 继繼 续續 "
    "编編 辑輯 资資 产產 业業 价價 钱錢 货貨 购購 买買 卖賣 贵貴 费費 税稅 银銀 场場 广廣 务務 "
    "图圖 馆館 东東 车車 电電 机機 网網 数數 据據 术術 艺藝 乐樂 声聲 听聽 画畫 长長 万萬 亿億 "
    "从從 总總 应應 压壓 处處 办辦 动動 劳勞 厂廠 卫衛 医醫 药藥 气氣 风風 云雲 岛島 陆陸 湾灣 "
    "边邊 权權 组組 织織 联聯 战戰 争爭 军軍 队隊 领領 导導 强強 严嚴 难難 证證 记記 阅閱"
).split()
SIMPLIFIED_HAN = {pair[0] for pair in HAN_VARIANTS}
TRADITIONAL_HAN = {pair[1] for pair in HAN_VARIANTS}


def local_path(value):
    return Path(value).expanduser().resolve()


def int_in_range(value, maximum):
    return type(value) is int and 1 <= value <= maximum


def load_config(path, pages):
    cfg = json.loads(local_path(path).read_text(encoding="utf-8-sig")) if path else {}
    unknown = set(cfg) - FIELDS
    if unknown:
        raise ValueError(f"Unknown config fields: {sorted(unknown)}")
    for key in ("start_page", "end_page", "ocr_start_page"):
        if key in cfg and not int_in_range(cfg[key], pages):
            raise ValueError(f"{key} must be a 1-based PDF page within 1..{pages}")
    if cfg.get("start_page", 1) > cfg.get("end_page", pages):
        raise ValueError("start_page exceeds end_page")
    for key in ("top_margin", "bottom_margin"):
        value = cfg.get(key, 0.025 if key == "top_margin" else 0.07)
        if not isinstance(value, (int, float)) or not 0 <= value < 0.3:
            raise ValueError(f"{key} must be a page-height fraction in [0, .3)")
    if any(not isinstance(cfg.get(k, ""), str) for k in ("title", "author")):
        raise ValueError("title and author must be strings")
    if cfg.get("columns", "auto") not in ("auto", "single", "two"):
        raise ValueError("columns must be auto, single, or two")
    if cfg.get("ocr_engine", "auto") not in ("auto", "windows", "paddle"):
        raise ValueError("ocr_engine must be auto, windows or paddle")
    if cfg.get("ocr", "auto") not in ("auto", "off", "force"):
        raise ValueError("ocr must be auto, off or force")
    if cfg.get("azw3_text_compression", "palmdoc") not in {"palmdoc", "compact"}:
        raise ValueError("azw3_text_compression must be palmdoc or compact")
    language = cfg.get("ocr_language", "en-US")
    if not isinstance(language, str) or not re.fullmatch(
        r"[A-Za-z]{2,8}(?:-[A-Za-z0-9]{1,8})*", language
    ):
        raise ValueError(
            "ocr_language must be a Windows language tag, such as zh-Hans-CN"
        )
    for region in cfg.get("figure_regions", []):
        if not isinstance(region, dict):
            raise ValueError(f"Invalid figure region: {region}")
        page = region.get("page")
        box = region.get("box")
        if (
            not int_in_range(page, pages)
            or not isinstance(box, list)
            or len(box) != 4
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in box)
            or box[0] >= box[2]
            or box[1] >= box[3]
        ):
            raise ValueError(f"Invalid figure region: {region}")
    if cfg.get("images", "retain") not in ("retain", "omit"):
        raise ValueError("images must be retain or omit")
    for key in ("clean_ocr_background", "skip_blank_pages", "remove_watermark"):
        if type(cfg.get(key, True)) is not bool:
            raise ValueError(key + " must be true or false")
    if type(cfg.get("keep_full_page_scans", False)) is not bool:
        raise ValueError("keep_full_page_scans must be true or false")
    if not int_in_range(cfg.get("split_level", 1), 6):
        raise ValueError("split_level must be 1..6")
    for p in cfg.get("skip_pages", []):
        if not int_in_range(p, pages):
            raise ValueError("skip_pages contains an invalid PDF page")
    for c in cfg.get("chapters", []):
        if (
            set(c) - {"page", "title", "match", "level"}
            or not isinstance(c.get("title"), str)
            or not c["title"].strip()
            or not int_in_range(c.get("page"), pages)
            or not int_in_range(c.get("level", 1), 6)
        ):
            raise ValueError(f"Invalid chapter entry: {c}")
    for pattern in cfg.get("drop_text_patterns", []):
        re.compile(pattern)
    return cfg


def column_gutter(lines, rect, mode):
    if mode == "single":
        return None
    if mode == "two":
        return (rect.x0 + rect.x1) / 2
    width = rect.width
    long_lines = [
        line
        for line in lines
        if width * 0.18 <= line["right"] - line["x"] <= width * 0.48
    ]
    candidates = []
    for step in range(43, 58):
        x = rect.x0 + width * step / 100
        left = [line for line in long_lines if line["right"] <= x - 2]
        right = [line for line in long_lines if line["x"] >= x + 2]
        if min(len(left), len(right)) < max(4, 0.22 * max(len(left), len(right))):
            continue
        overlap = min(max(l["bottom"] for l in left), max(l["bottom"] for l in right))
        overlap -= max(min(l["y"] for l in left), min(l["y"] for l in right))
        if overlap >= rect.height * 0.12:
            candidates.append((len(left) + len(right), -abs(step - 50), x))
    return max(candidates)[2] if candidates else None


def column_side(x, right, gutter):
    if gutter is None or x < gutter < right:
        return None
    return 0 if right <= gutter else 1


def reading_order(events, gutter):
    ordered = sorted(events, key=lambda event: event[0])
    if gutter is None:
        return ordered
    result = []
    columns = [[], []]
    for event in ordered:
        side = column_side(*event[-2:], gutter)
        if side is None:
            result.extend(columns[0] + columns[1] + [event])
            columns = [[], []]
        else:
            columns[side].append(event)
    return result + columns[0] + columns[1]


def simple_table_cells(page, table, rect):
    if table.col_count > 6 or table.row_count * table.col_count > 240:
        return None
    if any(
        len(row.cells) != table.col_count or None in row.cells for row in table.rows
    ):
        return None
    cells = table.extract()
    if len(cells) != table.row_count or any(
        len(row) != table.col_count or any(cell is None for cell in row)
        for row in cells
    ):
        return None
    # Reject merged grids or partial extraction that would drop cell text.
    text = "".join(cell for row in cells for cell in row)
    if not normalize(text) or Counter(normalize(text)) != Counter(
        normalize(page.get_text(clip=rect))
    ):
        return None
    if any(row.get("wingdings_markers_replaced") or row.get("pdf_font_codes_repaired")
           for row in pdf_lines(page, clip=rect)):
        for grid_row, values in zip(table.rows, cells):
            for index, box in enumerate(grid_row.cells):
                content = list(pdf_lines(page, clip=fitz.Rect(box)))
                if any(row.get("wingdings_markers_replaced") or row.get("pdf_font_codes_repaired") for row in content):
                    values[index] = "\n".join(row["text"] for row in content)
    return cells


def table_markup(cells, caption):
    label = f"<caption>{html.escape(caption)}</caption>" if caption else ""
    rows = "".join(
        "<tr>"
        + "".join(
            f"<td>{html.escape(cell).replace(chr(10), '<br/>')}</td>" for cell in row
        )
        + "</tr>"
        for row in cells
    )
    return f'<div class="table-wrap"><table>{label}<tbody>{rows}</tbody></table></div>'


def scan_text_boxes(page, rows):
    if rows is None:
        words = page.get_text("words", flags=fitz.TEXTFLAGS_WORDS & ~fitz.TEXT_PRESERVE_IMAGES)
        for word in words:
            yield fitz.Rect(word[:4]), word[4], 2
        return
    for row in rows:
        words = row.get("words")
        for word in words or (row,):
            yield (
                fitz.Rect(word["x"], word["y"], word["right"], word["bottom"]),
                word["text"],
                2 if words else 3,
            )


def scanned_artwork(page, rows):
    # Mask clear text, then find both illustrations and small unresolved text patches.
    pix = page.get_pixmap(colorspace=fitz.csGRAY, alpha=False)
    for text_box, text, padding in scan_text_boxes(page, rows):
        if not readable_scan_line(text):
            continue
        text_box += (-padding, -padding, padding, padding)
        pix.set_rect(text_box.irect & pix.irect, (255,))
    margin = page.rect + (8, 8, -8, -8)
    if margin.is_empty:
        return []
    ink = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    ink = ink.crop(tuple(margin.irect)).point([255] * 185 + [0] * 71)
    # A small dilation connects nearby glyphs so missing words can be kept together.
    tile = 4
    grid = ink.filter(ImageFilter.MaxFilter(5)).reduce(tile)
    tiles = {
        (i % grid.width, i // grid.width)
        for i, density in enumerate(grid.tobytes())
        if density >= 36
    }
    regions = []
    while tiles:
        pending = [tiles.pop()]
        left, top = right, bottom = pending[0]
        count = 0
        while pending:
            x, y = pending.pop()
            count += 1
            left, right = min(left, x), max(right, x)
            top, bottom = min(top, y), max(bottom, y)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    neighbor = (x + dx, y + dy)
                    if neighbor in tiles:
                        tiles.remove(neighbor)
                        pending.append(neighbor)
        if (
            count >= 4
            and (right - left + 1) * tile >= max(12, page.rect.width * 0.02)
            and bottom > top
        ):
            patch = ink.crop(
                (left * tile, top * tile, (right + 1) * tile, (bottom + 1) * tile)
            )
            bounds = patch.getbbox()
            if not bounds or patch.histogram()[255] < 20:
                continue
            ink_width = bounds[2] - bounds[0]
            ink_height = bounds[3] - bounds[1]
            if min(ink_width, ink_height) < 6 or (ink_height <= 8 and ink_width >= ink_height * 10):
                # Thin page rules and flecks are not useful as standalone crops.
                continue
            anchor_x, anchor_y = margin.x0 + left * tile, margin.y0 + top * tile
            box = fitz.Rect(
                anchor_x + bounds[0] - 3, anchor_y + bounds[1] - 3,
                anchor_x + bounds[2] + 3, anchor_y + bounds[3] + 3,
            ) & page.rect
            for index in range(len(regions) - 1, -1, -1):
                if box.intersects(regions[index]):
                    box |= regions.pop(index)
            regions.append(box)
    return sorted(regions, key=lambda box: (box.y0, box.x0))


def scan_margin_artifact(page_rect, box, lines, peers=()):
    """Recognize isolated folios and long, narrow scan-edge shadows."""
    width, height = page_rect.width, page_rect.height
    inset = min(box.x1 - page_rect.x0, page_rect.x1 - box.x0)
    if inset <= width * 0.12 and box.height >= height * 0.09 and box.height >= box.width * 8:
        return "binding_shadow"
    # A crease can break into short disconnected pieces. Only extend a proven
    # long edge shadow through a nearby, aligned narrow fragment outside text.
    if (inset <= width * 0.12 and box.width <= width * 0.035
            and box.height >= box.width * 4
            and not any(fitz.Rect(row["x"], row["y"], row["right"], row["bottom"]).intersects(box)
                        for row in lines)):
        for other in peers:
            overlap = min(box.x1, other.x1) - max(box.x0, other.x0)
            gap = max(box.y0 - other.y1, other.y0 - box.y1, 0)
            if (other.height >= height * 0.09 and other.height >= other.width * 8
                    and min(other.x1 - page_rect.x0, page_rect.x1 - other.x0) <= width * 0.12
                    and overlap >= min(box.width, other.width) * 0.6
                    and gap <= max(24, height * 0.04)):
                return "binding_shadow"
    at_bottom = box.y0 >= page_rect.y0 + height * 0.90
    at_top = box.y1 <= page_rect.y0 + height * 0.075
    if (
        (at_bottom or at_top)
        and box.width <= width * 0.065 and box.height <= height * 0.035
        and not any(
            row["bottom"] >= box.y0 - 5 and row["y"] <= box.y1 + 5
            for row in lines
        )
    ):
        return "page_number"
    return None


def nearby_crop_text(page_rect, box, lines):
    if box.width > page_rect.width * 0.25 or box.height > page_rect.height * 0.075:
        return []
    nearby = []
    for line in lines:
        if not readable_scan_line(line["text"]):
            continue
        # OCR text layers can be offset by roughly a line on display headings.
        pad_x = max(8, min(line["size"], 24))
        pad_y = max(6, min(line["size"] * 1.15, 36))
        rect = fitz.Rect(line["x"], line["y"], line["right"], line["bottom"])
        if box.intersects(rect + (-pad_x, -pad_y, pad_x, pad_y)):
            nearby.append(line["text"])
    return nearby


def crop_text_key(text):
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum())


def duplicate_scan_crops(doc, candidates, language, engine="auto"):
    """Confirm short crops against the nearby text from the same PDF page."""
    if not candidates:
        return set()
    captures = []
    with fitz.open() as crops:
        scale = fitz.Matrix(2.5, 2.5)
        for number, box, _ in checked(candidates):
            page = doc[number - 1]
            # Small characters near a crop edge need surrounding words for OCR.
            clip = (box + (-65, -22, 65, 22)) & page.rect
            raster = page.get_pixmap(matrix=scale, clip=clip, alpha=False)
            sample = crops.new_page(width=raster.width / 2.5, height=raster.height / 2.5)
            sample.insert_image(sample.rect, pixmap=raster)
            captures.append((number, clip, raster.x / 2.5, raster.y / 2.5))
        try:
            recognized = local_ocr(
                crops, range(1, len(crops) + 1), language, minimum_characters=1, engine=preferred_engine(doc, engine)
            )
        except (OcrLanguageUnavailable, OSError, ValueError):
            # Without confirmation, retain ambiguous crops.
            return set()

    observations = defaultdict(list)
    for index, (number, clip, dx, dy) in enumerate(captures, 1):
        rows = [
            [
                (
                    fitz.Rect(word["x"] + dx, word["y"] + dy, word["right"] + dx, word["bottom"] + dy),
                    crop_text_key(word["text"]),
                )
                for word in line.get("words") or (line,)
            ]
            for line in recognized.get(index, ())
        ]
        observations[number].append((clip, rows))

    duplicates = set()
    for number, box, lines in candidates:
        nearby = [crop_text_key(line) for line in lines]
        readings = []
        for clip, rows in observations[number]:
            if not clip.contains(box):
                continue
            fragments = []
            for row in rows:
                matching = "".join(
                    text for bounds, text in row
                    if not bounds.is_empty and (bounds & box).get_area() >= bounds.get_area() * 0.4
                )
                if matching:
                    fragments.append(matching)
            if fragments:
                readings.append(all(any(text in line for line in nearby) for text in fragments))
        if readings and all(readings):
            duplicates.add((number, tuple(box)))
    return duplicates


FIGURE_NUMBER = re.compile(r"^(?:图|圖|Figure|Picture|Fig\.)\s*\d", re.I)


def nearby_figure_caption(rect, captions):
    candidates = []
    for line in captions:
        if line["x"] >= rect.x1 or line["right"] <= rect.x0:
            continue
        gap = max(rect.y0 - line["bottom"], line["y"] - rect.y1)
        if -4 <= gap <= 36:
            candidates.append((abs(gap), line))
    return min(candidates, key=lambda match: match[0])[1] if candidates else None


def chart_crop(plot, caption, text, clusters, page_rect):
    # The table detector can find the plot grid without its nearby graphics.
    plot = fitz.Rect(plot)
    for cluster in clusters:
        shared = (plot & cluster).get_area()
        if shared >= 0.75 * max(plot.get_area(), cluster.get_area()):
            plot |= cluster

    caption_above = caption["y"] < plot.y0
    top = caption["bottom"] if caption_above else plot.y0 - 56
    bottom = plot.y1 + 56 if caption_above else caption["y"]
    crop = fitz.Rect(plot)
    outside = {"above": [], "below": []}
    for line in text:
        box = fitz.Rect(line["x"], line["y"], line["right"], line["bottom"])
        if (box.is_empty or box.y0 < top or box.y1 > bottom
                or box.x0 < plot.x0 - 24 or box.x1 > plot.x1 + 24
                or box.x1 <= plot.x0 - 14 or box.x0 >= plot.x1 + 14
                or FIGURE_NUMBER.match(line["text"])):
            continue
        if box.y0 < plot.y0:
            outside["above"].append((box, line["size"]))
        elif box.y1 > plot.y1:
            outside["below"].append((box, line["size"]))
        else:
            crop |= box

    # Follow each wrapped label from the plot, using alignment and line
    # spacing so a nearby paragraph does not enlarge the figure.
    for side, labels in outside.items():
        above = side == "above"
        labels.sort(key=lambda label: -label[0].y1 if above else label[0].y0)
        adjacent = []
        for box, size in labels:
            gap = plot.y0 - box.y1 if above else box.y0 - plot.y1
            attached = gap <= max(8, min(16, size * 1.2)) and box.width <= plot.width * 0.65
            between_caption_and_plot = above == caption_above
            if not (attached or between_caption_and_plot):
                attached = any(
                    max(box.x0, prior.x0) < min(box.x1, prior.x1)
                    and abs(size - prior_size) <= 1
                    and -size * 0.35 <= (prior.y0 - box.y1 if above else box.y0 - prior.y1) <= 4
                    for prior, prior_size in adjacent
                )
            if attached or between_caption_and_plot:
                adjacent.append((box, size))
                crop |= box

    # Small detached legend symbols may sit beside their labels.
    for cluster in clusters:
        if cluster.width <= 18 and cluster.height <= 18 and (cluster & (crop + (-10, -3, 10, 3))).get_area():
            crop |= cluster
    padded = crop + (-2, -2, 2, 2)
    if caption_above:
        padded.y0 = max(padded.y0, min(plot.y0, caption["bottom"]))
    else:
        padded.y1 = min(padded.y1, max(plot.y1, caption["y"]))
    return padded & page_rect


def page_artwork(page, cfg, lines):
    regions = [
        fitz.Rect(region["box"]) & page.rect
        for region in cfg.get("figure_regions", [])
        if region["page"] == page.number + 1
    ]
    regions = [(r, None) for r in regions if not r.is_empty]
    explicit_regions = len(regions)
    if not lines or page.number + 1 in cfg.get("_ocr_lines", {}):
        return regions

    drawings = page.get_drawings()
    captions = [line for line in lines if FIGURE_NUMBER.match(line["text"])]
    # A raster plot may have axis labels and a legend painted by PDF text operators.
    if captions and not page.rotation:
        for image in page.get_image_info():
            plot = fitz.Rect(image["bbox"]) & page.rect
            if (plot.width < page.rect.width * .14 or plot.height < 28
                    or scan_background(page, image) or any(plot.intersects(r) for r, _ in regions)):
                continue
            caption = nearby_figure_caption(plot, captions)
            if caption and any(plot.intersects(line_rect(l)) for l in lines if l is not caption):
                regions.append((chart_crop(plot, caption, list(pdf_lines(page)), [], page.rect), None))
    if not drawings:
        return regions
    strokes = list(segments(drawings))
    fractions = stacked_fractions(page, strokes)
    # Filled text backgrounds can look like table rows to the detector.
    rules_only = [
        drawing
        for drawing in drawings
        if drawing["type"] != "f"
        or min(drawing["rect"].width, drawing["rect"].height) <= 2
    ]
    try:
        tables = page.find_tables(paths=drawings).tables if len(rules_only) >= 3 else []
    except (ValueError, RuntimeError):
        tables = []
    for table in tables:
        rect = fitz.Rect(table.bbox)
        if (
            rect.width < page.rect.width * 0.15
            or min(table.row_count, table.col_count) < 2
        ):
            continue
        # Three-line tables may have a detected header grid but unruled data rows.
        rules = Counter()
        for drawing in drawings:
            rule = drawing["rect"]
            if (
                rect.y1 < rule.y0 < rect.y1 + page.rect.height * 0.16
                and rule.height <= 2
            ):
                rules[round(rule.y0 * 2) / 2] += max(
                    0, min(rect.x1, rule.x1) - max(rect.x0, rule.x0)
                )
        bottom_rules = [y for y, width in rules.items() if width >= rect.width * 0.85]
        if bottom_rules and not any(
            rect.y1 + 2 < line["y"] < min(bottom_rules)
            and line["x"] < rect.x1 and line["right"] > rect.x0
            and (prose_line(line, page.rect.width) or caption_kind(line["text"]))
            for line in lines
        ):
            rect.y1 = min(bottom_rules) + 2
        else:
            bottom_rules = []
        if not any(
            (rect & old).get_area() >= rect.get_area() * 0.7 for old, _ in regions
        ):
            rect &= page.rect
            cells = None if bottom_rules or any((box & rect).get_area() >= box.get_area() * .65
                                                 for box in fractions) else simple_table_cells(page, table, rect)
            regions.append((rect, cells))

    # A substantial drawing near a figure caption is likely a vector chart or diagram.
    if captions:
        clusters = page.cluster_drawings(drawings=drawings, x_tolerance=8, y_tolerance=8)
        for rect in clusters:
            if rect.width < page.rect.width * 0.14 or rect.height < 28:
                continue
            if any(
                (rect & old).get_area() >= rect.get_area() * 0.5 for old, _ in regions
            ):
                continue
            if nearby_figure_caption(rect, captions):
                regions.append((rect & page.rect, None))
        text = list(pdf_lines(page))
        for index in range(explicit_regions, len(regions)):
            rect, cells = regions[index]
            caption = nearby_figure_caption(rect, captions) if cells is None else None
            if caption:
                regions[index] = chart_crop(rect, caption, text, clusters, page.rect), None

    def already_rendered(box):
        return any((box & old).get_area() >= box.get_area() * .65 for old, _ in regions)

    for tree in decision_trees(page.rect, lines, strokes):
        if already_rendered(tree):
            continue
        # Endpoint labels and node circles can extend past the line segments.
        envelope = tree + (-16, -12, 6, 10)
        for fraction in fractions:
            if fraction in envelope:
                tree |= fraction
        for drawing in drawings:
            box = drawing["rect"]
            if 4 <= box.width <= 20 and 4 <= box.height <= 20 and box in envelope and box.x0 < tree.x0:
                tree |= box
        regions.append(((tree + (-2, -2, 2, 2)) & page.rect, None))
    retained_fractions = [box for box in fractions if not already_rendered(box)]
    for crop in fraction_crops(page.rect, lines, retained_fractions):
        if not already_rendered(crop):
            regions.append((crop, None))
    return regions


def artwork_caption(lines, rect):
    for i, line in enumerate(lines):
        if not caption_kind(line["text"]):
            continue
        if line["x"] >= rect.x1 or line["right"] <= rect.x0:
            continue
        before = -2 <= rect.y0 - line["bottom"] <= 20
        after = -2 <= line["y"] - rect.y1 <= 20
        if before or after:
            caption = [line]
            if after and i + 1 < len(lines):
                tail = lines[i + 1]
                if (
                    tail["x"] >= line["x"]
                    and tail["right"] <= rect.x1 + 12
                    and 0 <= tail["y"] - line["bottom"] <= 7
                    and abs(tail["size"] - line["size"]) <= 1
                    and tail["right"] - tail["x"] < rect.width * 0.85
                ):
                    caption.append(tail)
            return caption
    return []


def detect_book_language(source, engine="auto", clean_background=True):
    """Choose the predominant book language from sampled text and local OCR."""
    with fitz.open(source) as doc:
        if doc.needs_pass:
            raise ValueError("Password-protected PDF: provide a locally unlocked copy")
        if not len(doc):
            raise ValueError("This PDF has no pages.")
        last = len(doc) - 1
        sample = sorted({1 + last * pct // 100 for pct in (0, 10, 25, 50, 75, 90, 100)})
        texts = []
        scanned = []
        for p in checked(sample):
            page = doc[p - 1]
            if ocr_candidate(page):
                scanned.append(p)
            else:
                texts.append(page.get_text())
        if scanned and len(scanned) >= sum(len(text.strip()) >= 60 for text in texts):
            # The Chinese recognizers can also detect Latin text. Fall back
            # to another installed recognizer on an English-only PC.
            for language in ("zh-Hans-CN", "zh-TW", "en-US"):
                try:
                    recognized = local_ocr(doc, scanned, language, engine=engine, clean_background=clean_background)
                except OcrLanguageUnavailable:
                    continue
                if recognized:
                    texts.extend(
                        line["text"] for lines in recognized.values() for line in lines
                    )
                    break

    text = "\n".join(texts)
    han = len(re.findall(r"[\u3400-\u9fff]", text))
    latin = sum(len(word) for word in re.findall(r"[A-Za-z]{2,}", text))
    if han >= max(24, latin / 4):
        characters = set(text)
        simplified = len(characters & SIMPLIFIED_HAN)
        traditional = len(characters & TRADITIONAL_HAN)
        if traditional >= max(3, 2 * simplified):
            return "zh-TW"
        if simplified >= max(3, 2 * traditional):
            return "zh-Hans-CN"
    if latin >= 60 and han < max(12, latin / 8):
        return "en-US"
    raise ValueError(
        "Could not identify the book language. Choose a language manually, "
        "or select Keep scans without OCR."
    )


def margin_download(row, page, cfg):
    if not cfg.get("remove_watermark", True) or not re.match(r"Downloaded from https?://", row["text"], re.I):
        return False
    box = line_rect(row) * page.rotation_matrix
    return (box.x0 >= page.rect.width * .9 or box.x1 <= page.rect.width * .1
            or box.y0 >= page.rect.height * .92 or box.y1 <= page.rect.height * .08)


def landscape_plate(page):
    """Detect sideways plates in portrait books without flattening ordinary prose."""
    if page.rotation not in (90, 270) or page.rect.width <= page.rect.height:
        return False
    rows = [line for block in page.get_text("dict", flags=0)["blocks"] for line in block["lines"]]
    if not rows or not any(abs(row["dir"][1]) > .9 for row in rows):
        return False
    texts = ["".join(s["text"] for s in row["spans"]).strip() for row in rows]
    pictures = len(page.get_image_info())
    drawings = len(page.get_drawings())
    if drawings and any(re.match(r"^(?:Appendix +)?Table +[A-Z0-9]", t, re.I) for t in texts[:4]):
        return True
    # A divider or border alone does not make a rotated page a chart.
    prose = [t for t in texts if len(t.split()) >= 5 or len(re.findall(r"[一-鿿]", t)) >= 12]
    if len(prose) >= max(3, .55 * len(texts)) and pictures < 2 and drawings < 10:
        return False
    if pictures >= 8 or drawings >= 30:
        return True
    return (sum(len(t) < 40 for t in texts) >= len(rows) * .45
            and (pictures + drawings > 0) and len(rows) >= 6)


def plate_image(page, cfg):
    pix = page.get_pixmap(matrix=fitz.Matrix(2.5, 2.5), alpha=False)
    for row in pdf_lines(page):
        if margin_download(row, page, cfg):
            mask = line_rect(row) * page.rotation_matrix * fitz.Matrix(2.5, 2.5)
            pix.set_rect(mask.irect & pix.irect, (255, 255, 255))
    image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    bounds = image.convert("L").point(lambda v: 255 if v < 245 else 0).getbbox()
    if bounds:
        x, y, r, b = bounds
        image = image.crop((max(0,x-15), max(0,y-15), min(image.width,r+15), min(image.height,b+15)))
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return {"ext": "png", "image": buf.getvalue()}


def index_gutter(lines, width):
    # Locate the inner edge of the right column even on short final pages.
    starts = [l["x"] for l in lines if .49 * width <= l["x"] <= .62 * width]
    if len(starts) >= 2 and sum(l["right"] < min(starts) for l in lines) >= 3:
        return min(starts) - .5
    return None


def index_entries(lines, gutter):
    """Join hanging continuations within each column, never across columns."""
    result = []
    margins = {}
    for side in (0, 1) if gutter else (None,):
        group = [l for l in lines if column_side(l["x"], l["right"], gutter) == side]
        if group:
            margins[side] = min(l["x"] for l in group)
    for row in lines:
        side = column_side(row["x"], row["right"], gutter)
        previous = result[-1] if result else None
        if (previous and side in margins and row["x"] >= margins[side] + row["size"] * .75
                and column_side(previous["x"], previous["right"], gutter) == side
                and previous["y"] < row["y"] <= previous["bottom"] + row["size"]
                and abs(row["size"] - previous["size"]) < 1):
            previous["text"] = join_text(previous["text"], row["text"], True)
            previous["right"] = max(previous["right"], row["right"])
            previous["bottom"] = row["bottom"]
        else:
            result.append(dict(row, index_start=side in margins))
    return result


def page_lines(page, cfg):
    width, height = page.rect.width, page.rect.height
    top = height * cfg.get("top_margin", 0.025)
    bottom = height * (1 - cfg.get("bottom_margin", 0.035))
    drop_patterns = cfg.get("drop_text_patterns", [])
    raw = cfg.get("_ocr_lines", {}).get(page.number + 1)
    lines = []
    for line in pdf_lines(page) if raw is None else raw:
        text, y = line["text"], line["y"]
        if not text or not top <= y <= bottom or margin_download(line, page, cfg):
            continue
        if FOLIO.fullmatch(text) and (y < height * 0.08 or y > height * 0.88):
            continue
        if not any(re.search(p, text) for p in drop_patterns):
            lines.append(line)
    gutter = column_gutter(lines, page.rect, cfg.get("columns", "auto"))
    if page.number + 1 in cfg.get("_index_pages", ()):
        gutter = index_gutter(lines, width) or gutter
    bottom = cfg.get("bottom_margin", 0.045 if gutter is not None else 0.07)
    lines = [line for line in lines if line["y"] <= height * (1 - bottom)]
    if gutter is not None or cfg.get("_two_column_document"):
        if page.number > 0:
            header_rules = [
                d["rect"].y1
                for d in page.get_drawings()
                if d["rect"].width > width * 0.75
                and d["rect"].height <= 2
                and height * 0.04 < d["rect"].y0 < height * 0.12
            ]
            if header_rules:
                lines = [line for line in lines if line["y"] > max(header_rules) + 1]
        elif gutter is not None and lines:
            body_size = Counter(round(line["size"], 1) for line in lines).most_common(
                1
            )[0][0]
            for drawing in page.get_drawings():
                rule = drawing["rect"]
                if (
                    width * 0.12 <= rule.width <= width * 0.36
                    and rule.height <= 2
                    and height * 0.83 <= rule.y0 <= height * 0.93
                ):
                    notes = [line for line in lines if line["y"] >= rule.y1]
                    if notes and all(line["size"] < body_size * 0.92 for line in notes):
                        for line in notes:
                            line["note"] = True
                        break
    # Fragments of the same printed line are often separate PDF text objects.
    rows = []
    for line in sorted(lines, key=lambda z: (z["y"], z["x"])):
        if (
            rows
            and abs(line["y"] - rows[-1][0]["y"])
            < min(line["size"], rows[-1][0]["size"]) * 0.36
        ):
            rows[-1].append(line)
        else:
            rows.append([line])
    merged = []
    for row in rows:
        for line in sorted(row, key=lambda z: z["x"]):
            last = merged[-1] if merged else None
            if (
                last
                and line.get("note") == last.get("note")
                and column_side(line["x"], line["right"], gutter)
                == column_side(last["x"], last["right"], gutter)
                and abs(line["y"] - last["y"]) < min(line["size"], last["size"]) * 0.36
                and -2 <= line["x"] - last["right"] < line["size"] * 2.5
            ):
                if (re.fullmatch("[A-Z]", last["text"]) and last["size"] >= 1.8 * line["size"]
                        and re.match("[a-z]", line["text"]) and line["x"]-last["right"] <= .45*line["size"]):
                    # A dropped capital may share a baseline with the next row.
                    # Use the first body line for ordering and paragraph metrics.
                    last["text"] += (" " if last["text"] == "I" and re.match(r"(?:started|was|had|have|am|will|can|would|did|saw|went|think|found)\b", line["text"]) else "") + line["text"]
                    for key in ("size", "order_y", "y", "bottom"):
                        if key in line:
                            last[key] = line[key]
                elif last.get("wingdings_markers_replaced") and last["text"] in LIST_MARKERS:
                    last["text"] += " " + line["text"]
                else:
                    last["text"] = join_text(last["text"], line["text"])
                if count := line.get("wingdings_markers_replaced"):
                    last["wingdings_markers_replaced"] = last.get("wingdings_markers_replaced", 0) + count
                if count := line.get("pdf_font_codes_repaired"):
                    last["pdf_font_codes_repaired"] = last.get("pdf_font_codes_repaired", 0) + count
                last["right"] = line["right"]
                last["bottom"] = max(last["bottom"], line["bottom"])
            else:
                merged.append(line.copy())
    p = page.number + 1
    excluded = cfg.get("_folio_keys", {}).get(p, set()) | cfg.get(
        "_running_keys", {}
    ).get(p, set())
    merged = [l for l in merged if (l["x"], l["y"], l["text"]) not in excluded]
    events = [(l["y"], "line", l, l["x"], l["right"]) for l in merged]
    return [event[2] for event in reading_order(events, gutter)]


def ocr_folio_boxes(doc, pages, ocr_lines):
    candidates = defaultdict(list)
    anchors = defaultdict(list)
    for p in pages:
        rect = doc[p - 1].rect
        rows = ocr_lines.get(p, [])
        for line in rows:
            text = normalize(line["text"])
            x, y, right, bottom = (line[k] for k in ("x", "y", "right", "bottom"))
            edge = (
                "top"
                if y < rect.height * 0.17
                else "bottom"
                if y > rect.height * 0.67
                else None
            )
            if (
                not edge
                or not 1 <= len(text) <= 5
                or not 0 < right - x <= rect.width * 0.065
            ):
                continue
            if any(
                other is not line and other["y"] < bottom and other["bottom"] > y
                for other in rows
            ):
                continue
            center = ((x + right) / (2 * rect.width), (y + bottom) / (2 * rect.height))
            number = int(text) if re.fullmatch(r"[0-9]{1,4}", text) else None
            candidate = (line, center, number)
            candidates[p, edge].append(candidate)
            if number is not None:
                anchors[edge, p - number].append((p, center))

    boxes = defaultdict(list)
    for (p, edge), options in candidates.items():
        matches = []
        for line, (x, y), number in options:
            for (anchor_edge, offset), run in anchors.items():
                if anchor_edge != edge or len(run) < 3:
                    continue
                near = [
                    abs(x - ax) + abs(y - ay)
                    for page, (ax, ay) in run
                    if abs(p - page) <= 16
                    and abs(x - ax) <= 0.035
                    and abs(y - ay) <= 0.025
                ]
                exact = number == p - offset
                if len(near) >= (3 if not exact else 2):
                    matches.append((not exact, min(near), -len(near), line))
        if matches:
            line = min(matches, key=lambda m: m[:3])[3]
            ocr_lines[p] = [row for row in ocr_lines[p] if row is not line]
            boxes[p].append(
                fitz.Rect(
                    line["x"] - 1.5,
                    line["y"] - 1.5,
                    line["right"] + 1.5,
                    line["bottom"] + 1.5,
                )
            )
    return boxes


def image_folio_boxes(page, p, observed, rows):
    boxes = list(observed.get(p, []))
    width, height = page.rect.width, page.rect.height
    for top in (True, False):
        if any((box.y0 < height / 2) == top for box in boxes):
            continue
        nearby = [
            (n, box)
            for n in range(p - 16, p + 17, 2)
            if n != p
            for box in observed.get(n, [])
            if (box.y0 < height / 2) == top
        ]
        if len(nearby) < 4 or not min(n for n, _ in nearby) < p < max(
            n for n, _ in nearby
        ):
            continue
        x = median((box.x0 + box.x1) / 2 for _, box in nearby)
        y = median((box.y0 + box.y1) / 2 for _, box in nearby)
        aligned = [
            box
            for _, box in nearby
            if abs((box.x0 + box.x1) / 2 - x) <= width * 0.025
            and abs((box.y0 + box.y1) / 2 - y) <= height * 0.018
        ]
        if len(aligned) < 4:
            continue
        bounds = (
            fitz.Rect(
                x - width * 0.05,
                y - height * 0.0175,
                x + width * 0.05,
                y + height * 0.0175,
            )
            & page.rect
        )
        if any(
            bounds.intersects(fitz.Rect(r["x"], r["y"], r["right"], r["bottom"]))
            for r in rows
        ):
            continue
        # Only mask a compact ink patch surrounded by blank pixels in the learned margin.
        pix = page.get_pixmap(
            matrix=fitz.Matrix(2, 2), clip=bounds, colorspace=fitz.csGRAY, alpha=False
        )
        ink = [
            (i % pix.width, i // pix.width)
            for i, shade in enumerate(pix.samples)
            if shade < 150
        ]
        if not ink:
            continue
        left, right = min(i for i, _ in ink), max(i for i, _ in ink)
        top_px, bottom = min(j for _, j in ink), max(j for _, j in ink)
        if (
            left >= 4
            and top_px >= 4
            and right <= pix.width - 5
            and bottom <= pix.height - 5
            and 3 <= right - left <= width * 0.13
            and 5 <= bottom - top_px <= height * 0.04
        ):
            boxes.append(
                fitz.Rect(
                    (pix.x + left - 2) / 2,
                    (pix.y + top_px - 2) / 2,
                    (pix.x + right + 3) / 2,
                    (pix.y + bottom + 3) / 2,
                )
            )
    return boxes


def recurring_folios(doc, pages, cfg):
    runs = defaultdict(list)
    for p in checked(sorted(pages)):
        page = doc[p - 1]
        lines = sorted(page_lines(page, cfg), key=lambda l: l["y"])
        if len(lines) < 3:
            continue
        for edge, line, neighbor in (
            ("top", lines[0], lines[1]),
            ("bottom", lines[-1], lines[-2]),
        ):
            number = re.fullmatch(r"[0-9](?:\s*[0-9]){0,3}", line["text"])
            height = page.rect.height
            at_edge = (
                line["y"] < height * 0.17
                if edge == "top"
                else line["y"] > height * 0.67
            )
            if (
                not number
                or not at_edge
                or abs(line["y"] - neighbor["y"]) < line["size"]
            ):
                continue
            offset = p - int(normalize(number.group()))
            runs[edge, offset].append((p, (line["x"], line["y"], line["text"])))
    result = defaultdict(set)
    for run in runs.values():
        if len(run) >= 3:
            for p, key in run:
                result[p].add(key)
    return result


def running_margins(doc, pages, cfg):
    candidates = defaultdict(lambda: defaultdict(list))
    for p in checked(sorted(pages)):
        page = doc[p - 1]
        height = page.rect.height
        lines = sorted(page_lines(page, cfg), key=lambda line: line["y"])
        for edge, ordered in (("top", lines), ("bottom", lines[::-1])):
            if len(ordered) < 2:
                continue
            outer = ordered[0]
            size = outer["size"]
            row = [line for line in ordered if abs(line["y"] - outer["y"]) < size * 0.6]
            if len(row) == len(ordered):
                continue
            inner = ordered[len(row)]
            gap = (
                inner["y"] - max(line["bottom"] for line in row)
                if edge == "top"
                else min(line["y"] for line in row) - inner["bottom"]
            )
            if (gap < max(7, size * 0.8) and not (
                edge == "top" and outer["y"] < height * 0.085
                or edge == "bottom" and outer["y"] > height * 0.94
            )) or (
                outer["y"] > height * 0.15
                if edge == "top"
                else outer["y"] < height * 0.81
            ):
                continue
            # Include separate OCR folios that were already filtered out of the text.
            hidden_folios = [
                line
                for line in cfg.get("_ocr_lines", {}).get(p, ())
                if abs(line["y"] - outer["y"]) < size * 0.6
                and (line["y"] < height * 0.08 or line["y"] > height * 0.88)
                and re.fullmatch(r"\d+", line["text"])
            ]
            for line in row:
                text = unicodedata.normalize("NFKC", line["text"]).strip()
                label = re.sub(
                    r"^\d{1,4}(?:[\s|·:：–—-]+|(?=[\u3400-\u9fff]))"
                    r"|(?:[\s|·:：–—-]+|(?<=[\u3400-\u9fff]))\d{1,4}$",
                    "",
                    text,
                )
                if label.casefold() in {"chapter", "part", "section", "volume", "book"}:
                    label = text
                label = re.sub(r"^[ivxlcdm]+\s+|\s+[ivxlcdm]+$", "", label, flags=re.I)
                label = normalize(label).casefold()
                if 2 <= len(label) <= 100 and any(char.isalpha() for char in label):
                    candidates[edge, label][p].append(
                        (line, line["y"] / height, row + hidden_folios)
                    )

    removed = defaultdict(dict)
    for matches in candidates.values():
        for p, candidates_on_page in matches.items():
            for line, y, row in candidates_on_page:
                neighbors = sum(
                    any(
                        abs(y - py) <= 0.012
                        and abs(line["size"] - peer["size"])
                        <= max(1.5, line["size"] * 0.16)
                        for peer, py, _ in matches.get(other, ())
                    )
                    for other in range(p - 8, p + 9)
                    if other != p
                )
                if neighbors < 2:
                    continue
                for item in row:
                    if item is line or re.fullmatch(r"[\s\d|·:：–—-]+", item["text"]):
                        key = (item["x"], item["y"], item["text"])
                        removed[p][key] = fitz.Rect(
                            item["x"] - 1.5,
                            item["y"] - 1.5,
                            item["right"] + 1.5,
                            item["bottom"] + 1.5,
                        )
    return removed


def inspect_pdf(src, cfg, sample_pages=None):
    with fitz.open(src) as doc:
        samples = []
        for p in sample_pages or range(1, min(len(doc), 12) + 1):
            if not 1 <= p <= len(doc):
                raise ValueError(f"Sample page {p} is out of range")
            page = doc[p - 1]
            lines = page_lines(page, cfg)
            samples.append(
                {
                    "page": p,
                    "width": page.rect.width,
                    "height": page.rect.height,
                    "characters": sum(len(l["text"]) for l in lines),
                    "lines": lines[:35],
                    "images": len(page.get_images()),
                    "ocr_candidate": cfg.get("ocr", "auto") == "auto"
                    and ocr_candidate(page),
                    "column_gutter": column_gutter(
                        lines, page.rect, cfg.get("columns", "auto")
                    ),
                }
            )
        return {
            "source": str(src),
            "pages": len(doc),
            "metadata": doc.metadata,
            "bookmarks": [
                {"level": l, "title": t, "page": p} for l, t, p in doc.get_toc()
            ],
            "samples": samples,
        }


def heading_key(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def heading_match(lines, title, opening_only=False):
    needle = heading_key(title)
    if not needle:
        return None
    for i in range(min(len(lines), 4) if opening_only else len(lines)):
        for end in range(i + 1, min(len(lines), i + 5) + 1):
            if heading_key("".join(line["text"] for line in lines[i:end])) == needle:
                return i, end
    return None


def repair_bookmark(doc, cfg, heading, pages, next_bookmark):
    origin = heading["page"]
    label_match = DIVIDER_LABEL.fullmatch(heading["title"])
    label, subtitle = label_match.groups() if label_match else (None, None)
    divider_pages = []
    for page in range(origin, min(origin + 3, next_bookmark, len(doc) + 1)):
        if page not in pages:
            break
        lines = page_lines(doc[page - 1], cfg)
        if heading_match(lines, heading["title"], opening_only=True):
            return page, heading["title"], divider_pages
        if not lines:
            continue
        if label and len(lines) == 1 and normalize(lines[0]["text"]) == label:
            divider_pages.append(page)
            continue
        if divider_pages and heading_match(lines, subtitle, opening_only=True):
            return page, subtitle, divider_pages
        # Stop at real text; do not move a bookmark past prose or an unrelated heading.
        break
    return origin, heading["title"], []


def printed_contents_headings(doc, cfg, pages):
    """Use a printed contents only when its titles corroborate a page offset.

    Page numbers alone are insufficient: require several exact body-title
    matches, then match each entry near the corroborated location. Ambiguous
    or unrecognised entries stay out rather than inventing navigation targets.
    """
    entries, toc_pages = [], set()
    part_pattern = re.compile(r"^(第[一二三四五六七八九十百\d]+(?:部分|篇|部|卷))[I|Ⅰ]?$", re.I)
    entry_pattern = re.compile(r"^(.+?)\s*(?:[/／]|[.．…·]{2,}|\s+)\s*(\d{1,4})\s*$")
    in_part = False
    for p in range(1, min(len(doc), 60) + 1):
        rows = page_lines(doc[p - 1], cfg)
        # Older English contents often wrap a numbered title before its folio.
        merged = []
        index = 0
        while index < len(rows):
            row = dict(rows[index])
            if (re.match(r"^\d{1,2}\.\s+", row["text"])
                    and not entry_pattern.fullmatch(row["text"].strip())
                    and index + 1 < len(rows)
                    and not re.match(r"^\d+[.]", rows[index + 1]["text"])
                    and rows[index + 1]["y"] - row["bottom"] < row["size"] * 1.5
                    and entry_pattern.fullmatch(rows[index + 1]["text"].strip())):
                row["text"] += " " + rows[index + 1]["text"]
                index += 1
            merged.append(row)
            index += 1
        rows = merged
        found = [entry_pattern.fullmatch(row["text"].strip()) for row in rows]
        contents_label = any(normalize(row["text"]).casefold() in {
            "contents", "tableofcontents", "目录", "目錄"} for row in rows[:6])
        explicit_leaders = sum(bool(re.search(r"(?:[/／]|[.．…·]{2,})\s*\d+\s*$", row["text"])) for row in rows)
        if not contents_label and p - 1 not in toc_pages and explicit_leaders < 4:
            continue
        numbered = sum(bool(m and re.match(r"^\d{1,2}(?:\.\d+)*\s*\D", m[1])) for m in found)
        if sum(m is not None for m in found) < 4 or numbered < 3:
            continue
        toc_pages.add(p)
        part = None
        for row, match in zip(rows, found):
            label = part_pattern.fullmatch(normalize(row["text"]))
            if label:
                part = label[1]
                continue
            if not match:
                continue
            title, printed = match[1].strip(), int(match[2])
            if part:
                title = part + " " + title
                level, in_part, part = 1, True, None
            elif re.match(r"^\d{1,2}\.\d+", title):
                level = 3 if in_part else 2
            elif re.match(r"^\d{1,2}\s*[^\d.]", title):
                level = 2 if in_part else 1
            else:
                level, in_part = 1, False
            entries.append(dict(title=title, printed=printed, level=level))
    if len(entries) < 6 or len({e["printed"] for e in entries}) < 4:
        return []
    if any(a["printed"] > b["printed"] for a, b in zip(entries, entries[1:])):
        return []
    matches, offsets = [], Counter()
    title_index = defaultdict(list)
    for p in range(1, len(doc) + 1):
        if p in toc_pages:
            continue
        index_cfg = cfg
        if p in cfg.get("_layout_image_pages", ()):
            index_cfg = dict(cfg, _ocr_lines={n: v for n, v in cfg.get("_ocr_lines", {}).items() if n != p})
        rows = page_lines(doc[p - 1], index_cfg)
        for first, row in enumerate(rows):
            if row["y"] < doc[p - 1].rect.height * 0.08:
                continue
            for last in range(first + 1, min(len(rows), first + 4) + 1):
                actual = "".join(r["text"] for r in rows[first:last])
                key = heading_key(actual)
                if len(key) <= 100:
                    title_index[key].append((p, actual))
    for entry in entries:
        title = entry["title"]
        alternate = re.sub(r"^第[一二三四五六七八九十百\d]+(?:部分|篇|部|卷)\s*|^\d+(?:\.\d+)*\s*", "", title)
        hits = list(dict.fromkeys(hit for candidate in (title, alternate)
                                  for hit in title_index.get(heading_key(candidate), [])))
        for p in {p for p, _ in hits}:
            offsets[p - entry["printed"]] += 1
        matches.append(hits)
    if not offsets:
        return []
    offset, support = offsets.most_common(1)[0]
    if support < max(3, math.ceil(len(entries) * 0.4)):
        return []
    headings = []
    for entry, hits in zip(entries, matches):
        expected = entry["printed"] + offset
        nearby = [(p, text) for p, text in hits if abs(p - expected) <= 3]
        if not nearby:
            continue
        p, actual = min(nearby, key=lambda hit: abs(hit[0] - expected))
        title = re.sub(r"^(\d+(?:\.\d+)*)(?=[^\d.\s])", r"\1 ", entry["title"])
        headings.append(dict(title=title, level=entry["level"], page=p, match=actual))
    if len(headings) < max(3, math.ceil(len(entries) * 0.7)):
        return []
    return [h for h in headings if h["page"] in pages]


def reconcile_bookmarks(doc, cfg, pages, headings, repairs, warnings):
    """Use unique printed headings, never a fuzzy substring of body text."""
    if not headings:
        return
    targets = defaultdict(list)
    for h in headings:
        rows = page_lines(doc[h["page"]-1], cfg)
        title = h["title"]
        if len(title) > 64 and rows:
            first = rows[0]["text"].strip()
            if (2 <= len(first) <= 40 and not first.isnumeric() and title.startswith(first + " ")
                    and len(rows) > 1 and len(heading_key(rows[1]["text"])) >= 5
                    and heading_key(title[len(first):]).startswith(heading_key(rows[1]["text"]))):
                h["title"] = first
                warnings.append(f"Shortened a bookmark containing body text on page {h['page']}.")
        found = heading_match(rows, h.get("match", h["title"]))
        if not found and re.match(r"^附[录錄]", title):
            rows = list(pdf_lines(doc[h["page"]-1]))
            found = heading_match(rows, title)
        if found:
            last = rows[found[1]-1]
            suffix = last.get("superscript")
            if suffix and title.endswith(suffix) and re.match(r"^附[录錄]", title):
                h.update(title=title[:-len(suffix)].rstrip(), match=title)
            continue
        key = heading_key(h["title"])
        if 4 <= len(key) <= 100:
            targets[key].append(h)
    if targets:
        hits = defaultdict(set)
        for n in sorted(pages):
            rows = page_lines(doc[n-1], cfg)
            if not rows or FRONT.match(rows[0]["text"]):
                continue
            body = median(row["size"] for row in rows)
            candidates = set()
            for i,row in enumerate(rows):
                if i >= 4 and row["size"] < 1.1 * body:
                    continue
                key = ""
                for part in rows[i:i+4]:
                    key += heading_key(part["text"])
                    if len(key) > 100:
                        break
                    if key in targets:
                        candidates.add(key)
            # An unlabelled contents listing can repeat many headings.
            if len(candidates) < 4:
                for key in candidates:
                    hits[key].add(n)
        for key, group in targets.items():
            if len(group) == 1 and len(hits[key]) == 1:
                h = group[0]
                destination = next(iter(hits[key]))
                repairs.append(dict(title=h["title"], from_page=h["page"], to_page=destination))
                h["page"] = destination
            elif len(hits[key]) > 1:
                warnings.append(f"Ambiguous printed heading for bookmark on page {group[0]['page']}; kept original target.")
    # Merge a title-only divider followed by the same heading over prose.
    for left,right in zip(headings, headings[1:]):
        n = left["page"]
        if (right["page"] != n+1 or heading_key(left["title"]) != heading_key(right["title"])
                or len(heading_key(left["title"])) < 4):
            continue
        rows = page_lines(doc[n-1], cfg)
        found = heading_match(rows, left["title"])
        if (found and found[1] == len(rows) and (not found[0] or
                found[0] == 1 and re.fullmatch(r"PART\s+\w+", rows[0]["text"], re.I))
                and heading_match(page_lines(doc[n], cfg), right["title"], True)):
            right["level"] = min(left["level"], right["level"])
            left["_duplicate"] = True
            cfg.setdefault("_duplicate_lines", {})[n] = found
            warnings.append(f"Merged repeated divider heading on pages {n} and {n+1}.")
    headings[:] = [h for h in headings if not h.get("_duplicate")]


def front_metadata(doc, stem):
    """Accept an English title prefix or author only with independent evidence."""
    front = [unicodedata.normalize("NFKC", p.get_text()) for p in (doc[i] for i in range(min(len(doc), 10)))]
    title, author = None, None
    for page in front:
        lines = [line.strip() for line in page.splitlines() if line.strip()]
        if len(lines) == 1 and 10 <= len(lines[0]) <= 120 and len(lines[0].split()) >= 3:
            if (sum(len(word) > 1 for word in lines[0].split()) >= 2
                    and heading_key(stem).startswith(heading_key(lines[0]))):
                title = lines[0]
        for line in lines:
            match = re.fullmatch(r"(?:Copyright +)?© +([A-Z][A-Za-z. '’-]+),? +(?:19|20)\d\d", line)
            if match and re.fullmatch(r"[A-Z][a-z]+(?: [A-Z](?:[a-z]+|\.)){1,3}", match[1]):
                if any(heading_key(match[1]) == heading_key(line)
                       for other in front if other != page for line in other.splitlines()):
                    author = match[1]
        if 1 <= len(lines) <= 8 and lines[-1].isupper() and " " in lines[-1]:
            for other in front:
                name = re.match(r"([A-Z][a-z]+(?: [A-Z][a-z]+){1,3}) is (?:an? |the )", other.strip())
                if name and heading_key(lines[-1]) == heading_key(name[1]):
                    author = name[1]
    if not title:
        # A catalog title followed by a subtitle can confirm a spaced half-title.
        for line in "\n".join(front).splitlines():
            short = line.partition(" : ")[0].strip()
            if (" : " in line and 10 <= len(short) <= 90 and heading_key(stem).startswith(heading_key(short))
                    and any(heading_key(short) == heading_key(other) for page in front for other in page.splitlines())):
                title = short.title()
                break
    return title, author


def spelled_chapters(doc, cfg, pages):
    units = "Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen".split()
    words = units[1:] + [ten + ("-" + units[i] if i else "")
                         for ten in "Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()
                         for i in range(10)]
    chapters = {heading_key("Chapter " + word): (n, "Chapter " + word)
                for n, word in enumerate(words, 1)}
    labels = {heading_key(t): t for t in ("Contents", "Prologue", "Introduction", "Epilogue",
              "Afterword", "Acknowledgments", "Acknowledgements", "Notes", "Selected Bibliography",
              "Bibliography", "Index", "Photographic Credits")}
    found, numbers, seen = [], [], set()
    part = False
    previous_number = 0
    saw_words = False
    gaps = []
    for n in sorted(pages):
        rows = page_lines(doc[n-1], cfg)
        if not rows:
            continue
        first = rows[0]["text"].strip()
        key = heading_key(first)
        level = 1
        numeric = re.fullmatch(r"chapter\s+(\d{1,4})(?:\s*[:.―–—-]\s*.+)?", first, re.I)
        named = re.fullmatch(r"(chapter\s+[A-Za-z -]+?)\s*[:.―–—]\s*.+", first, re.I)
        chapter_key = heading_key(named[1]) if named else key
        if chapter_key in chapters or numeric:
            # Endnotes sometimes repeat individual chapter headings.
            if key in seen and seen.intersection({"notes", "bibliography", "selectedbibliography", "index"}):
                continue
            number, title = (int(numeric[1]), first) if numeric else chapters[chapter_key]
            if named:
                title = first
            if number <= previous_number:
                return []
            if previous_number and number > previous_number + 1:
                gaps.append(n)
            previous_number = number
            saw_words |= numeric is None
            numbers.append(number)
            level = 2 if part else 1
            found.append(dict(page=n, level=level, title=title))
            seen.add(key)
            continue
        elif re.fullmatch(r"Part\s+(?:[IVXLCDM]+|\d+)", first, re.I) and len(rows) <= 5:
            part, title = True, first
            previous_number = 0
        elif key in labels and key not in seen:
            title = labels[key]
        else:
            continue
        if key not in seen:
            found.append(dict(page=n, level=level, title=title))
            seen.add(key)
    # Let the general detector handle purely numeric outlines.
    if not saw_words or len(numbers) < 2:
        return []
    cfg["_chapter_gaps"] = gaps
    return found


def find_headings(doc, cfg, pages, warnings):
    if cfg.get("azw3_text_compression", "palmdoc") not in {"palmdoc", "compact"}:
        raise ValueError("azw3_text_compression must be palmdoc or compact")
    language = cfg.get("ocr_language", "en-US").lower()
    english = language.split("-")[0] != "zh"
    divider_pages, repairs = set(), []
    if "chapters" in cfg:
        headings = [dict(c) for c in cfg["chapters"]]
    else:
        bookmarks = doc.get_toc()
        bookmark_pages = sorted({p for _, _, p in bookmarks})
        headings = [
            dict(level=l, title=t.strip(), page=p)
            for l, t, p in bookmarks
            if p in pages and (not FRONT.match(t.strip()) or
                (re.fullmatch(r"目\s*[录錄]", t.strip()) and
                 heading_match(page_lines(doc[p-1], cfg), t, True)))
        ]
        if not headings:
            if english and (inferred := spelled_chapters(doc, cfg, pages)):
                if cfg.get("_chapter_gaps"):
                    printed = printed_contents_headings(doc, cfg, pages)
                    if len(printed or []) > len(inferred):
                        cfg["_heading_source"] = "matched_printed_contents"
                        return printed, set(), []
                    warnings.append(f"Chapter numbering skips before PDF pages {cfg['_chapter_gaps']}. Check the contents.")
                cfg["_heading_source"] = "printed_chapter_numbers"
                return inferred, set(), []
            printed = printed_contents_headings(doc, cfg, pages)
            if printed:
                cfg["_heading_source"] = "matched_printed_contents"
                return printed, set(), []
        # Some PDFs put every bookmark at level 1, including decimal subsections.
        for h in headings:
            origin = h["page"]
            next_bookmark = next(
                (p for p in bookmark_pages if p > origin), len(doc) + 1
            )
            page, match, dividers = repair_bookmark(doc, cfg, h, pages, next_bookmark)
            if page != origin:
                h.update(page=page, match=match)
                divider_pages.update(dividers)
                repairs.append(
                    {"title": h["title"], "from_page": origin, "to_page": page}
                )
            if re.match(r"^\d+\.\d+", h["title"]):
                h["level"] = max(h["level"], 3)
        reconcile_bookmarks(doc, cfg, pages, headings, repairs, warnings)
        if not english and headings:
            first = min(h["page"] for h in headings)
            for n in sorted(p for p in pages if p < first):
                rows = page_lines(doc[n-1], cfg)
                if rows and re.fullmatch(r"(?:版[权權]信息|出版[说說]明|序|自序|前言|扉[页頁]|目[录錄])", normalize(rows[0]["text"])):
                    headings.append(dict(level=1, title=rows[0]["text"], page=n))
        if (
            not headings
            and not english
            and (cfg.get("_two_column_document") or cfg.get("_ocr_lines"))
        ):
            first = min(pages)
            headings.append(dict(level=1, title="正文", page=first))
            warnings.append(
                "No PDF bookmarks; verify the article headings or supply a chapters list."
                if cfg.get("_two_column_document")
                else "No PDF bookmarks; verify the OCR headings or supply a chapters list."
            )
        if not headings:
            warnings.append(
                "No usable bookmarks: headings inferred from printed chapter titles. Inspect and set chapters if needed."
            )
        for p in sorted(pages - divider_pages):
            if p in cfg.get("_duplicate_lines", {}):
                continue
            lines = page_lines(doc[p - 1], cfg)
            gutter = column_gutter(lines, doc[p - 1].rect, cfg.get("columns", "auto"))
            if (
                cfg.get("_two_column_document")
                and gutter is None
                and p > min(pages)
                and any(
                    normalize(line["text"]).lower() == "abstract" for line in lines[:12]
                )
                and not any(h["page"] == p and h.get("level", 1) == 1 for h in headings)
            ):
                headings.append(dict(level=1, title="English abstract", page=p))
            body_size = Counter(round(l["size"], 1) for l in lines).most_common(1)
            for i, line in enumerate(
                lines if cfg.get("_two_column_document") else lines[:12]
            ):
                text, level = line["text"], 1
                label = normalize(text).lower()
                if cfg.get("_two_column_document") and label in ARTICLE_HEADINGS:
                    if any(heading_key(b) == heading_key(text) for _, b, _ in bookmarks):
                        continue
                    if label == "abstract" and any(
                        h["page"] == p and h["title"] == "English abstract"
                        for h in headings
                    ):
                        level = 2
                    headings.append(dict(level=level, title=text, page=p))
                    continue
                if gutter is not None:
                    numbered = re.match(r"^\d{1,2}(?:\.\d+){0,2}\s{2,}\D", text)
                    if not numbered:
                        continue
                    level = 2 if "." in numbered.group(0).split()[0] else 1
                    if level == 1 and line["size"] < body_size[0][0] * 1.12:
                        continue
                    if i + 1 < len(lines):
                        tail = lines[i + 1]
                        if (
                            line["right"] - line["x"] >= doc[p - 1].rect.width * 0.31
                            and tail["right"] - tail["x"]
                            < (line["right"] - line["x"]) * 0.72
                            and tail["x"] > line["x"] + 5
                            and -2 <= tail["y"] - line["bottom"] < 7
                            and abs(tail["size"] - line["size"]) <= 1
                            and not re.match(r"^\d", tail["text"])
                        ):
                            text += tail["text"]
                else:
                    if not (
                        CHAPTER.match(text) or (english and ENGLISH_CHAPTER.match(text))
                    ):
                        continue
                    if re.fullmatch(
                        r"第[一二三四五六七八九十百\d]+章", text
                    ) and i + 1 < len(lines):
                        text += " " + lines[i + 1]["text"]
                if any(
                    h["page"] == p
                    and (
                        heading_key(h["title"]) in heading_key(text)
                        or heading_key(text) in heading_key(h["title"])
                    )
                    for h in headings
                ):
                    continue
                # Printed chapter headings should be prominent, not ordinary numbered prose.
                if gutter is None:
                    body = body_size[0][0] if body_size else 12
                    if (line["size"] < body * 1.3 or len(normalize(text)) > 40
                            or re.search(r"[，。；！？,;!?]", text)
                            or re.match(r"^第.+[章篇部](?:和|与|及|中|的|讨论|探讨|指出)", text)):
                        continue
                headings.append(dict(level=level, title=text, page=p))
    headings = [h for h in headings if h["page"] in pages]
    if not headings and pages and not cfg.get("chapters"):
        label = "Main text" if english else "正文"
        headings.append(dict(level=1, title=label, page=min(pages)))
    if not headings:
        raise ValueError(
            "No chapters found. Supply a chapters list in --config; run inspect first."
        )
    return sorted(headings, key=lambda h: h["page"]), divider_pages, repairs


def trim_cover_padding(image):
    """Trim only broad white bands immediately bordering full-bleed artwork."""
    gray = image.convert("L")
    bounds = gray.point(lambda v: 255 if v < 232 else 0).getbbox()
    if not bounds:
        return image
    w,h = image.size
    x,y,r,b = bounds
    if (w > h*.74 and .45*w <= r-x < .65*w and b-y > .8*h
            and min(x,w-r) > .14*w and abs(x-(w-r)) < .04*w):
        pad = min(x-4,w-r-4,round((w-.65*h)/2))
        if pad > 0:
            return image.crop((pad,0,w-pad,h))
    if r-x < .65*w or b-y < .65*h:
        return image
    edges = [(x,y,x+2,b), (x,y,r,y+2), (r-2,y,r,b), (x,b-2,r,b)]
    output = [0,0,w,h]
    for i, edge in enumerate(edges):
        if abs(bounds[i]-output[i]) < .035 * (w,h)[i%2]:
            continue
        band = gray.crop(edge)
        if sum(band.histogram()[:232]) > .55 * band.width * band.height:
            output[i] = bounds[i] + (-2 if i < 2 else 2)
    return image.crop(output)


def original_cover(page):
    """Only extract a simple, unmasked, upright image with no other page art."""
    if page.rotation or page.get_drawings() or page.first_annot:
        return None
    images = page.get_image_info(xrefs=True)
    if len(images) != 1 or not images[0]["xref"]:
        return None
    info = images[0]
    a,b,c,d,_,_ = info["transform"]
    if (a <= 0 or d <= 0 or b or c or info.get("has-mask")
            or info["width"] * info["height"] > 30000000):
        return None
    try:
        raw = page.parent.extract_image(info["xref"])
        if not raw or raw.get("smask"):
            return None
        with Image.open(io.BytesIO(raw["image"])) as image:
            if image.mode in {"RGB","L"}:
                return image.convert("RGB")
    except (ValueError, OSError, RuntimeError):
        return None


def compress_image(image):
    return image["ext"], optimize_image(image["image"])


def convert_to_azw3(src, dest, cfg=None, force=False):
    from sota_folio.convert.azw3.writer import convert_epub

    if src == dest or dest.suffix.lower() != ".azw3":
        raise ValueError("Output must be a different file with .azw3 extension")
    if src.suffix.lower() not in (".pdf", ".epub"):
        raise ValueError("AZW3 input must be a PDF or EPUB")

    text_compression = (cfg or {}).get("azw3_text_compression", "palmdoc")
    if text_compression not in {"palmdoc", "compact"}:
        raise ValueError("AZW3 text compression must be palmdoc or compact.")
    cleanup_warnings = []
    with staged_book(dest, force, cleanup_warnings) as output:
        if src.suffix.lower() == ".pdf":
            # Keep the EPUB on disk for large scans and read it through the
            # same open handle. Windows removes it when that handle closes.
            with tempfile.TemporaryFile() as epub:
                report = write_pdf_epub(src, epub, cfg or {})
                convert_epub(epub, output, fallback_title=src.stem, optimize_images=False, text_compression=text_compression)
        else:
            report = {"source": str(src)}
            convert_epub(src, output, text_compression=text_compression)

    if cleanup_warnings:
        report.setdefault("warnings", []).extend(cleanup_warnings)
    report["output"] = str(dest)
    report["output_bytes"] = dest.stat().st_size
    return report


def convert(src, dest, cfg, force=False):
    if src.suffix.lower() in {".mobi", ".azw3", ".azw", ".prc"}:
        from sota_folio.convert.mobi.reader import convert_mobi
        return convert_mobi(src, dest, force=force, text_compression=cfg.get("azw3_text_compression", "palmdoc"), remove_watermark=cfg.get("remove_watermark", True))
    if dest.suffix.lower() == ".azw3":
        return convert_to_azw3(src, dest, cfg, force)
    if src == dest or dest.suffix.lower() != ".epub":
        raise ValueError("Output must be a different file with .epub extension")
    cleanup_warnings = []
    with staged_book(dest, force, cleanup_warnings) as output:
        report = write_pdf_epub(src, output, cfg)
    report["output"] = str(dest)
    report["output_bytes"] = dest.stat().st_size
    report["warnings"].extend(cleanup_warnings)
    return report


def validate_pdf_page_range(page_count, start_page=None, end_page=None):
    """Return inclusive, one-based physical PDF page bounds."""
    def parse(value, default, label):
        if value is None or isinstance(value, str) and not value.strip():
            return default
        if isinstance(value, bool) or not re.fullmatch(r"[0-9]+", str(value).strip()):
            raise ValueError(f"{label} must be a whole page number.")
        return int(str(value).strip())
    start = parse(start_page, 1, "Start page")
    end = parse(end_page, page_count, "End page")
    if not 1 <= start <= page_count or not 1 <= end <= page_count:
        raise ValueError(f"Page numbers must be between 1 and {page_count}.")
    if start > end:
        raise ValueError("Start page must not be greater than End page.")
    return start, end


def write_pdf_epub(src, output, cfg):
    from .preprocess import prepared_pdf
    with prepared_pdf(src, cfg) as (working, info):
        report = _write_pdf_epub(src, working, output, cfg)
    report["pdf_cleanup"] = info
    if info["status"] == "original":
        report["warnings"].append("PDF cleanup skipped. Used the original. " + info["reason"])
    elif info["retained_pages"]:
        report["warnings"].append(f"Kept original pages after PDF cleanup checks: {info['retained_pages']}")
    return report


def _write_pdf_epub(src, working, output, cfg):
    cfg = dict(cfg)
    if "ocr_language" not in cfg:
        cfg["ocr_language"] = detect_book_language(working, cfg.get("ocr_engine", "auto"), cfg.get("clean_ocr_background", True))
    ocr_language = cfg["ocr_language"]
    english = ocr_language.lower().split("-")[0] != "zh"
    traditional = ocr_language.lower() == "zh-tw"
    language = html.escape(ocr_language) if english or traditional else "zh-CN"
    contents = "Contents" if english else "目錄" if traditional else "目录"
    cover_title = "Cover" if english else "封面"
    front_matter = (
        "Front matter" if english else "前置內容" if traditional else "前置内容"
    )
    warnings, sections, assets, nav = [], [], {}, []
    pending, previous, current = "", None, None
    paragraph_count = character_count = wingdings_markers = font_codes = 0
    pending_blocks = []
    index_pages = set()
    pending_pages = set()
    source_page_records = {}
    bibliography = False

    def flush():
        nonlocal pending, paragraph_count
        if pending.strip() and current is not None:
            page_attr = ' '.join(map(str, sorted(pending_pages)))
            style = ' class="noindent reference"' if pending_pages & index_pages else ''
            current["body"].append(f'<p{style} data-source-pages="{page_attr}">' + html.escape(pending.strip()) + "</p>")
            paragraph_count += 1
        pending = ""
        pending_pages.clear()
        if pending_blocks and current is not None:
            current["body"].extend(pending_blocks)
            pending_blocks.clear()

    def heading(h):
        nonlocal current, previous, bibliography
        flush()
        bibliography = normalize(h["title"]).lower() in BIBLIOGRAPHY
        if current is None or h.get("level", 1) <= cfg.get("split_level", 1):
            current = {
                "name": f"s{len(sections):03}.xhtml",
                "title": h["title"],
                "body": [],
            }
            sections.append(current)
        anchor = f"h{len(nav)}"
        tag = "h1" if not current["body"] else "h2"
        current["body"].append(
            f'<{tag} id="{anchor}" data-source-pages="{h.get("page", p)}">{html.escape(h["title"])}</{tag}>'
        )
        nav.append(
            dict(
                title=h["title"],
                level=h.get("level", 1),
                href=current["name"] + "#" + anchor,
            )
        )
        previous = None

    with fitz.open(working) as doc:
        if doc.needs_pass:
            raise ValueError("Password-protected PDF: provide a locally unlocked copy")
        start_page, end_page = validate_pdf_page_range(
            len(doc), cfg.get("start_page"), cfg.get("end_page")
        )
        pages = set(range(start_page, end_page + 1)) - set(cfg.get("skip_pages", []))
        if not pages:
            raise ValueError("The selected page range contains no pages.")
        cfg = dict(cfg)
        ocr_start_page = cfg.get("ocr_start_page", start_page)
        if not int_in_range(ocr_start_page, len(doc)):
            raise ValueError("OCR start page must be within the physical PDF page range.")
        blank_scan_pages = []
        if cfg.get("skip_blank_pages", True):
            blank_scan_pages = [p for p in sorted(pages)
                if ocr_candidate(doc[p - 1]) and confident_blank_scan(doc[p - 1])]
            pages -= set(blank_scan_pages)
        if not pages:
            raise ValueError("The selected range contains only confidently blank scanned pages.")
        # A single image cover followed by digital text already has a dedicated
        # spine item. Avoid generating a second page of spurious OCR.
        cover_only = False
        if (start_page == 1 and 1 in pages and len(pages) > 1 and cfg.get("ocr", "auto") == "auto"
                and not cfg.get("keep_full_page_scans") and "chapters" not in cfg
                and not any(not margin_download(row, doc[0], cfg) for row in pdf_lines(doc[0]))
                and len(doc[0].get_image_info()) == 1
                and scan_background(doc[0], doc[0].get_image_info()[0])
                and (any(re.fullmatch(r"封面|cover(?: page)?", t.strip(), re.I) is None
                         for l,t,n in doc.get_toc() if n > 1)
                     or any(re.search(r"(?im)^contents\s*$", doc[n-1].get_text()) for n in sorted(pages)[1:16]))
                and not any(n == 1 and not FRONT.match(t.strip()) for l,t,n in doc.get_toc())
                and sum(len(doc[n-1].get_text().strip()) > 80 for n in sorted(pages)[1:8]) >= 2):
            pages.remove(1)
            cover_only = True
        plates = set()
        if cfg.get("images", "retain") == "retain" and cfg.get("ocr") != "force":
            explicit = {r["page"] for r in cfg.get("figure_regions", [])}
            plates = {p for p in checked(pages - explicit) if landscape_plate(doc[p - 1])}
        # Text extraction uses unrotated coordinates, while page margins use
        # the displayed dimensions. Normalize rotated prose in memory only.
        for number in checked(pages - plates - {r["page"] for r in cfg.get("figure_regions", [])}):
            page = doc[number - 1]
            if page.rotation in (90, 270) and page.get_text().strip():
                page.remove_rotation()
        layout_image_pages = {p for p in pages - plates if layout_sensitive_scan(doc[p - 1])}
        # A data-heavy page can still have useful prose outside its table.
        # Keep the embedded lines long enough to attempt a bounded crop.
        layout_text_candidates = {
            p for p in layout_image_pages
            if sum(prose_line(row, doc[p - 1].rect.width) for row in pdf_lines(doc[p - 1])) >= 2
        }
        layout_rotations = {p: scan_table_rotation(doc[p - 1]) for p in layout_image_pages}
        for p in sorted(layout_image_pages):
            if (not layout_rotations[p] and layout_rotations.get(p - 1) == 90
                    and not any(re.match(r"^Table\s+[A-Z0-9]\b", row["text"], re.I)
                                for row in pdf_lines(doc[p - 1]))):
                layout_rotations[p] = 90
        cfg["_layout_image_pages"] = layout_image_pages
        scan_pages = []
        if cfg.get("ocr", "auto") != "off":
            scan_pages = [p for p in sorted(pages) if p >= ocr_start_page and p not in layout_image_pages and p not in plates and (
                ocr_candidate(doc[p - 1]) or cfg.get("ocr") == "force" and any(
                    scan_background(doc[p - 1], image) for image in doc[p - 1].get_image_info()))]
        ocr_stats = {}
        ocr_options = dict(clean_background=cfg.get("clean_ocr_background", True),
                           engine=cfg.get("ocr_engine", "auto"), stats=ocr_stats)
        try:
            ocr_lines = local_ocr(doc, scan_pages, ocr_language, **ocr_options)
        except OcrLanguageUnavailable:
            if not traditional:
                raise
            ocr_lines = local_ocr(doc, scan_pages, "zh-Hans-CN", **ocr_options)
            warnings.append(
                "Traditional Chinese Windows OCR is unavailable. Used the installed Chinese recognizer offline. Review Traditional character recognition."
            )
        if ocr_stats.get("paddle_unavailable"):
            warnings.append("PaddleOCR unavailable. Used Windows OCR for remaining scanned pages.")
        if ocr_stats.get("uncertain", 0) > ocr_stats.get("retried", 0):
            warnings.append("Medium could not retry some regions. Kept Small readings for review.")
        if ocr_stats.get("windows_unavailable"):
            warnings.append("Windows OCR unavailable. Kept recognized pages and retained unrecognized scans as images where possible.")
        ocr_folios = ocr_folio_boxes(doc, sorted(pages), ocr_lines)
        scan_page_set = set(scan_pages)
        cleaned_images = set()
        cfg["_ocr_lines"] = {p: ocr_lines.get(p, []) for p in scan_pages}
        cfg["_ocr_lines"].update({
            p: [] for p in pages
            if p < ocr_start_page or p in layout_image_pages - layout_text_candidates
        })
        ocr_artwork_pages = set()
        keep_full_page_scans = cfg.get("keep_full_page_scans", False)
        mode = cfg.get("columns", "auto")
        retain_images = cfg.get("images", "retain") == "retain"
        if mode != "single":
            cfg["_two_column_document"] = any(
                column_gutter(page_lines(doc[p - 1], cfg), doc[p - 1].rect, mode)
                is not None
                for p in sorted(pages)
            )
        cfg["_folio_keys"] = recurring_folios(doc, pages, cfg)
        running = running_margins(doc, pages, cfg)
        cfg["_running_keys"] = {p: set(items) for p, items in running.items()}
        headings, divider_pages, bookmark_repairs = find_headings(
            doc, cfg, pages, warnings
        )
        # Words seen in the book decide whether a line-end hyphen is a break
        # inside one word or part of a compound such as "twenty-five".
        vocabulary = book_vocabulary(
            line["text"] for p in sorted(pages) for line in page_lines(doc[p - 1], cfg)
        ) if english else None
        headings_by_page = defaultdict(list)
        for h in headings:
            headings_by_page[h["page"]].append(h)
        if mode == "auto":
            for i, h in enumerate(headings):
                if heading_key(h["title"]) in {"index", "subjectindex", "nameindex"}:
                    end = next((a["page"] for a in headings[i+1:] if a["level"] <= h["level"]), len(doc)+1)
                    index_pages.update(range(h["page"], end))
        cfg["_index_pages"] = index_pages
        def keep_sparse_scan(p, lines):
            page = doc[p - 1]
            return retain_images and not usable_scan_text(page, lines) and any(
                scan_background(page, image) for image in page.get_image_info()
            )

        pages -= {
            p for p in divider_pages if not keep_sparse_scan(p, page_lines(doc[p - 1], cfg))
        }
        if "start_page" not in cfg and not cover_only:
            first_heading = headings[0]["page"]
            found_front_matter = False
            for p in sorted(p for p in pages if p < first_heading):
                opening = page_lines(doc[p - 1], cfg)
                if keep_sparse_scan(p, opening):
                    continue
                if opening and FRONT.match(opening[0]["text"]) and len(opening) == 1:
                    pages.remove(p)
                    continue
                if found_front_matter:
                    continue
                if opening and (
                    re.match(
                        r"^(?:序言|前言|自序|引言|(?:preface|foreword|introduction)\b)",
                        opening[0]["text"],
                        re.IGNORECASE,
                    )
                    or sum(char.isalnum() for row in opening for char in row["text"])
                    >= 25
                ):
                    found_front_matter = True
                else:
                    pages.remove(p)
        unreadable_scans = sorted((pages & set(scan_pages)) - ocr_lines.keys())
        if unreadable_scans:
            warnings.append(
                f"Local OCR found insufficient text on PDF pages: {unreadable_scans}"
            )
        repeated_images = Counter(im[0] for p in doc for im in p.get_images())
        image_infos = {}
        prepared_lines = {}
        prepared_scan_crops = {}
        prepared_illustrations = {}
        cropped_illustration_pages = Counter()
        discarded_crops = defaultdict(set)
        if retain_images and not keep_full_page_scans:
            candidates = []
            explicit_pages = {region["page"] for region in cfg.get("figure_regions", [])}
            for p in checked(sorted(pages - plates)):
                page = doc[p - 1]
                images = page.get_image_info(xrefs=True)
                image_infos[p] = images
                if not any(scan_background(page, image) for image in images):
                    continue
                lines = page_lines(page, cfg)
                prepared_lines[p] = lines
                if not usable_scan_text(page, lines) and sum(
                    prose_line(line, page.rect.width) for line in lines
                ) < 2:
                    continue
                retained = []
                artwork = scanned_artwork(page, ocr_lines.get(p))
                for box in artwork:
                    kind = scan_margin_artifact(page.rect, box, lines, artwork)
                    if kind:
                        discarded_crops[kind].add(p)
                    else:
                        retained.append(box)
                illustrations = scan_illustrations(
                    page, lines, retained, column_gutter(lines, page.rect, mode)
                )
                # An uncertain numbered crop must not replace the complete original.
                if p not in explicit_pages and any(
                    caption_kind(line["text"])
                    and not any(line_rect(line) in item.rect for item in illustrations)
                    for line in lines
                ):
                    continue
                retained = [
                    box for box in retained if not any(
                        (box & item.rect).get_area() >= box.get_area() * .8
                        for item in illustrations
                    )
                ]
                # Extensive or fragmented unexplained ink calls for the original scan.
                if len(retained) > 40 or any(scan_sized_region(page, box) for box in retained):
                    continue
                if p in layout_image_pages and not illustrations:
                    continue
                if illustrations:
                    prepared_illustrations[p] = illustrations
                prepared_scan_crops[p] = retained
                for box in retained:
                    nearby = nearby_crop_text(page.rect, box, lines)
                    if nearby:
                        candidates.append((p, box, nearby))
            duplicates = (
                duplicate_scan_crops(doc, candidates, ocr_language, cfg.get("ocr_engine", "auto"))
                if cfg.get("ocr", "auto") != "off"
                else set()
            )
            for p, boxes in prepared_scan_crops.items():
                prepared_scan_crops[p] = [box for box in boxes if (p, tuple(box)) not in duplicates]
            discarded_crops["duplicate_text"].update(p for p, _ in duplicates)
        layout_image_pages.difference_update(prepared_illustrations)
        empty_pages, image_only_pages = [], []
        two_column_pages, artwork_pages, text_table_pages = [], [], []
        skipped_scan_pages, skipped_embedded_text_scan_pages = set(), []
        omitted_note_icons = 0
        for p in checked(sorted(pages)):
            page = doc[p - 1]
            lines = prepared_lines.pop(p) if p in prepared_lines else page_lines(page, cfg)
            if p in layout_image_pages or p in plates:
                lines = []
            font_codes += sum(line.get("pdf_font_codes_repaired", 0) for line in lines)
            source_lines = [
                dict({key: row[key] for key in ('x', 'y', 'right', 'bottom') if key in row},
                     text=clean_xml_text(row['text']))
                for row in lines
            ]
            source_page_records[str(p)] = dict(
                text='\n'.join(row['text'] for row in source_lines), lines=source_lines
            )
            gutter = column_gutter(lines, page.rect, mode)
            if p in index_pages and sum(bool(re.search(r"\d", l["text"])) for l in lines) >= 5:
                gutter = index_gutter(lines, page.rect.width) or gutter
                lines = index_entries(lines, gutter)
            if gutter is not None:
                two_column_pages.append(p)
            regions = [
                (rect, cells)
                for rect, cells in page_artwork(page, cfg, lines)
                if retain_images or cells is not None
            ]
            images = image_infos.pop(p) if p in image_infos else (
                page.get_image_info(xrefs=True) if retain_images and p not in plates else []
            )
            drop_scan = p in prepared_scan_crops
            scan_crops = []
            if drop_scan:
                scan_crops = [
                    box for box in prepared_scan_crops.pop(p)
                    if not any((box & rect).get_area() >= box.get_area() * 0.8 for rect, _ in regions)
                ]
                if p not in ocr_lines:
                    skipped_embedded_text_scan_pages.append(p)
                lines = [line for line in lines if readable_scan_line(line["text"])]
            scan_typography = any(scan_background(page, image) for image in (images or page.get_image_info()))
            events = [(l.get("order_y", l["y"]), "line", l, l["x"], l["right"]) for l in lines]
            consumed = set()

            image_folios = None

            def add_artwork(rect, asset, image=None, cells=None, scanned_caption=None):
                nonlocal image_folios
                if image_folios is None:
                    image_folios = (
                        image_folio_boxes(page, p, ocr_folios, ocr_lines.get(p, []))
                        if p in scan_page_set
                        else []
                    )
                masks = [
                    rect & box
                    for box in (*image_folios, *running.get(p, {}).values())
                    if rect.intersects(box)
                ]
                if masks and cells is None:
                    asset = ("folio", p, asset)
                    image = None
                if cells is None and asset not in assets:
                    if image is None:
                        matrix = fitz.Matrix(2.5, 2.5)
                        # Extraction coordinates precede page rotation. Rendering
                        # clips and masks must be transformed into display space.
                        clip = (rect * page.rotation_matrix) & page.rect
                        if clip.is_empty:
                            warnings.append(f"Skipped artwork outside visible PDF page {p}.")
                            return
                        pix = page.get_pixmap(matrix=matrix, clip=clip, alpha=False)
                        for mask in masks:
                            pix.set_rect(
                                ((mask * page.rotation_matrix * matrix).irect & pix.irect), (255, 255, 255)
                            )
                        if any(rect.intersects(box) for box in image_folios):
                            cleaned_images.add(p)
                        payload = pix.tobytes("png")
                        if layout_rotations.get(p) == 90 and scan_sized_region(page, rect):
                            from io import BytesIO
                            with Image.open(BytesIO(payload)) as original:
                                rotated = original.transpose(Image.Transpose.ROTATE_270)
                                stream = BytesIO()
                                rotated.save(stream, 'PNG', dpi=original.info.get('dpi', (96, 96)))
                                payload = stream.getvalue()
                        image = {"ext": "png", "image": payload}
                    extension, data = compress_image(image)
                    assets[asset] = (f"img{len(assets):04}.{extension}", data)
                text = ""
                notes = []
                if scanned_caption is not None:
                    # Caption and credits are already visible in this complete scan crop.
                    kind, value = "structured-image", (asset, scanned_caption, "", notes)
                else:
                    nearby = [l for l in lines if id(l) not in consumed]
                    caption = artwork_caption(nearby, rect)
                    for line in caption:
                        text = join_text(text, line["text"], english, vocabulary)
                    consumed.update(id(l) for l in caption)
                    if caption or cells is not None:
                        context = fitz.Rect(rect)
                        for line in caption:
                            context |= line_rect(line)
                        side = column_side(rect.x0, rect.x1, gutter)
                        attached = source_notes(
                            [l for l in nearby if id(l) not in consumed], context,
                            left=gutter if side == 1 else None,
                            right=gutter if side == 0 else None,
                        )
                        consumed.update(id(l) for l in attached)
                        notes = [line["text"] for line in attached]
                    if cells is None:
                        kind, value = "image", (asset, text, text, notes)
                    else:
                        kind, value = "table", table_markup(cells, text)
                        if notes:
                            value += ''.join(f'<p class="note">{html.escape(note)}</p>' for note in notes)
                events.append((rect.y0, kind, value, rect.x0, rect.x1))

            if p in plates:
                add_artwork(page.rect * page.derotation_matrix, ("plate", p), plate_image(page, cfg))
                artwork_pages.append(p)
            for i, (rect, cells) in enumerate(regions):
                asset = (p, i)
                consumed.update(
                    id(l)
                    for l in lines
                    if line_rect(l) in (rect + (-1.5, -2, 1.5, 2))
                )
                add_artwork(rect, asset, cells=cells)
            for i, illustration in enumerate(prepared_illustrations.pop(p, ())):
                rect = illustration.rect
                if any((rect & old).get_area() >= rect.get_area() * .8 for old, _ in regions):
                    continue
                for line in lines:
                    box = line_rect(line)
                    if not box.is_empty and (box & rect).get_area() >= box.get_area() * .68:
                        consumed.add(id(line))
                add_artwork(rect, ("scan-figure", p, i), scanned_caption=illustration.caption)
                regions.append((rect, None))
                cropped_illustration_pages[p] += 1
            # Crop bounds can include text that was masked during detection.
            # Keep that text searchable in the ebook.
            for i, rect in enumerate(scan_crops):
                add_artwork(rect, ("scan-artwork", p, i))
            regions.extend((rect, None) for rect in scan_crops)
            if any(cells is None for _, cells in regions):
                artwork_pages.append(p)
            if any(cells is not None for _, cells in regions):
                text_table_pages.append(p)
            if p in cfg.get("_duplicate_lines", {}):
                start, stop = cfg["_duplicate_lines"][p]
                consumed.update(id(line) for line in lines[start:stop])
            for h in headings_by_page[p]:
                found = heading_match(lines, h.get("match", h["title"]))
                if found:
                    i, end = found
                    consumed.update(id(line) for line in lines[i:end])
                    line = lines[i]
                    events.append(
                        (line.get("order_y", line["y"]) - 0.01, "heading", h, line["x"], line["right"])
                    )
                else:
                    if p not in layout_image_pages:
                        warnings.append(f"Heading not matched on PDF page {p}; inserted at page start: {h['title']}")
                    events.append((-1, "heading", h, page.rect.x0, page.rect.x1))
            if retain_images:
                try:
                    page_links = page.get_links()
                except (RuntimeError, ValueError):
                    page_links = []
                    warnings.append(f"Could not read link annotations on PDF page {p}. Page content was retained.")
                note_links = [
                    link["from"]
                    for link in page_links
                    if link["kind"] == fitz.LINK_GOTO
                ]
                composite_background_added = False
                for index, im in enumerate(images):
                    background = scan_background(page, im)
                    if background and drop_scan:
                        skipped_scan_pages.add(p)
                        continue
                    xref = im["xref"]
                    rect = fitz.Rect(im["bbox"])
                    edge = (
                        rect.y0 > page.rect.height * 0.88
                        or rect.y1 < page.rect.height * 0.1
                    )
                    if edge and repeated_images[xref] >= 3:
                        continue
                    if not background and any(
                        (rect & region).get_area() >= rect.get_area() * 0.8
                        for region, _ in regions
                    ):
                        continue
                    # A small image over an internal link in a text line is a note marker.
                    if (
                        0 < rect.width <= 14
                        and 0 < rect.height <= 14
                        and any(
                            (rect & link).get_area() >= rect.get_area() * 0.8
                            for link in note_links
                        )
                        and any(
                            rect.y0 < line["bottom"]
                            and rect.y1 > line["y"]
                            and line["x"] - 2 <= rect.x0 <= line["right"] + 14
                            for line in lines
                        )
                    ):
                        omitted_note_icons += 1
                        continue
                    if background and (p in layout_image_pages or sum(scan_background(page, layer) for layer in images) > 1):
                        if composite_background_added:
                            continue
                        # MRC scans store paper and masked ink as separate full-page
                        # layers. Export their rendered composition, never bare layers.
                        add_artwork(page.rect, ("composite-scan", p))
                        composite_background_added = True
                        if p in ocr_lines:
                            ocr_artwork_pages.add(p)
                        continue
                    asset = xref or ("inline", p, index)
                    image = None
                    a, b, c, d, _, _ = im["transform"]
                    if a <= 0 or d <= 0 or abs(b) > 1e-4 or abs(c) > 1e-4:
                        # The same image can be placed at different angles or
                        # mirrored. Render this occurrence in page coordinates.
                        asset = ("transformed-image", p, index)
                    elif xref and asset not in assets:
                        try:
                            image = doc.extract_image(xref)
                            if not image or image.get("smask") or im.get("has-mask"):
                                asset, image = ("masked-image", p, index), None
                            elif image["ext"] not in IMAGE_FORMATS:
                                pix = fitz.Pixmap(doc, xref)
                                # Indexed JPX can report one component even when
                                # its palette maps to spot colors. Resolve it first.
                                if pix.colorspace and pix.colorspace.name not in ("DeviceGray", "DeviceRGB"):
                                    pix = fitz.Pixmap(fitz.csRGB, pix)
                                image = {"ext": "png", "image": pix.tobytes("png")}
                        except (RuntimeError, ValueError, fitz.mupdf.FzErrorBase):
                            # Render this placement with its PDF color and mask context.
                            asset, image = ("rendered-image", p, index), None
                            warnings.append(f"Rendered embedded artwork from the PDF page on page {p}.")
                    add_artwork(rect, asset, image)
                    if background and p in ocr_lines:
                        ocr_artwork_pages.add(p)
            events = [e for e in events if e[1] != "line" or id(e[2]) not in consumed]
            if not lines:
                textless = (
                    image_only_pages
                    if any(e[1] in ("image", "structured-image") for e in events)
                    else empty_pages
                )
                textless.append(p)
            sizes = Counter(round(l["size"], 1) for l in lines)
            body_size = sizes.most_common(1)[0][0] if sizes else 12
            lefts = Counter(
                round(l["x"] / 2) * 2
                for l in lines
                if l["right"] - l["x"] > page.rect.width * 0.45
            )
            baseline = lefts.most_common(1)[0][0] if lefts else page.rect.width * 0.1
            margins, outer_margins = {}, {}
            if gutter is not None:
                for side in (0, 1):
                    aligned = Counter(
                        round(l["x"] / 2) * 2
                        for l in lines
                        if column_side(l["x"], l["right"], gutter) == side
                        and l["right"] - l["x"] > page.rect.width * 0.18
                    )
                    if aligned:
                        margins[side] = aligned.most_common(1)[0][0]
                        common = [x for x, count in aligned.items() if count >= 2]
                        outer_margins[side] = min(common or aligned)
            if gutter is None:
                common_lefts = Counter(round(row["x"] / 2) * 2 for row in lines
                    if row["right"] - row["x"] > page.rect.width * 0.3)
                common = [x for x, count in common_lefts.items() if count >= 2]
                if common:
                    outer_margins[None] = min(common)
            # Scanned text boxes often occupy less than half the baseline pitch.
            # Learn normal leading per column instead of splitting every such line.
            pitches = defaultdict(list)
            body_rows = defaultdict(list)
            for row in lines:
                if body_size * (0.62 if scan_typography else 0.82) <= row["size"] <= body_size * (1.5 if scan_typography else 1.2):
                    body_rows[column_side(row["x"], row["right"], gutter)].append(row)
            for side, rows in body_rows.items():
                rows.sort(key=lambda row: row.get("order_y", row["y"]))
                for previous_row, row in zip(rows, rows[1:]):
                    pitch = row.get("order_y", row["y"]) - previous_row.get("order_y", previous_row["y"])
                    if body_size * 0.9 <= pitch <= body_size * 3:
                        pitches[side].append(pitch)
            line_pitches = {side: median(values) for side, values in pitches.items() if len(values) >= 2}
            widths = defaultdict(list)
            for line in lines:
                if body_size * (0.62 if scan_typography else 0.82) <= line["size"] <= body_size * (1.5 if scan_typography else 1.2):
                    side = column_side(line["x"], line["right"], gutter)
                    widths[side].append(line["right"] - line["x"])
            text_widths = {
                side: max(samples)
                if len(samples) > 3 or gutter is not None
                else max(max(samples), page.rect.width * 0.7)
                for side, samples in widths.items()
            }
            for _, kind, value, x0, x1 in reading_order(events, gutter):
                if kind == "heading":
                    heading(value)
                    continue
                # Create front matter only when a real content event arrives.
                if current is None:
                    heading(dict(title=front_matter, level=1))
                side = column_side(x0, x1, gutter)
                if kind in ("image", "structured-image", "table"):
                    if kind == "table":
                        block = value
                    else:
                        asset, alt, caption, notes = value
                        caption_lines = [html.escape(s) for s in (caption, *notes) if s]
                        label = f"<figcaption>{'<br/>'.join(caption_lines)}</figcaption>" if caption_lines else ""
                        fallback_alt = 'Original book illustration' if english else '原書插圖' if traditional else '原书插图'
                        block = f'<figure><img src="images/{assets[asset][0]}" alt="{html.escape(alt) or fallback_alt}"/>{label}</figure>'
                    if (
                        pending
                        and kind != "structured-image"
                        and (gutter is not None or regions)
                        and not SENTENCE_END.search(pending)
                    ):
                        pending_blocks.append(block)
                    else:
                        flush()
                        current["body"].append(block)
                        previous = None
                else:
                    text = value["text"]
                    character_count += len(text)
                    markers = value.get("wingdings_markers_replaced", 0)
                    wingdings_markers += markers
                    if value.get("note"):
                        pending_blocks.append(
                            f'<p class="note" data-source-pages="{p}">{html.escape(text)}</p>'
                        )
                        continue
                    reference_start = (
                        bibliography
                        and side in outer_margins
                        and x0 <= outer_margins[side] + 2
                    )
                    same_column = (
                        previous and previous["page"] == p and previous["side"] == side
                    )
                    gap = value["y"] - previous["bottom"] if same_column else 0
                    left, size = margins.get(side, baseline), value["size"]
                    paragraph_gap = max(12, size * 0.95, line_pitches.get(side, 0) * 0.65)
                    aligned_wrap = (
                        same_column
                        and abs(previous["x"] - x0) <= 2
                        and gap <= paragraph_gap
                    )
                    indent = (
                        left + size * (0.55 if english else 1.3) < x0 < left + size * (3.0 if english else 2.8) and not aligned_wrap
                    )
                    if bibliography and pending and side in outer_margins and x0 > outer_margins[side] + 2:
                        indent = False  # Hanging reference continuations belong to the entry.
                    page_break = previous and previous["page"] != p
                    sentence_end = previous and SENTENCE_END.search(previous["text"])
                    new_sentence = not english or re.match(r"""[“‘"'(]*[A-Z]""", text)
                    short_end = (
                        (aligned_wrap or page_break)
                        and previous["short"]
                        and sentence_end
                        and new_sentence
                    )
                    # Old invisible OCR fonts vary with glyph bounding boxes even
                    # within one printed font. Require a much clearer size change
                    # before treating scan text as small notes.
                    small = size < body_size * (0.62 if scan_typography else 0.82)
                    transition = (
                        previous
                        and not bibliography
                        and small != previous["small"]
                        and (not page_break or sentence_end)
                    )
                    if (
                        indent
                        or value.get("index_start")
                        or reference_start
                        or short_end
                        or gap > paragraph_gap
                        or transition
                        or re.match(r"^\[\d+\]", text)
                        or (markers and text[:1] in LIST_MARKERS)
                    ):
                        flush()
                    pending = join_text(pending, text, english, vocabulary)
                    pending_pages.add(p)
                    previous = dict(
                        value,
                        page=p,
                        small=small,
                        side=side,
                        short=x1 - x0 < text_widths.get(side, 0) * 0.78,
                    )
        flush()
        if character_count < max(12, len(pages) * 8):
            if not assets:
                raise ValueError("No usable text or page images were found. Check this PDF and its OCR settings.")
            warnings.append("Little searchable text was available. Retained page images can still be read.")
        if empty_pages:
            warnings.append(
                f"Pages without extracted text (inspect for scans/dividers): {empty_pages}"
            )
        title = (
            cfg.get("title") or pdf_title(doc.metadata.get("title"), src.stem)
        )
        source_author = (doc.metadata.get("author") or "").strip()
        author = cfg.get("author", "").strip() or pdf_author(decode_library_field(source_author, "")) or "Unknown"
        if not cfg.get("title") and title != (doc.metadata.get("title") or "").strip() and doc.metadata.get("title"):
            warnings.append("Cleaned PDF title metadata. Verify the title before sharing.")
        if not english and start_page == 1 and not cfg.get("author") and re.fullmatch(r"[a-zA-Z0-9_.-]+", author):
            front = doc[0].get_text()
            credits = re.findall(r"(?m)^[ \t]*([\u3400-\u9fff]{2,4})[ \t]+著[ \t]*$", front)
            if len(credits) == 1 and title in front:
                author = credits[0]
        if english and start_page == 1 and (title == src.stem or author == "Unknown"):
            front_title, front_author = front_metadata(doc, src.stem)
            if front_title and title == src.stem and not cfg.get("title"):
                title = front_title
            if front_author and author == "Unknown" and not cfg.get("author"):
                author = front_author
        if not english:
            inferred = None
            named = re.fullmatch(r"([\u3400-\u9fff]{2,4})《([^》]+)》", src.stem)
            quoted = re.fullmatch(r"《([^》]+)》([\u3400-\u9fff]{2,4})", src.stem)
            if named and any(re.search(r"(?m)^\s*" + named[1] + r"\s*著\s*$", doc[n-1].get_text())
                             for n in sorted(pages)[:5]):
                inferred, book = named.groups()
            elif quoted and author.casefold() == "unknown" and quoted[1] in title and quoted[2] in title:
                book, inferred = quoted.groups()
            if inferred and not cfg.get("author", "").strip():
                author = inferred
                warnings.append("Recovered the author from the filename and corroborating PDF text or metadata.")
            if not cfg.get("title"):
                if inferred:
                    title = book
                title = re.sub(r"^【精排】|\s*[(（](?:独立作者|[^()（）]*(?:书系|丛书[^()（）]*文库)|献给[^()（）]{20,})[)）]$", "", title).strip() or title
        author_repaired = bool(source_author and not cfg.get("author", "").strip() and author != source_author)
        first_page = doc[start_page - 1]
        scale = min(2.5, 1000 / max(first_page.rect.width, first_page.rect.height))
        pix = first_page.get_pixmap(matrix=fitz.Matrix(scale, scale))
        if cover_only:
            art = original_cover(first_page) or Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            art = trim_cover_padding(art)
            art.thumbnail((1200,1500), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            art.save(buf, "PNG")
            cover = optimize_image(buf.getvalue())
        else:
            cover = optimize_image(pix.tobytes("png"))
    uid = "urn:uuid:" + str(uuid.uuid4())
    modified = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    esc = html.escape
    # Parent each heading beneath the nearest preceding shallower heading.
    roots, stack = [], []
    for i, entry in enumerate(nav):
        node = dict(entry, index=i, children=[])
        while stack and stack[-1]["level"] >= node["level"]:
            stack.pop()
        (stack[-1]["children"] if stack else roots).append(node)
        stack.append(node)
    def nav_list(nodes):
        if not nodes:
            return ""
        return "<ol>" + "".join(
            f'<li><a href="{n["href"]}">{esc(n["title"])}</a>' + nav_list(n["children"]) + "</li>"
            for n in nodes) + "</ol>"
    nav_body = f'<nav xmlns:epub="http://www.idpf.org/2007/ops" epub:type="toc" id="toc"><h1>{contents}</h1>' + nav_list(roots) + "</nav>"
    manifest = '<item id="source-map" href="source-map.json" media-type="application/json"/><item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/><item id="css" href="style.css" media-type="text/css"/><item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
    manifest += (
        '<item id="cover-image" href="cover.png" media-type="image/png" properties="cover-image"/>'
        '<item id="cover-page" href="cover.xhtml" media-type="application/xhtml+xml"/>'
    )
    manifest += "".join(
        f'<item id="s{i}" href="{s["name"]}" media-type="application/xhtml+xml"/>'
        for i, s in enumerate(sections)
    )
    for i, (name, _) in enumerate(assets.values()):
        ext = name.rsplit(".", 1)[-1]
        mime = "jpeg" if ext == "jpg" else ext
        manifest += f'<item id="im{i}" href="images/{name}" media-type="image/{mime}"/>'
    spine = '<itemref idref="cover-page"/>' + "".join(
        f'<itemref idref="s{i}"/>' for i in range(len(sections))
    )
    opf = f"""<?xml version="1.0" encoding="UTF-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="uid"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="uid">{uid}</dc:identifier><dc:title>{esc(title)}</dc:title><dc:language>{language}</dc:language><dc:creator>{esc(author)}</dc:creator><meta property="dcterms:modified">{modified}</meta></metadata><manifest>{manifest}</manifest><spine toc="ncx">{spine}</spine></package>"""
    def ncx_points(nodes):
        return "".join(
            f'<navPoint id="n{n["index"]}" playOrder="{n["index"] + 1}"><navLabel><text>{esc(n["title"])}</text></navLabel><content src="{n["href"]}"/>' + ncx_points(n["children"]) + "</navPoint>"
            for n in nodes)
    points = ncx_points(roots)
    def nav_depth(nodes):
        return max((1 + nav_depth(n["children"]) for n in nodes), default=0)
    ncx = f'''<?xml version="1.0" encoding="UTF-8"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1"><head><meta name="dtb:uid" content="{uid}"/><meta name="dtb:depth" content="{nav_depth(roots)}"/><meta name="dtb:totalPageCount" content="0"/><meta name="dtb:maxPageNumber" content="0"/></head><docTitle><text>{esc(title)}</text></docTitle><navMap>{points}</navMap></ncx>'''
    cover_body = (
        f'<figure class="cover"><img src="cover.png" alt="{esc(title)}"/></figure>'
    )
    repairs = {}
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as z:
        with open(src, 'rb') as source_stream:
            source_hash = hashlib.file_digest(source_stream, 'sha256').hexdigest()
        z.writestr(
            "mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED
        )
        z.writestr('OEBPS/source-map.json', json.dumps(dict(version=1, pdf_sha256=source_hash,
            pages=source_page_records, included_pages=sorted(pages),
            image_only_pages=image_only_pages), ensure_ascii=False))
        z.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        for name, data in [
            ("content.opf", opf),
            ("toc.ncx", ncx),
            ("nav.xhtml", xhtml(contents, nav_body, language)),
            ("style.css", CSS),
            ("cover.xhtml", xhtml(cover_title, cover_body, language)),
            ("cover.png", cover),
        ]:
            z.writestr("OEBPS/" + name, clean_xml_text(data, repairs) if name.endswith((".xml", ".opf", ".ncx", ".xhtml")) else data)
        for section in sections:
            z.writestr(
                "OEBPS/" + section["name"],
                clean_xml_text(xhtml(section["title"], "".join(section["body"]), language), repairs),
            )
        for name, data in assets.values():
            z.writestr("OEBPS/images/" + name, data)
    validation = validate_epub(output)
    if repairs:
        warnings.append(f"Replaced {repairs['invalid_xml_characters_replaced']} invalid XML character(s) with U+FFFD.")
    if wingdings_markers:
        repairs["wingdings_markers_replaced"] = wingdings_markers
        warnings.append(f"Replaced {wingdings_markers} Wingdings list marker(s) with standard Unicode symbols.")
    if font_codes:
        repairs["pdf_font_codes_repaired"] = font_codes
        warnings.append(f"Repaired {font_codes} font-specific character(s) in the PDF text layer.")
    if author_repaired:
        key = "repeated_pdf_author_removed" if source_author.startswith(author) and source_author != author else "pdf_author_cleaned"
        repairs[key] = 1
        warnings.append("Cleaned PDF author metadata. Verify the author before sharing.")
    return {
        "source": str(src),
        "ocr_language": ocr_language,
        "start_page": start_page,
        "end_page": end_page,
        "sections": len(sections),
        "headings": nav,
        "heading_source": cfg.get("_heading_source", "bookmarks_or_inferred"),
        "paragraphs": paragraph_count,
        "characters": character_count,
        "images": len(assets),
        "bookmark_repairs": bookmark_repairs,
        "dedicated_pdf_cover": cover_only,
        "omitted_note_icons": omitted_note_icons,
        "retained_image_only_pages": image_only_pages,
        "skipped_embedded_text_scan_pages": skipped_embedded_text_scan_pages,
        "skipped_scan_pages": sorted(skipped_scan_pages),
        "discarded_scan_crop_pages": {
            kind: sorted(page_numbers) for kind, page_numbers in discarded_crops.items()
        },
        "two_column_pages": two_column_pages,
        "ocr_pages": sorted(ocr_lines.keys() & pages),
        "ocr_details": ocr_stats,
        "ocr_start_page": ocr_start_page,
        "blank_scan_pages_skipped": blank_scan_pages,
        "landscape_plates": sorted(plates),
        "layout_image_pages": sorted(layout_image_pages),
        "rotated_table_pages": sorted(p for p, rotation in layout_rotations.items() if rotation),
        "ocr_unreadable_pages": unreadable_scans,
        "ocr_retained_image_pages": sorted(ocr_artwork_pages),
        "rendered_artwork_pages": artwork_pages,
        "cropped_scan_illustrations": dict(cropped_illustration_pages),
        "text_table_pages": text_table_pages,
        "removed_folios": sum(
            len(keys) for p, keys in cfg["_folio_keys"].items() if p in pages
        )
        + sum(len(boxes) for p, boxes in ocr_folios.items() if p in pages),
        "folio_cleaned_image_pages": sorted(cleaned_images),
        "removed_running_lines": sum(len(running[p]) for p in pages & running.keys()),
        "warnings": warnings,
        "cleanup": repairs,
        "validation": validation,
    }


def main():
    parser = argparse.ArgumentParser(prog="python -m sota_folio.pdf", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("inspect", "convert", "validate"):
        cmd = sub.add_parser(command)
        cmd.add_argument("input")
        if command != "validate":
            cmd.add_argument(
                "--config", help="UTF-8 JSON; physical PDF pages are 1-based"
            )
        if command == "inspect":
            cmd.add_argument("--pages", help="Comma-separated sample page numbers")
            cmd.add_argument("--output", help="Save inspection JSON locally")
        if command == "convert":
            cmd.add_argument("--output", required=True, help="Output .epub or .azw3")
            cmd.add_argument("--report", help="Save conversion/check report JSON")
            cmd.add_argument(
                "--force", action="store_true", help="Replace existing output"
            )
    args = parser.parse_args()
    src = local_path(args.input)
    report = args.output if args.command == "inspect" else getattr(args, "report", None)
    if report:
        target = local_path(report)
        if target == src or (
            args.command == "convert" and target == local_path(args.output)
        ):
            raise ValueError("Report path must differ from input and output")
    if args.command == "validate":
        result = validate_epub(src)
    elif args.command == "convert" and src.suffix.lower() in {".epub", ".mobi", ".azw3", ".azw", ".prc"}:
        if args.config:
            parser.error("--config only applies to PDF input")
        result = convert(src, local_path(args.output), {}, force=args.force)
    else:
        with fitz.open(src) as doc:
            cfg = load_config(args.config, len(doc))
        if args.command == "inspect":
            pages = [int(p) for p in args.pages.split(",")] if args.pages else None
            result = inspect_pdf(src, cfg, pages)
        else:
            result = convert(src, local_path(args.output), cfg, args.force)
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if report:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


def run():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        main()
    except (ValueError, OSError, KeyError, zipfile.BadZipFile, ET.ParseError) as error:
        print(f"Error: {error}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    run()

