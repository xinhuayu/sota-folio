"""Whiten the grey or yellow paper of scanned pages."""
from __future__ import annotations

import io

import numpy as np
import pikepdf
import pymupdf
from PIL import Image

# Anything at least this bright, relative to the paper around it, becomes white.
STRENGTHS = {"light": 0.95, "normal": 0.88, "strong": 0.78}
KEEP = 0.5  # darker than this share of the paper: left as it is
BLOCK = 20


def _luma(a):
    return a if a.ndim == 2 else a @ np.array([0.299, 0.587, 0.114], np.float32)


def paper_colour(im: Image.Image):
    """Estimate the paper's colour across the page, or None if it is not a paper page.

    Covers, plates and pages that are already white give None.
    """
    small = im.copy()
    small.thumbnail((1000, 1000), Image.BOX)
    a = np.asarray(small, np.float32)
    a = a.reshape(a.shape[0], a.shape[1], -1)
    h, w = (-(-a.shape[0] // BLOCK), -(-a.shape[1] // BLOCK))
    a = np.pad(a, ((0, h * BLOCK - a.shape[0]), (0, w * BLOCK - a.shape[1]), (0, 0)), mode="edge")
    blocks = a.reshape(h, BLOCK, w, BLOCK, -1).swapaxes(1, 2).reshape(h, w, BLOCK * BLOCK, -1)
    local = np.percentile(blocks, 75, axis=2).astype(np.float32)  # paper between the letters
    luma = _luma(local) if local.shape[2] == 3 else local[..., 0]

    bright = luma >= 0.8 * np.percentile(luma, 95)
    paper = np.median(local[bright], axis=0)
    level = float(paper.mean())
    if level < 110 or (paper.max() - paper.min()) / paper.max() > 0.4:
        return None  # too dark or too colourful to be paper
    if np.any(paper <= 0):
        return None
    ratio = local / paper
    valid = (ratio.mean(axis=2) > 0.75) & (ratio.max(axis=2) - ratio.min(axis=2) < 0.15)
    if valid.mean() < 0.5:
        return None  # mostly pictures or solid colour
    if local[valid].min(axis=0).min() >= 248:
        return None  # already white

    # Under pictures and dark edges, continue the paper colour from around them.
    field = np.where(valid[..., None], local, 0)
    known = valid.astype(np.float32)

    def near(x):
        p = np.pad(x, ((1, 1), (1, 1)) + ((0, 0),) * (x.ndim - 2), mode="edge")
        return sum(p[1 + i:p.shape[0] - 1 + i, 1 + j:p.shape[1] - 1 + j]
                   for i in (-1, 0, 1) for j in (-1, 0, 1))

    if not known.any():
        return None
    while not known.all():
        weight = near(known)
        new = (known == 0) & (weight > 0)
        field[new] = near(field * known[..., None])[new] / weight[new][:, None]
        known[new] = 1
    for _ in range(2):
        field = near(field) / 9
    return field


def whiten(im: Image.Image, strength: str = "normal"):
    """Return a copy with white paper, or None if the image should be left alone."""
    field = paper_colour(im)
    if field is None:
        return None
    white = STRENGTHS[strength]
    bands = []
    for n, band in enumerate(im.split()):
        paper = Image.fromarray(field[..., n]).resize(im.size, Image.BILINEAR)
        x = np.asarray(band, np.float32) / np.maximum(np.asarray(paper), 1)
        x = np.where(x < KEEP, x, KEEP + (x - KEEP) * (1 - KEEP) / (white - KEEP))
        bands.append(Image.fromarray((np.clip(x, 0, 1) * 255 + 0.5).astype(np.uint8)))
    return Image.merge(im.mode, bands)


def _picture(view, xref):
    pix = pymupdf.Pixmap(view, xref)
    if pix.colorspace is None:
        return None
    if pix.alpha:
        pix = pymupdf.Pixmap(pix, 0)
    if pix.n not in (1, 3):
        pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
    mode = "L" if pix.n == 1 else "RGB"
    return Image.frombytes(mode, (pix.width, pix.height), pix.samples, "raw", mode, pix.stride)


def clean_page(view, page, units, strength, done) -> bool:
    """Whiten the page-sized scans on one page. ``done`` remembers shared images."""
    media = [float(v) for v in page.mediabox]
    area = abs((media[2] - media[0]) * (media[3] - media[1]))
    changed = False
    for unit in units:
        if unit.key[0] != "image":
            continue
        x0, y0, x1, y1 = unit.box
        xobj = unit.info["xobj"]
        if (x1 - x0) * (y1 - y0) < 0.6 * area:
            continue
        # A layer with a mask holds the letters; black-and-white scans have no grey.
        if "/SMask" in xobj or "/Mask" in xobj or xobj.get("/ImageMask", False) \
                or int(xobj.get("/BitsPerComponent", 8)) == 1:
            continue
        if xobj.objgen not in done:
            done[xobj.objgen] = _rewrite(view, xobj, strength)
        changed = changed or done[xobj.objgen]
    return changed


def _rewrite(view, xobj, strength) -> bool:
    im = _picture(view, xobj.objgen[0])
    out = whiten(im, strength) if im is not None else None
    if out is None:
        return False
    if np.asarray(out).min() >= 250:
        out = Image.new("L", (1, 1), 255)  # nothing left but white
    data = io.BytesIO()
    out.save(data, "JPEG", quality=85, subsampling=0, optimize=True)
    xobj.write(data.getvalue(), filter=pikepdf.Name.DCTDecode)
    xobj.Width, xobj.Height = out.size
    xobj.BitsPerComponent = 8
    xobj.ColorSpace = pikepdf.Name.DeviceGray if out.mode == "L" else pikepdf.Name.DeviceRGB
    for key in ("/Decode", "/SMaskInData"):
        if key in xobj:
            del xobj[key]
    return True
