"""Windows-safe filenames for converted and compressed ebooks."""

import re
import unicodedata
from pathlib import PureWindowsPath

FILENAME_LIMIT = 240
INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
CLEANED = re.compile(r"(?:_no-watermark|_white-background)(?:-\d+)?$", re.I)


def source_stem(path):
    """The book's own name, without the ending the PDF cleaner adds to its copies."""
    return CLEANED.sub("", path.stem) or path.stem


def pinyin_title(stem):
    from pypinyin import lazy_pinyin

    stem = unicodedata.normalize("NFKC", stem)
    parts = lazy_pinyin(stem, v_to_u=True)
    if parts == [stem]:
        return stem
    title = " ".join(" ".join(parts).split())
    title = re.sub(r"(?<=[(\[])\s+|\s+(?=[)\]])", "", title)
    return title[:1].upper() + title[1:]


def windows_length(text):
    return len(text.encode("utf-16-le")) // 2


def folder_filename_limit(folder):
    # The launcher also runs on PCs without Windows long paths enabled.
    directory = str(folder.resolve()).rstrip("\\/")
    return min(FILENAME_LIMIT, 259 - windows_length(directory) - 1)


def book_filename(stem, suffix, *, label="", number=1, limit=FILENAME_LIMIT):
    tail = f" ({label})" if label else ""
    if number > 1:
        tail += f" ({number})"
    tail += suffix
    budget = min(limit, FILENAME_LIMIT) - windows_length(tail)
    if budget < 1:
        raise ValueError("Choose a shorter output folder for this book.")
    stem = INVALID.sub("-", stem).strip(" .") or "Book"

    def fit(text):
        return text.encode("utf-16-le")[: budget * 2].decode("utf-16-le", "ignore").rstrip(" .")

    stem = fit(stem) or fit("Book")
    if PureWindowsPath(stem + tail).is_reserved():
        stem = fit("_" + stem)
    return stem + tail


def plan_kindle_names(stems, suffix, limit=FILENAME_LIMIT, *, occupied=()):
    """Reserve original names before allocating collision suffixes."""
    stems = list(stems)
    originals = [book_filename(s, suffix, limit=limit) for s in stems]
    reserved = {name.casefold() for name in originals}
    used, plan = {s.casefold() for s in occupied}, []
    reserved.update(used)
    for stem, name in zip(stems, originals):
        collision = name.casefold() in used
        if collision:
            number = 2
            while True:
                name = book_filename(stem, suffix, number=number, limit=limit)
                if name.casefold() not in reserved:
                    break
                number += 1
        used.add(name.casefold())
        reserved.add(name.casefold())
        plan.append((name, collision))
    return plan


def available_output(folder, stem, suffix, *, label="", reserved=()):
    limit = folder_filename_limit(folder)
    number = 1
    while True:
        dest = folder / book_filename(stem, suffix, label=label, number=number, limit=limit)
        if dest not in reserved and not dest.exists() and not dest.is_symlink():
            return dest
        number += 1
