"""MOBI7 and KF8 import, metadata, navigation, figures, DRM rejection and cleanup."""
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from io import BytesIO
import struct,hashlib,xml.etree.ElementTree as ET,shutil
from PIL import Image
from sota_folio.convert.mobi.reader import convert_mobi
from sota_folio.convert.azw3.writer import convert_epub
from sota_folio.convert.azw3._kf8 import records
from Build.test_azw3_structure import index_entries
from sota_folio.convert.azw3._kf8.palmdoc import palmdoc_decompress
from sota_folio.convert.azw3.jpeg import _text_record

def legacy_book(path,encrypted=False):
    text=b'<html><head><title>Legacy test</title></head><body><h1 id="one">One</h1><p>Legacy searchable text and equation x = y + 2.</p><img recindex="1"><h2 id="two">Two</h2><p>Second chapter text.</p><a href="#one">Back</a></body></html>'
    header=bytearray(248);struct.pack_into('>HHIHHHH',header,0,1,0,len(text),1,4096,1 if encrypted else 0,0)
    header[16:20]=b'MOBI'
    for offset,value in [(20,232),(24,2),(28,65001),(32,12345),(36,6),(40,0xffffffff),(44,0xffffffff),(80,2),(84,248),(88,11),(92,9),(108,2),(244,0xffffffff)]:struct.pack_into('>I',header,offset,value)
    header.extend(b'Legacy test')
    im=Image.new('RGB',(30,20),'red');buf=BytesIO();im.save(buf,'PNG')
    parts=[bytes(header),text,buf.getvalue()];offset=80+8*len(parts);offsets=[]
    for part in parts:offsets.append(offset);offset+=len(part)
    with path.open('wb') as out:records._write_palmdb_header(out,'Legacy test',len(parts),offsets);out.writelines(parts)

def read_text(book):
    data=book.read_bytes();n=struct.unpack_from('>H',data,76)[0];o=[struct.unpack_from('>I',data,78+i*8)[0] for i in range(n)]+[len(data)];rs=[data[a:b] for a,b in zip(o,o[1:])];h=rs[0];assert struct.unpack_from('>H',h)[0]==2
    count=struct.unpack_from('>H',h,8)[0];flags=struct.unpack_from('>H',h,242)[0]
    raw=b''.join(palmdoc_decompress(_text_record(r,flags)[0]) for r in rs[1:count+1])
    nav=index_entries(rs,struct.unpack_from('>I',h,244)[0]);assert len(nav)>=2
    return raw

def main():
    with TemporaryDirectory() as tmp:
        root=Path(tmp);mobi=root/'legacy.mobi';legacy_book(mobi);original=hashlib.sha256(mobi.read_bytes()).digest()
        epub=root/'legacy.epub';convert_mobi(mobi,epub)
        with ZipFile(epub) as z:
            opf=ET.fromstring(z.read('OEBPS/content.opf'));assert opf.findtext('.//{*}creator')=='Unknown'
            nav=ET.fromstring(z.read('OEBPS/mobi-navigation.xhtml'));assert len(nav.findall('.//{*}a'))==2
            assert nav.findall('.//{*}ol/{*}li/{*}ol/{*}li')
            chapter=b''.join(z.read(n) for n in z.namelist() if n.endswith(('.html','.xhtml')))
            assert b'Legacy searchable text' in chapter and b'x = y + 2' in chapter
            assert any(n.endswith('.png') for n in z.namelist())
        azw=root/'legacy.azw3';convert_mobi(mobi,azw);assert b'Legacy searchable text' in read_text(azw)
        kf8=root/'kf8.mobi';convert_epub(epub,kf8);converted=root/'kf8.epub';convert_mobi(kf8,converted)
        from sota_folio.convert.pipeline import convert_book
        for suffix in ('.azw3', '.azw', '.prc'):
            alias=root/('source'+suffix);shutil.copy2(kf8,alias)
            before=hashlib.sha256(alias.read_bytes()).digest()
            result=root/('from-'+suffix[1:]+'.epub');convert_book(alias,result)
            with ZipFile(result) as z:
                text=b''.join(z.read(n) for n in z.namelist() if n.endswith(('.html','.xhtml')))
                assert b'Second chapter text' in text and b'Legacy searchable text' in text
            convert_book(alias,root/('from-'+suffix[1:]+'.azw3'))
            assert hashlib.sha256(alias.read_bytes()).digest()==before
        convert_mobi(kf8,root/'kf8.azw3');assert b'Second chapter text' in read_text(root/'kf8.azw3')
        assert hashlib.sha256(mobi.read_bytes()).digest()==original
        protected=root/'protected.mobi';legacy_book(protected,True)
        try:convert_mobi(protected,root/'bad.epub')
        except ValueError as error:assert 'DRM' in str(error)
        else:raise AssertionError('Encrypted MOBI accepted')
        assert not (root/'bad.epub').exists() and not list(root.glob('.azw3-*'))
    print('MOBI7 and KF8 conversions passed: text, equations, figure, nested contents, Unknown author, PalmDOC AZW3, encrypted input rejection and original preservation.')
if __name__=='__main__':main()
