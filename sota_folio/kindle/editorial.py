"""Evidence-based text, citation and bibliographic checks on the local reading order."""
import posixpath
import re
from urllib.parse import quote
import xml.etree.ElementTree as ET

from sota_folio.cancellation import checked

HAN = r"\u3400-\u9fff"
MARK = re.compile(r"。([°□'。])(?=\s*[\u3400-\u9fff0-9])")
NUMBER = re.compile(r"^\s*(\d{1,3})(?=\s|$)")


def text(node):
    return "".join(node.itertext()).strip()


def compact(value):
    return re.sub(r"[\s:：·?？�]+", "", value)


def metadata(pages, row):
    """Require an independent catalog entry and a matching short title page."""
    opening = []
    for _, body in pages[:9]:
        lines = [text(p) for p in body.iter() if p.tag.split('}')[-1] in ('p','h1','h2','h3')]
        opening.append(lines[:40])
    candidates = set()
    for lines in opening:
        for line in lines:
            m = re.match(r"^([^/／\n]{4,90})\s*[/／]\s*(?:[（(〔\[][^\]）)〕]{1,6}[\]）)〕])?"
                         r"([^著译譯编編；;/]{2,65}?)\s*著[；;。]", line)
            if not m:
                continue
            title, author = (v.strip() for v in m.groups())
            for page in opening:
                if (page is lines or not page or compact(page[0]) != compact(title)
                        or not any(compact(author)+"著" in compact(x) for x in page[1:5])):
                    continue
                old, new = compact(row["title"]), compact(title)
                if len(old) < 5 or not (0 <= len(new)-len(old) <= 4):
                    continue
                it = iter(new)
                if not all(c in it for c in old):
                    continue
                creators = [compact(x) for x in row["author"].split(",") if x.strip() not in ("等","等人")]
                translated = compact("".join(page[1:5]))
                if creators and all(x and x in translated and x not in compact(author) for x in creators) and re.search("[译譯]",translated):
                    candidates.add((title, author))
                elif new != old and compact(row["author"]) == compact(author):
                    candidates.add((title, row["author"]))
    if len(candidates) == 1:
        title, author = candidates.pop()
        if not re.search("[?�？]",title+author):
            return dict(title=title,author=author)
    return {}


def apply_metadata(package, docs, row, changed):
    meta = package.find("{*}metadata")
    old = row["title"]
    row.update(row["correction"])
    if old == row["title"] and len(meta.findall("{*}creator")) <= 1:
        from sota_folio.authors import set_author
        set_author(meta, row["author"])
        return
    meta.find("{*}title").text = row["title"]
    creators = meta.findall("{*}creator")
    creators[0].text = row["author"]
    for creator in creators[1:]:
        meta.remove(creator)
    for name, tree in docs.items():
        for key in ("{*}head/{*}title","{*}docTitle/{*}text"):
            node = tree.find(key)
            if node is not None and compact(node.text or "") == compact(old):
                node.text = row["title"]
                changed.add(name)


def numbered_notes(paras):
    """Only expand truncated digits within a continuous, independently anchored list."""
    for j,p in enumerate(paras):
        if text(p) not in ("注释","註釋","Notes","Endnotes"):
            continue
        group = []
        for n,node in enumerate(paras[j+1:j+100],1):
            m = NUMBER.match(node.text or (node[0].text if len(node) else "") or "")
            if not m or m[1] not in (str(n),str(n)[0]) or len(text(node)) < 5:
                break
            group.append((node,m[1]))
        if len(group) >= 10 and group[-1][1] == str(len(group)):
            yield group


def restore_run(name, paras, endname, group, plan):
    """Restore a run of lost superscripts bounded by legible reference numbers."""
    def href(a,b,key):
        return quote(posixpath.relpath(b,posixpath.dirname(a)))+"#"+key
    for i,p in enumerate(paras):
        if len(p) or len(list(MARK.finditer(p.text or ""))) < 3 or not i:
            continue
        prev = paras[i-1]
        if text(prev) == "o" and i>1:
            prev = paras[i-2]
        if not len(prev) or not re.fullmatch(r"[0-9]{1,2}",text(prev[-1])) or prev[-1].tag.split("}")[-1] not in ("span","sup"):
            continue
        start = int(text(prev[-1]))
        found = []
        boundary = None
        for part in paras[i:i+6]:
            if len(part):
                if (not len(part[0]) and part[0].tag.split("}")[-1]=="sup" and (part.text or "").endswith("。】")
                        and text(part[0]) == str(start+len(found)+1)[-1]):
                    found.append((part,None))
                    if len(part)>1 and part[1].tag.split("}")[-1]=="sup":
                        boundary = text(part[1])
                break
            found.extend((part,m.start(1)) for m in MARK.finditer(part.text or ""))
        stop = start+len(found)+1
        if not start or stop>len(group) or boundary != str(stop):
            continue
        nums = range(start+1,stop)
        if any("folio-ref-"+str(n) in plan.ids[name] or "folio-note-"+str(n) in plan.ids[endname]
               or group[n-1][0].get("id") or group[n-1][0].find(".//{*}a") is not None for n in nums):
            continue
        for num,(part,index) in reversed(list(zip(nums,found))):
            note = group[num-1][0]
            nid,rid = "folio-note-"+str(num),"folio-ref-"+str(num)
            ns = part.tag[:-1]
            if index is None:
                part.text = part.text[:-1]
                sup = part[0]
                sup.text = None
            else:
                sup = ET.Element(ns+"sup")
                sup.tail = part.text[index+1:]
                part.text = part.text[:index]
                part.insert(0,sup)
            ET.SubElement(sup,ns+"a",id=rid,href=href(name,endname,nid)).text = f"[{num}]"
            note.set("id",nid)
            ET.SubElement(note,note.tag[:-1]+"a",href=href(endname,name,rid)).text = " ↩"
            plan.ids[name].add(rid)
            plan.ids[endname].add(nid)
        return len(found)
    return 0


def inspect(plan, order, meta, row):
    pages = [(name,plan.docs[name].find("{*}body")) for name in order if name in plan.docs]
    pages = [(n,b) for n,b in pages if b is not None]
    row.update(correction={}, editorial=[], cautions=[])
    if row.get("format") not in ("AZW3","KFX","EPUB"):
        return
    change = metadata(pages,row)
    creators = meta.findall("{*}creator")
    if change and creators and len(meta.findall("{*}title")) == 1:
        if any(c.attrib or len(c) for c in creators):
            row["cautions"].append("Review creator roles against title page · "+change["author"])
        else:
            row["correction"] = change
            row["editorial"].append("Title page and catalog agree · "+change["title"]+" · "+change["author"])
    counts = {}
    history = []
    history_all = []
    for name,body in checked(pages):
        def record(label,count):
            if count:
                counts[label] = counts.get(label,0)+count
                plan.edited.add(name)
        if "missingNotes" in plan.ids[name]:
            box = body.find(".//*[@id='missingNotes']")
            if box is not None and re.search("缺[文注]|未收录",text(box)):
                row["cautions"].append("Existing missing-note notice · "+name)
        paras = body.findall(".//{*}p")
        for group in numbered_notes(paras):
            for prev,previous in reversed(history[-8:]):
                total = restore_run(prev,previous,name,group,plan)
                if total:
                    plan.edited.add(prev)
                    record("restored note links with returns",total)
                    break
            for num,(node,label) in enumerate(group,1):
                if label != str(num) and node.text:
                    node.text = re.sub(r"^\s*\d+",str(num),node.text)
                    record("corrected endnote numbers",1)
            history.clear()
        history.append((name,paras))
        history_all.append((name,paras))
    for name,paras in history_all:
        for p in paras:
            if p.text and "�" in p.text and p.text.count("�") >= 3 and p.text.count("�")*20 >= len(p.text):
                row.setdefault("damaged_text", []).append(name)
            if len(p) or not p.text or len(p.text)<16:
                continue
            if "。。" in p.text:
                p.text,k = re.subn(r"(?<=["+HAN+r"”》])。。(?!。)(?=["+HAN+r"])", "。",p.text)
                if k:
                    plan.edited.add(name)
                    counts["doubled full stops removed"] = counts.get("doubled full stops removed",0)+k
            if "□" in p.text or "�" in p.text:
                if re.search(r"。□["+HAN+r"]|["+HAN+r"]�["+HAN+r"]",p.text):
                    row["cautions"].append("Possible OCR gap · "+name)
    row["cosmetic"] = bool(counts) and set(counts)=={"doubled full stops removed"}
    row["editorial"].extend(f"{v} {k}" for k,v in counts.items())
    row["cautions"] = list(dict.fromkeys(row["cautions"]))[:10]


def update_header(source, new, correction):
    """Replace UTF-8 bibliographic fields in existing KF8 padding, never shift records."""
    import struct
    data = bytearray(source.read_bytes())
    start, end = (struct.unpack_from(">I", data, pos)[0] for pos in (78,86))
    raw = data[start:end]
    def integer(pos):
        return struct.unpack_from(">I",raw,pos)[0]
    base = 16+integer(20)
    offset, size = integer(84), integer(88)
    if (integer(36)!=8 or integer(28)!=65001 or raw[base:base+4]!=b"EXTH"
            or offset < base+integer(base+4) or offset+size>len(raw)
            or any(raw[offset+size:]) or any(raw[base+integer(base+4):offset])):
        raise ValueError("Unsupported AZW3 metadata layout. Original kept.")
    records = []
    pos = base+12
    for _ in range(integer(base+8)):
        kind, length = struct.unpack_from(">II",raw,pos)
        if length<8 or pos+length>base+integer(base+4):
            raise ValueError("Invalid metadata record.")
        if kind not in (100,503):
            records.append(raw[pos:pos+length])
        pos += length
    title = correction["title"].encode()
    for kind, value in [(100,correction["author"].encode()),(503,title)]:
        records.append(struct.pack(">II",kind,8+len(value))+value)
    payload = b"".join(records)
    payload += bytes(-len(payload)%4)
    metadata = b"EXTH"+struct.pack(">II",12+len(payload),len(records))+payload
    if base+len(metadata)+len(title)+2>len(raw):
        raise ValueError("Insufficient AZW3 metadata space. Original kept.")
    struct.pack_into(">II",raw,84,base+len(metadata),len(title))
    raw[base:] = (metadata+title).ljust(len(raw)-base,b"\0")
    data[start:end] = raw
    new.write_bytes(data)
