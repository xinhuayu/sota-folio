"""Offline MOBI/KF8 import through the bundled KindleUnpack decoder."""
from pathlib import Path
import contextlib,io,json,posixpath,re,shutil,tempfile,uuid
from datetime import datetime,timezone
from zipfile import ZipFile,ZIP_DEFLATED,ZIP_STORED
import xml.etree.ElementTree as ET

XHTML='http://www.w3.org/1999/xhtml'
DC='http://purl.org/dc/elements/1.1/'
OPF='http://www.idpf.org/2007/opf'

def _local(root,href):
    from urllib.parse import unquote,urlsplit
    url=urlsplit(href)
    if url.scheme or url.netloc:raise ValueError('External resources cannot be packaged from MOBI.')
    path=(root/unquote(url.path)).resolve()
    if not path.is_relative_to(root.resolve()):raise ValueError('Unsafe MOBI resource path.')
    return path

def _decode_markup(data):
    """Decode KindleUnpack HTML in the codepage its meta tag declares."""
    import codecs
    if data.startswith(b'\xef\xbb\xbf'):return data[3:].decode('utf-8')
    declared=re.search(rb'<meta[^>]+charset=["\']?([A-Za-z0-9_.:-]+)',data[:4096],re.I)
    encoding='utf-8'
    if declared:
        try:encoding=codecs.lookup(declared.group(1).decode('ascii')).name
        except LookupError:pass
    try:return data.decode(encoding)
    except UnicodeDecodeError:
        if encoding=='utf-8':return data.decode('cp1252')
        raise ValueError(f'This MOBI text is not valid {encoding}.') from None

def _legacy_epub(folder,dest):
    import html5lib
    opfs=list(folder.glob('*.opf'))
    if len(opfs)!=1:raise ValueError('This MOBI has no usable reading package.')
    package=ET.parse(opfs[0]).getroot();meta=package.find('{*}metadata')
    title=meta.findtext('.//{*}title') or 'Untitled'
    author=(meta.findtext('.//{*}creator') or '').strip() or 'Unknown'
    language=(meta.findtext('.//{*}language') or 'en').strip()
    items={i.get('id'):dict(i.attrib) for i in package.findall('{*}manifest/{*}item')}
    order=[i.get('idref') for i in package.findall('{*}spine/{*}itemref')]
    if not order:raise ValueError('This MOBI has an empty reading order.')
    files={};trees={}
    for key,item in items.items():
        path=_local(folder,item['href'])
        if not path.is_file():continue
        href=path.relative_to(folder.resolve()).as_posix();item['href']=href
        data=path.read_bytes()
        if key in order or item.get('media-type') in {'text/html','application/xhtml+xml','text/x-oeb1-document'}:
            markup=_decode_markup(data)
            markup=re.sub(r'<mbp:pagebreak\b[^>]*?/?>','<div style="page-break-after:always"></div>',markup,flags=re.I)
            # HTML5 ignores the slash on empty anchors and can duplicate the ID
            # across every following paragraph until the next chapter.
            markup=re.sub(r'<a\s+id="(filepos\d+)"\s*/>', r'<a id="\1"></a>', markup, flags=re.I)
            tree=html5lib.parse(markup,treebuilder='etree',namespaceHTMLElements=True)
            for parent in tree.iter():
                for child in list(parent):
                    tag=child.tag.rsplit('}',1)[-1] if isinstance(child.tag,str) else ''
                    if tag in {'script','iframe','object'}:parent.remove(child)
                for attr in list(parent.attrib):
                    if attr.lower().startswith('on'):del parent.attrib[attr]
                tag=parent.tag.rsplit('}',1)[-1] if isinstance(parent.tag,str) else ''
                if tag=='font':
                    parent.tag='{'+XHTML+'}span';styles=[]
                    size=parent.attrib.pop('size',None)
                    if size and size.isdigit():styles.append('font-size:'+{1:'0.65em',2:'0.8em',3:'1em',4:'1.15em',5:'1.4em',6:'1.7em',7:'2em'}.get(int(size),'1em'))
                    parent.attrib.pop('face',None)
                    if styles:parent.set('style',parent.get('style','')+';'+';'.join(styles))
            head=tree.find('{*}head');style=ET.SubElement(head,'{'+XHTML+'}style');style.text='body,p{ text-align:justify } img{max-width:100%;height:auto}'
            tree.set('lang',language);tree.set('{http://www.w3.org/XML/1998/namespace}lang',language)
            trees[href]=tree;item['media-type']='application/xhtml+xml'
        files[href]=data
    if any(k not in items or items[k]['href'] not in trees for k in order):raise ValueError('MOBI reading order contains a missing chapter.')
    ncx_item=next((i for i in items.values() if i.get('media-type')=='application/x-dtbncx+xml' and i['href'] in files),None)
    toc=[]
    if ncx_item:
        ncx=ET.fromstring(files[ncx_item['href']]);base=posixpath.dirname(ncx_item['href'])
        def collect(parent,level=1):
            for point in parent.findall('{*}navPoint'):
                content=point.find('{*}content');label=point.findtext('{*}navLabel/{*}text')
                if content is not None and label:
                    toc.append((level,label,posixpath.normpath(posixpath.join(base,content.get('src')))))
                    collect(point,level+1)
        navmap=ncx.find('{*}navMap')
        if navmap is not None:collect(navmap)
    if not toc:
        for key in order:
            href=items[key]['href'];tree=trees[href]
            for node in tree.iter():
                tag=node.tag.rsplit('}',1)[-1] if isinstance(node.tag,str) else ''
                if re.fullmatch('h[1-6]',tag):
                    label=''.join(node.itertext()).strip()
                    if label:
                        anchor=node.get('id') or 'mobi-heading-'+str(len(toc));node.set('id',anchor)
                        toc.append((int(tag[1]),label,href+'#'+anchor))
    if not toc:toc=[(1,'Start',items[order[0]]['href'])]
    # Verify every decoded contents destination before producing either format.
    from urllib.parse import urlsplit,unquote
    for level,label,href in toc:
        u=urlsplit(href);tree=trees.get(unquote(u.path))
        if tree is None:raise ValueError('MOBI contents refers to a missing chapter: '+href)
        if u.fragment and not any(n.get('id')==unquote(u.fragment) or n.get('name')==unquote(u.fragment) for n in tree.iter()):raise ValueError('MOBI contents anchor is missing: '+href)
    nav=ET.Element('{'+XHTML+'}html',{'lang':language});head=ET.SubElement(nav,'{'+XHTML+'}head');ET.SubElement(head,'{'+XHTML+'}title').text='Contents';body=ET.SubElement(nav,'{'+XHTML+'}body');n=ET.SubElement(body,'{'+XHTML+'}nav',{'{http://www.idpf.org/2007/ops}type':'toc'});ET.SubElement(n,'{'+XHTML+'}h1').text='Contents';top=ET.SubElement(n,'{'+XHTML+'}ol');stack=[]
    for level,label,href in toc:
        while stack and stack[-1][0]>=level:stack.pop()
        parent=top if not stack else stack[-1][1]
        li=ET.SubElement(parent,'{'+XHTML+'}li');ET.SubElement(li,'{'+XHTML+'}a',{'href':href}).text=label
        child=ET.SubElement(li,'{'+XHTML+'}ol');stack.append((level,child))
    for parent in nav.iter():
        for child in list(parent):
            if child.tag=='{'+XHTML+'}ol' and not len(child):parent.remove(child)
    navname='mobi-navigation.xhtml'
    while navname in files:navname='_'+navname
    files[navname]=ET.tostring(nav,encoding='utf-8',xml_declaration=True)
    pkg=ET.Element('{'+OPF+'}package',{'version':'3.0','unique-identifier':'uid'});md=ET.SubElement(pkg,'{'+OPF+'}metadata')
    ET.SubElement(md,'{'+DC+'}identifier',{'id':'uid'}).text='urn:uuid:'+str(uuid.uuid4())
    for tag,text in [('title',title),('creator',author),('language',language)]:ET.SubElement(md,'{'+DC+'}'+tag).text=text
    ET.SubElement(md,'{'+OPF+'}meta',{'property':'dcterms:modified'}).text=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    manifest=ET.SubElement(pkg,'{'+OPF+'}manifest')
    for key,item in items.items():
        if item['href'] in files:ET.SubElement(manifest,'{'+OPF+'}item',{'id':key,'href':item['href'],'media-type':item['media-type']})
    navid='mobi-navigation'
    while navid in items:navid='_'+navid
    ET.SubElement(manifest,'{'+OPF+'}item',{'id':navid,'href':navname,'media-type':'application/xhtml+xml','properties':'nav'})
    spine=ET.SubElement(pkg,'{'+OPF+'}spine')
    if ncx_item:spine.set('toc',ncx_item['id'])
    for key in order:ET.SubElement(spine,'{'+OPF+'}itemref',{'idref':key})
    # Keep existing cover metadata and guide references when available.
    for cover in package.findall('.//{*}meta[@name="cover"]'):
        if cover.get('content') in items:ET.SubElement(md,'{'+OPF+'}meta',dict(cover.attrib))
    guide=package.find('{*}guide')
    if guide is not None:pkg.append(guide)
    for href,tree in trees.items():files[href]=ET.tostring(tree,encoding='utf-8',xml_declaration=True)
    files['content.opf']=ET.tostring(pkg,encoding='utf-8',xml_declaration=True)
    with ZipFile(dest,'w',compression=ZIP_DEFLATED) as z:
        z.writestr('mimetype','application/epub+zip',compress_type=ZIP_STORED)
        z.writestr('META-INF/container.xml','<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0"><rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>')
        for name,data in files.items():z.writestr('OEBPS/'+name,data)


def convert_mobi(source,destination,*,force=False,text_compression='palmdoc',remove_watermark=True,optimize_images=True):
    from sota_folio.files import staged_book
    from sota_folio.convert.mobi._mobi.mobi_sectioner import Sectionizer
    from sota_folio.convert.mobi._mobi.mobi_header import MobiHeader
    from sota_folio.convert.mobi._mobi.kindleunpack import unpackBook
    from sota_folio.convert.azw3.writer import convert_epub
    from sota_folio.convert.epub.watermarks import write_clean_epub
    src,dest=Path(source).resolve(),Path(destination).resolve()
    if src.suffix.lower() not in {'.mobi','.azw3','.azw','.prc'} or dest.suffix.lower() not in {'.epub','.azw3'} or src==dest:
        raise ValueError('Choose an unprotected MOBI, AZW3, AZW or PRC source and a separate EPUB or AZW3 destination.')
    warnings=[]
    with staged_book(dest,force,warnings) as output, tempfile.TemporaryDirectory(prefix='mobi-import-') as temporary:
        work=Path(temporary)
        with contextlib.redirect_stdout(io.StringIO()):
            sections=Sectionizer(str(src));header=MobiHeader(sections,0)
            if header.isEncrypted():raise ValueError('This MOBI is DRM-protected; supply an unprotected source book.')
            if header.isPrintReplica():raise ValueError('Print Replica MOBI is not a reflowable book; use its original PDF instead.')
            unpackBook(str(src),str(work/'unpacked'))
        epubs=list((work/'unpacked'/'mobi8').glob('*.epub'))
        if epubs:intermediate=epubs[0]
        else:
            intermediate=work/'legacy.epub';_legacy_epub(work/'unpacked'/'mobi7',intermediate)
        # Normalize missing author even for a KF8 source.
        normalized=work/'normalized.epub'
        with ZipFile(intermediate) as before,ZipFile(normalized,'w',compression=ZIP_DEFLATED) as after:
            package_path=ET.fromstring(before.read('META-INF/container.xml')).find('.//{*}rootfile').get('full-path')
            for info in before.infolist():
                data=before.read(info)
                if info.filename==package_path:
                    # KindleUnpack repeats titles verbatim inside an informational
                    # XML comment. A double hyphen there invalidates the package.
                    data=re.sub(br'<!-- BEGIN INFORMATION ONLY .*?END INFORMATION ONLY -->',b'',data,flags=re.S)
                    pkg=ET.fromstring(data);metadata=pkg.find('{*}metadata');creator=metadata.find('{'+DC+'}creator')
                    if creator is None:creator=ET.SubElement(metadata,'{'+DC+'}creator')
                    if not (creator.text or '').strip():creator.text='Unknown'
                    data=ET.tostring(pkg,encoding='utf-8',xml_declaration=True)
                if optimize_images and info.filename.lower().endswith((".png", ".jpg", ".jpeg")):
                    from sota_folio.images import optimize_image
                    data = optimize_image(data)
                after.writestr(info,data)
        if remove_watermark:
            cleaned=work/'cleaned.epub'
            with cleaned.open('wb') as f:write_clean_epub(normalized,f,'')
            normalized=cleaned
        if dest.suffix.lower()=='.azw3':convert_epub(normalized,output,fallback_title=src.stem,text_compression=text_compression)
        else:shutil.copyfile(normalized,output)
    return dict(source=str(src),output=str(dest),output_bytes=dest.stat().st_size,warnings=warnings,mobi_input=True)
