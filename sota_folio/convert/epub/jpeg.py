"""Optional offline JPEG compatibility for EPUB resources and inline SVG."""
from sota_folio.cancellation import checked
from pathlib import Path, PurePosixPath
from zipfile import ZipFile, ZIP_DEFLATED
from urllib.parse import urlsplit, urlunsplit, unquote, quote
from io import BytesIO
import base64, math, posixpath, re, xml.etree.ElementTree as ET
from PIL import Image, ImageOps, ImageChops, ImageStat


def convert_epub_images(source, destination, *, force=False, svg_only=False):
    from sota_folio.files import staged_book
    from sota_folio.convert.epub.structure import validate_epub
    src, dest = Path(source).resolve(), Path(destination).resolve()
    if src == dest or dest.exists() and src.samefile(dest):
        raise ValueError('Keep the source book; choose a separate EPUB filename.')
    warnings = []
    with ZipFile(src) as archive:
        files = {n: archive.read(n) for n in archive.namelist() if not n.endswith('/')}
    original_files = dict(files)
    package_path = ET.fromstring(files['META-INF/container.xml']).find('.//{*}rootfile').get('full-path')
    package = ET.fromstring(files[package_path])
    manifest = package.find('{*}manifest')
    spine_ids = {n.get('idref') for n in package.findall('{*}spine/{*}itemref')}
    renamed, metrics = {}, []

    def resource(base, value):
        return posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(urlsplit(value).path)))

    def raster_svg(data, base, depth=0):
        if depth > 4:
            raise ValueError('SVG resources are nested too deeply to rasterize safely.')
        tree = ET.fromstring(data)
        for node in tree.iter():
            local = node.tag.rsplit('}', 1)[-1]
            if local in {'script', 'foreignObject'}:
                raise ValueError('This SVG needs an unsupported script or foreign object; keep its original EPUB.')
            if local in {'image', 'use'}:
                for attr in ('href', '{http://www.w3.org/1999/xlink}href'):
                    value = node.get(attr, '')
                    if not value or value.startswith(('#', 'data:')):
                        continue
                    url = urlsplit(value)
                    if url.scheme or url.netloc:
                        raise ValueError('SVG images must use resources inside the EPUB; no remote content is downloaded.')
                    target = resource(base, value)
                    if local == 'use':
                        raise ValueError('External SVG symbol references need their original EPUB representation.')
                    if target not in original_files:
                        raise ValueError('Missing SVG image resource: ' + target)
                    import mimetypes
                    mime = mimetypes.guess_type(target)[0] or 'image/png'
                    node.set(attr, 'data:' + mime + ';base64,' + base64.b64encode(original_files[target]).decode('ascii'))
        markup = ET.tostring(tree, encoding='utf-8')
        if re.search(rb'url\(\s*[\'"]?(?!#|data:)[^)]', markup, re.I):
            raise ValueError('SVG external styles or fonts cannot be safely rasterized; keep the original EPUB.')
        import pymupdf
        with pymupdf.open(stream=markup, filetype='svg') as svg:
            page = svg[0]
            scale = min(4, 6000 / max(page.rect.width, page.rect.height))
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=True)
            return Image.frombytes('RGBA', (pix.width, pix.height), pix.samples)

    def jpeg_bytes(data, media, path):
        if media == 'image/svg+xml':
            original = raster_svg(data, path)
        else:
            with Image.open(BytesIO(data)) as image:
                if getattr(image, 'n_frames', 1) > 1:
                    warnings.append('Animated image saved as its first frame: ' + path)
                original = ImageOps.exif_transpose(image).convert('RGBA')
        rgba = original.convert('RGBA')
        background = Image.new('RGB', rgba.size, 'white')
        background.paste(rgba, mask=rgba.getchannel('A'))
        for quality in (97, 99, 100):
            stream = BytesIO()
            background.save(stream, 'JPEG', quality=quality, subsampling=0, optimize=True, progressive=False)
            encoded = stream.getvalue()
            with Image.open(BytesIO(encoded)) as decoded:
                difference = ImageChops.difference(background, decoded.convert('RGB'))
                stats = ImageStat.Stat(difference)
                mse = sum(n*n for n in stats.rms) / 3
                psnr = 99 if not mse else 10 * math.log10(255**2 / mse)
                error = sum(stats.mean) / 3
            if psnr >= 45 and error <= 1.5:
                break
        if psnr < 40:
            warnings.append('Inspect fine detail in JPEG image: ' + path)
        metrics.append(dict(source=path, width=background.width, height=background.height,
                            quality=quality, psnr_db=round(psnr, 2)))
        return encoded

    def available_jpeg(path):
        proposed = str(PurePosixPath(path).with_suffix('.jpg'))
        serial = 0
        while proposed in files and proposed != path:
            serial += 1
            proposed = str(PurePosixPath(path).with_suffix('')) + f'-jpeg-{serial}.jpg'
        return proposed

    for item in checked(list(manifest)):
        media = item.get('media-type', '')
        if svg_only and media != 'image/svg+xml':
            continue
        if not media.startswith('image/') or media == 'image/jpeg':
            continue
        if item.get('id') in spine_ids:
            raise ValueError('Image documents directly in the EPUB spine need their original layout; use a reflowable EPUB.')
        old = resource(package_path, item.get('href'))
        if svg_only:
            # KFX may package a raw SVG with no image type. Keep transparency
            # and leave all existing raster images unchanged.
            new = old + '.png'
            while new in files:
                new += '.png'
            raster = raster_svg(files[old], old)
            buf = BytesIO()
            raster.save(buf, 'PNG')
            files[new] = buf.getvalue()
            metrics.append(dict(source=old, width=raster.width, height=raster.height))
        else:
            new = available_jpeg(old)
            files[new] = jpeg_bytes(files[old], media, old)
        if new != old:
            del files[old]
        renamed[old] = new
        item.set('href', quote(posixpath.relpath(new, posixpath.dirname(package_path)), safe='/'))
        item.set('media-type', 'image/png' if svg_only else 'image/jpeg')

    # Rasterize self-contained inline SVG as well as separately stored SVG images.
    for name, data in checked(list(files.items())):
        if not name.lower().endswith(('.xhtml', '.html', '.htm')):
            continue
        tree = ET.fromstring(data)
        for parent in list(tree.iter()):
            for node in list(parent):
                if node.tag != '{http://www.w3.org/2000/svg}svg':
                    continue
                # Percentage-sized cover wrappers do not have a fixed viewport.
                # Reuse the original raster rather than painting it on a default canvas.
                if svg_only and len(node) == 1 and node[0].tag == '{http://www.w3.org/2000/svg}image':
                    child = node[0]
                    href = child.get('href') or child.get('{http://www.w3.org/1999/xlink}href', '')
                    box = node.get('viewBox', '').split()
                    if (box == ['0', '0', child.get('width'), child.get('height')]
                            and not any(child.get(k) for k in ('x', 'y', 'transform', 'style', 'id', 'clip-path'))
                            and resource(name, href) in files and not urlsplit(href).scheme
                            and href.lower().endswith(('.jpeg', '.jpg', '.png', '.gif'))):
                        attrs = {k: v for k, v in node.attrib.items() if k in {'id', 'class', 'style', 'width'}}
                        attrs.update(src=href, alt=node.get('aria-label') or 'Illustration')
                        image = ET.Element('{http://www.w3.org/1999/xhtml}img', attrs)
                        image.tail = node.tail
                        parent[list(parent).index(node)] = image
                        continue
                tail, node.tail = node.tail, None
                path = posixpath.join(posixpath.dirname(package_path), f'inline-svg-{len(metrics)}.png')
                if svg_only:
                    new = path
                    while new in files:
                        new += '.png'
                    raster = raster_svg(ET.tostring(node), name)
                    buf = BytesIO()
                    raster.save(buf, 'PNG')
                    files[new] = buf.getvalue()
                    metrics.append(dict(source=name, width=raster.width, height=raster.height))
                else:
                    new = available_jpeg(path)
                    files[new] = jpeg_bytes(ET.tostring(node), 'image/svg+xml', name)
                ident = 'raster-inline-' + str(len(metrics))
                while any(item.get('id') == ident for item in manifest):
                    ident += '-new'
                ET.SubElement(manifest, '{http://www.idpf.org/2007/opf}item',
                              {'id': ident, 'href': posixpath.relpath(new, posixpath.dirname(package_path)), 'media-type': 'image/png' if svg_only else 'image/jpeg'})
                attrs = {k: v for k, v in node.attrib.items() if k in {'id', 'class', 'style', 'width', 'height'}}
                attrs.update(src=posixpath.relpath(new, posixpath.dirname(name)), alt=node.get('aria-label') or ''.join(node.itertext()).strip() or 'Original SVG illustration')
                image = ET.Element('{http://www.w3.org/1999/xhtml}img', attrs)
                image.tail = tail
                index = list(parent).index(node)
                parent.remove(node)
                parent.insert(index, image)
        files[name] = ET.tostring(tree, encoding='utf-8', xml_declaration=True)
    for name, data in checked(list(files.items())):
        if name == package_path:
            continue
        if name.endswith('.css'):
            value = data.decode('utf-8-sig')
            def css_url(match):
                value = match.group(1).strip(' \"\'')
                target = resource(name, value)
                return 'url("' + posixpath.relpath(renamed[target], posixpath.dirname(name)) + '")' if target in renamed else match.group(0)
            files[name] = re.sub(r'url\(([^)]+)\)', css_url, value).encode('utf-8')
        elif name.endswith(('.xhtml', '.html', '.htm', '.ncx', '.xml', '.opf')):
            tree = ET.fromstring(data)
            for node in tree.iter():
                for attr in ('href', 'src', '{http://www.w3.org/1999/xlink}href'):
                    value = node.get(attr)
                    if not value:
                        continue
                    url = urlsplit(value)
                    if url.scheme or url.netloc or not url.path:
                        continue
                    target = resource(name, value)
                    if target in renamed:
                        new_path = quote(posixpath.relpath(renamed[target], posixpath.dirname(name)), safe='/')
                        node.set(attr, urlunsplit(('', '', new_path, url.query, url.fragment)))
            files[name] = ET.tostring(tree, encoding='utf-8', xml_declaration=True)
    # The svg property is no longer needed by XHTML after rasterization.
    for item in manifest:
        path = resource(package_path, item.get('href', ''))
        if item.get('media-type') == 'application/xhtml+xml' and path in files:
            if b'http://www.w3.org/2000/svg' not in files[path]:
                properties = [v for v in item.get('properties', '').split() if v != 'svg']
                if properties: item.set('properties', ' '.join(properties))
                else: item.attrib.pop('properties', None)
    files[package_path] = ET.tostring(package, encoding='utf-8', xml_declaration=True)
    with staged_book(dest, force, warnings) as temporary:
        with ZipFile(temporary, 'w', compression=ZIP_DEFLATED) as archive:
            archive.writestr('mimetype', files.pop('mimetype'), compress_type=0)
            for name, data in files.items():
                archive.writestr(name, data)
        validate_epub(temporary)
    return dict(output=str(dest), images_converted=len(metrics), image_metrics=metrics, warnings=warnings)
