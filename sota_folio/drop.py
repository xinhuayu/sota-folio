"""Explorer file drops on the main Tk window, without a runtime dependency."""
from collections import deque
import ctypes
from ctypes import wintypes
from pathlib import Path

INPUTS = (".pdf", ".epub", ".mobi", ".azw3", ".azw", ".prc", ".docx",
          ".txt", ".md", ".markdown", ".html", ".htm")


def split_drop(names):
    books, kfx, skipped = [], [], []
    for path in dict.fromkeys(Path(name) for name in names):
        try:
            valid = path.is_file()
        except OSError:
            valid = False
        ext = path.suffix.lower()
        if valid and ext in INPUTS:
            books.append(path)
        elif valid and ext == ".kfx":
            kfx.append(path)
        else:
            skipped.append(path)
    return tuple(books), tuple(kfx), tuple(skipped)


def install(root, receive):
    """Register the native outer window. Defer all UI work to the Tk event loop."""
    user = ctypes.WinDLL("user32", use_last_error=True)
    shell = ctypes.WinDLL("shell32", use_last_error=True)
    controls = ctypes.WinDLL("comctl32", use_last_error=True)
    hwnd, uint = wintypes.HWND, wintypes.UINT
    word, signed = ctypes.c_size_t, ctypes.c_ssize_t
    proc = ctypes.WINFUNCTYPE(signed, hwnd, uint, word, signed, word, word)

    def api(lib, name, result, *args):
        func = getattr(lib, name)
        func.argtypes = args
        func.restype = result
        return func

    ancestor = api(user, "GetAncestor", hwnd, hwnd, uint)
    accept = api(shell, "DragAcceptFiles", None, wintypes.HANDLE, wintypes.BOOL)
    query = api(shell, "DragQueryFileW", uint, wintypes.HANDLE, uint, wintypes.LPWSTR, uint)
    finish = api(shell, "DragFinish", None, wintypes.HANDLE)
    attach = api(controls, "SetWindowSubclass", wintypes.BOOL, hwnd, proc, word, word)
    detach = api(controls, "RemoveWindowSubclass", wintypes.BOOL, hwnd, proc, word)
    forward = api(controls, "DefSubclassProc", signed, hwnd, uint, word, signed)
    window = ancestor(root.winfo_id(), 2)  # GA_ROOT resolves Tk's native frame
    wm_dropfiles = 0x0233

    # A posted WM_DROPFILES arrives inside Tcl's native event dispatch.
    # Even calling Tk.after_idle from the ctypes callback can corrupt the
    # interpreter thread state. Only exchange plain data across that boundary.
    pending = deque()

    @proc
    def dispatch(handle, message, arg, param, token, ref):
        if message != wm_dropfiles:
            return forward(handle, message, arg, param)
        paths = []
        try:
            for index in range(query(arg, 0xffffffff, None, 0)):
                length = query(arg, index, None, 0)
                if length:
                    buf = ctypes.create_unicode_buffer(length + 1)
                    if query(arg, index, buf, len(buf)) == length:
                        paths.append(buf.value)
        finally:
            finish(arg)
        if paths:
            pending.append(tuple(paths))
        return 0

    if not window or not attach(window, dispatch, 1, 0):
        raise ctypes.WinError(ctypes.get_last_error())
    accept(window, True)

    def drain():
        nonlocal timer
        timer = None
        try:
            if pending:
                receive(pending.popleft())
        finally:
            if not closed:
                timer = root.after(120, drain)

    closed = False
    timer = root.after(120, drain)

    def close(event):
        nonlocal closed
        if event.widget is root:
            closed = True
            if timer is not None:
                root.after_cancel(timer)
            pending.clear()
            accept(window, False)
            detach(window, dispatch, 1)

    # Keep the callback alive until the subclass has been removed.
    root.bind("<Destroy>", close, add="+")
