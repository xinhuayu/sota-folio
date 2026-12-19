"""Build a portable Windows ZIP and matching source from a verified release pair."""

import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile

# The portable Python runtime uses an explicit search path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build import ROOT, ZIP_NAME, source_files


SOURCE_NAME = 'sota-folio-source.zip'
SOURCE_ROOT = 'Sota Folio Corresponding Source'
BOOK_SUFFIXES = {'.pdf', '.epub', '.azw', '.azw3', '.kfx', '.mobi', '.prc', '.docx', '.odt'}
NATIVE_HELPERS = ('boko/boko.exe', 'kindle_usb.exe')


def digest(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def archive_members(archive, root):
    members = {}
    seen = set()
    for info in archive.infolist():
        path = PurePosixPath(info.filename)
        if (not path.parts or path.parts[0] != root or '..' in path.parts
                or any(':' in part or '\\' in part or part.rstrip(' .') != part
                       for part in path.parts)):
            raise ValueError(f'Unexpected ZIP path: {info.filename}')
        if info.is_dir():
            continue
        relative = PurePosixPath(*path.parts[1:]).as_posix()
        if relative.casefold() in seen or path.suffix.lower() in BOOK_SUFFIXES:
            raise ValueError(f'Unexpected or duplicate release entry: {info.filename}')
        seen.add(relative.casefold())
        members[relative] = info
    return members


def extract(archive, info, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with archive.open(info) as source, destination.open('xb') as output:
        shutil.copyfileobj(source, output)


def checkout_paths():
    return sorted(path.relative_to(ROOT).as_posix() for path in source_files())


def populate(stage, portable, source, checkout):
    with ZipFile(portable) as runtime_zip, ZipFile(source) as source_zip:
        portable_files = archive_members(runtime_zip, 'Sota Folio')
        source_files = archive_members(source_zip, SOURCE_ROOT)
        seed = json.loads(source_zip.read(source_files['SOURCE-MANIFEST.json']))
        if digest(portable) != seed['portable_zip_sha256']:
            raise ValueError('The portable ZIP and corresponding-source ZIP must belong to the same release.')
        for name in ('requirements.txt', 'Source/boko/Cargo.lock'):
            bundled = source_zip.read(source_files[name]).decode('utf-8').replace('\r\n', '\n')
            if (ROOT / name).read_text(encoding='utf-8') != bundled:
                raise ValueError(f'{name} has changed. Use a release pair with matching dependency versions.')
        for relative in checkout:
            destination = stage / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / relative, destination)
        helper_files = {'runtime/kindle_usb.exe', 'runtime/boko/boko.exe', 'runtime/boko/STIXTwoMath-Regular.otf'}
        for relative, info in portable_files.items():
            if (relative.startswith('runtime/') and relative not in helper_files
                    and not relative.startswith('runtime/packages/bin/')):
                extract(runtime_zip, info, stage / relative)
        extras = {'Source/boko/.cargo/config.toml', 'Source/release-build/Prepare-MuPDF.py'}
        prefixes = ('Source/archives/', 'Source/boko/vendor/', 'Licenses/runtime/')
        for relative, info in source_files.items():
            if relative in extras or relative.startswith(prefixes):
                extract(source_zip, info, stage / relative)
                extras.add(relative)
        for dependency in seed['dependency_sources']:
            relative = 'Source/archives/' + dependency['file']
            if relative not in extras or digest(stage / relative) != dependency['bundle_archive_sha256']:
                raise ValueError(f'Dependency source failed its SHA-256 check: {relative}')
        for relative, expected in seed['runtime_license_sha256'].items():
            if relative not in extras or digest(stage / relative) != expected:
                raise ValueError(f'Runtime notice failed its SHA-256 check: {relative}')
        return seed, extras


def build_package(stage, cargo):
    build_env = os.environ.copy()
    rustflags = build_env.get('CARGO_ENCODED_RUSTFLAGS')
    flags = rustflags.split('\x1f') if rustflags else build_env.get('RUSTFLAGS', '').split()
    # Rust panic messages can include absolute paths to vendored crates.
    for folder in {stage.absolute(), stage.resolve()}:
        flags.append(f'--remap-path-prefix={folder}=sota-folio')
    build_env['CARGO_ENCODED_RUSTFLAGS'] = '\x1f'.join(flags)
    subprocess.run(
        ['powershell.exe', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
         str(stage / 'Build/Prepare-Windows.ps1'), '-Cargo', cargo, '-Offline'],
        cwd=stage, env=build_env, check=True,
    )
    for name in NATIVE_HELPERS:
        binary = (stage / 'runtime' / name).read_bytes().lower()
        windows_paths = (b':\\users\\', b':/users/', b'\\appdata\\local\\temp\\sota-build-')
        if any(path in binary or path.decode('ascii').encode('utf-16le') in binary
               for path in windows_paths):
            raise ValueError(f'Local build path in {name}. Check the compiler path remapping.')
    subprocess.run(
        [str(stage / 'runtime/python.exe'), '-B', '-X', 'utf8', 'Build/build.py', 'zip'],
        cwd=stage, check=True,
    )
    return stage / 'dist' / ZIP_NAME


def make_source(stage, portable, checkout, seed, extras):
    app_hashes = {}
    runtime_hashes = {}
    with ZipFile(portable) as package:
        for name, info in archive_members(package, 'Sota Folio').items():
            if name.startswith('runtime/'):
                if name.startswith(('runtime/ocr/', 'runtime/cleanup/')) or name in {'runtime/python.exe', 'runtime/boko/boko.exe', 'runtime/kindle_usb.exe'}:
                    runtime_hashes[name] = sha256(package.read(info)).hexdigest()
            else:
                if name not in checkout and name not in extras:
                    raise ValueError(f'Missing corresponding source: {name}')
                app_hashes[name] = sha256(package.read(info)).hexdigest()
                if app_hashes[name] != digest(stage / name):
                    raise ValueError(f'Packaged file differs from its source: {name}')

    checksum = digest(portable)
    manifest = {
        'portable_zip': portable.name,
        'portable_zip_sha256': checksum,
        'license': 'AGPL-3.0-only for Sōta Folio application code',
        'matching_source_sha256': app_hashes,
        'runtime_binary_sha256': runtime_hashes,
        **{key: seed[key] for key in ('dependency_sources', 'runtime_license_sha256', 'locked_boko_crates')},
    }
    guide = (
        f'# Sōta Folio corresponding source\n\n'
        f'This bundle accompanies **{portable.name}**.\n\n'
        f'**Portable ZIP SHA-256** `{checksum}`\n\n'
        '[Read the product guide](README.md) or [build on Windows](docs/DEVELOPMENT.md). '
        'The portable ZIP contains the offline OCR pack. See `Build/prepare_ocr.py` and the wheel lists `Build/ocr-wheels.json` and `Build/cleanup-wheels.json` for its verified inputs. '
        'To rebuild the PDF engine, run `Source/release-build/Prepare-MuPDF.py` to unpack '
        'MuPDF and restore its build templates. Set `PYMUPDF_SETUP_MUPDF_BUILD` to the '
        'unpacked MuPDF directory when building the bundled PyMuPDF version. '
        'See the [application license](LICENSE) and [third-party notices](Licenses/Third-party%20notices.txt).\n'
    )
    source = stage / 'dist' / SOURCE_NAME
    with ZipFile(source, 'x', compression=ZIP_DEFLATED, compresslevel=5) as output:
        for name in sorted(set(checkout) | extras):
            mode = ZIP_STORED if name.endswith(('.zip', '.gz', '.tgz', '.otf')) else ZIP_DEFLATED
            output.write(stage / name, f'{SOURCE_ROOT}/{name}', compress_type=mode)
        output.writestr(f'{SOURCE_ROOT}/RELEASE-SOURCE.md', guide)
        output.writestr(f'{SOURCE_ROOT}/SOURCE-MANIFEST.json', json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    with ZipFile(source) as output:
        if bad := output.testzip():
            raise ValueError(f'Invalid source ZIP entry: {bad}')
    return source


def release(portable, source, cargo):
    dist = ROOT / 'dist'
    reserved = {dist / ZIP_NAME, dist / SOURCE_NAME}
    if {portable.resolve(), source.resolve()} & {path.resolve() for path in reserved}:
        raise ValueError('Keep the input release pair outside the build output folder dist/.')
    checkout = checkout_paths()
    with tempfile.TemporaryDirectory(prefix='sota-build-') as scratch:
        stage = Path(scratch)
        seed, extras = populate(stage, portable, source, checkout)
        package = build_package(stage, cargo)
        sources = make_source(stage, package, checkout, seed, extras)
        dist.mkdir(exist_ok=True)
        checksums = []
        with tempfile.TemporaryDirectory(prefix='.release-', dir=dist) as pending:
            for artifact in (package, sources):
                temporary = Path(pending) / artifact.name
                shutil.copyfile(artifact, temporary)
                checksums.append(f'{digest(temporary)}  {artifact.name}')
            for temporary in Path(pending).iterdir():
                temporary.replace(dist / temporary.name)
        (dist / 'SHA256SUMS.txt').write_text('\n'.join(checksums) + '\n', encoding='ascii')
    print(f'Portable ZIP, corresponding source, and checksums are ready in {dist}.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('portable_zip', type=Path)
    parser.add_argument('source_zip', type=Path)
    parser.add_argument('--cargo', default='cargo')
    args = parser.parse_args()
    try:
        if os.name != 'nt':
            raise OSError('A portable release requires Windows.')
        release(args.portable_zip, args.source_zip, args.cargo)
    except (OSError, ValueError, KeyError, BadZipFile, subprocess.CalledProcessError) as error:
        parser.exit(1, f'Release build failed: {error}\n')


if __name__ == '__main__':
    main()
