"""Reader-friendly EPUB cleanup; conservative promotion and paragraph repair rules."""
from sota_folio.marks import SITE_HOSTS, DOWNLOAD_DATE, stamp_date, known_notice, exact_match
from sota_folio.cancellation import checked
from sota_folio.images import marker_symbol, INLINE_SYMBOLS
from pathlib import Path,PurePosixPath
from zipfile import ZipFile,ZIP_DEFLATED
from urllib.parse import urlsplit,unquote
import re,copy,html,xml.etree.ElementTree as ET
import tinycss2
from sota_folio.convert.epub.repair import (
    decode_library_field, pdf_title, open_package, parse_book_xml, recover_missing_resources, repair_content_tree,
    repair_images, repair_citations, repair_links, repair_resource_paths, restore_cover_links, restore_navigation,
)
XHTML='http://www.w3.org/1999/xhtml'
ET.register_namespace('',XHTML)
READER_CSS='''body{margin:5%}p{text-align:justify!important;text-indent:1.5em!important;margin:0 0 .7em!important}li p,td p,th p,blockquote p,figcaption p,.noindent{text-indent:0!important}img,svg{max-width:100%;height:auto}pre{white-space:pre-wrap}table{border-collapse:collapse;max-width:100%}td,th{padding:.25em .4em;border:1px solid}'''
FONT_EXT={'.ttf','.otf','.woff','.woff2'}
AD_HOSTS=SITE_HOSTS|{'doubleclick.net','googleadservices.com','googlesyndication.com'}
AD_CLASSES={'advertisement','ad-banner','adsbygoogle','sponsored-content','promo-banner','advertising-banner'}

def tag(node):return node.tag.rsplit('}',1)[-1] if isinstance(node.tag,str) else ''
def text(node):return ''.join(node.itertext())
def reference(base,url):
    u=urlsplit(url)
    if u.scheme or u.netloc:return None
    import posixpath
    path=unquote(u.path)
    return posixpath.normpath(posixpath.join(posixpath.dirname(base),path)) if path else base

def ad_link(url):
    host=(urlsplit(url).hostname or '').casefold()
    return any(host==h or host.endswith('.'+h) for h in AD_HOSTS)

def promotional(node, kept=()):
    if tag(node) in {'html','body','head'}:return False
    label=(node.get('aria-label','')+' '+node.get('alt','')).strip().casefold()
    classes=set((node.get('class','')+' '+node.get('id','')).casefold().split())
    if classes & AD_CLASSES or label in {'advertisement','advertising','sponsored advertisement'}:return True
    if tag(node)=='img' and not node.get('data-src'):
        return node.get('width') in {'0','1'} and node.get('height') in {'0','1'}
    return False

def notice_blocks(tree, kept=(), marker=""):
    """Only complete, text-only blocks qualify. Preserve notes, artwork and links' targets.

    An EPUB has no page margins, so a notice from an unknown site may be a citation.
    """
    result = set()
    def plain(node):
        if tag(node) not in {'p','div','aside','footer'}:
            return ""
        if any(tag(n) not in {'a','span','em','i','b','strong','small','br','u','font'}
               for n in node.iter() if n is not node):
            return ""
        return text(node).strip()

    def visit(parent):
        if tag(parent) in {'head','nav','table','figure','pre','code','math','blockquote','ol','ul'}:
            return
        if re.search(r'\b(?:footnote|endnote|reference|bibliography|citation)\b',parent.get('class',''),re.I):
            return
        nodes=list(parent)
        for i,node in enumerate(nodes):
            value=plain(node)
            key="".join(value.split()).casefold()
            if key in kept:
                continue
            if value and (known_notice(value) or key in SITE_HOSTS or exact_match(value, marker)):
                result.add(node)
                if known_notice(value):
                    for j in (i-1,i+1):
                        if 0 <= j < len(nodes):
                            date=plain(nodes[j])
                            if (stamp_date(date) or DOWNLOAD_DATE.fullmatch(date)) and "".join(date.split()).casefold() not in kept:
                                result.add(nodes[j])
            elif tag(node) in {'body','main','article','div','section','footer','header','aside'}:
                visit(node)
    visit(tree)
    return result


def _drop_type(d, reader, keep_fonts, kfx, preserve_scale):
    if keep_fonts or not (reader or kfx):
        return False
    if d.lower_name=='font-family':
        return True
    if reader and d.lower_name=='font-size' and preserve_scale:
        value=tinycss2.serialize(d.value).strip().lower()
        # Keep the hierarchy scalable, independent of the reader's chosen face.
        if re.fullmatch(r'(?:\d*\.)?\d+(?:em|rem|%)|larger|smaller|small|large|x-large',value):
            return False
        match=re.fullmatch(r'(\d*\.?\d+)(px|pt)',value)
        if match:
            unit=16 if match[2]=='px' else 12
            size=float(match[1])/unit
            if .65<=size<=2.5:
                d.value=tinycss2.parse_component_value_list(f'{size:.3g}rem')
                return False
    return reader and d.lower_name in {'font-size','line-height'}


def clean_css(source,reader=True,keep_fonts=False,kfx=False,preserve_scale=False):
    def declarations(tokens):
        out=[]
        for d in tinycss2.parse_declaration_list(tokens,skip_comments=True,skip_whitespace=True):
            if d.type!='declaration':continue
            if (reader or kfx) and not keep_fonts and d.lower_name=='font':
                value=tinycss2.serialize(d.value)
                if re.search(r'\b(?:bold|bolder|[6-9]00)\b',value):out.append('font-weight:bold;')
                if re.search(r'\b(?:italic|oblique)\b',value):out.append('font-style:italic;')
                continue
            if _drop_type(d,reader,keep_fonts,kfx,preserve_scale):continue
            out.append(d.serialize()+';')
        return ''.join(out)
    result=[]
    for rule in tinycss2.parse_stylesheet(source,skip_comments=True,skip_whitespace=True):
        if rule.type=='at-rule':
            if (reader or kfx) and not keep_fonts and rule.lower_at_keyword=='font-face':continue
            if rule.content is not None and rule.lower_at_keyword in {'media','supports','layer'}:
                result.append('@'+rule.at_keyword+' '+tinycss2.serialize(rule.prelude)+'{'+clean_css(tinycss2.serialize(rule.content),reader,keep_fonts,kfx,preserve_scale)+'}')
            else:result.append(rule.serialize())
        elif rule.type=='qualified-rule':result.append(tinycss2.serialize(rule.prelude)+'{'+declarations(rule.content)+'}')
    return ''.join(result)

def _append_text(parent,value):
    if len(parent):parent[-1].tail=(parent[-1].tail or '')+value
    else:parent.text=(parent.text or '')+value

def _last_text(node):
    for child in reversed(list(node)):
        if child.tail:return child,'tail'
        found=_last_text(child)
        if found:return found
    return (node,'text') if node.text else None

def _read_note_icons(samples):
    """Check only a bounded set of repeated, unlabelled icon candidates offline."""
    if not samples:
        return {}
    import pymupdf as fitz
    from sota_folio.pdf.scanner import local_ocr
    images = []
    found = {}
    with fitz.open() as doc:
        for data in checked(samples):
            try:
                page = doc.new_page(width=200, height=120)
                page.insert_image(fitz.Rect(60,20,140,100), stream=data)
            except (ValueError, RuntimeError, fitz.mupdf.FzErrorBase):
                continue
            images.append((len(doc), data))
        try:
            rows = local_ocr(doc, [i for i,_ in images], 'zh-Hans-CN',
                             minimum_characters=1, engine='paddle')
        except (OSError, ValueError, RuntimeError, fitz.mupdf.FzErrorBase):
            return {}
        for i, data in images:
            label = ''.join(row['text'] for row in rows.get(i, ())).strip()
            if label in ('注','註','译','譯','注释','註釋','脚注','腳註') or label in ('?', '？', '※', '†', '‡'):
                found[data] = label
    return found


def _join_note_runs(body, markers, stats):
    """Boko wraps one interrupted paragraph in a div containing p, icon, p, ..."""
    for box in list(body.iter()):
        if tag(box) != 'div' or len(box) < 2:
            continue
        children = list(box)
        def marker(node):
            return node in markers or (tag(node) == 'a' and len(node) == 1
                    and node[0] in markers and not (node.text or '').strip())
        if not any(marker(n) for n in children) or not any(tag(n)=='p' for n in children):
            continue
        if any((n.tail or '').strip() or not marker(n) and (
                tag(n)!='p' or re.search('heading|caption|title|verse', n.get('class',''), re.I)
                or any(tag(el) in ('figure','table','div','math') for el in n.iter()))
               for n in children) or (box.text or '').strip():
            continue
        # A div containing independent paragraphs is a section, not a single run.
        if any(tag(a)==tag(b)=='p' for a,b in zip(children,children[1:])):
            continue
        box.tag = '{'+XHTML+'}p'
        box.text = None
        for i,n in enumerate(children):
            n.tail = None
            if tag(n)=='p':
                n.tag = '{'+XHTML+'}span'
                for attr in ('class','style'):
                    n.attrib.pop(attr,None)
                n.text = (n.text or '').lstrip()
                if len(n):
                    n[-1].tail = (n[-1].tail or '').rstrip()
                else:
                    n.text = n.text.rstrip()
            elif i and tag(n)=='a' and n.get('href'):
                prev = children[i-1]
                if (len(prev) and tag(prev[-1])=='a' and not text(prev[-1]).strip()
                        and prev[-1].get('href') == n.get('href')
                        and all(tag(x) in ('a','span') and not x.get('id') and not x.get('name')
                                for x in prev[-1].iter())):
                    prev.remove(prev[-1])
        stats['note_runs_joined'] = stats.get('note_runs_joined',0)+1


def replace_note_icons(trees, files, stats, *, join=True, kfx=False):
    """Replace small note graphics in prose while keeping links and anchors."""
    from collections import Counter
    from io import BytesIO
    from PIL import Image
    counts = Counter(reference(name, n.get('src','')) for name, tree in trees.items()
                     for n in tree.iter() if tag(n) == 'img')
    sizes = {}
    unlabeled = Counter()
    dimensions = Counter()
    shape = {}
    linked_icons = set()
    for name, tree in checked(trees.items()):
        linked_icons.update(files[src] for a in tree.iter() if tag(a)=='a' and '#' in a.get('href','')
                            and not urlsplit(a.get('href')).scheme for child in a if tag(child)=='img'
                            and (src:=reference(name, child.get('src',''))) in files)
        for img in tree.iter():
            if tag(img) != 'img' or not img.get('src'):
                continue
            src = reference(name, img.get('src'))
            if src not in files:
                continue
            if src not in sizes:
                try:
                    with Image.open(BytesIO(files[src])) as image:
                        sizes[src] = image.size
                except (ValueError, OSError, Image.DecompressionBombError):
                    sizes[src] = (0, 0)
            w, h = sizes[src]
            alt = (img.get('alt') or img.get('title') or '').strip()
            if (6 <= max(w,h) <= 96 and .36*h <= w <= 1.45*h
                    and (files[src] in linked_icons or alt in ('', '原书插图', '原書插圖', 'Original book illustration'))):
                unlabeled[files[src]] += 1
                dimensions[w, h] += 1
                shape[files[src]] = (w, h)
    def recurring(w, h):
        # Rounding the same PDF icon can add or remove one pixel at either edge.
        return sum(dimensions[x,y] for x in range(w-1,w+2) for y in range(h-1,h+2)) >= 3
    guesses = {data: marker_symbol(data) for data in checked(unlabeled) if recurring(*shape[data])}
    guesses.update(_read_note_icons([data for data, _ in unlabeled.most_common(16)
                                     if not guesses.get(data) and (recurring(*shape[data]) or data in linked_icons)]))
    removed = set()
    for name, tree in checked(trees.items()):
        body = tree.find('{*}body')
        if body is None:
            continue
        # Some KFX readers export bare images directly between paragraph siblings.
        wrapped = {}
        for parent in list(body.iter()):
            if tag(parent) not in ('body','section','div'):
                continue
            children = list(parent)
            for i, node in enumerate(children[1:-1], 1):
                if (tag(node) == 'img' and tag(children[i-1]) == tag(children[i+1]) == 'p'
                        and not (node.tail or '').strip() and not (children[i-1].tail or '').strip()):
                    src = reference(name, node.get('src',''))
                    if src in sizes and (recurring(*sizes[src]) or node.get('alt') in INLINE_SYMBOLS):
                        wrapper = ET.Element('{'+XHTML+'}figure')
                        parent[i] = wrapper
                        wrapper.append(node)
                        wrapped[wrapper] = (parent, i, node)
        parents = {child: node for node in body.iter() for child in node}
        blocks = set()
        markers = set()
        for img in list(body.iter()):
            if tag(img) != 'img' or not img.get('src'):
                continue
            src = reference(name, img.get('src'))
            if src not in files:
                continue
            chain = []
            node = img
            while node in parents:
                node = parents[node]
                chain.append(node)
            if any(tag(n) in ('nav','table','math','svg','code','pre','aside','figcaption')
                   or re.search(r'equation|formula|mathml|cover', n.get('class',''), re.I) for n in [img]+chain):
                continue
            block = next((n for n in chain if tag(n) in ('p','figure','div')), None)
            if block is None:
                continue
            alt = (img.get('alt') or img.get('title') or '').strip()
            explicit = re.fullmatch(r'[\[（(]?(?:注|註|脚注|腳註|注释|註釋|footnote|endnote|note)[)）\]]?', alt, re.I)
            reference_link = any(tag(n) == 'a' and '#' in n.get('href','')
                                 and not urlsplit(n.get('href')).scheme for n in chain)
            semantic = any(re.search(r'noteref|footnote|endnote|note[-_]?ref', ' '.join(
                n.get(k,'') for k in ('role','class','{http://www.idpf.org/2007/ops}type')), re.I)
                           for n in [img]+chain if n is not body)
            w, h = sizes[src]
            if not (6 <= max(w,h) <= 96 and .36*h <= w <= 1.45*h):
                continue
            generic = alt in ('', '原书插图', '原書插圖', 'Original book illustration')
            symbol = alt if alt in INLINE_SYMBOLS else None
            if generic or reference_link and not (symbol or explicit):
                guess = guesses.get(files[src])
                if guess in INLINE_SYMBOLS:
                    symbol = guess
                elif guess:
                    explicit = alt = guess
            note = explicit or (generic and semantic)
            isolated = not text(block).strip()
            repeated = counts[src] >= 3 or unlabeled[files[src]] >= 3
            if not repeated and generic and recurring(w,h) and (note or symbol):
                repeated = True
            # Dimensions alone cannot establish that different glyphs mean the same thing.
            if not (note or symbol or (generic and (repeated or reference_link))):
                continue
            if not isolated and re.search(r'[=+∑∫√<>]', text(block)) and not note:
                continue
            if not isolated and not (note or symbol):
                # Existing inline images survive EPUB/KF8, but KFX splits the paragraph.
                in_prose = tag(block) == 'p' and len(re.findall(r'[一-鿿A-Za-z]', text(block))) >= 3
                if not (kfx and repeated and in_prose) and not re.search(
                        r'display\s*:\s*block', img.get('style',''), re.I):
                    continue
            if isolated:
                parent = parents.get(block)
                if (not join or parent is None or any(tag(n) not in ('p','figure','div','a','span','sup','img')
                                                       for n in block.iter())
                        or sum(tag(n)=='img' for n in block.iter()) != 1):
                    continue
                pos = list(parent).index(block)
                if not pos or tag(parent[pos-1]) != 'p' or not text(parent[pos-1]).strip():
                    continue
                if not note:
                    # A centered ornament between complete paragraphs can be a section break.
                    prev = text(parent[pos-1]).rstrip()
                    following = parent[pos+1] if pos+1 < len(parent) else None
                    if (following is None or tag(following) != 'p' or not text(following).strip()
                            or re.search(r'[=+∑∫√<>]', prev + text(following))
                            or re.search('heading|title|caption|verse|note', following.get('class',''), re.I)
                            or len(prev) < 3 or re.search(r'[。！？.!?：:][”’」』）)]*$', prev)
                            or (block.tail or '').strip() or (parent[pos-1].tail or '').strip()
                            or not (repeated or reference_link or alt in INLINE_SYMBOLS)):
                        continue
                blocks.add(block)
            # Repetition and size alone cannot distinguish a note from a custom glyph.
            if not (note or symbol):
                img.set('style', 'display:inline!important;height:1em!important;width:auto;vertical-align:middle')
                stats['inline_graphics'] = stats.get('inline_graphics', 0) + 1
                continue
            chinese = re.search('[一-鿿]', alt or text(block)[:160] or text(parents[block])[:160])
            label = symbol or ('('+alt+')' if alt in ('译','譯') else '(註)' if '註' in alt else '(注)' if chinese else '(note)')
            ident = img.get('id')
            img.tag = '{'+XHTML+'}span'
            img.attrib.clear()
            if ident:
                img.set('id', ident)
            img.text = label
            markers.add(img)
            removed.add(src)
            key = 'inline_symbols' if symbol else 'inline_note_markers'
            stats[key] = stats.get(key,0)+1
        for wrapper, (parent, i, node) in wrapped.items():
            if wrapper not in blocks:
                parent[i] = node
        if markers and join:
            _join_note_runs(body, markers, stats)
        # A previous converter may have put the icon alone between two paragraphs.
        for block in reversed([n for n in body.iter() if n in blocks]):
            parent = parents[block]
            pos = list(parent).index(block)
            left = parent[pos-1]
            before = text(left).rstrip()
            right = parent[pos+1] if pos+1 < len(parent) else None
            parent.remove(block)
            block.tag = '{'+XHTML+'}span'
            for attr in ('class','style'):
                block.attrib.pop(attr, None)
            left.text = (left.text or '').rstrip() if not len(left) else left.text
            if len(left):
                left[-1].tail = (left[-1].tail or '').rstrip()
            for n in block.iter():
                if n.text and not n.text.strip():
                    n.text = None
                if n.tail and not n.tail.strip():
                    n.tail = None
            left.append(block)
            stats['note_positions_estimated'] = stats.get('note_positions_estimated', 0) + 1
            if (right is not None and tag(right)=='p' and not (block.tail or '').strip()
                    and not re.search(r'[。！？.!?：:][”’」』）)]*$', before)
                    and re.match(r'[一-鿿a-z，。、]' if not re.search(r'[（(][^）)]*$', before) else r'[一-鿿A-Za-z，。、]', text(right).lstrip())
                    and not re.search(r'heading|title|caption|verse|note',right.get('class',''),re.I)
                    and not any(tag(n) in ('img','table','math','br') for n in right.iter())):
                parent.remove(right)
                right.tag = '{'+XHTML+'}span'
                for attr in ('class','style'):
                    right.attrib.pop(attr, None)
                if right.text:
                    right.text = right.text.lstrip()
                if re.search(r'[a-zA-Z]$', before):
                    block.tail = ' '
                left.append(right)
                stats['paragraphs_joined'] = stats.get('paragraphs_joined',0)+1
    return removed


def clean_tree(tree,*,kfx=False,preserve_scale=False,reader=True,join=True,promotions=True,keep_fonts=False,stats=None,kept=(),marker=""):
    if stats is None:stats={}
    repair_content_tree(tree, stats)
    for k in ('promotional_blocks_removed','promotional_links_removed','paragraphs_joined','fonts_removed'):stats.setdefault(k,0)
    removed=[]
    notices = notice_blocks(tree, kept, marker) if promotions else set()
    for parent in list(tree.iter()):
        for child in list(parent):
            if tag(child) in {'script','iframe'} or child in notices or promotions and promotional(child, kept):
                removed.extend(n.get('src','') for n in child.iter() if tag(n)=='img')
                # Keep text following a removed element in its original position.
                tail=child.tail or '';index=list(parent).index(child)
                anchors=[n.get('id') for n in child.iter() if n.get('id')]
                parent.remove(child)
                for ident in anchors:
                    parent.insert(index,ET.Element('{'+XHTML+'}span',{'id':ident}));index+=1
                if index:parent[index-1].tail=(parent[index-1].tail or '')+tail
                else:parent.text=(parent.text or '')+tail
                stats['promotional_blocks_removed']+=1
                if child in notices:stats.setdefault('removed_notice_text',[]).append(text(child).strip()[:200])
                continue
            if tag(child)=='a' and promotions and (ad_link(child.get('href','')) or 'sponsored' in child.get('rel','').split()):
                child.attrib.pop('href',None);child.attrib.pop('rel',None);stats['promotional_links_removed']+=1
    for node in tree.iter():
        for attr in list(node.attrib):
            if attr == 'xmlns' or attr.startswith('{http://www.w3.org/2000/xmlns/}'):
                del node.attrib[attr]
                continue
            if attr.casefold().startswith('on'):del node.attrib[attr]
        if node.get('style'):
            styles=[]
            for d in tinycss2.parse_declaration_list(node.get('style'),skip_comments=True,skip_whitespace=True):
                if d.type=='declaration':
                    if (reader or kfx) and not keep_fonts and d.lower_name=='font':
                        value=tinycss2.serialize(d.value)
                        if re.search(r'\b(?:bold|bolder|[6-9]00)\b',value):styles.append('font-weight:bold;')
                        if re.search(r'\b(?:italic|oblique)\b',value):styles.append('font-style:italic;')
                    elif not(_drop_type(d,reader,keep_fonts,kfx,preserve_scale)):styles.append(d.serialize()+';')
            if styles:node.set('style',''.join(styles))
            else:node.attrib.pop('style',None)
        if kfx and not keep_fonts:node.attrib.pop('font-family',None)
        if tag(node)=='font' and (reader or kfx) and not keep_fonts:
            node.tag='{'+XHTML+'}span';node.attrib.pop('face',None);node.attrib.pop('size',None)
        if tag(node)=='style':node.text=clean_css(node.text or '',reader,keep_fonts,kfx,preserve_scale)
    if join:
        from sota_folio.pdf.text import join_text
        # Repair hard wraps within a paragraph without changing poetry/code/math.
        protected_nodes=set()
        for node in tree.iter():
            if node in protected_nodes or tag(node) in {'nav','table','li','aside','pre','figure','blockquote','code','math'} or re.search(
                    r'note|poem|verse|caption|reference',node.get('class',''),re.I):
                protected_nodes.add(node)
                protected_nodes.update(node)
        for paragraph in tree.iter():
            if paragraph in protected_nodes:continue
            if tag(paragraph)!='p' or re.search(r'note|poem|verse|caption',paragraph.get('class',''),re.I):continue
            if any(tag(n) in {'pre','code','math','svg'} for n in paragraph.iter()):continue
            for n in paragraph.iter():
                for attr in ('text','tail'):
                    value=getattr(n,attr)
                    if not value:continue
                    value,count=re.subn(r'([A-Za-z]{2,}[-¬\u00ad])[ \t]*\r?\n[ \t]*([a-z][A-Za-z]*)',
                                        lambda m: join_text(m[1],m[2],True),value)
                    setattr(n,attr,value)
                    stats['broken_words_joined']=stats.get('broken_words_joined',0)+count
        for parent in tree.iter():
            if tag(parent) not in {'body','div','section'}:continue
            if parent in protected_nodes:continue
            nodes=list(parent);i=0
            while i+1<len(nodes):
                a,b=nodes[i:i+2];left,right=text(a).rstrip(),text(b).lstrip()
                protected=a.get("data-vertical-source") or b.get("data-vertical-source") or a in protected_nodes or b in protected_nodes or any(n.get('id') or n.get('name') or tag(n) in {'img','math','table','pre','br'} for n in b.iter()) or any(tag(n) in {'img','math','table','pre','br'} for n in a.iter())
                special=any(re.search(r'note|poem|verse|caption|reference',n.get('class',''),re.I) for n in (a,b))
                discretionary=bool(re.search(r'[A-Za-z]{2,}[-¬\u00ad]$',left) and re.match(r'[a-z]',right))
                broken=bool(len(left)>=40 and not re.search(r'[.!?。！？:;：；][”’"\')]*$',left) and re.match(r'[a-z]',right))
                chinese=bool(len(left)>=24 and re.search(r'[\u3400-\u9fff，、]$',left)
                             and re.match(r'[\u3400-\u9fff]',right)
                             and not re.match(r'(?:第.{1,6}[章节篇]|[一二三四五六七八九十]+、)',right)
                             and (left.endswith(('，','、')) or a.get('data-source-pages') and b.get('data-source-pages')
                                  and a.get('data-source-pages')!=b.get('data-source-pages')))
                if tag(a)==tag(b)=='p' and left and right and not protected and not special and (discretionary or broken or chinese):
                    slot=_last_text(a)
                    if slot:
                        tail=getattr(slot[0],slot[1]).rstrip()
                        if discretionary and not join_text(left,right,True).startswith(left):
                            tail=tail[:-1]
                        setattr(slot[0],slot[1],tail)
                    _append_text(a,('' if discretionary or chinese else ' ')+(b.text or '').lstrip())
                    for child in list(b):a.append(child)
                    source_pages=set((a.get('data-source-pages','')+' '+b.get('data-source-pages','')).split())
                    if source_pages:a.set('data-source-pages',' '.join(sorted(source_pages,key=lambda s:int(s) if s.isdigit() else 0)))
                    a.tail=b.tail;parent.remove(b);nodes.pop(i+1);stats['paragraphs_joined']+=1
                else:i+=1
    return removed

def read_xml(data, name="document", stats=None):
    return parse_book_xml(data, name, stats, html=not name.lower().endswith(".ncx"))

PRIVATE = re.compile('[\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]')
BULLETS = {'\uf0b7':'•', '\uf0a7':'▪', '\uf0d8':'▸', '\uf099':'•', '\uf07a':'●'}


def list_glyph(font, ch):
    if font == 'symbol':
        return '•' if ch == '\uf0b7' else None
    if font == 'wingdings' and ch != '\uf0b7':
        return BULLETS.get(ch)
    return None


def repair_symbols(tree, path, stats, warnings):
    """Normalize list glyphs in visible text. Never rewrite IDs, URLs or style rules."""
    from collections import Counter
    missing = Counter()
    def repair(value, font):
        if not value or not PRIVATE.search(value):
            return value
        def symbol(match):
            ch = match[0]
            at_start = not value[:match.start()].strip()
            marker = list_glyph(font, ch)
            if not font and at_start and value[match.end():].strip() and value[match.end()].isspace():
                marker = BULLETS.get(ch)
            if marker:
                stats['portable_bullets'] = stats.get('portable_bullets', 0) + 1
                return marker
            missing[ord(ch)] += 1
            return '□'
        return PRIVATE.sub(symbol, value)

    def visit(node, inherited=False):
        if tag(node) in {'style','script','link','meta'}:
            return
        font = node.get('face', '') + ' ' + node.get('style', '')
        match = re.search(r'\b(wingdings|symbol)\b', font, re.I)
        known = match[1].lower() if match else inherited
        node.text = repair(node.text, known)
        for child in node:
            visit(child, known)
            child.tail = repair(child.tail, known)
    visit(tree)
    if missing:
        count = sum(missing.values())
        stats['unresolved_symbols'] = stats.get('unresolved_symbols', 0) + count
        codes = ', '.join(f'U+{c:04X} × {qty}' for c,qty in missing.most_common(16))
        warnings.append(f'{path}: marked {count} unknown symbol(s) with □. Check against the source ({codes}).')


def clean_epub(source,destination,*,keep_embedded_fonts=False,source_sections=None,writing_mode="auto",simplify_chinese=False,reader=True,join=True,promotions=True,optimize_images=True,portable_symbols=False,kfx=False,fallback_title=None,author_ocr=True,kept=(),marker=""):
    from sota_folio.files import staged_book
    from sota_folio.convert.epub.structure import validate_epub
    src,dest=Path(source).resolve(),Path(destination).resolve()
    if src==dest:raise ValueError('Save the cleaned EPUB as a separate file.')
    stats={};warnings=[]
    with ZipFile(src) as archive:
        files={n:archive.read(n) for n in checked(archive.namelist()) if not n.endswith('/')}
        package_path, pkg = open_package(files, stats, warnings)
        manifest = pkg.find('{*}manifest')
        if manifest is None or pkg.find('{*}spine') is None:
            raise ValueError(f'The EPUB package {package_path} is missing the manifest or reading order.')
        path_repairs = repair_resource_paths(files, {package_path: pkg}, reference)
        for item in manifest:
            if item.get('media-type') != 'application/x-dtbncx+xml':
                continue
            path = reference(package_path, item.get('href', ''))
            if path in files:
                before = stats.get('invalid_xml_characters_replaced', 0)
                ncx = parse_book_xml(files[path], path, stats)
                if stats.get('invalid_xml_characters_replaced', 0) > before:
                    files[path] = ET.tostring(ncx, encoding='utf-8', xml_declaration=True)
        items = list(manifest)
        trees = {}
        for item in checked(items):
            path = reference(package_path, item.get('href', ''))
            if item.get('media-type') in {'application/xhtml+xml', 'text/html'} and path in files:
                trees[path] = read_xml(files[path], path, stats)
        has_fonts = any(PurePosixPath(n.lower()).suffix in FONT_EXT for n in files)
        if not has_fonts:
            for tree in trees.values():
                body = tree.find('{*}body')
                if body is None:
                    continue
                for node in body.iter():
                    if tag(node) in {'script','style','code','pre','math','svg'}:
                        continue
                    for attr in ('text','tail'):
                        original = getattr(node, attr)
                        if not original or not re.search('[\ue000-\uf8ff]', original):
                            continue
                        value = repair_legacy_readings(original)
                        if value != original:
                            setattr(node, attr, value)
                            stats['legacy_readings_repaired'] = stats.get('legacy_readings_repaired',0)+1
            if stats.get('legacy_readings_repaired'):
                warnings.append('Normalized legacy Chinese characters or pinyin. Check inferred pronunciation against the source.')
        if portable_symbols or not has_fonts:
            for path,tree in trees.items():
                repair_symbols(tree, path, stats, warnings)
            if stats.get('portable_bullets'):
                warnings.append(f"Restored {stats['portable_bullets']} portable list marker(s).")
            for path,data in checked(list(files.items())):
                if path.lower().endswith(('.svg','.ncx')) and (PRIVATE.search(data.decode('utf8','ignore')) or b'&#' in data):
                    graphic = parse_book_xml(data,path,stats)
                    if PRIVATE.search(text(graphic)):
                        repair_symbols(graphic,path,stats,warnings)
                        files[path] = ET.tostring(graphic,encoding='utf-8',xml_declaration=True)
        keep_fonts=any(PRIVATE.search(text(t)) for t in trees.values())
        keep_fonts = keep_fonts or any(name.endswith('.svg') and (b'@font-face' in data or any(0xe000<=ord(c)<=0xf8ff for c in data.decode('utf-8',errors='replace'))) for name,data in files.items())
        if kfx:
            if keep_fonts and not keep_embedded_fonts:
                warnings.append('Private-use symbols may need publisher fonts. Check symbols or enable Keep embedded fonts.')
            keep_fonts=bool(keep_embedded_fonts)
        elif keep_fonts:warnings.append('Private-use characters detected; font resources retained to protect symbols.')
        removed_images = replace_note_icons(trees, files, stats, join=join, kfx=kfx)
        if stats.get('note_positions_estimated'):
            warnings.append(f"Check {stats['note_positions_estimated']} marker positions inferred from paragraph breaks. Convert the original PDF for precise placement.")
        if simplify_chinese:
            from .chinese import convert_tree, simplify
            count = convert_tree(pkg, 'opf')
            for tree in checked(trees.values()):
                count += convert_tree(tree, 'html')
            for item in manifest:
                if item.get('media-type') == 'application/x-dtbncx+xml':
                    path = reference(package_path, item.get('href', ''))
                    if path in files:
                        ncx = parse_book_xml(files[path], path, stats)
                        count += convert_tree(ncx, 'ncx')
                        files[path] = ET.tostring(ncx, encoding='utf-8', xml_declaration=True)
            marker = simplify(marker)
            kept = {simplify(value) for value in kept}
            stats['simplified_characters'] = count
        path_repairs += repair_resource_paths(files, trees, reference)
        if promotions:
            # Missing share banners are not missing illustrations. Never infer this from size.
            for doc,tree in trees.items():
                for parent in tree.iter():
                    for i,node in reversed(list(enumerate(parent))):
                        if tag(node)!='img' or node.get('id') or node.get('data-src') or node.get('srcset'):
                            continue
                        src=node.get('src','')
                        if not re.fullmatch(r'(?:[./\w-]+/)?书籍分享微(?:信)?[A-Za-z0-9_-]{4,40}\.(?:jpe?g|png)',src,re.I):
                            continue
                        if node.get('alt','').strip() not in ('','图像','圖片','图片') or reference(doc,src) in files:
                            continue
                        if i:parent[i-1].tail=(parent[i-1].tail or '')+(node.tail or '')
                        else:parent.text=(parent.text or '')+(node.tail or '')
                        parent.remove(node)
                        stats['missing_share_banners_removed']=stats.get('missing_share_banners_removed',0)+1
        image_fixes = repair_images(files, trees, manifest, package_path, reference)
        missing_inline = sum(fix['kind'] == 'missing_inline_image' for fix in image_fixes)
        if missing_inline:
            warnings.append(f'{missing_inline} inline image(s) missing in the source. Omitted broken placeholders. See the report for filenames.')
        if source_sections is not None:
            from sota_folio.convert.checks import source_section
            paths = {item.get("id"): reference(package_path, item.get("href", "")) for item in manifest}
            for ref in checked(pkg.find("{*}spine")):
                path = paths.get(ref.get("idref"))
                if path in trees:
                    source_sections[path] = source_section(trees[path], promotions, kept, marker)
        if writing_mode not in ("auto", "vertical-rl", "horizontal-tb"):
            raise ValueError("Invalid output text layout")
        if writing_mode != "auto":
            spine = pkg.find("{*}spine")
            meta = pkg.find("{*}metadata")
            if spine is None or meta is None:
                raise ValueError("Missing EPUB spine or metadata")
            spine.set("page-progression-direction", "rtl" if writing_mode == "vertical-rl" else "ltr")
            for node in meta.findall("{*}meta"):
                if node.get("name") == "primary-writing-mode":
                    meta.remove(node)
            ET.SubElement(meta, meta.tag.removesuffix("data"), {"name": "primary-writing-mode", "content": writing_mode})
        preserve_scale = writing_mode != "auto" or any(
            b"vertical-rl" in data or b"vertical-lr" in data or b"data-vertical-source" in data
            for path,data in files.items() if path.endswith((".css",".xhtml",".html",".opf"))
        )
        remaining=set();empty_docs=set()
        for name,tree in checked(trees.items()):
            before=stats.get('promotional_blocks_removed',0)
            removed_images.update(reference(name,url) for url in clean_tree(tree,kfx=kfx,preserve_scale=preserve_scale,reader=reader,join=join,promotions=promotions,kept=kept,marker=marker,keep_fonts=keep_fonts,stats=stats) if url)
            body=tree.find('{*}body')
            if (body is not None and not text(body).strip() and not any(tag(n) in {'img','svg','math','table'} for n in body.iter())
                    and stats.get('promotional_blocks_removed',0)>before):empty_docs.add(name)
            for node in tree.iter():
                for attr in ('src','href','{http://www.w3.org/1999/xlink}href'):
                    if node.get(attr):remaining.add(reference(name,node.get(attr)))
            if writing_mode != "auto":
                # Page progression is independent of inline Unicode text direction.
                for root in (tree, body):
                    if root is not None:
                        inline = re.sub(r"(?i)(?:^|;)\s*(?:-(?:webkit|epub)-)?writing-mode\s*:[^;]*", "", root.get("style", ""))
                        root.set("style", inline.rstrip("; ") + ";" + "".join(
                            f"{prefix}writing-mode:{writing_mode} !important;"
                            for prefix in ("-webkit-", "-epub-", "")))
            if reader:
                head=tree.find('{*}head')
                if head is not None:
                    style=ET.SubElement(head,'{'+XHTML+'}style');style.text=READER_CSS
                    if writing_mode=="vertical-rl":
                        style.text+="p{margin:0 0 0 .35em!important}p.verse{margin:0 .7em 0 .2em!important;text-indent:0!important}"
                    elif writing_mode=="horizontal-tb":
                        style.text+="p{margin:0 0 .35em!important;line-height:1.2!important}p.verse{margin:.7em 0 .2em!important;text-indent:0!important}"
            files[name]=ET.tostring(tree,encoding='utf-8',xml_declaration=True)
        metadata=pkg.find('{*}metadata')
        if metadata is None:raise ValueError(f'The EPUB package {package_path} is missing its metadata.')
        creator=metadata.find('{http://purl.org/dc/elements/1.1/}creator')
        if creator is None:creator=ET.SubElement(metadata,'{http://purl.org/dc/elements/1.1/}creator')
        if not(creator.text or '').strip():creator.text='Unknown'
        title = metadata.find('{http://purl.org/dc/elements/1.1/}title')
        if title is None:
            title = ET.SubElement(metadata, '{http://purl.org/dc/elements/1.1/}title')
        raw = (title.text or '').strip()
        if not raw or re.fullmatch(r'<[0-9a-fA-F\s]+>', raw) or re.match(r'(?i)^Microsoft Word\s*[-–—]', raw):
            title.text = pdf_title(raw, fallback_title or src.stem)
            stats['library_titles_repaired'] = 1
            warnings.append('Recovered the Library title. Verify it against the title page.')
        for person in metadata.findall('{http://purl.org/dc/elements/1.1/}creator'):
            raw = (person.text or '').strip()
            if raw and re.fullmatch(r'<[0-9a-fA-F\s]+>', raw):
                person.text = decode_library_field(raw, 'Unknown')
                stats['library_authors_repaired'] = stats.get('library_authors_repaired', 0) + 1
                warnings.append('Repaired encoded author metadata. Verify it against the title page.')
        from sota_folio.authors import pictures, recover, set_author, unknown
        credit = None
        if unknown(creator.text):
            paths = {i.get('id'): reference(package_path, i.get('href','')) for i in items}
            order = [paths.get(ref.get('idref')) for ref in pkg.findall('{*}spine/{*}itemref')]
            pages = [(n, trees[n].find('{*}body')) for n in order if n in trees]
            pages = [(n, body) for n, body in pages if body is not None]
            name, evidence = recover(metadata, pages, fallback_title or src.stem,
                (lambda: pictures(pkg, pages, paths, reference, files.__getitem__)) if author_ocr else None)
            if name:
                set_author(metadata, name)
                credit = dict(kind='author_recovered', author=name, evidence=evidence)
                stats['library_authors_repaired'] = 1
            elif evidence:
                warnings.append(evidence)
        if promotions and title is not None and title.text:
            short = collection_title(title.text, creator.text)
            if short != title.text:
                title.text = short
                stats['collection_title_cleaned'] = 1
        for item in checked(items):
            path=reference(package_path,item.get('href'))
            if item.get('media-type')=='text/css' and path in files:
                css=clean_css(files[path].decode('utf-8-sig'),reader,keep_fonts,kfx,preserve_scale)
                files[path]=css.encode('utf-8')
                for url in re.findall(r'url\([\s\'"]*([^\)\'"\s]+)',css):remaining.add(reference(path,url))
        for item in checked(items):
            path=reference(package_path,item.get('href'));font=PurePosixPath(path).suffix.lower() in FONT_EXT
            if (reader or kfx) and not keep_fonts and font or path in removed_images-remaining and 'cover-image' not in item.get('properties','').split():
                manifest.remove(item);files.pop(path,None)
                if font:stats['fonts_removed']=stats.get('fonts_removed',0)+1
        if empty_docs:
            removed_ids={item.get('id') for item in list(manifest) if reference(package_path,item.get('href')) in empty_docs}
            for item in list(manifest):
                if item.get('id') in removed_ids:manifest.remove(item)
            spine=pkg.find('{*}spine')
            for item in list(spine):
                if item.get('idref') in removed_ids:spine.remove(item)
            if not len(spine):raise ValueError('No book content remains after promotional cleanup; originals were kept.')
            for name in empty_docs:files.pop(name,None)
            for name,data in list(files.items()):
                if not name.endswith(('.xhtml','.html','.ncx')):continue
                tree=read_xml(data, name)
                changed=False
                for parent in list(tree.iter()):
                    for child in list(parent):
                        if tag(child)=='navPoint':
                            content=child.find('{*}content');href=content.get('src','') if content is not None else ''
                        elif tag(child)=='li':
                            link=child.find('{*}a');href=link.get('href','') if link is not None else ''
                        else:continue
                        if href and reference(name,href) in empty_docs:
                            index=list(parent).index(child)
                            nested=child.findall('{*}navPoint') if tag(child)=='navPoint' else child.findall('{*}ol/{*}li')
                            parent.remove(child)
                            for offset,node in enumerate(nested):parent.insert(index+offset,node)
                            changed=True
                if changed:files[name]=ET.tostring(tree,encoding='utf-8',xml_declaration=True)
            guide=pkg.find('{*}guide')
            if guide is not None:
                for item in list(guide):
                    if reference(package_path,item.get('href','')) in empty_docs:guide.remove(item)
            stats['promotional_documents_removed']=len(empty_docs)
        if 'META-INF/encryption.xml' in files and (reader or kfx) and not keep_fonts:
            encrypted=ET.fromstring(files['META-INF/encryption.xml'])
            for node in list(encrypted):
                ref=node.find('.//{*}CipherReference')
                if ref is not None and ref.get('URI') not in files:encrypted.remove(node)
            if len(encrypted):files['META-INF/encryption.xml']=ET.tostring(encrypted)
            else:files.pop('META-INF/encryption.xml')
        if optimize_images:
            from sota_folio.images import optimize_image
            for name,data in list(files.items()):
                if name.lower().endswith(('.jpg','.jpeg','.png')):files[name]=optimize_image(data)
        nav_paths = {reference(package_path, item.get('href')) for item in manifest
                     if 'nav' in item.get('properties', '').split()}
        indexes = {name: read_xml(data, name) for name,data in files.items() if name.endswith('.ncx')}
        # Reload only chapters whose navigation may have been changed by removal.
        if empty_docs:
            trees = {name: read_xml(files[name], name) for name in trees if name in files}
        path_repairs += repair_resource_paths(files, {**trees, **indexes}, reference)
        cover_repairs = restore_cover_links(files, trees, package_path, pkg, indexes, reference)
        missing_repairs, missing_pages = recover_missing_resources(
            files, trees, package_path, pkg, nav_paths, indexes, reference
        )
        # Legacy Adobe page maps can refer to pagination absent from this edition.
        # Retain real print anchors. Never redirect many pages to one chapter start.
        for item in list(manifest):
            if item.get('media-type') != 'application/oebps-page-map+xml':
                continue
            name = reference(package_path, item.get('href'))
            if name not in files:
                continue
            mapping = read_xml(files[name], name)
            ids = {path: {n.get('id') for n in tree.iter()} for path,tree in trees.items()}
            removed = 0
            for page in list(mapping):
                if tag(page) != 'page':
                    continue
                href = page.get('href','')
                try:
                    target = reference(name, href)
                    anchor = unquote(urlsplit(href).fragment)
                except ValueError:
                    target = None
                if target not in ids or (anchor and anchor not in ids[target]):
                    mapping.remove(page)
                    removed += 1
            if removed:
                if len(mapping):
                    files[name] = ET.tostring(mapping, encoding='utf-8', xml_declaration=True)
                else:
                    spine = pkg.find('{*}spine')
                    if spine.get('page-map') == item.get('id'):
                        spine.attrib.pop('page-map',None)
                    manifest.remove(item)
                    files.pop(name)
                stats['invalid_page_map_entries'] = stats.get('invalid_page_map_entries',0) + removed
                warnings.append(f'Ignored {removed} invalid print page references in {name}.')
        citations = repair_citations(files, trees, nav_paths, reference)
        for name in {fix['target_document'] for fix in citations}:
            files[name] = ET.tostring(trees[name], encoding='utf-8', xml_declaration=True)
        if citations:
            stats['citations_repaired'] = len(citations)
        repaired_links = repair_links(files, trees, nav_paths, indexes, reference, missing_pages)
        repairs = path_repairs + image_fixes + cover_repairs + missing_repairs + citations + repaired_links
        for name in {issue['document'] for issue in repairs}:
            tree = trees.get(name, indexes.get(name))
            if tree is not None:
                files[name] = ET.tostring(tree, encoding='utf-8', xml_declaration=True)
        restore_navigation(files, package_path, pkg, reference, stats, warnings)
        if path_repairs or any(f['kind'] == 'resource_path' for f in image_fixes):
            stats['resource_paths_repaired'] = len(path_repairs) + sum(f['kind'] == 'resource_path' for f in image_fixes)
        if missing_repairs:
            stats['missing_resources_handled'] = len(missing_repairs)
            gaps = sum(issue['kind'] in {'missing_section', 'missing_illustration'} for issue in missing_repairs)
            if gaps:
                warnings.append(f'Added {gaps} notice(s) for missing sections or illustrations. See the conversion report.')
            elif any(issue['kind'] != 'missing_guide_target' for issue in missing_repairs):
                warnings.append('Omitted unavailable optional files. See the conversion report.')
        if cover_repairs:
            stats['cover_repairs'] = len(cover_repairs)
            warnings.append('Recovered missing cover pages or broken cover links. See the conversion report.')
        if repaired_links:
            stats['broken_links_repaired'] = len(repaired_links)
            warnings.append(f'Handled {len(repaired_links)} broken internal link(s). See the conversion report for each change.')
        if credit:
            repairs.append(credit)
        files[package_path]=ET.tostring(pkg,encoding='utf-8',xml_declaration=True)
    with staged_book(dest,False,warnings) as output:
        with ZipFile(output,'w',compression=ZIP_DEFLATED) as z:
            z.writestr('mimetype','application/epub+zip',compress_type=0)
            for name,data in files.items():
                if name!='mimetype':z.writestr(name,data)
        validate_epub(output)
    if stats.get('invalid_xml_characters_replaced'):
        warnings.append(f"Replaced {stats['invalid_xml_characters_replaced']} invalid XML character(s) with U+FFFD.")
    if stats.get('html_documents_repaired'):
        warnings.append(f"Repaired malformed HTML markup in {stats['html_documents_repaired']} document(s).")
    if stats.get('duplicate_anchors_renamed'):
        warnings.append(f"Renamed {stats['duplicate_anchors_renamed']} duplicate anchors. Existing links keep their first target.")
    if stats.get('named_anchors_restored'):
        warnings.append(f"Restored {stats['named_anchors_restored']} legacy named anchor(s).")
    return dict(source=str(src),output=str(dest),output_bytes=dest.stat().st_size,cleanup=stats,warnings=warnings,repairs=repairs)







def repair_legacy_readings(value):
    """Restrict legacy encodings to recognizable contexts in fontless EPUBs."""
    value = value.replace("奕\ue844", "奕䜣")
    value = re.sub(r"(?<=[泷瀧]（)I\ue7b2ng(?=）)", "lóng", value)
    tones = str.maketrans({"\ue563":"ā", "\ue564":"á", "\ue565":"ǎ", "\ue566":"à"})
    return re.sub(r"(?<=[\u3400-\u9fff][（(])[a-zA-Zü]{0,3}[\ue563-\ue566](?:ng?|i|o)?(?=[）)])",
                  lambda m: m.group().translate(tones), value)


def collection_title(title, author):
    """Drop a repeated author and a sales blurb after a complete volume count."""
    match = re.fullmatch(r"([^：:]+)[：:](.+?[（(]全[一二三四五六七八九十百\d]+[册冊卷][）)])"
                         r"[（(](?:知名|著名|畅销|重磅|热销)[^（）()]{8,}[！!][）)]", title.strip())
    if match and match[1].strip() == author.strip() and author != "Unknown":
        return match[2].strip()
    promo = re.fullmatch(r"(.+?)[（(]([^()（）]{20,}[！!])[）)](\s*[（(][^（）()]{1,30}丛书[）)])?", title.strip())
    if (promo and author and author != "Unknown" and author in promo[2]
            and re.search(r"畅销书|畅销榜|重磅新作", promo[2])):
        return promo[1].strip() + (promo[3] or "")
    return title
