"""Verified USB transfer through Windows native WPD, including MTP Kindles."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from time import monotonic
from datetime import datetime, timezone
from uuid import uuid4

from sota_folio.filenames import book_filename, folder_filename_limit
from sota_folio.paths import RUNTIME_DIR


KINDLE_FORMATS = frozenset({'.kfx', '.azw3', '.epub'})


def _shell(request):
    if os.name != 'nt':
        raise OSError('Kindle USB transfer requires Windows.')
    request = dict(request)
    if request.get('action') == 'copy' and request.get('replace_existing'):
        stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
        request['transfer_id'] = f'{stamp}-{uuid4().hex}'
    with tempfile.TemporaryDirectory(prefix='kindle-transfer-') as temporary:
        work = Path(temporary)
        request_path, response_path = work / 'request.json', work / 'response.json'
        request_path.write_text(json.dumps(request), encoding='utf-8')
        helper = RUNTIME_DIR / 'kindle_usb.exe'
        if not helper.is_file():
            raise OSError('The Kindle USB helper is missing. Extract the complete portable package or rebuild it.')
        with subprocess.Popen(
            [str(helper), str(request_path), str(response_path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ) as process:
            try:
                exit_code = _wait_helper(process, request, work / 'existing-size.txt')
            except subprocess.TimeoutExpired:
                process.kill()
                raise OSError(_timeout_message(request)) from None
        if not response_path.exists():
            raise OSError('Windows could not access the Kindle USB connection. Reconnect it and try again.')
        result = json.loads(response_path.read_text(encoding='utf-8-sig'))
        if exit_code or result.get('error'):
            raise OSError(result.get('error', 'Kindle USB transfer failed.'))
        return result


# Slow MTP links can move about 256 KB/s. A replacement reads the old book
# several times (hashes and backup) and then uploads and hashes the new one,
# so the limit scales with the book instead of stopping a long transfer midway.
MTP_BYTES_PER_SECOND = 256 * 1024
MTP_PASSES = 8


def _helper_timeout(request, existing_size=0):
    if request.get('action') == 'discover':
        return 30
    try:
        size = Path(request['source']).stat().st_size
    except (KeyError, OSError):
        size = 0
    return 660 + MTP_PASSES * (size + existing_size) // MTP_BYTES_PER_SECOND


def _wait_helper(process, request, existing_size_path):
    timeout = _helper_timeout(request)
    started = monotonic()
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        # WPD supplies the old size once it locates the replacement target.
        # Keep the same process running when the initial estimate was too short.
        try:
            old_size = int(existing_size_path.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            old_size = 0
        budget = _helper_timeout(request, old_size)
        remaining = budget - (monotonic() - started)
        if budget <= timeout or remaining <= 0:
            raise
        return process.wait(timeout=remaining)


def _timeout_message(request):
    message = 'The Kindle transfer did not finish in time. Check the book on the Kindle before retrying.'
    backup_root, transfer_id = request.get('backup_folder'), request.get('transfer_id')
    if not request.get('replace_existing') or not (backup_root and transfer_id):
        return message
    session = Path(backup_root) / transfer_id
    try:
        record = json.loads(_io_path(session / 'Transfer.json').read_text(encoding='utf-8-sig'))
        status = record['status']
        backup = session / request['name']
        if record['target'] != request['name'] or not _io_path(backup).is_file():
            return message
    except (OSError, ValueError, TypeError, KeyError):
        return message
    return (f'{message} Replacement status: {status}. If the book is missing from the Kindle, '
            f'copy the verified original back from {backup}.')


def discover_kindles():
    return _shell({'action': 'discover'}).get('devices', [])


def _io_path(path):
    """Use extended Windows paths for backups while keeping display paths plain."""
    path = Path(path).absolute()
    if os.name != 'nt' or str(path).startswith('\\\\?\\'):
        return path
    value = str(path)
    return Path('\\\\?\\UNC\\' + value[2:] if value.startswith('\\\\') else '\\\\?\\' + value)


def _hash(path):
    with _io_path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def replace_in_folder(source, target, backup_folder, previous=None):
    """Verify a permanent computer backup before an atomic same-name replacement."""
    source, target = Path(source), Path(target)
    backup_root = Path(backup_folder).expanduser().resolve()
    if backup_root.is_relative_to(target.parent.resolve()):
        raise ValueError('Choose a computer backup folder outside the Kindle book folder.')
    original_hash, expected = _hash(target), _hash(source)
    if previous is not None and original_hash != previous:
        raise OSError("The Kindle file changed since the last transfer. Existing copy kept.")
    session = backup_root / (datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S') + '-' + uuid4().hex[:8])
    _io_path(session).mkdir(parents=True, exist_ok=False)
    backup = session / target.name
    with _io_path(target).open('rb') as incoming, _io_path(backup).open('xb') as output:
        shutil.copyfileobj(incoming, output)
    if _hash(backup) != original_hash or _hash(target) != original_hash:
        raise OSError(f'Backup verification failed; Kindle original kept. Backup: {backup}')
    journal = dict(target=str(target), backup=str(backup), original_sha256=original_hash,
                   new_sha256=expected, status='backup verified')
    manifest = session / 'Transfer.json'
    def record(status):
        journal['status'] = status
        _io_path(manifest).write_text(json.dumps(journal, indent=2), encoding='utf-8')
    record('backup verified')
    replaced = False
    try:
        with tempfile.TemporaryDirectory(prefix='.kindle-transfer-', dir=_io_path(target.parent)) as tmp:
            staged = Path(tmp) / target.name
            shutil.copyfile(_io_path(source), _io_path(staged))
            if _hash(staged) != expected or _hash(target) != original_hash:
                raise OSError('Book changed during transfer; existing Kindle file kept.')
            os.replace(_io_path(staged), _io_path(target))
            replaced = True
            if _hash(target) != expected:
                raise OSError('Kindle replacement failed verification.')
        record('replaced and SHA256 verified')
    except Exception as error:
        if replaced:
            try:
                shutil.copyfile(_io_path(backup), _io_path(target))
                if _hash(target) != original_hash:
                    raise OSError('Restored book hash mismatch')
                record('original restored after transfer failure')
            except Exception as restore:
                record('restore failed; permanent backup retained')
                raise OSError(f'{error}; restoration failed: {restore}. Original backup: {backup}') from error
        else:
            record('transfer failed; original kept')
        raise OSError(f'{error}. Original backup: {backup}') from error
    return dict(kindle_copy=str(target), kindle_verified=True, kindle_replaced=True, kindle_backup=str(backup))


def copy_to_folder(source, folder, *, replace_existing=False, backup_folder=None, previous=None):
    """Exclusive creation and byte verification; also supports mounted Kindles."""
    source, folder = Path(source), Path(folder)
    if not folder.is_dir():
        raise OSError('The Kindle documents folder is no longer available.')
    if source.suffix.lower() not in KINDLE_FORMATS:
        raise ValueError('Choose a KFX, AZW3 or EPUB book.')
    target = folder / book_filename(source.stem, source.suffix.lower(), limit=folder_filename_limit(folder))
    if _io_path(target).exists():
        with _io_path(source).open('rb') as a, _io_path(target).open('rb') as b:
            identical = hashlib.file_digest(a, 'sha256').digest() == hashlib.file_digest(b, 'sha256').digest()
        if identical:
            return {'kindle_copy': str(target), 'kindle_verified': True, 'kindle_already_present': True}
        if replace_existing:
            if backup_folder is None:
                raise ValueError('Choose a computer backup folder before replacing Kindle books.')
            return replace_in_folder(source, target, backup_folder, previous)
        return {'kindle_skipped': 'A different book already uses this filename; the existing file was kept.'}
    output = _io_path(target).open('xb')
    try:
        with output, _io_path(source).open('rb') as incoming:
            shutil.copyfileobj(incoming, output)
        with _io_path(source).open('rb') as a, _io_path(target).open('rb') as b:
            if hashlib.file_digest(a, 'sha256').digest() != hashlib.file_digest(b, 'sha256').digest():
                raise OSError('The copied book did not pass verification.')
    except Exception:
        # Only remove the file this operation created, never an existing book.
        _io_path(target).unlink(missing_ok=True)
        raise
    return {'kindle_copy': str(target), 'kindle_verified': True}


def _copy_mounted_book(source, folder, name, replace_existing, backup_folder, previous):
    if name is None:
        return copy_to_folder(source, folder, replace_existing=replace_existing, backup_folder=backup_folder, previous=previous)
    with tempfile.TemporaryDirectory(prefix='kindle-name-') as tmp:
        staged = Path(tmp) / book_filename(Path(name).stem, source.suffix.lower(), limit=folder_filename_limit(folder))
        shutil.copyfile(_io_path(source), _io_path(staged))
        return copy_to_folder(staged, folder, replace_existing=replace_existing, backup_folder=backup_folder, previous=previous)


def _copy_mounted_thumbnail(thumbnail, book, expected_book_hash, refresh_backup=None):
    if _hash(book) != expected_book_hash:
        raise OSError('The KFX changed while preparing its cover.')
    system = _io_path(book.parent.parent / 'system')
    if not system.is_dir():
        raise OSError('The Kindle cover cache is unavailable over USB.')
    folder = system / 'thumbnails'
    folder.mkdir(exist_ok=True)
    target = folder / thumbnail.name
    expected = _hash(thumbnail)
    try:
        output = target.open('xb')
    except FileExistsError:
        if _hash(target) == expected:
            return 'already present'
        if not refresh_backup:
            raise OSError('Existing Library cover differs. Kept it because replacement was not selected.')
        replace_in_folder(thumbnail, target, refresh_backup)
        return 'refreshed'
    try:
        with output, thumbnail.open('rb') as source:
            shutil.copyfileobj(source, output)
        if _hash(target) != expected:
            raise OSError('The cover thumbnail did not pass USB read-back verification.')
    except Exception:
        target.unlink(missing_ok=True)
        raise
    return 'added'


def _same_drive(backup_folder, folder):
    return os.name == 'nt' and Path(backup_folder).resolve().drive.casefold() == folder.resolve().drive.casefold()


def copy_to_kindle(source, device, *, name=None, replace_existing=False, backup_folder=None, previous=None):
    source = Path(source).resolve()
    extension = source.suffix.lower()
    if extension not in KINDLE_FORMATS or not source.is_file():
        raise ValueError('Choose an existing KFX, AZW3 or EPUB book.')
    # Refresh the device list to catch unplugging or selecting an obsolete target.
    current = next((item for item in discover_kindles() if item['id'] == device['id']), None)
    if current is None:
        raise OSError('The selected Kindle is disconnected. Your local book copy is saved.')

    with tempfile.TemporaryDirectory(prefix='kindle-cover-') as temporary:
        thumbnail = thumbnail_book_hash = warning = None
        if extension == '.kfx':
            from PIL import Image
            from zipfile import BadZipFile
            from xml.etree.ElementTree import ParseError
            from sota_folio.convert.kfx.writer import make_kindle_thumbnail

            try:
                thumbnail_book_hash = _hash(source)
                thumbnail = make_kindle_thumbnail(source, Path(temporary))
                if thumbnail is None:
                    warning = "KFX has no designated cover. No Library thumbnail was generated."
            except (OSError, ValueError, KeyError, AttributeError, ParseError, BadZipFile, Image.DecompressionBombError) as error:
                warning = str(error)

        if current['kind'] == 'folder':
            folder = Path(current['path'])
            if replace_existing and backup_folder and _same_drive(backup_folder, folder):
                raise ValueError('Choose a backup folder on your computer, outside the Kindle drive.')
            if extension == '.epub':
                folder = folder.parent / 'EPUB Books'
                folder.mkdir(exist_ok=True)
            result = _copy_mounted_book(source, folder, name, replace_existing, backup_folder, previous)
            if thumbnail and result.get('kindle_verified'):
                try:
                    result['kindle_thumbnail'] = _copy_mounted_thumbnail(
                        thumbnail, Path(result['kindle_copy']), thumbnail_book_hash,
                        backup_folder if replace_existing else None
                    )
                except OSError as error:
                    warning = str(error)
        else:
            request = {
                'action': 'copy', 'device': current['id'], 'source': str(source),
                'replace_existing': bool(replace_existing),
                'backup_folder': str(Path(backup_folder).expanduser().resolve()) if backup_folder else None,
                'name': book_filename(Path(name).stem if name else source.stem, extension, limit=240),
            }
            if previous is not None:
                request["previous_sha256"] = previous
            if thumbnail:
                request.update(thumbnail=str(thumbnail), thumbnail_book_sha256=thumbnail_book_hash)
            result = _shell(request)
        if extension == ".kfx" and result.get("kindle_verified") and not result.get("kindle_thumbnail"):
            warning = warning or result.get("kindle_thumbnail_warning") or "Library thumbnail was not verified."
        if warning and result.get('kindle_verified'):
            result['kindle_thumbnail_warning'] = warning
        return result
