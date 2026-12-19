"""Locate and delete drawing commands in page content streams.

A "unit" is the smallest thing that can be deleted without moving anything else:
a run of text-showing commands between two positioning commands, or one drawing
of an image or form XObject (Acrobat stores watermarks as forms).
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass

import pikepdf
from pikepdf import ContentStreamInstruction as Instr
from pikepdf import Operator

IDENTITY = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


@dataclass
class Unit:
    key: tuple  # same content, size, direction and place => same key
    indices: list[int]
    tagged: bool  # marked as a watermark in the PDF itself
    box: tuple | None = None  # images and forms: x0, y0, x1, y1 in PDF coordinates
    info: dict | None = None
    anchors: tuple = ()  # place measured from the page centre and each corner


def mul(m, n):
    a, b, c, d, e, f = m
    g, h, i, j, k, l = n
    return (a * g + b * i, a * h + b * j, c * g + d * i, c * h + d * j,
            e * g + f * i + k, e * h + f * j + l)


def _bounds(rect, m):
    x0, y0, x1, y1 = rect
    pts = [(x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5])
           for x in (x0, x1) for y in (y0, y1)]
    xs, ys = zip(*pts)
    return min(xs), min(ys), max(xs), max(ys)


def _xobjects(resources) -> dict:
    xobj = resources.get("/XObject") if resources is not None else None
    return {str(k): v for k, v in xobj.items()} if xobj is not None else {}


def _hash(xobj, memo, depth=0) -> str:
    gen = xobj.objgen
    if gen not in memo:
        h = hashlib.sha256(xobj.read_raw_bytes())
        if "/SMask" in xobj and isinstance(xobj.SMask, pikepdf.Stream):
            h.update(xobj.SMask.read_raw_bytes())
        if depth < 5:
            for name, sub in sorted(_xobjects(xobj.get("/Resources")).items()):
                h.update(name.encode() + _hash(sub, memo, depth + 1).encode())
        memo[gen] = h.hexdigest()
    return memo[gen]


def _is_watermark_tag(operands, props) -> bool:
    if len(operands) < 2:
        return False
    value = operands[1]
    if isinstance(value, pikepdf.Name):
        value = props.get(str(value)) if props is not None else None
    return isinstance(value, pikepdf.Dictionary) and value.get("/Subtype") == "/Watermark"


def scan(page, memo) -> tuple[list, list[Unit]]:
    """Return the page's instructions and its units."""
    instrs = list(pikepdf.parse_content_stream(page))
    media = [float(v) for v in page.mediabox]
    cx, cy = (media[0] + media[2]) / 2, (media[1] + media[3]) / 2
    xobjects = _xobjects(page.resources)
    props = page.resources.get("/Properties")

    def grid(m, x, y):  # position relative to (x, y), on a 2-point grid
        return round((m[4] - x + 0.37) / 2), round((m[5] - y + 0.37) / 2)

    def place(m):
        return tuple(round(v, 1) for v in m[:4]) + grid(m, cx, cy)

    def anchors(m):
        # Pages of a scan differ in size, so a stamp may keep its distance from
        # one corner but not from the centre.
        points = [(cx, cy)] + [(x, y) for x in media[::2] for y in media[1::2]]
        return tuple((n,) + grid(m, x, y) for n, (x, y) in enumerate(points))

    ctm, tm, size, lead = IDENTITY, IDENTITY, 1.0, 0.0
    stack, tags, units = [], [], []
    run, data, start, where = [], b"", None, ()

    def flush():
        nonlocal run, data
        if data.strip():
            units.append(Unit(("text", data) + start, run, any(tags), anchors=where))
        run, data = [], b""

    for i, ins in enumerate(instrs):
        op, args = str(ins.operator), ins.operands
        if op in ("Tj", "TJ", "'", '"'):
            if op in ("'", '"'):
                flush()
                tm = mul((1, 0, 0, 1, 0, -lead), tm)
            if not run:
                full = mul((size, 0, 0, size, 0, 0), mul(tm, ctm))
                start, where = place(full), anchors(full)
            run.append(i)
            parts = args[0] if op == "TJ" else [args[-1]]
            data += b"".join(bytes(p) for p in parts if isinstance(p, pikepdf.String))
        elif op in ("Td", "TD", "Tm", "T*", "BT", "ET"):
            flush()
            if op == "Tm":
                tm = tuple(float(v) for v in args)
            elif op in ("Td", "TD"):
                x, y = (float(v) for v in args)
                tm = mul((1, 0, 0, 1, x, y), tm)
                if op == "TD":
                    lead = -y
            elif op == "T*":
                tm = mul((1, 0, 0, 1, 0, -lead), tm)
            elif op == "BT":
                tm = IDENTITY
        elif op == "Tf":
            size = float(args[1])
        elif op == "TL":
            lead = float(args[0])
        elif op == "q":
            stack.append((ctm, size, lead))
        elif op == "Q":
            if stack:
                ctm, size, lead = stack.pop()
        elif op == "cm":
            ctm = mul(tuple(float(v) for v in args), ctm)
        elif op in ("BDC", "BMC"):
            flush()
            tags.append(op == "BDC" and _is_watermark_tag(args, props))
        elif op == "EMC":
            flush()
            if tags:
                tags.pop()
        elif op == "Do" and str(args[0]) in xobjects:
            xobj = xobjects[str(args[0])]
            kind = str(xobj.get("/Subtype"))
            if kind == "/Image":
                box = _bounds((0, 0, 1, 1), ctm)
                info = {"size": (int(xobj.Width), int(xobj.Height)), "mask": "/SMask" in xobj, "xobj": xobj}
            elif kind == "/Form":
                own = tuple(float(v) for v in xobj.get("/Matrix", IDENTITY))
                rect = [float(v) for v in xobj.get("/BBox", [0, 0, 0, 0])]
                box, info = _bounds(rect, mul(own, ctm)), {}
            else:
                continue
            units.append(Unit((kind[1:].lower(), _hash(xobj, memo)) + place(ctm),
                              [i], any(tags), box, info, anchors(ctm)))
    flush()
    return instrs, units


def without(instrs, units, keys) -> bytes:
    """Serialise the instructions minus the units whose key is in ``keys``."""
    drop = {i for u in units if u.key in keys for i in u.indices}
    out = []
    for i, ins in enumerate(instrs):
        if i not in drop:
            out.append(ins)
            continue
        op = str(ins.operator)  # ' and " also change text state: keep that part
        if op == '"':
            out.append(Instr([ins.operands[0]], Operator("Tw")))
            out.append(Instr([ins.operands[1]], Operator("Tc")))
        if op in ("'", '"'):
            out.append(Instr([], Operator("T*")))
    return pikepdf.unparse_content_stream(out)
