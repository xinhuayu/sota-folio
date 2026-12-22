"""Offline Chinese script conversion of reader-facing strings only."""

import ctypes
import re
from functools import lru_cache

_OLD = str.maketrans("眞爲幷尙羣峯敎說兎衆卽旣絶祕裏", "真为并尚群峰教说兔众即既绝秘里")
_HAN = re.compile(r"[\u3400-\u9fff]+")
_URL = re.compile(r"(?:https?://|www\.)[^\s<>]+|[\u3400-\u9fff]+")
_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


@lru_cache(maxsize=1)
def _mapper():
    fn = ctypes.WinDLL("kernel32", use_last_error=True).LCMapStringEx
    fn.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_uint32,
        ctypes.c_wchar_p,
        ctypes.c_int,
        ctypes.c_wchar_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_ssize_t,
    ]
    fn.restype = ctypes.c_int
    return fn


def simplify(value):
    if not value or not _HAN.search(value):
        return value

    def convert(match):
        run = match[0]
        if not _HAN.match(run):
            return run
        buf = ctypes.create_unicode_buffer(len(run) + 1)
        written = _mapper()(
            "zh-CN", 0x02000000, run.translate(_OLD), len(run), buf, len(buf), None, None, 0
        )
        if written != len(run):
            raise ValueError("Windows could not simplify the Chinese text without changing its length.")
        return "".join(
            mapped if _HAN.fullmatch(mapped) else original
            for original, mapped in zip(run, buf[:written])
        )

    return _URL.sub(convert, value)


def convert_tree(root, kind):
    changed = 0

    def apply(value):
        nonlocal changed
        new = simplify(value)
        if new != value:
            changed += sum(a != b for a, b in zip(value, new))
        return new

    def visit(node):
        if not isinstance(node.tag, str):
            return
        tag = node.tag.split("}")[-1]
        lang = node.get(_LANG, node.get("lang", "")).lower()
        if lang.split("-")[0] in {"ja", "ko"} or tag in {
            "script",
            "style",
            "code",
            "pre",
            "math",
            "svg",
        }:
            return
        if kind == "html":
            for key in ("alt", "title", "aria-label"):
                if key in node.attrib:
                    node.set(key, apply(node.get(key)))
            node.text = apply(node.text)
        elif kind == "ncx" and tag == "text":
            node.text = apply(node.text)
        elif kind == "opf" and tag in {
            "creator",
            "title",
            "subject",
            "publisher",
            "contributor",
            "rights",
        }:
            node.text = apply(node.text)
        if (
            kind == "opf"
            and tag == "language"
            and (node.text or "").strip().lower().split("-")[0] == "zh"
        ):
            node.text = "zh-CN"
        for key in ("lang", _LANG):
            if node.get(key, "").lower().split("-")[0] == "zh":
                node.set(key, "zh-CN")
        for child in node:
            visit(child)
            if kind == "html":
                child.tail = apply(child.tail)

    visit(root)
    return changed
