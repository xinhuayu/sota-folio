"""The Sōta Folio window: one book list, with settings kept for each book."""

import hashlib
import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import queue
import subprocess
import threading
from time import monotonic
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from PIL import Image, ImageOps, ImageTk

from sota_folio import __version__
from sota_folio import books as model
from sota_folio.kindle import history
from sota_folio import preferences as stored
from sota_folio.books import result_state
from sota_folio.drop import INPUTS, install as install_drop, split_drop
from sota_folio.filenames import available_output, folder_filename_limit, plan_kindle_names
from sota_folio.jobs import Background, Job, isolated_conversion, early_watermarks, inspect_pdf, mark_pictures, page_comparison
from sota_folio.paths import LOGO_PATH
from sota_folio.reader.server import BrowserReader, EXTENSIONS as READER_FORMATS
from sota_folio.summary import conversion_summary
from sota_folio.tool_tabs import CleanTab, ReadTab, ShrinkTab
from sota_folio.widgets import ScrollFrame, points, set_enabled, wrapped

APP_NAME = "Sōta Folio"
WINDOWS_APP_ID = "SotaFolio.Desktop"
CONVERT, CLEAN, SHRINK, READ = range(4)
GUIDE = """Convert
Add books or drop them anywhere in the window. Select a book to see its settings. Page numbers and language belong to that book only. “Use these choices for all books” copies the other settings.

Select rows to show Remove selected book(s) and Clear all books. Use Ctrl or Shift to select multiple books. Escape hides the actions. Undo removal restores books with their settings during this session.

Settings → Books to convert at once controls the next batch. Kindle transfers run one at a time.

Choose a format, then Convert. KFX and AZW3 are for the Kindle reader. EPUB suits other readers and allows the optional AI check. Originals are never changed, and an existing file is never replaced: the new one gets a number.

After converting
“Check 3 things” means the converter noticed something to compare with the original. Select the book to read the list. For PDFs, Show page opens the original page. The checks cannot find every mistake, so look through a few pages of each book.

PDF and EPUB cleanup
PDF conversion removes running headers and page numbers. Page footnotes are kept. To leave them out, tick “Remove small-print page footnotes” under More options. Stamps from known download sites, and the same stamp repeated in the page margins, are removed automatically with their dates. Details lists what was removed. Under More options, use Find repeated text to choose an additional line for this PDF. Only choose a line you want removed everywhere. Use Clean → Clean EPUBs to repair existing EPUBs and save separate copies.

Scanned PDFs
Try a short page range first. Page 1 is the first page of the file, whatever number is printed on it. Check the page numbers in any recognition warnings. The converter keeps usable text from other pages and may save a difficult page as an image. If the language is wrong, choose it yourself. For a poor text layer, turn on “Recognize scanned pages again” under More options.

Pictures
Grayscale makes KFX files smaller and keeps the cover in color. Choose Keep original for color-coded maps and charts. This disables screen fitting. Some formats still require image conversion.

Kindle
Connect the Kindle by USB. Turn on Copy to Kindle before conversion or select a verified result and click Copy to Kindle afterward. If a book needs review, open Details and choose Copy to Kindle anyway to confirm a one-time transfer. If a transfer fails, use Retry Kindle copy. A local copy is always saved first. Review the planned filenames and backup folder before approving replacements. A different book with the same name on the Kindle is skipped unless you turn on replacement in Settings, which backs it up on this computer first.

Other tabs
Clean removes watermarks and whitens paper. Shrink makes smaller copies of finished Kindle books. Read opens a book in your browser."""


class App:
    def __init__(self, root):
        self.root = root
        self.preferences = stored.load()
        self.defaults = model.settings_from(self.preferences.book_defaults)
        self.books = []
        self.recent_books = []    # most recently selected last
        self.removals = []        # in memory only, bounded to ten actions
        self.shown = None           # book in the settings panel
        self.job = None
        self.review_open = False
        self.more = False
        self.binding = False        # true while the panel is being filled
        self.background = Background()
        self.looking = threading.Event()    # set to end the quick watermark check
        self.pictures = {}          # recent watermark previews, so a redraw does not flicker
        self.viewing = {}           # book -> (mark number, page) on show
        self.waiting_for = {}       # pending preview -> current panel callback
        self.blank = tk.PhotoImage(master=root, width=1, height=1)      # gives a label a size in pixels
        self.mark_variables = []    # Tk keeps only the names
        self.reader = BrowserReader()
        self.replace_on_kindle = tk.BooleanVar(root, False)   # never remembered: it changes the device
        self.copy_to_kindle = tk.BooleanVar(root, False)
        self.output_format = tk.StringVar(root, self.preferences.output_format)
        self.status = tk.StringVar(root)
        self.settings_window = None
        self.dpi = 0
        self.timers = {}
        self._look()
        self._build()
        self._rescale()
        self._poll()
        self.fill_panel()
        self.refresh()

    @property
    def suffix(self):
        return model.FORMATS[self.output_format.get()]

    def text_compression(self):
        return "compact" if self.preferences.compact_azw3 else "palmdoc"

    # Appearance

    def _look(self):
        root = self.root
        root.title(f"{APP_NAME} {__version__}")
        try:
            with Image.open(LOGO_PATH) as source:
                logo = source.convert("RGBA")
            bounds = logo.getchannel("A").point(lambda a: 255 if a >= 16 else 0).getbbox()
            logo = logo.crop(bounds)
            # Windows can use either the class icon or the window's own icon.
            # Supply both, with square images for small and high-DPI taskbars.
            self.window_icons = [
                ImageTk.PhotoImage(ImageOps.pad(logo, (size, size), Image.Resampling.LANCZOS,
                                               color=(0, 0, 0, 0)), master=root)
                for size in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
            ]
            root.iconphoto(True, *self.window_icons)
            root.iconphoto(False, *self.window_icons)
            edge = points(root, 20)
            logo.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            self.brand = ImageTk.PhotoImage(logo, master=root)
        except (OSError, ValueError):
            pass
        root.option_add("*TCombobox*Listbox.font", "TkTextFont")
        self.fonts = [font.nametofont(name, root=root) for name in ("TkDefaultFont", "TkTextFont")]
        self.heading = font.Font(root, family="Segoe UI", size=11, weight="bold")
        self.small = font.Font(root, family="Segoe UI", size=9)
        style = ttk.Style(root)
        style.configure("Heading.TLabel", font=self.heading)
        style.configure("Muted.TLabel", font=self.small, foreground="#555555")
        style.configure("Warn.TLabel", foreground="#8A4B00")
        style.configure("Good.TLabel", foreground="#20663A")
        style.configure("Bad.TLabel", foreground="#A12622")
        style.configure("More.TButton", anchor="w")
        # Native Windows buttons ignore fills, so the main button borrows a drawable border.
        style.element_create("Main.border", "from", "clam", "Button.border")
        style.layout("Main.TButton", [("Main.border", {"sticky": "nswe", "children": [
            ("Button.focus", {"sticky": "nswe", "children": [
                ("Button.padding", {"sticky": "nswe", "children": [
                    ("Button.label", {"sticky": "nswe"})]})]})]})])
        style.configure("Main.TButton", background="#174866", foreground="#FFFFFF", bordercolor="#174866",
                        lightcolor="#174866", darkcolor="#174866", font=self.heading)
        style.map("Main.TButton",
                  background=[("disabled", "#E6E6E6"), ("pressed", "#0E3047"), ("active", "#1F5E85")],
                  foreground=[("disabled", "#595959")], bordercolor=[("disabled", "#BDBDBD")],
                  lightcolor=[("disabled", "#E6E6E6")], darkcolor=[("disabled", "#E6E6E6")])

    def _rescale(self):
        """Follow the DPI of the monitor the window is on."""
        get_dpi = ctypes.windll.user32.GetDpiForWindow
        get_dpi.argtypes, get_dpi.restype = [wintypes.HWND], wintypes.UINT
        dpi = get_dpi(self.root.winfo_id())
        if dpi and dpi != self.dpi:
            self.dpi = dpi
            self.root.tk.call("tk", "scaling", dpi / 72)
            for item in self.fonts:
                item.configure(family="Segoe UI", size=10)
            self.heading.configure(size=11)
            self.small.configure(size=9)
            line = self.fonts[0].metrics("linespace")
            style = ttk.Style(self.root)
            style.configure("TButton", padding=(points(self.root, 6), points(self.root, 2)))
            style.configure("Main.TButton", padding=(points(self.root, 11), points(self.root, 4)))
            style.configure("TNotebook.Tab", padding=(points(self.root, 10), points(self.root, 4)))
            style.configure("Book.Treeview", rowheight=line * 2 + points(self.root, 7))
            style.configure("Single.Treeview", rowheight=line + points(self.root, 6))
            self.tree.column("state", width=self.fonts[0].measure("Saved · check 88 things") + points(self.root, 10))
            self.root.minsize(min(points(self.root, 570), self.root.winfo_screenwidth() - 40),
                              min(points(self.root, 390), self.root.winfo_screenheight() - 90))
        self.timers["scale"] = self.root.after(500, self._rescale)

    # Layout

    def _build(self):
        root, pad = self.root, points(self.root, 9)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(0, weight=1)
        self.tabs = ttk.Notebook(root)
        self.tabs.grid(row=0, column=0, sticky="nsew", padx=pad, pady=(pad, 0))
        corner = ttk.Frame(root)
        corner.place(relx=1, x=-pad, y=points(root, 4), anchor="ne")
        if getattr(self, "brand", None):
            ttk.Label(corner, image=self.brand).pack(side="left", padx=(0, pad))
        ttk.Button(corner, text="Settings", command=self.open_settings).pack(side="left", padx=(0, 5))
        ttk.Button(corner, text="Help", command=self.open_guide).pack(side="left")

        convert = ttk.Frame(self.tabs, padding=pad)
        self.tabs.add(convert, text="Convert")
        self.clean_tab = CleanTab(self.tabs, self)
        self.tabs.add(self.clean_tab, text="Clean")
        self.shrink_tab = ShrinkTab(self.tabs, self)
        self.tabs.add(self.shrink_tab, text="Shrink")
        self.read_tab = ReadTab(self.tabs, self)
        self.tabs.add(self.read_tab, text="Read")
        from sota_folio.audit_tab import AuditTab
        self.audit_tab = AuditTab(self.tabs, self)
        self.tabs.add(self.audit_tab, text="Kindle audit")
        self.tabs.enable_traversal()

        convert.columnconfigure(0, weight=3, uniform="half")
        convert.columnconfigure(1, weight=2, uniform="half")
        convert.rowconfigure(0, weight=1)
        self._build_list(convert, pad)
        self.panel = ScrollFrame(convert, padding=(pad, 0, 0, 0))
        self.panel.grid(row=0, column=1, sticky="nsew")
        self.result_area = ttk.Frame(self.panel.body)
        self.result_area.grid(row=0, column=0, sticky="ew")
        self.result_area.columnconfigure(0, weight=1)
        self.settings_area = ttk.Frame(self.panel.body)
        self.settings_area.grid(row=1, column=0, sticky="ew")
        self.settings_area.columnconfigure(0, weight=1)
        self._build_bar(convert, pad)

        self.footer = ttk.Frame(root, padding=(pad, pad, pad, 0))
        self.footer.grid(row=1, column=0, sticky="ew")
        self.footer.columnconfigure(1, weight=1)
        self.activity = ttk.Label(self.footer)
        self.activity.grid(row=0, column=0, sticky="w", padx=(0, pad))
        self.progress = ttk.Progressbar(self.footer)
        self.progress.grid(row=0, column=1, sticky="ew")
        self.stop_button = ttk.Button(self.footer, text="Stop after this book", command=self.stop_job)
        self.stop_button.grid(row=0, column=2, padx=(pad, 0))
        self.cancel_button = ttk.Button(self.footer, text="Cancel", command=self.cancel_job)
        self.cancel_button.grid(row=0, column=3, padx=(6, 0))
        self.footer.grid_remove()
        ttk.Label(root, textvariable=self.status, padding=(pad, 5)).grid(row=2, column=0, sticky="ew")

    def _build_list(self, parent, pad):
        left = ttk.Frame(parent)
        left.grid(row=0, column=0, sticky="nsew")
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        tools = ttk.Frame(left)
        tools.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(tools, text="Book queue", style="Heading.TLabel").pack(side="left")
        self.undo_button = ttk.Button(left, text="Undo removal", command=self.undo_removal)
        self.undo_button.grid(row=3, column=0, sticky="w", pady=(5, 0))
        self.undo_button.grid_remove()
        self.selection_tools = ttk.Frame(left)
        self.selection_tools.grid(row=2, column=0, sticky="ew", pady=(5, 0))
        self.remove_button = ttk.Button(self.selection_tools, text="Remove selected book(s)",
                                        command=self.remove, width=-1)
        self.remove_button.pack(side="left")
        self.clear_button = ttk.Button(self.selection_tools, text="Clear all books", command=self.clear, width=-1)
        self.clear_button.pack(side="right")
        ttk.Button(tools, text="Add books…", command=self.choose_books, width=-1).pack(side="right")
        box = ttk.Frame(left)
        box.grid(row=1, column=0, sticky="nsew")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(box, columns=("state",), show="tree", selectmode="extended", style="Book.Treeview")
        self.tree.column("state", stretch=False)
        self.tree.bind("<Configure>", self._resize_names)
        self.tree.bind("<ButtonRelease-1>", self._resize_names, add="+")
        self.tree.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        bar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.bind("<<TreeviewSelect>>", lambda event: self.select())
        self.tree.bind("<Delete>", lambda event: self.remove())
        self.tree.bind("<Escape>", lambda event: self.tree.selection_remove(self.tree.selection()))
        self.tree.bind("<Control-a>", lambda event: self.tree.selection_set(self.tree.get_children()))
        for name, color in (("check", "#8A4B00"), ("saved", "#20663A"), ("failed", "#A12622")):
            self.tree.tag_configure(name, foreground=color)
        self.empty = tk.Frame(box, background="#EFF6FA", highlightbackground="#51829E",
                              highlightthickness=1, cursor="hand2")
        middle = tk.Frame(self.empty, background="#EFF6FA")
        middle.place(relx=.5, rely=.5, anchor="center")
        self.empty_title = tk.Label(middle, text="Drop books here", font=self.heading, fg="#174866", bg="#EFF6FA")
        self.empty_title.pack()
        tk.Label(middle, text="or click to choose files\n\nPDF, EPUB, MOBI, AZW3, Word, text, Markdown, HTML",
                 font=self.small, fg="#315B70", bg="#EFF6FA").pack(pady=(4, 0))
        for widget in (self.empty, middle, *middle.winfo_children()):
            widget.bind("<Button-1>", lambda event: self.choose_books())

    def _build_bar(self, parent, pad):
        bar = ttk.Frame(parent, padding=(0, pad, 0, 0))
        bar.grid(row=1, column=0, columnspan=2, sticky="ew")
        bar.columnconfigure(3, weight=1)
        ttk.Label(bar, text="Make").grid(row=0, column=0, padx=(0, 6))
        chooser = ttk.Combobox(bar, textvariable=self.output_format, values=tuple(model.FORMATS),
                               state="readonly", width=14)
        self.format_chooser = chooser
        chooser.grid(row=0, column=1, padx=(0, pad))
        chooser.bind("<<ComboboxSelected>>", lambda event: self.format_changed())
        self.folder_button = ttk.Menubutton(bar)
        menu = tk.Menu(self.folder_button, tearoff=False)
        menu.add_command(label="New file beside each original book", command=lambda: self.set_folder(""))
        menu.add_command(label="Choose a folder…", command=self.choose_folder)
        self.folder_button.configure(menu=menu)
        self.folder_button.grid(row=0, column=2)
        self.kindle_button = ttk.Checkbutton(bar, text="Copy to Kindle", variable=self.copy_to_kindle)
        self.kindle_button.grid(row=0, column=3, sticky="w", padx=pad)
        self.convert_button = ttk.Button(bar, style="Main.TButton", command=self.convert)
        self.convert_button.grid(row=0, column=4, sticky="e")

    # Book list

    def choose_books(self):
        names = filedialog.askopenfilenames(parent=self.root, title="Add books", filetypes=[
            ("Books and documents", tuple("*" + ext for ext in INPUTS))])
        if names:
            self.add_books(map(Path, names))

    def add_books(self, paths):
        present = self.queued_paths()
        added = []
        for path in paths:
            key = os.path.normcase(path.absolute())
            if key in present:
                continue
            present.add(key)
            book = model.Book(path, self.defaults)
            self.books.append(book)
            added.append(book)
            self.inspect(book)
        self.refresh()
        if added:
            self.status.set("")
            self.preview(added[0])

    def inspect(self, book):
        if not book.is_pdf:
            return
        path = book.path
        self.background.submit(lambda: inspect_pdf(path),
                               lambda value, error: self.inspected(book, path, value, error))

    def watermarks_seen(self, book, path, value):
        if value is not None and book in self.books and book.path == path:
            book.marks = value
            if value:
                self.refresh()
                if book is self.shown:
                    self.fill_result()

    def look(self, book):
        """Check the first pages for a watermark, without holding up other work."""
        path, stop = book.path, self.looking
        self.background.submit(lambda: early_watermarks(path, stop),
                               lambda found, failed: self.watermarks_seen(book, path, () if failed else found))

    def queued_paths(self):
        return {os.path.normcase(path.absolute()) for book in self.books
                for path in (book.path, book.original) if path}

    def same_book(self, path):
        key = os.path.normcase(path.absolute())
        return next((b for b in self.books if key in (os.path.normcase(p.absolute())
                                                      for p in (b.path, b.original) if p)), None)

    def cleaned(self, kind, files):
        """The PDF cleaner saved copies, or the person chose to convert them."""
        used, busy, new = [], [], []
        for source, copy in files:
            book = self.same_book(source)
            if book is None:
                if kind == "use":
                    new.append(copy)
                continue
            book.cleaned = copy
            if kind == "use":
                (used if self.use_file(book, copy) else busy).append(book)
        if new:
            self.add_books(new)
        self.refresh()
        self.fill_result()
        if busy:
            self.status.set("The original is being converted. Choose “Use cleaned copy” when it has finished.")
        elif used or new:
            count = len(used) + len(new)
            self.status.set("The cleaned copy will be converted." if count == 1 else
                            f"{count} cleaned copies will be converted.")

    def use_file(self, book, path):
        if not path.is_file():
            messagebox.showerror("File not found", f"{path} is no longer there.", parent=self.root)
            return False
        if not book.use_file(path):
            return False
        self.forget_preview(book)
        self.inspect(book)
        self.refresh()
        if book is self.shown:
            self.fill_panel()
        return True

    def inspected(self, book, path, value, error):
        if book not in self.books or book.path != path:
            return      # removed or another copy chosen meanwhile
        if error is None:
            book.pages, book.scan, book.inspection = value
            if not book.original:
                # After the page count, so a slow file does not delay the rest.
                self.look(book)
        else:
            book.problem = str(error) or "The file could not be opened."
        if book in self.books:
            self.refresh()
            if book is self.shown:
                if self.page_total is not None and self.page_total.winfo_exists() and book.pages:
                    self.page_total.configure(text=f"of {book.pages}")
                self.fill_result()

    def forget_preview(self, book):
        self.viewing.pop(book, None)
        for key in list(self.pictures):
            if key[0] is book:
                del self.pictures[key]

    def selected_books(self):
        selected = set(self.tree.selection())
        return [book for book in self.books if str(id(book)) in selected]

    def remove(self):
        # Read the actual selection even if Tk has not delivered the event yet.
        self._remove_books(set(self.selected_books()))

    def clear(self):
        if self.tree.selection():
            self._remove_books(set(self.books))

    def _remove_books(self, targets):
        if not targets or any(book.active for book in targets):
            return
        removed = [(i, b) for i, b in enumerate(self.books) if b in targets]
        self.removals.append((removed, self.shown))
        del self.removals[:-10]
        for book in targets:
            self.forget_preview(book)
        self.books = [b for b in self.books if b not in targets]
        self.recent_books = [b for b in self.recent_books if b not in targets]
        self.refresh()
        self.preview(self.recent_books[-1] if self.recent_books else next(iter(self.books), None))

    def undo_removal(self):
        if not self.removals:
            return
        removed, selected = self.removals.pop()
        restored = []
        present = self.queued_paths()
        for index, book in removed:
            paths = {os.path.normcase(p.absolute()) for p in (book.path, book.original) if p}
            if present & paths:
                continue  # Re-added in the meantime. Keep its current settings.
            present.update(paths)
            self.books.insert(index, book)
            restored.append(book)
            if book.is_pdf and not book.pages and not book.problem:
                self.inspect(book)
            elif book.is_pdf and book.pages and book.marks is None and not book.original:
                self.look(book)
        self.refresh()
        if restored:
            self.preview(selected if selected in self.books else restored[0])
        else:
            self.status.set("Already in the list. Kept the current settings.")

    def pending(self):
        return [book for book in self.books if not book.problem and book.needs(self.suffix)]

    def _queue_text(self, book):
        width = self.tree.column("#0", "width") - points(self.root, 24)
        return fit_name(book.path.name, width, self.fonts[0].measure) + "\n" + book.details()

    def _resize_names(self, event):
        # Tk updates the stretch column after delivering Configure.
        if timer := self.timers.pop("names", None):
            self.root.after_cancel(timer)
        self.timers["names"] = self.root.after_idle(self._fit_queue)

    def _fit_queue(self):
        self.timers.pop("names", None)
        for book in self.books:
            row = str(id(book))
            if self.tree.exists(row):
                self.tree.item(row, text=self._queue_text(book))

    def refresh(self):
        rows = {str(id(book)): book for book in self.books}
        for row in self.tree.get_children():
            if row not in rows:
                self.tree.delete(row)
        for index, (row, book) in enumerate(rows.items()):
            state = model.status_text(book, self.suffix)
            tag = ("failed" if state.startswith(("Failed", "Can't", "Copy failed")) else "check" if
                   state in ("Needs review", "Saved with repairs", "Copy skipped", "Check cover", "Report failed") or "check" in state
                   else "saved" if state in ("Saved", "Verified", "Copied to Kindle") else "")
            options = dict(text=self._queue_text(book), values=(state,), tags=(tag,))
            if self.tree.exists(row):
                self.tree.item(row, **options)
            else:
                self.tree.insert("", index, iid=row, **options)
        if self.books:
            self.empty.place_forget()
        else:
            self.empty.place(relx=0, rely=0, relwidth=1, relheight=1)
        waiting = len(self.pending())
        self.convert_button.configure(text="Convert" if not waiting else "Convert 1 book" if waiting == 1
                                      else f"Convert {waiting} books")
        self.convert_button.state(["!disabled" if waiting and not self.job else "disabled"])
        self.update_selection_tools()
        if self.removals:
            self.undo_button.grid()
        else:
            self.undo_button.grid_remove()
        for control in (self.format_chooser, self.folder_button):
            control.state(["disabled" if self.job else "!disabled"])
        self.kindle_button.state(["!disabled" if not self.job and self.suffix in model.KINDLE_COPY else "disabled"])
        folder = self.preferences.save_folder
        self.folder_button.configure(text=f"Save new files in {shorten(Path(folder).name or folder, 24)}" if folder
                                     else "Save new file beside each book")

    def update_selection_tools(self):
        selected = self.selected_books()
        if selected:
            self.selection_tools.grid()
        else:
            self.selection_tools.grid_remove()
        self.remove_button.state(["!disabled" if selected and not any(b.active for b in selected) else "disabled"])
        self.clear_button.state(["!disabled" if selected and not any(b.active for b in self.books) else "disabled"])

    def select(self):
        selected = self.selected_books()
        if selected:
            focus = self.tree.focus()
            self._display(next((b for b in selected if str(id(b)) == focus), selected[0]))
        self.update_selection_tools()

    def _display(self, book):
        if book is not self.shown:
            self.shown = book
            if book is not None:
                if book in self.recent_books:
                    self.recent_books.remove(book)
                self.recent_books.append(book)
            self.fill_panel()

    def preview(self, book):
        """Show settings without making the book a target for Remove or Delete."""
        self.tree.selection_remove(self.tree.selection())
        if book is not None:
            self.tree.focus(str(id(book)))
            self.tree.see(str(id(book)))
        self._display(book)
        self.update_selection_tools()

    def show(self, book):
        if book is None:
            self.preview(None)
            return
        self.tree.focus(str(id(book)))
        self.tree.selection_set(str(id(book)))
        self.tree.see(str(id(book)))
        self.select()

    # Settings and result of the selected book

    def fill_panel(self):
        self.fill_result()
        self.fill_settings()
        self.panel.to_top()

    def fill_result(self):
        area, book = self.result_area, self.shown
        for child in area.winfo_children():
            child.destroy()
        area.configure(height=1)
        if book is None:
            return
        gap = points(self.root, 5)
        wrapped(area, book.path.name, style="Heading.TLabel").grid(sticky="ew", pady=(0, gap))
        if book.problem or (book.state == "failed" and book.last_format in ("", self.suffix)):
            wrapped(area, book.problem or book.error, style="Bad.TLabel").grid(sticky="ew", pady=(0, gap))
            self.fill_copies(area, book, gap)
            return
        report = book.report_for(self.suffix)
        if self.suffix not in book.saved or not report:
            if book.inspection:
                wrapped(area, book.inspection, style="Muted.TLabel").grid(sticky="ew", pady=(0, gap))
            elif book.path.suffix.lower() == ".epub":
                wrapped(area, "Checks contents links, cover and text. Choose EPUB to save a cleaned copy.",
                        style="Muted.TLabel").grid(sticky="ew", pady=(0, gap))
            self.fill_copies(area, book, gap)
            self.fill_marks(area, book, gap)
            return
        checks = model.things_to_check(report)
        output = Path(report["output"])
        wrapped(area, f"Saved as {output.name}", style="Good.TLabel").grid(sticky="ew")
        sizes = size_summary(report)
        if sizes:
            wrapped(area, sizes, style="Muted.TLabel").grid(sticky="ew")
        actions = []
        if output.suffix.lower() in READER_FORMATS:
            actions.append(("Preview", lambda: self.open_reader(output)))
        actions.extend([("Show file", lambda: self.show_file(output)),
                        ("Details", lambda: self.show_text("Details",
                            f"{book.path}\nSaved to {output}\n{sizes}\n\n{conversion_summary(report, full_corrections=True)}"))])
        action_row(area, actions, gap)
        if (not book.active and self.suffix in model.KINDLE_COPY and not report.get("kindle_verified")
                and can_copy(report, allow_review=True)):
            label = "Retry Kindle copy" if report.get("kindle_error") else "Copy to Kindle"
            if model.needs_review(report):
                label = "Copy to Kindle anyway"
            ttk.Button(area, text=label,
                       command=lambda: self.copy_saved(book)).grid(sticky="w", pady=(0, gap))
        if copy := (report.get("pdf_cleanup") or {}).get("cleaned_pdf"):
            wrapped(area, f"Cleaned PDF: {Path(copy).name}", style="Good.TLabel").grid(sticky="ew")
        if report.get("kindle_verified"):
            wrapped(area, "Copied to the Kindle and checked.", style="Good.TLabel").grid(sticky="ew")
        if book.cleaned or book.original:
            self.fill_copies(area, book, gap)
        if not checks:
            wrapped(area, "The converter flagged nothing. Still look through a few pages.",
                    style="Muted.TLabel").grid(sticky="ew", pady=(0, gap))
        else:
            ttk.Label(area, text="Please check", style="Heading.TLabel").grid(sticky="w", pady=(gap, 0))
        for check in checks:
            row = ttk.Frame(area)
            row.grid(sticky="ew", pady=(3, 3))
            row.columnconfigure(0, weight=1)
            wrapped(row, check.text, style="Warn.TLabel").grid(row=0, column=0, sticky="ew")
            if book.is_pdf and check.pages:
                ttk.Button(row, text="Show page" if len(check.pages) == 1 else "Show pages",
                           command=lambda c=check: self.compare(book, c.pages)).grid(row=0, column=1, sticky="ne", padx=(5, 0))
        destination = Path(self.preferences.save_folder or book.folder)
        if output.parent.resolve() != destination.resolve():
            actions = [("Convert again to this folder", lambda: self.convert(only=book))]
        else:
            actions = [("Convert again", lambda: self.again(book))]
        if book.is_pdf and output.suffix.lower() == ".epub":
            actions.append(("AI check (optional)…", self.open_ai_review))
        action_row(area, actions, gap)
        if not all(map(book.removes, book.marks or ())):
            ttk.Frame(area, height=gap).grid()
            self.fill_marks(area, book, gap)
        ttk.Separator(area).grid(sticky="ew", pady=gap * 2)

    def fill_copies(self, area, book, gap):
        """Choose between the original PDF and the copy saved by the PDF cleaner."""
        if not book.is_pdf:
            return
        row = ttk.Frame(area)
        if book.original:
            wrapped(area, "Converting the cleaned copy. Your settings were kept.", style="Good.TLabel").grid(sticky="ew")
            ttk.Button(row, text="Use original again",
                       command=lambda: self.use_file(book, book.original)).pack(side="left")
        elif book.cleaned:
            wrapped(area, f"Cleaned copy saved: {book.cleaned.name}", style="Good.TLabel").grid(sticky="ew")
            ttk.Button(row, text="Use cleaned copy",
                       command=lambda: self.use_file(book, book.cleaned)).pack(side="left")
        else:
            return
        row.grid(sticky="w", pady=(gap, gap * 2))
        set_enabled(row, not book.active)

    def fill_marks(self, area, book, gap):
        """Show likely watermarks on the page and choose what conversion removes."""
        self.mark_variables = []
        if not book.marks:
            return
        wrapped(area, model.watermark_note(book), style="Warn.TLabel").grid(sticky="ew", pady=(0, gap))
        index, number = self.viewing.get(book, (0, None))
        index = min(index, len(book.marks) - 1)
        number = number or book.marks[index].found.pages[0]
        for n, mark in enumerate(book.marks):
            row = ttk.Frame(area)
            row.grid(sticky="ew")
            row.columnconfigure(0, weight=1)
            ticked = tk.BooleanVar(row, book.removes(mark))
            box = ttk.Checkbutton(row, text=f"Remove {mark.label}", variable=ticked,
                                  command=lambda m=mark, v=ticked: self.choose_mark([book], m, v.get()))
            self.mark_variables.append(ticked)
            box.grid(row=0, column=0, sticky="w")
            if len(book.marks) > 1 and n != index:
                ttk.Button(row, text="Show", width=6, command=lambda n=n: self.view_mark(book, n)).grid(row=0, column=1)
            others = [b for b in self.books if b is not book and not b.active and any(
                m.signature == mark.signature and b.removes(m) != book.removes(mark) for m in b.marks or ())]
            if others and book.removes(mark):
                count = len(others)
                ttk.Button(row, text=f"Also in {count} other book{'s' if count > 1 else ''} that ha{'ve' if count > 1 else 's'} it",
                           command=lambda m=mark, o=others: self.choose_mark(o, m, True)).grid(
                               row=1, column=0, sticky="w", pady=(2, 0))
        full, part = (points(self.root, 92), points(self.root, 122)), (points(self.root, 128), points(self.root, 46))
        frame = ttk.Frame(area)
        frame.grid(sticky="w", pady=(gap, 0))
        page = tk.Label(frame, width=full[0], height=full[1], background="#E4E4E4", borderwidth=0)
        page.configure(image=self.blank, text="Opening…", compound="center")
        page.grid(row=0, column=0, rowspan=4, padx=(0, gap * 2))
        close = []
        for n, text in enumerate(("Now", "After removal")):
            ttk.Label(frame, text=text, style="Muted.TLabel").grid(row=n * 2, column=1, sticky="sw")
            label = tk.Label(frame, image=self.blank, width=part[0], height=part[1], background="#E4E4E4",
                             borderwidth=0, compound="center")
            label.grid(row=n * 2 + 1, column=1, sticky="nw")
            close.append(label)
        turn = ttk.Frame(area)
        turn.grid(sticky="w", pady=(3, gap))
        total = book.pages or number
        for text, step in (("‹", -1), ("›", 1)):
            button = ttk.Button(turn, text=text, width=3, command=lambda s=step: self.view_mark(book, index, number + s))
            button.state(["!disabled" if 1 <= number + step <= total else "disabled"])
            button.pack(side="left" if step < 0 else "right")
        ttk.Label(turn, text=f"Page {number} of {total}").pack(side="left", padx=8)
        saving = tk.BooleanVar(area, book.settings.save_cleaned)

        def keep_copy():
            book.change(save_cleaned=saving.get())
            self.fill_result()
            self.refresh()
        box = ttk.Checkbutton(area, text="Also save the cleaned PDF as a new file", variable=saving, command=keep_copy)
        self.mark_variables.append(saving)
        box.grid(sticky="w", pady=(0, gap * 2))
        box.state(["!disabled" if any(map(book.removes, book.marks)) else "disabled"])
        if book.active:
            set_enabled(area, False)
        key = (book, book.path, book.marks[index].signature, number, full, part)

        def draw(value):
            small, parts = value
            page.configure(image=small, text="")
            for label, picture in zip(close, parts or ()):
                label.configure(image=picture)
            if not parts:
                close[0].configure(text="Not found on this page")

        def ready(value, error):
            if not page.winfo_exists():
                return
            if error:
                page.configure(text="No preview")
                return
            small, parts, _ = value
            while len(self.pictures) >= 12:
                self.pictures.pop(next(iter(self.pictures)))
            self.pictures[key] = (ImageTk.PhotoImage(small, master=self.root),
                                  parts and [ImageTk.PhotoImage(p, master=self.root) for p in parts])
            draw(self.pictures[key])

        if key in self.pictures:
            draw(self.pictures[key])
        elif key in self.waiting_for:
            self.waiting_for[key] = ready
        else:
            self.waiting_for[key] = ready
            path, mark = book.path, book.marks[index]

            def finished(value, error):
                self.waiting_for.pop(key)(value, error)
            self.background.submit(lambda: mark_pictures(path, mark, number, full, part), finished)

    def view_mark(self, book, index, number=None):
        self.viewing[book] = (index, number)
        self.fill_result()

    def choose_mark(self, books, mark, remove):
        for book in books:
            for own in book.marks or ():
                if own.signature == mark.signature:
                    book.choose_mark(own, remove)
        self.fill_result()
        self.refresh()

    def again(self, book):
        if book.active:
            return
        book.reset(self.suffix)
        self.fill_result()
        self.refresh()

    def fill_settings(self):
        area, book = self.settings_area, self.shown
        for child in area.winfo_children():
            child.destroy()
        self.page_total = None
        area.configure(height=1)
        if book is None:
            wrapped(area, "Select a book to see its settings." if self.books else
                    "Add a book, choose a format below, then convert. Originals are never changed.",
                    style="Muted.TLabel").grid(sticky="ew", pady=20)
            return
        gap = points(self.root, 7)
        self.variables = []

        def keep(name, variable, convert=lambda value: value):
            def changed(*_):
                book.change(**{name: convert(variable.get())})
                self.fill_result()
                self.refresh()
            variable.trace_add("write", changed)
            self.variables.append(variable)     # Tk keeps only the name
            return variable

        def label(text):
            ttk.Label(area, text=text).grid(sticky="w")

        def choice(name, options):
            names = {value: key for key, value in options.items()}
            current = getattr(book.settings, name)
            if name == "pictures":
                current = model.effective_pictures(book.settings, self.suffix)
            variable = keep(name, tk.StringVar(area, names[current]), options.__getitem__)
            ttk.Combobox(area, textvariable=variable, values=tuple(options), state="readonly").grid(
                sticky="ew", pady=(2, gap))

        def tick(name, text):
            ttk.Checkbutton(area, text=text, variable=keep(name, tk.BooleanVar(area, getattr(book.settings, name)))).grid(
                sticky="w", pady=1)

        def entry(parent, name, width=6):
            return ttk.Entry(parent, width=width, textvariable=keep(name, tk.StringVar(area, getattr(book.settings, name))))

        if book.is_pdf:
            label("Pages (blank for all)")
            row = ttk.Frame(area)
            row.grid(sticky="w", pady=(2, gap))
            entry(row, "first_page").pack(side="left")
            ttk.Label(row, text="to").pack(side="left", padx=5)
            entry(row, "last_page").pack(side="left")
            self.page_total = ttk.Label(row, text=f"of {book.pages}" if book.pages else "")
            self.page_total.pack(side="left", padx=5)
            label("Language")
            choice("language", {name: name for name in model.LANGUAGES})
            label("Text direction in PDF")
            choice("text_direction", model.TEXT_DIRECTIONS)
        if self.suffix in {".epub", ".kfx"} and book.path.suffix.lower() != ".kfx":
            label("Output text layout")
            choice("writing_mode", model.WRITING_MODES)
        label("Pictures")
        choice("pictures", {name: value for name, value in model.PICTURES.items()
                            if self.suffix == ".kfx" or value not in model.KFX_PICTURES})
        picture_choice = self.variables[-1]
        picture_hint = wrapped(area, "Keep original keeps color and disables Kindle resizing. Format conversion and compression may still apply.", style="Muted.TLabel")
        picture_hint.grid(sticky="ew", pady=(0, gap))
        def picture_help(*_):
            if model.PICTURES[picture_choice.get()] == "lossless":
                picture_hint.grid()
            else:
                picture_hint.grid_remove()
        picture_choice.trace_add("write", picture_help)
        picture_help()
        if self.suffix == ".kfx":
            pictures = self.variables[-1]
            fit = ttk.Checkbutton(area, text="Fit pictures to Kindle screen", variable=keep(
                "fit_screen", tk.BooleanVar(area, book.settings.fit_screen)))
            fit.grid(sticky="w")
            ttk.Checkbutton(area, text="Extra lossless compression (slow)", variable=keep(
                "extra_lossless", tk.BooleanVar(area, book.settings.extra_lossless))).grid(sticky="w", pady=(0, gap))

            def original(*_):
                fit.state(["disabled" if model.PICTURES[pictures.get()] == "lossless" else "!disabled"])
            pictures.trace_add("write", original)
        self.more_button = ttk.Button(area, text="▼  Fewer options" if self.more else "▶  More options",
                                      style="More.TButton", command=self.toggle_more)
        self.more_button.grid(sticky="ew", pady=(0, gap))
        if self.more:
            label("File name (blank for automatic)")
            entry(area, "filename").grid(sticky="ew", pady=(2, gap))
            if book.is_pdf:
                label("Text recognition")
                choice("engine", model.ENGINES)
                row = ttk.Frame(area)
                row.grid(sticky="w", pady=(0, 3))
                ttk.Label(row, text="Start recognition at page").pack(side="left", padx=(0, 5))
                entry(row, "ocr_start").pack(side="left")
                tick("remove_footnotes", "Remove small-print page footnotes")
                tick("force_ocr", "Recognize scanned pages again")
                tick("keep_scans", "Keep full-page scans beside the text")
                tick("skip_blank", "Skip blank scanned pages")
                tick("clean_paper", "Whiten paper for recognition only")
            if book.path.suffix.lower() != ".kfx":
                tick("simplify_chinese", "Convert Traditional Chinese to Simplified")
            tick("reader_formatting", "Use reader formatting")
            if self.suffix == ".kfx" and book.path.suffix.lower() != ".kfx":
                tick("keep_embedded_fonts", "Keep embedded fonts and publisher typefaces")
            tick("join_paragraphs", "Join broken words and paragraphs")
            tick("remove_ads", "Remove ads, download stamps and watermarks")
            if book.is_pdf or book.path.suffix.lower() == ".epub":
                label("Extra watermark line (optional)")
                entry(area, "exact_watermark", 24).grid(sticky="ew", pady=(2, gap))
                if book.is_pdf:
                    ttk.Button(area, text="Find repeated text…", command=lambda:
                               self.clean_tab.find_exact(book)).grid(sticky="w", pady=(0, gap))
            if book.path.suffix.lower() == ".epub" and self.suffix == ".kfx":
                ttk.Button(area, text="Replace equation pictures…", command=lambda: self.equations(book)).grid(
                    sticky="w", pady=(gap, 0))
            ttk.Button(area, text="Use these choices for all books", command=lambda: self.use_for_all(book)).grid(
                sticky="w", pady=(gap, 0))
            wrapped(area, "Pages, language and file name stay with each book.", style="Muted.TLabel").grid(sticky="ew")
        set_enabled(area, not book.active)
        if self.suffix == ".kfx" and not book.active:
            original()
        if book.active:
            for child in area.winfo_children():
                if isinstance(child, ttk.Combobox):
                    child.state(["disabled"])

    def toggle_more(self):
        self.more = not self.more
        self.fill_settings()
        self.more_button.focus_set()    # the old button was replaced

    def use_for_all(self, book):
        values = model.shared_values(book.settings)
        self.defaults = model.settings_from(values)
        for other in self.books:
            if not other.active:
                other.change(**values)
        self.preferences.book_defaults = values
        self.save_preferences()
        self.refresh()
        self.status.set("These choices now apply to every book, including books you add later.")

    def equations(self, book):
        from sota_folio.convert.kfx.equations import review_images
        try:
            review = review_images(self.root, book.path)
        except Exception as error:
            messagebox.showerror("Equation pictures", str(error), parent=self.root)
            return
        if review:
            book.equations = review
            book.reset()
            self.fill_result()
            self.refresh()

    def format_changed(self):
        self.preferences.output_format = self.output_format.get()
        self.save_preferences()
        if self.suffix not in model.KINDLE_COPY:
            self.copy_to_kindle.set(False)
        self.fill_panel()
        self.refresh()

    def set_folder(self, folder):
        self.preferences.save_folder = folder
        self.save_preferences()
        self.fill_result()
        self.refresh()

    def choose_folder(self):
        folder = filedialog.askdirectory(parent=self.root, title="Save converted books in",
                                         initialdir=self.preferences.save_folder or None)
        if folder:
            self.set_folder(folder)

    def save_preferences(self):
        if not stored.save(self.preferences):
            self.status.set("Your choices could not be remembered for next time.")

    # Conversion

    def convert(self, *, only=None):
        if self.busy_message():
            return
        chosen, suffix = ([only] if only is not None else self.pending()), self.suffix
        if not chosen:
            return
        folder = self.preferences.save_folder
        if folder and not Path(folder).is_dir():
            messagebox.showerror("Folder not found", f"{folder} is not available. Choose another folder.", parent=self.root)
            return
        device = None
        copying = self.copy_to_kindle.get() and suffix in model.KINDLE_COPY
        configs = {}
        for book in chosen:
            try:
                configs[book] = model.conversion_config(
                    book, suffix, text_compression="palmdoc" if copying else self.text_compression())
            except ValueError as error:
                self.preview(book)
                messagebox.showerror("Check the page numbers", f"{book.path.name}\n\n{error}", parent=self.root)
                return
        if copying:
            device = self.choose_kindle()
            if device is None and not messagebox.askyesno(
                    "No Kindle selected", "Convert and save on this computer only?", parent=self.root):
                return
        romanize = self.preferences.romanize
        stems = {book: model.output_stem(book, romanize) for book in chosen}
        planned = {}
        if suffix in model.KINDLE_COPY:
            limit = 240
            if device and device["kind"] == "folder":
                target = Path(device["path"])
                limit = folder_filename_limit(target.parent / "EPUB Books" if suffix == ".epub" else target)
            try:
                names = (history.plan_batch([b.path for b in chosen], stems.values(), device, suffix, limit)
                         if device else plan_kindle_names(stems.values(), suffix, limit))
                planned = dict(zip(chosen, names))
            except (OSError, ValueError) as error:
                messagebox.showerror("Kindle file names", str(error), parent=self.root)
                return
        replacing, backup = self.replace_on_kindle.get(), self.preferences.backup_folder
        if device and not self.confirm_transfers(planned, replacing, backup):
            return
        workers = self.preferences.parallel_books
        reserved, targets = set(), {}
        for book in chosen:
            try:
                target = available_output(Path(folder).resolve() if folder else book.folder.resolve(),
                                          stems[book], suffix, reserved=reserved)
                reserved.add(target)
                targets[book] = target
            except (OSError, ValueError) as error:
                targets[book] = error
        transfer_lock = threading.Lock()
        copied = []

        def final_check():
            if len(copied) < 2:
                return
            for item, target, saved in copied:
                batch.events.put(("stage", item, "Checking Kindle"))
                try:
                    history.verify_batch_copy(device, target, planned[item][0], saved["saved_sha256"])
                except Exception as error:
                    from sota_folio.convert.checks import save_conversion_report
                    result = dict(saved, kindle_verified=False, transfer_status="failed", kindle_error=str(error))
                    result["warnings"] = [*saved.get("warnings", []), f"Final Kindle check failed. {error}"]
                    result["report_path"] = save_conversion_report(target, result)
                    if not result["report_path"]:
                        result["report_error"] = True
                    batch.events.put(("recheck", item, result))

        def process(book):
            from sota_folio.convert.pipeline import convert_book
            source = book.path.expanduser().resolve()
            target = targets[book]
            if isinstance(target, Exception):
                raise target
            def progress(stage):
                batch.events.put(("stage", book, stage))

            if batch.workers > 1:
                report = isolated_conversion(source, target, configs[book], device is not None,
                                             batch.workers, batch.cancel, progress)
            else:
                report = convert_book(source, target, configs[book], defer_report=device is not None, progress=progress)
            progress("Checking file")
            if book.is_pdf:
                tag = report["ocr_language"]
                report["book_language"] = "Not specified (OCR off)" if tag == "und" else next(
                    (name for name, code in model.LANGUAGES.items() if code == tag), tag)
            report["original_bytes"] = source.stat().st_size
            report["saved_bytes"] = target.stat().st_size
            report["saved_sha256"] = file_digest(target)
            if planned:
                report["copy_plan"] = planned[book][:2]
            if device is not None:
                progress("Waiting for USB")
                with transfer_lock:
                    progress("Copying to Kindle")
                    copy_report(report, target, device, planned[book], replacing, backup, batch.cancel.is_set())
                    if report.get("kindle_verified"):
                        copied.append((book, target, report))
            return report

        for book in chosen:
            if only is not None:
                book.reset(suffix)
            book.stage = ""
            book.state, book.error, book.last_format = "waiting", "", suffix
        batch = Job(chosen, process, workers)
        batch.finalize = final_check
        self.start_job(chosen, process, "Converting", lambda *event: self.converted(suffix, *event),
                       lambda: self.conversion_finished(chosen, suffix), batch=batch)
        self.fill_panel()
        self.refresh()

    def converted(self, suffix, event, book, value):
        if event == "started":
            book.state = "working"
        elif event == "saved":
            book.state, book.report = "ready", value
            book.saved.add(suffix)
            book.reports[suffix] = value
            if Path(value["output"]).suffix.lower() in READER_FORMATS:
                self.read_tab.add(value["output"])
        elif event == "failed":
            book.state, book.error = "failed", value
        else:
            book.state = "cancelled" if event == "cancelled" else "ready"
        self.refresh()
        if book is self.shown:
            self.fill_panel()

    def conversion_finished(self, chosen, suffix):
        for book in self.books:
            if book.is_pdf and book.pages and book.marks is None and not book.original:
                self.look(book)     # the conversion had cut this short
        saved = [b for b in chosen if suffix in b.saved]
        failed = [b for b in chosen if b.state == "failed"]
        checks = [b for b in saved if model.things_to_check(b.report_for(suffix))]
        text = f"Saved {len(saved)} of {len(chosen)}."
        if checks:
            text += f" {len(checks)} to check."
        if uncopied := sum(result_state(b.report_for(suffix)) in ("Copy failed", "Copy skipped") or bool(b.report_for(suffix).get("kindle_skipped"))
                           for b in saved):
            text += f" {uncopied} not copied to the Kindle."
        if failed:
            text += f" {len(failed)} failed."
        self.status.set(text)
        target = (failed or checks or saved or [None])[0]
        if target in self.books and (self.shown is None or self.shown in chosen):
            self.preview(target)

    # Jobs

    def busy_message(self):
        if self.job or self.review_open:
            messagebox.showinfo("Still working", "Wait for the current work to finish, or cancel it.", parent=self.root)
            return True
        return False

    def start_job(self, items, process, activity, on_event, on_done, cancel=True, *, batch=None):
        # The work checks whole files itself, so do not let the quick look delay it.
        self.looking.set()
        self.looking = threading.Event()
        self.job = job = batch or Job(items, process)
        self.job_name, self.on_event, self.on_done = activity, on_event, on_done
        self.job_text, self.job_started = f"{activity}…", monotonic()
        self.status.set("")
        many = len(job.items) > 1
        self.stop_button.configure(text="Finish active books" if job.workers > 1 else "Stop after this book")
        self.progress.stop()
        self.progress.configure(mode="determinate" if many else "indeterminate", maximum=len(job.items), value=0)
        if not many:
            self.progress.start(15)
        for button, wanted in ((self.stop_button, many), (self.cancel_button, cancel)):
            button.state(["!disabled"])
            button.grid() if wanted else button.grid_remove()
        self.footer.grid()
        self.refresh()
        job.start()
        return job

    def run_tool(self, items, process, activity):
        """Run a cleanup and show its results in one window."""
        lines = []

        def event(kind, path, value):
            if kind == "saved":
                lines.append(f"{path}\nSaved to {value['output']}\n{conversion_summary(value)}")
            elif kind == "failed":
                lines.append(f"{path}\nFailed · {value}")
            elif kind in ("cancelled", "not run"):
                lines.append(f"{path}\nNot run")

        self.start_job(items, process, activity, event,
                       lambda: self.show_text("Results", "\n\n".join(lines)), cancel=False)

    def stop_job(self):
        self.job.stop.set()
        self.stop_button.state(["disabled"])
        self.status.set("Finishing active books. Waiting books will stay in the queue.")

    def cancel_job(self):
        self.job.cancel.set()
        self.cancel_button.state(["disabled"])
        self.stop_button.state(["disabled"])
        if self.audit_tab.running:
            self.status.set("Cancelling audit. Completed results will stay visible.")
            return
        self.status.set("Cancelling. Saved books stay saved, and a Kindle copy already under way will finish.")

    def _poll(self):
        try:
            self.background.poll()
            self.audit_tab.drain()
            self._job_events()
        finally:
            # One failed update must not freeze the window.
            self.timers["poll"] = self.root.after(100, self._poll)

    def _job_events(self):
        job = self.job
        while job:
            try:
                event, item, value = job.events.get_nowait()
            except queue.Empty:
                break
            if event == "stage":
                item.stage = value
                if item.state == "working":
                    self.refresh()
                else:
                    self.status.set(f"{value} · {shorten(item.path.name)}")
                continue
            if event == "recheck":
                if item.report_for(item.last_format) is not None and value.get("kindle_error"):
                    item.report = item.reports[item.last_format] = value
                    if item is self.shown:
                        self.fill_result()
                    self.refresh()
                continue
            if event == "finished":
                self.job = job = None
                self.progress.stop()
                self.footer.grid_remove()
                self.on_done()
                self.refresh()
                self.shrink_tab.refresh()
                break
            if event == "started":
                job.active += 1
                name = getattr(item, "path", item).name
                self.job_text = f"{self.job_name} {job.done + 1} of {len(job.items)} · {shorten(name)}"
                if job.workers == 1:
                    self.job_started = monotonic()
            elif event != "not run":
                job.active -= 1
                job.done += 1
                if len(job.items) > 1:
                    self.progress.configure(value=job.done)
            self.on_event(event, item, value)
        if job:
            if job.workers > 1:
                waiting = len(job.items) - job.done - job.active
                self.job_text = f"{job.active} active · {job.done} finished · {waiting} waiting"
            seconds = int(monotonic() - self.job_started)
            self.activity.configure(text=f"{self.job_text} · {seconds // 60}:{seconds % 60:02}")

    # Kindle

    def confirm_transfers(self, planned, replacing, backup):
        changes = [f"{book.path.name} → {name}" for book, (name, numbered, digest) in planned.items()
                   if digest or (replacing and not numbered)]
        if not changes:
            return True
        if len(changes) > 6 or sum(map(len, changes)) > 500:
            window = tk.Toplevel(self.root)
            window.title("Review Kindle replacements")
            window.transient(self.root)
            form = ttk.Frame(window, padding=12)
            form.pack(fill="both", expand=True)
            ttk.Label(form, text="Matching files may be replaced after backup.").pack(anchor="w")
            entries = ScrolledText(form, width=65, height=14, wrap="word")
            entries.insert("1.0", "\n\n".join(changes) + "\n\nBackup folder\n" + backup)
            entries.configure(state="disabled")
            entries.pack(fill="both", expand=True, pady=10)
            accepted = []
            def proceed():
                accepted.append(True)
                window.destroy()
            ttk.Button(form, text="Continue", command=proceed).pack(side="right")
            ttk.Button(form, text="Cancel", command=window.destroy).pack(side="right", padx=8)
            window.bind("<Escape>", lambda _: window.destroy())
            self.center(window)
            window.grab_set()
            self.root.wait_window(window)
            return bool(accepted)
        return messagebox.askyesno(
            "Review Kindle replacements",
            "Matching files may be replaced after backup.\n\n" + "\n".join(changes)
            + f"\n\nBackup folder\n{backup}\n\nContinue?",
            default="no", parent=self.root)

    def copy_saved(self, book):
        suffix = self.suffix
        report = book.report_for(suffix)
        if self.busy_message() or suffix not in model.KINDLE_COPY or not can_copy(report, allow_review=True):
            return
        override = model.needs_review(report)
        if override:
            notices = [w for w in report.get("warnings", []) if not w.startswith(
                ("Kindle copy skipped.", "Local book saved. Kindle copy failed."))]
            reason = "\n".join(notices[:3])[:550] or "Some conversion checks did not pass. See Details."
            if not messagebox.askyesno(
                    "Copy to Kindle anyway?",
                    f"{Path(report['output']).name}\n\n{reason}\n\n"
                    "The book may have missing or incorrect content. Copy this file once anyway? "
                    "This may replace a previous Kindle copy after backup.",
                    icon="warning", default="no", parent=self.root):
                return
        device = self.choose_kindle()
        if device is None:
            return
        target = Path(report["output"])
        replacing, backup = self.replace_on_kindle.get(), self.preferences.backup_folder
        plan = report.get("copy_plan", (target.name, False))
        try:
            old = history.prior_copy(report.get("source"), device, suffix)
        except (ValueError, OSError) as error:
            messagebox.showerror("Kindle file names", str(error), parent=self.root)
            return
        plan = (old[0], plan[1], old[1]) if old else (*plan[:2], None)
        if not self.confirm_transfers({book: plan}, replacing, backup):
            return

        def process(item):
            if file_digest(target) != report.get("saved_sha256"):
                raise ValueError("Saved file changed. Convert again before copying.")
            updated = {k: v for k, v in report.items() if not k.startswith("kindle_")
                       and k not in ("transfer_status", "report_error", "report_path")}
            updated["warnings"] = [w for w in report.get("warnings", [])
                                   if not w.startswith(("Local book saved. Kindle copy failed.", "Kindle copy skipped."))
                                   and w != report.get("kindle_thumbnail_warning")]
            copy_report(updated, target, device, plan, replacing, backup, False, review_confirmed=override)
            return updated

        def event(kind, item, value):
            if kind == "saved":
                book.report = book.reports[suffix] = value
                self.status.set(result_state(value))
            elif kind == "failed":
                self.status.set(str(value))

        previous = book.state
        book.state = "copying"

        def finished():
            book.state = previous
            self.fill_panel()
        self.start_job([book], process, "Copying", event, finished, cancel=False)
        self.fill_panel()
        self.refresh()

    def choose_kindle(self):
        from sota_folio.kindle.transfer import discover_kindles
        waiting = tk.Toplevel(self.root)
        waiting.title("Kindle")
        waiting.transient(self.root)
        ttk.Label(waiting, text="Looking for a connected Kindle…", padding=20).pack()
        pending, found = queue.SimpleQueue(), []

        def find():
            try:
                pending.put((discover_kindles(), None))
            except Exception as error:
                pending.put(([], str(error)))

        def poll():
            if not waiting.winfo_exists():
                return
            try:
                found.append(pending.get_nowait())
            except queue.Empty:
                self.root.after(100, poll)
                return
            waiting.destroy()

        threading.Thread(target=find, daemon=True).start()
        self.center(waiting)
        waiting.grab_set()
        self.root.after(100, poll)
        self.root.wait_window(waiting)
        devices, error = found[0] if found else ([], None)
        if error:
            messagebox.showerror("Kindle connection", error, parent=self.root)
        if len(devices) < 2:
            return devices[0] if devices else None
        window = tk.Toplevel(self.root)
        window.title("Choose a Kindle")
        window.transient(self.root)
        form = ttk.Frame(window, padding=16)
        form.pack(fill="both", expand=True)
        picked, choice = [], tk.StringVar(window, "0")
        for index, device in enumerate(devices):
            ttk.Radiobutton(form, text=device["name"], variable=choice, value=str(index)).pack(anchor="w", pady=4)

        def accept():
            picked.append(devices[int(choice.get())])
            window.destroy()

        ttk.Button(form, text="Use this Kindle", command=accept).pack(side="left", pady=(10, 0))
        ttk.Button(form, text="Cancel", command=window.destroy).pack(side="right", pady=(10, 0))
        self.center(window)
        window.grab_set()
        self.root.wait_window(window)
        return picked[0] if picked else None

    # Other windows

    def center(self, window):
        window.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - window.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + points(self.root, 40)
        window.geometry(f"{max(x, self.root.winfo_rootx()):+d}{y:+d}")

    def open_settings(self):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift()
            return
        window = self.settings_window = tk.Toplevel(self.root)
        window.title("Settings")
        window.transient(self.root)
        window.resizable(False, False)
        form = ttk.Frame(window, padding=points(self.root, 11))
        form.pack(fill="both", expand=True)
        form.columnconfigure(0, weight=1)
        form.columnconfigure(0, minsize=points(self.root, 330))
        romanize = tk.BooleanVar(window, self.preferences.romanize)
        compact = tk.BooleanVar(window, self.preferences.compact_azw3)
        parallel = tk.IntVar(window, self.preferences.parallel_books)

        def changed():
            self.preferences.romanize, self.preferences.compact_azw3 = romanize.get(), compact.get()
            self.preferences.parallel_books = parallel.get()
            self.save_preferences()

        ttk.Label(form, text="Files", style="Heading.TLabel").grid(sticky="w")
        ttk.Checkbutton(form, text="Name files in Roman letters (pinyin for Chinese titles)", variable=romanize,
                        command=changed).grid(sticky="w", pady=2)
        ttk.Checkbutton(form, text="Compact text in AZW3 files (not used when copying to a Kindle)", variable=compact,
                        command=changed).grid(sticky="w", pady=2)
        row = ttk.Frame(form)
        row.grid(sticky="w", pady=(points(self.root, 6), 0))
        ttk.Label(row, text="Books to convert at once").pack(side="left")
        for count in (0, 1, 2, 3):
            ttk.Radiobutton(row, text=str(count) if count else "Auto", value=count, variable=parallel,
                            command=changed).pack(side="left", padx=5)
        ttk.Label(form, text="Auto runs up to 4 books at once, including up to 2 PDFs.",
                  style="Muted.TLabel").grid(sticky="w")
        ttk.Label(form, text="Kindle", style="Heading.TLabel").grid(sticky="w", pady=(points(self.root, 9), 0))
        ttk.Checkbutton(form, text="Also replace unrecognized books with the same filename",
                        variable=self.replace_on_kindle).grid(sticky="w", pady=2)
        wrapped(form, "Review matching filenames before replacement. Existing books are backed up. KFX covers refresh too. The override above resets on exit.", style="Muted.TLabel").grid(sticky="ew")
        shown = tk.StringVar(window, f"Backups go to {self.preferences.backup_folder}")
        folder_label = wrapped(form, textvariable=shown)
        folder_label.grid(sticky="ew", pady=(4, 2))

        def backup():
            current = Path(self.preferences.backup_folder)
            folder = filedialog.askdirectory(parent=window, title="Folder for Kindle backups",
                                             initialdir=current if current.is_dir() else Path.home())
            if folder:
                self.preferences.backup_folder = folder
                shown.set(f"Backups go to {folder}")
                self.save_preferences()

        ttk.Button(form, text="Change backup folder…", command=backup).grid(sticky="w")
        ttk.Button(form, text="Done", command=window.destroy).grid(sticky="e", pady=(points(self.root, 9), 0))
        window.bind("<Escape>", lambda event: window.destroy())
        self.center(window)
        window.variables = (romanize, compact, shown, parallel)

    def open_guide(self):
        self.show_text("How to use Sōta Folio", GUIDE)

    def show_text(self, title, text):
        window = tk.Toplevel(self.root)
        window.title(title)
        window.transient(self.root)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        area = ScrolledText(window, width=76, height=22, wrap="word", font="TkTextFont", padx=10, pady=8, borderwidth=0)
        area.grid(row=0, column=0, sticky="nsew")
        area.insert("end", text)
        area.configure(state="disabled")
        ttk.Button(window, text="Close", command=window.destroy).grid(row=1, column=0, pady=8)
        window.bind("<Escape>", lambda event: window.destroy())
        self.center(window)

    def compare(self, book, pages):
        """Show the original PDF page, beside the converted text when it is recorded."""
        window = tk.Toplevel(self.root)
        window.title(f"Original page · {book.path.name}")
        window.transient(self.root)
        window.geometry(f"{min(points(self.root, 640), self.root.winfo_screenwidth() - 60)}x"
                        f"{min(points(self.root, 520), self.root.winfo_screenheight() - 120)}")
        window.columnconfigure(0, weight=1, uniform="half")
        window.columnconfigure(1, weight=1, uniform="half")
        window.rowconfigure(1, weight=1)
        bar = ttk.Frame(window, padding=8)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        title = ttk.Label(bar, style="Heading.TLabel")
        title.pack(side="left")
        left = ScrollFrame(window)
        left.grid(row=1, column=0, sticky="nsew", padx=(8, 4), pady=(0, 8))
        picture = ttk.Label(left.body)
        picture.grid(row=0, column=0, sticky="nw")
        right = ScrolledText(window, wrap="word", font="TkTextFont", padx=8, pady=6)
        right.grid(row=1, column=1, sticky="nsew", padx=(4, 8), pady=(0, 8))
        position = 0

        def write(text):
            right.configure(state="normal")
            right.delete("1.0", "end")
            right.insert("end", text)
            right.configure(state="disabled")

        def load(step=0):
            nonlocal position
            position = (position + step) % len(pages)
            number = pages[position]
            title.configure(text=f"Page {number}" + (f" ({position + 1} of {len(pages)})" if len(pages) > 1 else ""))
            write("Waiting for the current book to finish…" if self.job else "Opening the page…")
            window.update_idletasks()
            width = max(300, left.winfo_width() - points(self.root, 14))
            output = (book.report_for(self.suffix) or {}).get("output")

            def ready(value, error):
                if not window.winfo_exists() or pages[position] != number:
                    return
                if error:
                    write(f"The page could not be shown. {error}")
                    return
                data, text = value
                picture.image = tk.PhotoImage(master=window, data=data)
                picture.configure(image=picture.image)
                left.to_top()
                if text is None:
                    write("Use Preview to read the converted text. Only EPUB files record which text came from "
                          "which page.")
                else:
                    write(text or "No text was taken from this page. It may be in the book as a picture.")

            self.background.submit(lambda: page_comparison(book.path, output, number, width), ready)

        ttk.Button(bar, text="Close", command=window.destroy).pack(side="right")
        if len(pages) > 1:
            ttk.Button(bar, text="Next", command=lambda: load(1)).pack(side="right", padx=5)
            ttk.Button(bar, text="Previous", command=lambda: load(-1)).pack(side="right")
        window.bind("<Escape>", lambda event: window.destroy())
        self.root.after(50, lambda: window.winfo_exists() and load())

    def open_reader(self, path=None):
        try:
            self.reader.open(path)
        except (OSError, ValueError) as error:
            messagebox.showerror("Reader", str(error), parent=self.root)

    def show_file(self, path):
        if not path.exists():
            messagebox.showinfo("File not found", f"{path.name} has been moved or deleted.", parent=self.root)
            return
        subprocess.Popen(f'explorer /select,"{path}"')

    def open_ai_review(self):
        if self.busy_message():
            return
        from sota_folio.review.ui import open_review
        epub, pdf = model.review_pair(self.books, self.shown)
        self.review_open = True
        try:
            open_review(self.root, epub, pdf)
        finally:
            self.review_open = False

    # Window

    def receive_drop(self, names):
        if self.root.grab_current() is not None:
            return
        books, kfx, skipped = split_drop(names)
        tab = self.tabs.index("current")
        kindle = [p for p in (*books, *kfx) if p.suffix.lower() in (".kfx", ".azw3")]
        if tab == READ and any(p.suffix.lower() in READER_FORMATS for p in (*books, *kfx)):
            self.open_reader(next(p for p in (*books, *kfx) if p.suffix.lower() in READER_FORMATS))
            return
        if tab == CLEAN and any(p.suffix.lower() == ".pdf" for p in books):
            self.clean_tab.open_cleaner([p for p in books if p.suffix.lower() == ".pdf"])
            return
        if tab == SHRINK and kindle:
            self.shrink_tab.add(kindle)
            books = [p for p in books if p not in kindle]
        elif kfx:
            self.shrink_tab.add(kfx)
            if not books:
                self.tabs.select(SHRINK)
        if books:
            self.tabs.select(CONVERT)
            self.add_books(books)
        notes = []
        if kfx and books:
            notes.append("KFX books were added under Shrink.")
        if skipped:
            notes.append(f"Skipped {len(skipped)} folder{'s' if len(skipped) != 1 else ''} or unsupported "
                         f"file{'s' if len(skipped) != 1 else ''}: {', '.join(p.name for p in skipped[:3])}")
        if notes:
            self.status.set(" ".join(notes))

    def close(self):
        if self.job:
            messagebox.showinfo("Still working", "Cancel the conversion first, or wait for it to finish.", parent=self.root)
            return
        for timer in self.timers.values():
            self.root.after_cancel(timer)
        self.reader.close()
        self.root.destroy()


def fit_name(name, width, measure):
    """Keep the extension and a distinguishing suffix visible when space permits."""
    if measure(name) <= width:
        return name
    tail = name[-min(12, len(name) // 2):]
    while tail and measure(name[0] + "…" + tail) > width:
        tail = tail[1:]
    lo, hi = 0, len(name) - len(tail)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if measure(name[:mid] + "…" + tail) <= width:
            lo = mid
        else:
            hi = mid - 1
    return name[:lo] + "…" + tail


def action_row(parent, actions, gap):
    """Wrap actions inside the scrollable details pane at the current display scale."""
    row = ttk.Frame(parent)
    row.grid(sticky="ew", pady=gap)
    buttons = [ttk.Button(row, text=label, command=command) for label, command in actions]

    def arrange(event):
        used = line = column = 0
        for button in buttons:
            width = button.winfo_reqwidth()
            if column and used + width + gap > event.width:
                line += 1
                column = used = 0
            button.grid(row=line, column=column, sticky="w", padx=(0, gap), pady=(0, gap))
            column += 1
            used += width + gap

    row.bind("<Configure>", arrange)
    for i, button in enumerate(buttons):
        button.grid(row=0, column=i)


def shorten(name, limit=44):
    return name if len(name) <= limit else name[:limit - 14] + "…" + name[-13:]


def can_copy(report, *, allow_review=False):
    if not report or not report.get("saved_sha256") or report.get("skipped"):
        return False
    states = ("passed", "needs review") if allow_review else ("passed",)
    return report.get("status") in states and report.get("validation", {}).get("status", "passed") in states


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def size_summary(report):
    before, after = report.get("original_bytes"), report.get("saved_bytes")
    if not before or after is None:
        return ""
    unit, scale = ("MB", 1048576) if min(before, after) >= 1048576 else ("KB", 1024)
    return f"{before/scale:,.1f} → {after/scale:,.1f} {unit}"


def copy_report(report, target, device, planned, replacing, backup, cancelled, *, review_confirmed=False):
    """Copy one saved book and record the outcome. The local book is kept whatever happens."""
    from sota_folio.convert.checks import save_conversion_report
    from sota_folio.kindle.history import send_book

    warnings = report.setdefault("warnings", [])
    if cancelled:
        report["kindle_skipped"] = "Cancelled after local save. No Kindle copy started."
    elif model.needs_review(report) and not (review_confirmed and can_copy(report, allow_review=True)):
        report["kindle_skipped"] = "Review the conversion checks before copying."
    else:
        if review_confirmed and model.needs_review(report):
            report["kindle_review_override"] = True
        try:
            report.update(send_book(report, target, device, planned, replacing, backup))
            if not report.get("kindle_verified") and not report.get("kindle_skipped"):
                report["kindle_error"] = "USB verification did not complete."
        except Exception as error:
            report["kindle_error"] = str(error) or type(error).__name__
    if report.get("kindle_error"):
        report["transfer_status"] = "failed"
        warnings.append("Local book saved. Kindle copy failed. " + report["kindle_error"])
    elif report.get("kindle_skipped"):
        report["transfer_status"] = "skipped"
        warnings.append("Kindle copy skipped. " + report["kindle_skipped"])
    else:
        report["transfer_status"] = "verified"
        if report.get("kindle_thumbnail_warning"):
            warnings.append(report["kindle_thumbnail_warning"])
    path = save_conversion_report(target, report)
    if path:
        report["report_path"] = path
    else:
        report["report_error"] = True
        warnings.append("Could not save the final conversion and transfer report.")


def main():
    # Per-monitor DPI awareness v2 must be enabled before Tk creates a window.
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    # Give the portable app its own taskbar group before Tk creates any windows.
    set_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
    set_id.argtypes = [wintypes.LPCWSTR]
    set_id.restype = ctypes.c_long
    set_id(WINDOWS_APP_ID)
    root = tk.Tk()
    app = App(root)
    root.update_idletasks()
    width = min(points(root, 690), root.winfo_screenwidth() - 80)
    height = min(points(root, 480), root.winfo_screenheight() - 110)
    root.geometry(f"{width}x{height}")
    root.protocol("WM_DELETE_WINDOW", app.close)
    try:
        install_drop(root, app.receive_drop)
    except (OSError, AttributeError):
        app.empty_title.configure(text="Add books")
        app.status.set("Drag and drop is unavailable. Use Add books.")
    root.mainloop()


def run():
    try:
        main()
    except tk.TclError as error:
        ctypes.windll.user32.MessageBoxW(
            None,
            "The Windows interface could not start. Extract the entire ZIP and try again.\n\n" + str(error),
            f"{APP_NAME} could not open",
            0x10,
        )
        raise SystemExit(1)


if __name__ == "__main__":
    run()
