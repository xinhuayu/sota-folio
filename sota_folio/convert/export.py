"""Export a clean EPUB to portable HTML or Markdown with retained illustrations."""
from sota_folio.cancellation import checkpoint
from pathlib import Path
from zipfile import ZipFile
from urllib.parse import urlsplit,unquote,quote
import base64,copy,mimetypes,re,uuid,xml.etree.ElementTree as ET
from sota_folio.convert.epub.cleanup import XHTML,READER_CSS,tag,reference,read_xml

def _text(n):return ''.join(n.itertext())
def _load(source):
 with ZipFile(source) as z:
  files={n:z.read(n) for n in z.namelist() if not n.endswith('/')}
 package_path=ET.fromstring(files['META-INF/container.xml']).find('.//{*}rootfile').get('full-path');package=ET.fromstring(files[package_path])
 items={n.get('id'):n for n in package.findall('{*}manifest/{*}item')}
 paths=[reference(package_path,items[n.get('idref')].get('href')) for n in package.findall('{*}spine/{*}itemref')]
 title=package.findtext('.//{*}title') or Path(source).stem;author=package.findtext('.//{*}creator') or 'Unknown'
 nav=next((reference(package_path,n.get('href')) for n in items.values() if 'nav' in n.get('properties','').split()),None)
 if nav and nav not in paths:paths.append(nav)
 bodies=[];mapping={}
 for i,path in enumerate(paths):
  tree=read_xml(files[path]);body=tree.find('{*}body');mapping[path]={'':'section-'+str(i)}
  if body is None:continue
  for n in body.iter():
   ident=n.get('id') or n.get('name')
   if ident:mapping[path][ident]='s'+str(i)+'-'+ident
  bodies.append((path,body))
 return files,title,author,bodies,mapping

def export_epub(source,destination,*,asset_stem=None):
 from contextlib import ExitStack
 with ExitStack() as cleanup:
  result=_export(source,destination,asset_stem,cleanup)
  cleanup.pop_all()
  return result

def _export(source,destination,asset_stem,cleanup):
 import shutil
 from sota_folio.files import staged_book
 src,dest=Path(source),Path(destination);files,title,author,bodies,mapping=_load(src)
 if dest.suffix.lower() not in {'.html','.htm','.md','.markdown'}:raise ValueError('Choose an HTML or Markdown destination.')
 markdown=dest.suffix.lower() in {'.md','.markdown'}
 assets_folder=None;assets={};warnings=[]
 def image_url(base,url):
  nonlocal assets_folder
  path=reference(base,url)
  if path not in files:raise ValueError('An EPUB illustration is missing or remote: '+url)
  data=files[path];mime=mimetypes.guess_type(path)[0] or 'application/octet-stream'
  if not markdown:return 'data:'+mime+';base64,'+base64.b64encode(data).decode('ascii')
  if path not in assets:
   if assets_folder is None:
    base=(asset_stem or dest.stem)[:90]+' assets';assets_folder=dest.parent/base;number=2
    # Reserve the companion folder before emitting any links to it.
    while True:
     try:
      assets_folder.mkdir()
      cleanup.callback(shutil.rmtree,assets_folder,ignore_errors=True)
      break
     except FileExistsError:
      assets_folder=dest.parent/(base+' ('+str(number)+')');number+=1
   name='image-'+str(len(assets))+Path(path).suffix
   assets[path]=(name,data)
  return quote(assets_folder.name+'/'+assets[path][0],safe='/')
 def target(base,href):
  u=urlsplit(href)
  if u.scheme or u.netloc:return href
  path=reference(base,href);ids=mapping.get(path)
  if ids is not None and unquote(u.fragment) in ids:return '#'+ids[unquote(u.fragment)]
  if not u.path and not u.fragment:return '#'+mapping[base]['']
  return href
 root=ET.Element('{'+XHTML+'}html');head=ET.SubElement(root,'{'+XHTML+'}head');ET.SubElement(head,'{'+XHTML+'}meta',{'charset':'utf-8'});ET.SubElement(head,'{'+XHTML+'}title').text=title;ET.SubElement(head,'{'+XHTML+'}meta',{'name':'author','content':author});ET.SubElement(head,'{'+XHTML+'}style').text=READER_CSS;out=ET.SubElement(root,'{'+XHTML+'}body')
 for name,data in files.items():
  # Markdown output carries no stylesheet, so its CSS resources are not copied.
  if name.endswith('.css') and not markdown:
   css=data.decode('utf-8-sig')
   def css_image(match):
    url=match[1].strip(' \"\'')
    # Fragments, data URLs and remote URLs already work outside the EPUB.
    if url.startswith(('#','//')) or urlsplit(url).scheme:return match[0]
    if reference(name,url) not in files:
     warnings.append('A stylesheet resource is missing and was left unchanged: '+url)
     return match[0]
    return 'url("'+image_url(name,url)+'")'
   css=re.sub(r'url\(([^)]+)\)',css_image,css)
   ET.SubElement(head,'{'+XHTML+'}style').text=css
 for base,original in bodies:
  original_tree=read_xml(files[base])
  for style in original_tree.findall('{*}head/{*}style'):ET.SubElement(head,'{'+XHTML+'}style').text=style.text
  section=ET.SubElement(out,'{'+XHTML+'}section',{'id':mapping[base]['']})
  body=copy.deepcopy(original)
  for n in body.iter():
   ident=n.get('id') or n.get('name')
   if ident:n.set('id',mapping[base][ident]);n.attrib.pop('name',None)
   if tag(n)=='img' and n.get('src'):n.set('src',image_url(base,n.get('src')))
   if tag(n)=='image':
    # SVG pictures, such as the usual cover wrapper, link with (xlink:)href.
    for key in ('{http://www.w3.org/1999/xlink}href','href'):
     href=n.get(key)
     if href:
      url=urlsplit(href)
      if url.path and not (url.scheme or url.netloc):n.set(key,image_url(base,href))
   if tag(n)=='a' and n.get('href'):n.set('href',target(base,n.get('href')))
  section.text=body.text
  for n in list(body):section.append(n)
 def serialized(node):
  node=copy.deepcopy(node);node.tail=None
  return ET.tostring(node,encoding='unicode',method='html')
 inline_tags={'strong','b','em','i','code','img','a','br','sup','sub','math','svg','span'}
 def md_inline_element(node):
  name=tag(node);value=md_inline(node)
  if name in {'strong','b'}:value='**'+value+'**'
  elif name in {'em','i'}:value='*'+value+'*'
  elif name=='code':value='`'+value.replace('`','\\`')+'`'
  elif name=='img':value='!['+node.get('alt','Illustration').replace(']','\\]')+']('+node.get('src','')+')'
  elif name=='a' and node.get('href'):value='['+value+']('+node.get('href')+')'
  elif name=='br':value='  \n'
  elif name in {'sup','sub','math','svg'}:return serialized(node)
  if node.get('id'):value='<a id="'+node.get('id')+'"></a>'+value
  return value
 def md_inline(node):
  return (node.text or '')+''.join(md_inline_element(c)+(c.tail or '') for c in node)
 def md_flow(node,depth):
  parts=[]
  inline=node.text or ''
  for child in node:
   if tag(child) in inline_tags:
    inline+=md_inline_element(child)+(child.tail or '')
   else:
    parts.extend((inline.strip(),md_block(child,depth).strip()))
    inline=child.tail or ''
  parts.append(inline.strip())
  return '\n\n'.join(part for part in parts if part)
 def md_block(node,depth=0):
  name=tag(node);anchor=('<a id="'+node.get('id')+'"></a>\n\n') if node.get('id') else ''
  if name in inline_tags:return md_inline_element(node)
  if re.fullmatch('h[1-6]',name):return anchor+'#'*int(name[1])+' '+md_inline(node)+'\n\n'
  if name in {'p','figcaption'}:return anchor+md_inline(node)+'\n\n'
  if name=='figure':return anchor+md_flow(node,depth)+'\n\n'
  if name=='pre':return anchor+'```\n'+_text(node).rstrip()+'\n```\n\n'
  if name in {'ul','ol'}:
   values=[]
   if name=='ol' and ('reversed' in node.attrib or 'type' in node.attrib or any('value' in li.attrib for li in node)):
    return serialized(node)+'\n\n'
   start=node.get('start','1')
   if not re.fullmatch(r'[0-9]{1,9}',start):return serialized(node)+'\n\n'
   for i,li in enumerate(node):
    value=md_inline(li) if not any(tag(c) in {'p','ul','ol'} for c in li) else (li.text or '')+''.join(md_block(c,depth+1)+(c.tail or '') for c in li)
    lines=value.strip().splitlines();prefix=str(int(start)+i)+'. ' if name=='ol' else '- '
    values.append('  '*depth+prefix+(lines[0] if lines else '')+'\n'+''.join('  '*(depth+1)+l+'\n' for l in lines[1:]))
   return anchor+''.join(values)+'\n'
  if name=='table':
   # Pipe tables cannot represent captions, notes, or grouped headers.
   if any(tag(n) in {'caption','tfoot'} for n in node):return serialized(node)+'\n\n'
   rows=node.findall('.//{*}tr')
   if any(c.get('rowspan') or c.get('colspan') for c in node.iter()):return anchor+serialized(node)+'\n\n'
   cells=[[md_inline(c).replace('|','\\|').replace('\n',' ') for c in row if tag(c) in {'td','th'}] for row in rows]
   if not cells:return ''
   width=max(map(len,cells));cells=[r+['']*(width-len(r)) for r in cells]
   lines=['| '+' | '.join(r)+' |' for r in cells];lines.insert(1,'| '+' | '.join(['---']*width)+' |')
   return anchor+'\n'.join(lines)+'\n\n'
  if name=='blockquote':
   return anchor+'\n'.join('> '+line if line else '>' for line in md_flow(node,depth).splitlines())+'\n\n'
  return anchor+(node.text or '')+''.join(md_block(c,depth)+(c.tail or '') for c in node)
 checkpoint()
 if markdown:
  import json
  content='---\ntitle: '+json.dumps(title,ensure_ascii=False)+'\nauthor: '+json.dumps(author,ensure_ascii=False)+'\n---\n\n'+'\n'.join(md_block(n) for n in out)
  if assets_folder is not None:
   checkpoint()
   for name,data in assets.values():(assets_folder/name).write_bytes(data)
 else:
  import html5lib
  content='<!doctype html>\n'+html5lib.serialize(root,tree='etree',quote_attr_values='always',omit_optional_tags=False)
 checkpoint()
 with staged_book(dest,False,warnings) as temporary:temporary.write_text(content,encoding='utf-8')
 return dict(output=str(dest),output_bytes=dest.stat().st_size,assets_folder=str(assets_folder) if assets_folder else None,warnings=warnings)
