"""Lines that download sites add to books. Used when the person enters no text of their own."""

import re

KNOWN_SITES = ("oceanofpdf.com",)
_SITES = "|".join(map(re.escape, KNOWN_SITES))
SITE_LINE = re.compile(rf"(?:downloaded from\s+)?(?:https?://)?(?:www\.)?(?:{_SITES})/?", re.I)
SITE_HOSTS = {prefix + site for site in KNOWN_SITES for prefix in ("", "www.")}


# Match a complete notice, never a date or web address embedded in a sentence.
_DATE = (r"(?:\d{4}[-./年]\d{1,2}[-./月]\d{1,2}日?|\d{1,2}[-./]\d{1,2}[-./]\d{4}"
         r"|\d{1,2}\s+[a-z]{3,9}\s+\d{4}|[a-z]{3,9}\s+\d{1,2},?\s+\d{4})"
         r"(?:[ T]+(?:at\s+)?\d{1,2}:\d\d(?::\d\d)?(?:\s*(?:AM|PM|UTC|GMT|Z))?)?")
_DOWNLOAD = r"(?:downloaded\s+from|download\s+source[:：]?|下载自[:：]?|下载来源[:：]?)\s*"
_HOST = r"(?:https?://)?(?:[\w-]+\.)+[a-z]{2,24}(?::\d+)?"
_WHEN = r"(?:download(?:ed)?\s+(?:date|time|on|at)|下载(?:日期|时间))\s*[:：]?\s*"
DATE_LINE = re.compile(rf"(?:(?:date|日期)\s*[:：]\s*)?{_DATE}", re.I)
DOWNLOAD_DATE = re.compile(_WHEN + _DATE, re.I)
DOWNLOAD_LINE = re.compile(
    rf"(?P<link>{_DOWNLOAD}{_HOST}(?:/\S*)?)(?:[\s,|·-]+(?:(?:on|at)\s+|{_WHEN})?{_DATE})?", re.I)
ROOT_NOTICE = re.compile(rf"{_DOWNLOAD}{_HOST}/?", re.I)


def notice(value, *, margin=False):
    """Bare download notices are clear. Deep links in prose can be citations."""
    line = " ".join(value.split())
    if len(line) > 350:
        return False
    return bool(SITE_LINE.fullmatch(line) or DOWNLOAD_DATE.fullmatch(line)
                or ROOT_NOTICE.fullmatch(line) or DOWNLOAD_LINE.fullmatch(line)
                and (margin or re.search(rf"[\s,|·-]{_DATE}$", line, re.I)))


def notice_key(value):
    """Compare complete download links, ignoring only recognized stamp dates."""
    line = " ".join(value.split())
    match = DOWNLOAD_LINE.fullmatch(line)
    if match:
        return match["link"]
    if DOWNLOAD_DATE.fullmatch(line):
        return re.match(_WHEN, line, re.I)[0].strip()
    return line


def notice_site(value):
    """The site named by a notice, used to see whether the same stamp repeats."""
    line = " ".join(value.split())
    if DOWNLOAD_DATE.fullmatch(line):
        return "download date"
    found = re.search(_HOST, line, re.I)
    return re.sub(r"^(?:https?://)?(?:www\.)?", "", found[0].casefold()) if found else ""


def known_notice(value):
    """Only these can be removed from the body of a page without other evidence."""
    line = " ".join(value.split())
    return notice(line, margin=True) and notice_site(line) in KNOWN_SITES


def stamp_date(value):
    """Standalone historical dates should never disappear next to a notice."""
    return bool(DATE_LINE.fullmatch(value) and re.search(r"(?<!\d)(?:199\d|20\d\d)(?!\d)", value))


def exact_match(value, marker):
    return bool(marker and marker.strip() and " ".join(value.split()).casefold()
                == " ".join(marker.split()).casefold())
