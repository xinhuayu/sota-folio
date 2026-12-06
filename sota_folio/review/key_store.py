"""Explicit opt-in, current-user Windows DPAPI storage outside the release tree."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import tempfile

# Keep the storage path and entropy compatible with existing saved keys.
_ENTROPY = b'Ebook Converter AI review v1'


def key_file():
    return Path(os.environ['LOCALAPPDATA']) / 'Ebook Converter' / 'openai-key.bin'


class _Blob(ctypes.Structure):
    _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_ubyte))]


def _blob(data):
    buffer = ctypes.create_string_buffer(data)
    return _Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _protect(data, decrypt=False):
    if os.name != 'nt':
        raise OSError('Saved keys require Windows user protection.')
    crypt = ctypes.WinDLL('crypt32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    func = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    func.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.POINTER(_Blob),
                     ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    func.restype = wintypes.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    source, keep_source = _blob(data)
    entropy, keep_entropy = _blob(_ENTROPY)
    output = _Blob()
    if not func(ctypes.byref(source), None, ctypes.byref(entropy), None, None, 1, ctypes.byref(output)):
        raise OSError('Windows could not protect or unlock the saved key.')
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel.LocalFree(output.pbData)


def save_key(key, path=None):
    key = key.strip()
    if not key or len(key) > 8192 or any(c in key for c in '\r\n\x00'):
        raise ValueError('Enter a valid key in the masked field.')
    encrypted = _protect(key.encode('utf-8'))
    target = Path(path) if path is not None else key_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix='.key-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(encrypted)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def load_key(path=None):
    target = Path(path) if path is not None else key_file()
    try:
        if target.stat().st_size > 65536:
            return None
        value = _protect(target.read_bytes(), decrypt=True).decode('utf-8')
        if not value or len(value) > 8192 or any(c in value for c in '\r\n\x00'):
            return None
        return value
    except (OSError, UnicodeError):
        return None


def forget_key(path=None):
    (Path(path) if path is not None else key_file()).unlink(missing_ok=True)
