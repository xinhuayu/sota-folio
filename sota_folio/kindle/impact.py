"""Rank audit evidence by its effect on reading. Never discard the raw findings."""
from collections import Counter
import posixpath
import re
from urllib.parse import unquote

CAPTION = re.compile(r"(?:图|圖|表|续表|續表|插图|公式|fig(?:ure)?\.?|table|equation|map|chart|diagram)\s*"
                     r"(?:[一二三四五六七八九十\d]|[A-Z]\d|[A-Z][.-])", re.I)
CONTENT = re.compile(r"图表|圖表|示意图|示意圖|地图|地圖|流程图|公式|插画|插圖|"
                     r"(?:^|[\W_])(?:fig(?:ure)?|table|chart|diagram|map|formula|equation|screenshot|graph)(?=[\W_\d]|$)",re.I)
NOTICE = re.compile(r"【(?:本电子版)?缺文(?:说明)?】|(?:原文件|本电子版|本章)在此(?:处)?中断|"
                    r"\[(?:missing passage|text missing from (?:the )?source)\]",re.I)
PROMO = re.compile(r"关注这个微信号|公众号名称|公众号ID|扫描这个二维码|扫码关注|扫描二维码关注|微信公众号|关注公众号|微信公众平台|书籍分享|"
                   r"follow us on|subscribe to (?:our|the) newsletter",re.I)


def plain(node):
    return " ".join("".join(node.itertext()).split())


class Evidence:
    def __init__(self, docs, order, archive):
        self.docs, self.order, self.archive = docs, order, archive
        self.findings = {}
        self.images = []
        self.nav = None

    def add(self, rank, reason):
        self.findings[reason] = max(rank, self.findings.get(reason, 0))

    def shortcut(self, name, node, target, plan):
        if self.nav is None:
            self.nav = set()
            for p, tree in self.docs.items():
                for point in tree.findall(".//{*}navPoint"):
                    dest = point.find("{*}content")
                    if dest is None or not dest.get("src"):
                        continue
                    try:
                        path, key = plan.resolve(p, dest.get("src"))
                    except ValueError:
                        continue
                    if path in self.docs and (not key or key in plan.ids[path]):
                        self.nav.add((point.findtext("{*}navLabel/{*}text") or "").strip().lower())
        label = plain(node).casefold()
        if node.tag.split("}")[-1] != "a":
            self.add(3, "Broken navigation or reading resource")
        elif re.fullmatch(r"(?:front\s*)?cover(?:\s*page)?|封面|begin reading|start reading|开始阅读",label) and re.search(
                r"(?:^|[-_/])(?:f?cover(?:page)?\d*|cvi_r\d+)\.x?html?$",target,re.I) and (
                    self.nav or label not in ("begin reading","start reading","开始阅读")):
            self.add(1, "Cover shortcut")
        elif self.nav and (label in ("copyright","版权页","版權頁","contents","table of contents","目录","目錄")
                           or (len(label)>=4 and any(t in ("后记 "+label,"後記 "+label,"afterword "+label) for t in self.nav))):
            self.add(1, "Secondary shortcut with working native navigation")
        else:
            self.add(3, "Broken reading link")

    def pictures(self):
        if not self.images:
            return
        classes = Counter()
        missing = Counter(value for _,_,value in self.images)
        for tree in self.docs.values():
            for img in tree.findall(".//{*}img"):
                classes.update(img.get("class","").split())
        css = ""
        for entry in self.archive.infolist():
            if entry.filename.lower().endswith(".css") and entry.file_size <= 500000 and len(css)<1500000:
                css += self.archive.read(entry).decode("utf8","replace")
        widths = {}
        for key, px in re.findall(r"\.([\w-]+)\s*\{[^{}]*?\bwidth\s*:\s*(\d+)px\b",css,re.I):
            widths[key] = max(widths.get(key,0),int(px))
        groups = {}
        for name,node,value in self.images:
            groups.setdefault(name,{})[node] = value
        for name, nodes in groups.items():
            tree = self.docs[name]
            body = tree.find("{*}body")
            if body is None:
                self.add(2, "Image in a standalone graphic needs checking")
                continue
            # Keep the two adjacent passages without repeatedly flattening a chapter.
            parts = []
            offsets = {}
            def visit(el):
                if el in nodes:
                    offsets[el] = len(parts)
                if el.text and el.text.strip():
                    parts.append(el.text.strip())
                for child in el:
                    visit(child)
                    if child.tail and child.tail.strip():
                        parts.append(child.tail.strip())
            visit(body)
            pos = self.order.index(name) if name in self.order else -1
            for node,value in nodes.items():
                if node not in offsets:
                    self.add(2,"Unresolved image outside the reading body")
                    continue
                i = offsets[node]
                left = "".join(parts[max(0,i-5):i])[-95:]
                right = "".join(parts[i:i+5])[:95]
                nearby = left+" "+right
                file = posixpath.basename(unquote(value))
                label = " ".join(node.get(k,"") for k in ("alt","title","aria-label")).strip()
                width = node.get("width","").removesuffix("px")
                pixels = max([widths.get(c,0) for c in node.get("class","").split()]+
                             [int(width) if re.fullmatch(r"\d{1,4}",width) else 0])
                small = (bool(re.fullmatch(r"\d{1,3}",width)) and int(width)<=48) or any(
                    classes[c]>=3 and 0<widths.get(c,999)<=48 for c in node.get("class","").split())
                divider = (len(self.images)>=3 and label in ("","原书图表") and
                           re.fullmatch(r"CHAPTER\d+|EPILOGUE","".join(right.split()),re.I))
                if (CAPTION.search(nearby+" "+label) or CONTENT.search(file+" "+("" if divider else label))
                        or re.search(r"如下图|见下图|如图所示|续表|續表|下表|下图|下圖|图示如下|见下表|"
                                     r"图标|圖標|见图|如下所示|see (?:the )?(?:figure|table)|shown below",nearby,re.I)
                        or node.get("role")=="math" or node.get("data-w") and "fullimg" in node.get("class","")):
                    self.add(3,"Missing figure, table or graphic referenced in the text")
                elif divider:
                    self.add(1,"Repeated chapter dividers with readable headings")
                elif PROMO.search(nearby+" "+label+" "+file):
                    self.add(1,"Sharing or promotional graphic")
                elif (node.get("role")=="doc-cover" or re.match(r"^(?:front )?cover\b|^封面",label,re.I)):
                    self.add(1,"Cover artwork")
                elif re.search(r"(?:^|[_-])(?:f?cover|cvi_r\d+)\.",file,re.I) or (
                        pos>=len(self.order)-3 and re.fullmatch(r"97[89]\d{10}\.\w+",file)):
                    self.add(1,"Cover or back-cover artwork")
                elif small and not label and not (node.tail or "").strip() and not (left and left[-1].isalnum() and right and right[0].isalnum()):
                    self.add(1,"Small decorative graphic")
                elif (0<pixels<=160 and left and (not right or re.match(r"^\[\d+\]",right))
                      and re.fullmatch(r"(?:image_?\d+|[a-f0-9]{24,})?",label,re.I)):
                    self.add(1,"Small graphic at a section boundary")
                elif (0<=pos<=2 and len(self.order)>4 and len(nodes)==1 and not left and not right
                      and (not label or label=="图像") and
                      (any("cover" in (p or "").lower() for p in self.order[:3]) or
                       re.fullmatch(r"frontispiece|cover|title page|封面",tree.findtext("{*}head/{*}title") or "",re.I))):
                    self.add(1,"Opening artwork beside a separate cover")
                elif re.search(r"(?:Chapter\s*\d+|第[一二三四五六七八九十\d]+章)[^。！？]{0,24}$",left,re.I) and (right or missing[value]>=3):
                    self.add(1,"Chapter-opening artwork with readable heading and text")
                elif pixels>=400 and left and right and not re.search(r"chapter\s*\d+|第.{1,6}章",nearby,re.I):
                    self.add(3,"Large missing illustration within the text")
                elif not parts and name in self.order and (len(self.order)==1 or
                        (3<=pos<len(self.order)-2 and len(nodes)==1 and
                         len(self.images)>len(self.order)*0.75)):
                    self.add(3,"Missing image on an image-only page")
                else:
                    self.add(2,"Uncaptioned image. Check against the source before replacing")

    def finish(self,row):
        self.pictures()
        if row.get("editorial"):
            self.add(1 if row.get("cosmetic") or row.get("optional") else 2,
                     "Optional cleanup" if row.get("optional") else "Review proposed text or credit changes")
        if row.get("cautions"):
            self.add(2,"Uncertain text or existing note notice")
        for name in dict.fromkeys(row.get("damaged_text",())):
            self.add(3,"Dense unreadable characters in a paragraph · "+name)
        if row.get("opening_resource"):
            self.add(1,"Opening cover artwork")
        if self.findings:
            row["impact"] = max(self.findings.values())
            row["reasons"] = sorted(self.findings,key=self.findings.get,reverse=True)
