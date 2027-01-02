"""Offline DOCX, plain-text, Markdown and local HTML imports into EPUB."""
from sota_folio.cancellation import checked
from pathlib import Path
from zipfile import ZipFile,ZIP_DEFLATED
from urllib.parse import urlsplit,unquote
from datetime import datetime,timezone
import base64,mimetypes,re,uuid,xml.etree.ElementTree as ET
from sota_folio.convert.epub.cleanup import XHTML,READER_CSS,clean_tree,clean_css,reference,tag
from sota_folio.convert.epub.repair import clean_xml_text, parse_book_xml, repair_content_tree

W='http://schemas.openxmlformats.org/wordprocessingml/2006/main'
R='http://schemas.openxmlformats.org/officeDocument/2006/relationships'
DC='http://purl.org/dc/elements/1.1/'
OPF='http://www.idpf.org/2007/opf'

def q(name):return '{'+XHTML+'}'+name

def decode_text(data):
    if data.startswith((b'\xff\xfe',b'\xfe\xff')):return data.decode('utf-16')
    try:return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        import chardet
        match=chardet.detect(data)
        if not match.get('encoding') or match.get('confidence',0)<0.5:raise ValueError('Text encoding is uncertain. Save the source as UTF-8 and try again.')
        encoding = match['encoding'].lower()
        fallbacks = {'big5': 'big5hkscs', 'gb2312': 'gb18030', 'gbk': 'gb18030'}
        for codec in (encoding, fallbacks.get(encoding)):
            if codec is not None:
                try:
                    return data.decode(codec)
                except (UnicodeDecodeError, LookupError):
                    continue
        raise ValueError('Text encoding is uncertain. Save the source as UTF-8 and try again.') from None

class Assets:
    def __init__(self,root=None):self.files={};self.items=[];self.known={};self.root=Path(root).resolve() if root else None
    def add(self,data,suffix,mime=None):
        import hashlib
        suffix=suffix.lower();key=hashlib.sha256(data).hexdigest()
        if key in self.known:return self.known[key]
        if suffix in {'.emf','.wmf'}:raise ValueError('This Word picture needs an image fallback. Save it as PNG or SVG first.')
        if suffix=='.svg':
            svg=ET.fromstring(data)
            for node in svg.iter():
                if tag(node)=='script':raise ValueError('SVG scripts are not supported in book illustrations.')
                for attr in ('href','{http://www.w3.org/1999/xlink}href'):
                    href=node.get(attr,'')
                    if href and not href.startswith(('#','data:')):raise ValueError('SVG illustrations must contain their resources, without external links.')
        elif suffix!='.css':
            from PIL import Image
            from io import BytesIO
            try:
                with Image.open(BytesIO(data)) as image:image.verify()
            except Exception as error:raise ValueError('A referenced illustration is not a supported image.') from error
        if suffix in {'.jpg','.jpeg','.png'}:
            from sota_folio.images import optimize_image
            data=optimize_image(data)
        name='assets/asset'+str(len(self.items))+suffix
        self.files[name]=data;self.items.append((name,mime or mimetypes.guess_type(name)[0] or 'application/octet-stream'));self.known[key]=name
        return name
    def local(self,url,base):
        u=urlsplit(url)
        if u.scheme=='data':
            header,raw=url.split(',',1);mime=header[5:].split(';')[0]
            data=base64.b64decode(re.sub(r'\s+','',unquote(raw)),validate=True) if ';base64' in header else unquote(raw).encode()
            suffix=mimetypes.guess_extension(mime) or '.bin'
            return self.add(data,suffix,mime)
        if u.scheme or u.netloc:raise ValueError('A real image or stylesheet is still remote. Save the HTML as a complete local web page with its images; the converter does not download them.')
        path=(Path(base).parent/unquote(u.path)).resolve()
        if self.root is not None and not path.is_relative_to(self.root):raise ValueError('A resource lies outside the document folder. Copy its illustrations into that folder first.')
        if not path.is_file():raise ValueError('Missing document resource: '+str(path))
        return self.add(path.read_bytes(),path.suffix)

def html_document(markup,source,assets,stats,promotions=True):
    import html5lib
    tree=html5lib.parse(markup,treebuilder='etree',namespaceHTMLElements=True)
    clean_tree(tree,reader=False,join=False,promotions=promotions,stats=stats)
    for node in tree.iter():
        if tag(node)=='img':
            url=node.get('data-src') or node.get('src')
            if not url:raise ValueError('An illustration has no usable image source.')
            node.set('src',assets.local(url,source))
            for attr in ('srcset','data-src','loading'):node.attrib.pop(attr,None)
        elif tag(node)=='link' and 'stylesheet' in node.get('rel','').split():
            u=urlsplit(node.get('href',''))
            if u.scheme or u.netloc:node.tag=q('meta');node.attrib.clear();continue
            path=(Path(source).parent/unquote(u.path)).resolve()
            css=clean_css(decode_text(path.read_bytes()))
            def css_resource(match):
                import posixpath
                value=assets.local(match[1].strip(' \"\''),path)
                return 'url("'+posixpath.relpath(value,'assets')+'")'
            css=re.sub(r'url\(([^)]+)\)',css_resource,css)
            node.set('href',assets.add(css.encode(),'.css','text/css'))
    for parent in tree.iter():
        for child in list(parent):
            if tag(child)=='source':parent.remove(child) # local picture fallback image is already present
    return tree

def _relations(archive,part,stats):
    import posixpath
    rel=posixpath.join(posixpath.dirname(part),'_rels',posixpath.basename(part)+'.rels')
    if rel not in archive.namelist():return {}
    return {n.get('Id'):(n.get('Target'),n.get('TargetMode')=='External') for n in parse_book_xml(archive.read(rel),rel,stats)}

def docx_document(path,assets,stats):
    with ZipFile(path) as z:
        def read_part(name):
            return parse_book_xml(z.read(name), name, stats)

        root=read_part('word/document.xml')

        if root.findall('.//{http://schemas.openxmlformats.org/officeDocument/2006/math}oMath'):
            raise ValueError('This DOCX contains native Word equations. Export them as pictures or use the PDF source so equations are preserved.')
        if root.findall('.//{http://schemas.openxmlformats.org/drawingml/2006/chart}chart'):
            raise ValueError('This DOCX contains a chart without a standard picture import. Export charts as pictures or use the PDF source.')
        title=Path(path).stem;author='Unknown'
        if 'docProps/core.xml' in z.namelist():
            core=read_part('docProps/core.xml');title=core.findtext('{'+DC+'}title') or title;author=core.findtext('{'+DC+'}creator') or author
        tree=ET.Element(q('html'));head=ET.SubElement(tree,q('head'));ET.SubElement(head,q('title')).text=title;body=ET.SubElement(tree,q('body'))
        styles={}
        if 'word/styles.xml' in z.namelist():
            for style in read_part('word/styles.xml').findall('{'+W+'}style'):
                n=style.find('{'+W+'}name');styles[style.get('{'+W+'}styleId')]=n.get('{'+W+'}val','') if n is not None else ''
        number_formats={}
        if 'word/numbering.xml' in z.namelist():
            numbering=read_part('word/numbering.xml');abstract={a.get('{'+W+'}abstractNumId'):a for a in numbering.findall('{'+W+'}abstractNum')}
            for num in numbering.findall('{'+W+'}num'):
                a=num.find('{'+W+'}abstractNumId');node=abstract.get(a.get('{'+W+'}val')) if a is not None else None
                if node is not None:
                    number_formats[num.get('{'+W+'}numId')]={int(l.get('{'+W+'}ilvl')):l.find('{'+W+'}numFmt').get('{'+W+'}val') for l in node.findall('{'+W+'}lvl') if l.find('{'+W+'}numFmt') is not None}
        def append_text(parent,value):
            if len(parent):parent[-1].tail=(parent[-1].tail or '')+value
            else:parent.text=(parent.text or '')+value
        referenced = {node.get('{'+W+'}anchor') for node in root.iter('{'+W+'}hyperlink')}
        relationships = {}
        def inline(source,parent,part='word/document.xml'):
            if part not in relationships:
                relationships[part] = _relations(z,part,stats)
            rels=relationships[part]
            for child in source:
                name=child.tag.rsplit('}',1)[-1]
                # Moved text also appears at its new place, in moveTo.
                if name in {'pPr','rPr','del','moveFrom'}:continue
                if name=='t':append_text(parent,child.text or '')
                elif name=='noBreakHyphen':append_text(parent,'-')
                elif name=='tab':append_text(parent,'    ')
                elif name in {'br','cr'}:append_text(parent,' ')
                elif name=='hyperlink':
                    href='#'+child.get('{'+W+'}anchor') if child.get('{'+W+'}anchor') else rels.get(child.get('{'+R+'}id'),('',False))[0]
                    a=ET.SubElement(parent,q('a'),{'href':href});inline(child,a,part)
                elif name=='bookmarkStart':
                    ident=child.get('{'+W+'}name','')
                    if ident and (not ident.startswith('_') or ident in referenced):ET.SubElement(parent,q('span'),{'id':ident})
                elif name in {'footnoteReference','endnoteReference'}:
                    ident=name+'-'+child.get('{'+W+'}id');sup=ET.SubElement(parent,q('sup'));ET.SubElement(sup,q('a'),{'href':'#'+ident,'id':'ref-'+ident}).text=child.get('{'+W+'}id')
                elif name in {'drawing','pict'}:
                    embeds=[]
                    for n in child.iter():
                        if n.tag.rsplit('}',1)[-1] not in {'blip','svgBlip','imagedata'}:continue
                        rid=n.get('{'+R+'}embed') or n.get('{'+R+'}id')
                        if rid in rels and rid not in embeds:embeds.append(rid)
                    if not embeds and any(n.tag.rsplit('}',1)[-1] not in {'drawing','inline','extent','effectExtent','docPr','cNvGraphicFramePr','graphic','graphicData'} for n in child.iter()):
                        raise ValueError('A Word drawing has no standard picture fallback. Use a PDF source to preserve it.')
                    svg_ids=[rid for rid in embeds if rels[rid][0].lower().endswith('.svg')]
                    if svg_ids:embeds=svg_ids[:1]
                    for rid in embeds:
                        target,external=rels[rid]
                        if external:raise ValueError('A Word illustration is linked externally. Embed it in the DOCX first.')
                        name=reference(part,target);data=z.read(name);asset=assets.add(data,Path(name).suffix)
                        description=next((n.get('descr') or n.get('title') for n in child.iter() if n.get('descr') or n.get('title')),'Illustration')
                        ET.SubElement(parent,q('img'),{'src':asset,'alt':description})
                elif name=='sym':
                    from sota_folio.convert.epub.cleanup import list_glyph
                    font=child.get('{'+W+'}font','').casefold()
                    try:
                        code=int(child.get('{'+W+'}char',''),16)
                        glyph=chr(code+0xf000 if 0<=code<256 else code)
                    except (ValueError,OverflowError):
                        glyph=''
                    value=list_glyph(font,glyph)
                    key='word_bullets' if value else 'unknown_word_symbols'
                    stats[key]=stats.get(key,0)+1
                    append_text(parent,value or '□')
                elif name=='AlternateContent':
                    choice=next((n for n in child if n.tag.rsplit('}',1)[-1]=='Choice'),None)
                    if choice is None:choice=next(iter(child),None)
                    if choice is not None:inline(choice,parent,part)
                elif name=='r':
                    props=child.find('{'+W+'}rPr');out=parent
                    if props is not None:
                        for prop,htmltag in [('b','strong'),('i','em')]:
                            v=props.find('{'+W+'}'+prop)
                            if v is not None and v.get('{'+W+'}val','true') not in {'0','false','off'}:out=ET.SubElement(out,q(htmltag))
                        align=props.find('{'+W+'}vertAlign')
                        if align is not None and align.get('{'+W+'}val') in {'superscript','subscript'}:out=ET.SubElement(out,q('sup' if align.get('{'+W+'}val')=='superscript' else 'sub'))
                    inline(child,out,part)
                else:inline(child,parent,part)
        def paragraph(p,part='word/document.xml'):
            props=p.find('{'+W+'}pPr');style=props.find('{'+W+'}pStyle') if props is not None else None
            name=styles.get(style.get('{'+W+'}val'),'') if style is not None else ''
            match=re.search(r'heading\s*([1-6])',name,re.I);htmltag='h'+match[1] if match else 'p'
            out=ET.Element(q(htmltag));inline(p,out,part)
            if 'poem' in name.casefold() or 'verse' in name.casefold():out.set('class','verse')
            return out
        def block_children(parent):
            for child in parent:
                if child.tag == '{'+W+'}sdt':
                    content = child.find('{'+W+'}sdtContent')
                    if content is not None:
                        yield from block_children(content)
                else:
                    yield child

        def blocks(parent,target,part='word/document.xml'):
            lists=[]
            for child in checked(block_children(parent)):
                name=child.tag.rsplit('}',1)[-1]
                if name=='p':
                    node=paragraph(child,part);num=child.find('{'+W+'}pPr/{'+W+'}numPr')
                    if num is None:lists=[];target.append(node)
                    else:
                        level=num.find('{'+W+'}ilvl');nid=num.find('{'+W+'}numId');level=int(level.get('{'+W+'}val','0')) if level is not None else 0;nid=nid.get('{'+W+'}val') if nid is not None else ''
                        typ='ul' if number_formats.get(nid,{}).get(level)=='bullet' else 'ol'
                        while lists and (lists[-1][0]>level or lists[-1][0]==level and lists[-1][1].tag!=q(typ)):lists.pop()
                        if not lists or lists[-1][0]<level:
                            base=target if not lists else lists[-1][2]
                            listing=ET.SubElement(base,q(typ));lists.append((level,listing,None))
                        li=ET.SubElement(lists[-1][1],q('li'));li.append(node);lists[-1]=(level,lists[-1][1],li)
                elif name=='tbl':
                    lists=[];table=ET.SubElement(target,q('table'))
                    vertical={}
                    for row in child.findall('{'+W+'}tr'):
                        tr=ET.SubElement(table,q('tr'));header=row.find('{'+W+'}trPr/{'+W+'}tblHeader') is not None
                        column=0;extended=set()
                        for cell in row.findall('{'+W+'}tc'):
                            vmerge=cell.find('{'+W+'}tcPr/{'+W+'}vMerge');span=cell.find('{'+W+'}tcPr/{'+W+'}gridSpan');span=int(span.get('{'+W+'}val')) if span is not None else 1
                            continuation=vmerge is not None and vmerge.get('{'+W+'}val')!='restart'
                            if continuation and column in vertical:
                                td=vertical[column]
                                if id(td) not in extended:td.set('rowspan',str(int(td.get('rowspan','1'))+1));extended.add(id(td))
                                if any((n.text or '').strip() for n in cell.findall('.//{'+W+'}t')):blocks(cell,td,part)
                            else:
                                td=ET.SubElement(tr,q('th' if header else 'td'))
                                if span>1:td.set('colspan',str(span))
                                blocks(cell,td,part)
                            for c in range(column,column+span):
                                if vmerge is not None:vertical[c]=td
                                else:vertical.pop(c,None)
                            column+=span
        blocks(root.find('{'+W+'}body'),body)
        anchors = {node.get('id') for node in body.iter()}
        for filename,kind in [('word/footnotes.xml','footnoteReference'),('word/endnotes.xml','endnoteReference')]:
            if filename not in z.namelist():continue
            for note in read_part(filename):
                ident=note.get('{'+W+'}id')
                if ident is None or ident.startswith('-') or note.get('{'+W+'}type', 'normal') != 'normal':
                    continue
                aside=ET.SubElement(body,q('aside'),{'id':kind+'-'+ident,'{http://www.idpf.org/2007/ops}type':'footnote'})
                blocks(note,aside,filename)
                reference_id = 'ref-'+kind+'-'+ident
                if reference_id in anchors:
                    ET.SubElement(aside,q('a'),{'href':'#'+reference_id}).text='Back'
        return tree,title,author

def write_document_epub(source,dest,*,promotions=True):
    path=Path(source);assets=Assets(path.parent);stats={};suffix=path.suffix.lower();author='Unknown';title=path.stem
    if suffix=='.docx':tree,title,author=docx_document(path,assets,stats)
    else:
        content=clean_xml_text(decode_text(path.read_bytes()), stats)
        if suffix in {'.md','.markdown'}:
            import markdown,json
            if content.startswith('---\n') or content.startswith('---\r\n'):
                parts=re.split(r'^---[ \t]*\r?$',content,flags=re.M,maxsplit=2)
                # A pair of thematic breaks is also valid Markdown. Only consume
                # a complete block of supported metadata, never intervening prose.
                fields = parts[1].strip().splitlines() if len(parts)==3 else []
                if fields and all(re.fullmatch(r'(title|author)\s*:\s*\S.*', line, re.I)
                                  for line in fields):
                    for line in parts[1].splitlines():
                        if ':' not in line:continue
                        key,value=line.split(':',1);value=value.strip()
                        try:value=json.loads(value)
                        except (ValueError,TypeError):value=value.strip('\"\'')
                        if key.strip().lower()=='title' and isinstance(value,str):title=value
                        if key.strip().lower()=='author':author='; '.join(value) if isinstance(value,list) else str(value)
                    content=parts[2].lstrip('\r\n')
            markup=markdown.markdown(content,extensions=['tables','fenced_code','footnotes','sane_lists','toc'])
            tree=html_document('<html><head></head><body>'+markup+'</body></html>',path,assets,stats,promotions)
        elif suffix in {'.html','.htm','.xhtml'}:
            tree=html_document(content,path,assets,stats,promotions);title=tree.findtext('{*}head/{*}title') or title
            for meta in tree.findall('{*}head/{*}meta'):
                if meta.get('name','').casefold()=='author':author=meta.get('content') or author
        elif suffix=='.txt':
            tree=ET.Element(q('html'));ET.SubElement(tree,q('head'));body=ET.SubElement(tree,q('body'))
            from sota_folio.pdf.text import join_text
            for block in checked(re.split(r'\n\s*\n',content.replace('\r\n','\n').strip())):
                value=''
                for line in block.splitlines():value=join_text(value,line.strip(),english=not bool(re.search(r'[\u3400-\u9fff]',line)))
                lines=block.splitlines()
                preformatted=len(lines)>=2 and sum(line.startswith(('    ','\t')) for line in lines)>=len(lines)*0.75
                heading=len(lines)==1 and len(value)<100 and bool(re.match(r'^(?:Chapter\s+(?:\d+|[IVXLCDM]+)\b|第[一二三四五六七八九十百0-9]+[章部篇])',value,re.I)) and not re.search(r'[.!?。！？]$',value)
                ET.SubElement(body,q('pre' if preformatted else 'h1' if heading else 'p')).text=block if preformatted else value
        else:raise ValueError('Choose DOCX, TXT, Markdown or HTML input.')
    repair_content_tree(tree, stats)
    title = clean_xml_text(title, stats)
    author = clean_xml_text(author, stats)
    body=tree.find('{*}body');head=tree.find('{*}head')
    if head is None:head=ET.SubElement(tree,q('head'))
    if head.find('{*}title') is None:ET.SubElement(head,q('title')).text=title
    ET.SubElement(head,q('style')).text=READER_CSS
    toc=[];ids={n.get('id') for n in tree.iter() if n.get('id')}
    for n in body.iter():
        if re.fullmatch('h[1-6]',tag(n)) and ''.join(n.itertext()).strip():
            ident=n.get('id') or 'heading-'+str(len(toc))
            while ident in ids and not n.get('id'):ident+='x'
            n.set('id',ident);ids.add(ident);toc.append((int(tag(n)[1]),''.join(n.itertext()).strip(),'book.xhtml#'+ident))
    if not toc:toc=[(1,'Start','book.xhtml')]
    nav=ET.Element(q('html'));nh=ET.SubElement(nav,q('head'));ET.SubElement(nh,q('title')).text='Contents';nb=ET.SubElement(nav,q('body'));nv=ET.SubElement(nb,q('nav'),{'{http://www.idpf.org/2007/ops}type':'toc'});ET.SubElement(nv,q('h1')).text='Contents';top=ET.SubElement(nv,q('ol'));stack=[]
    for level,label,href in toc:
        while stack and stack[-1][0]>=level:stack.pop()
        parent=top if not stack else stack[-1][1];li=ET.SubElement(parent,q('li'));ET.SubElement(li,q('a'),{'href':href}).text=label;stack.append((level,ET.SubElement(li,q('ol'))))
    for parent in nav.iter():
        for child in list(parent):
            if tag(child)=='ol' and not len(child):parent.remove(child)
    uid='urn:uuid:'+str(uuid.uuid4());pkg=ET.Element('{'+OPF+'}package',{'version':'3.0','unique-identifier':'uid'});md=ET.SubElement(pkg,'{'+OPF+'}metadata')
    ET.SubElement(md,'{'+DC+'}identifier',{'id':'uid'}).text=uid
    han=len(re.findall(r'[\u3400-\u9fff]',''.join(body.itertext())));latin=len(re.findall(r'[A-Za-z]',''.join(body.itertext())))
    language=tree.get('lang') or ('zh-CN' if han>=4 and han>latin/4 else 'en')
    tree.set('lang',language);tree.set('{http://www.w3.org/XML/1998/namespace}lang',language)
    for name,value in [('title',title),('creator',author.strip() or 'Unknown'),('language',language)]:ET.SubElement(md,'{'+DC+'}'+name).text=value
    ET.SubElement(md,'{'+OPF+'}meta',{'property':'dcterms:modified'}).text=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    manifest=ET.SubElement(pkg,'{'+OPF+'}manifest')
    for ident,href,mime,props in [('book','book.xhtml','application/xhtml+xml',''),('nav','nav.xhtml','application/xhtml+xml','nav')]+[(f'asset{i}',name,mime,'') for i,(name,mime) in enumerate(assets.items)]:
        attrs={'id':ident,'href':href,'media-type':mime}
        if props:attrs['properties']=props
        ET.SubElement(manifest,'{'+OPF+'}item',attrs)
    ET.SubElement(ET.SubElement(pkg,'{'+OPF+'}spine'),'{'+OPF+'}itemref',{'idref':'book'})
    with ZipFile(dest,'w',compression=ZIP_DEFLATED) as z:
        z.writestr('mimetype','application/epub+zip',compress_type=0)
        z.writestr('META-INF/container.xml','<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        for name,data in [('book.xhtml',ET.tostring(tree,encoding='utf-8',xml_declaration=True)),('nav.xhtml',ET.tostring(nav,encoding='utf-8',xml_declaration=True)),('content.opf',ET.tostring(pkg,encoding='utf-8',xml_declaration=True))]+list(assets.files.items()):z.writestr('OEBPS/'+name,data)
    replacements = stats.get('invalid_xml_characters_replaced', 0)
    warnings = [f'Replaced {replacements} invalid XML character(s) with U+FFFD.'] if replacements else []
    if stats.get('unknown_word_symbols'):
        warnings.append(f"Marked {stats['unknown_word_symbols']} unknown Word symbol(s) with □. Check against the source.")
    return dict(source=str(path),cleanup=stats,warnings=warnings)
