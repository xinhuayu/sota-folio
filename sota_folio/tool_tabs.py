"""The Clean, Shrink and Read tabs."""

import json
from pathlib import Path
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from sota_folio.filenames import available_output, pinyin_title
from sota_folio.paths import CLEANER_MESSAGE
from sota_folio.summary import conversion_summary
from sota_folio.widgets import ScrollFrame, points, wrapped

KFX_MODES = {
    "Grayscale, color cover": dict(grayscale=True, keep_color_cover=True),
    "No loss of detail": {},
    "High-quality JPEG": dict(high_quality=True),
    "Grayscale, covers too": dict(grayscale=True),
    "Adaptive Ink for line drawings": dict(adaptive_ink=True),
}
AZW3_MODES = {
    "Grayscale, color cover": "gray",
    "No loss of detail": "lossless",
    "High-quality JPEG": "high",
    "JPEG for older readers": "jpeg",
}


def section(parent, title, text):
    frame = ttk.LabelFrame(parent, text=title, padding=points(parent, 9))
    frame.columnconfigure(0, weight=1)
    wrapped(frame, text).grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, points(parent, 6)))
    return frame


class CleanTab(ScrollFrame):
    """Watermark and paper cleanup. The PDF cleaner runs in its own process."""

    def __init__(self, parent, app):
        super().__init__(parent, padding=points(parent, 11))
        self.app = app
        self.columnconfigure(0, weight=1)
        gap = points(self, 9)
        pdf = section(self.body, "PDF watermarks and paper color",
                      "See each repeated mark on the page, choose what to remove, and whiten grey or yellow "
                      "paper. Saves a separate PDF. You can also drop PDFs here.")
        pdf.grid(row=0, column=0, sticky="ew", pady=(0, gap))
        ttk.Button(pdf, text="Open PDF cleaner", command=self.open_cleaner).grid(row=1, column=0, sticky="w")

        epub = section(self.body, "EPUB cleanup",
                       "Repair links and covers, remove embedded fonts and ads, and join broken paragraphs. "
                       "Save separate EPUB copies.")
        epub.grid(row=2, column=0, sticky="ew", pady=(gap, 0))
        actions = ttk.Frame(epub)
        actions.grid(row=1, column=0, sticky="w")
        ttk.Button(actions, text="Clean EPUBs…", command=self.repair_epubs).pack(side="left")
        ttk.Button(actions, text="Repair KFX markers…", command=self.repair_kfx_notes).pack(side="left", padx=gap)
        wrapped(epub, "To remove only a repeated line, enter its exact text. Leave it blank for common "
                "download notices.").grid(row=2, column=0, sticky="ew", pady=gap)
        row = ttk.Frame(epub)
        row.grid(row=3, column=0, sticky="w")
        self.marker = tk.StringVar()
        ttk.Label(row, text="Text").pack(side="left", padx=(0, 6))
        ttk.Entry(row, textvariable=self.marker, width=26).pack(side="left", padx=(0, 10))
        self.as_azw3 = tk.BooleanVar(value=False)
        ttk.Checkbutton(row, text="Save as AZW3", variable=self.as_azw3).pack(side="left", padx=(0, 10))
        ttk.Button(row, text="Remove line…", command=self.clean_epubs).pack(side="left")

        exact = section(self.body, "Exact line in a PDF",
                        "For a line the PDF cleaner did not list. Removes whole lines that match the text.")
        exact.grid(row=1, column=0, sticky="ew")
        row = ttk.Frame(exact)
        row.grid(row=1, column=0, sticky="w")
        self.exact = tk.StringVar()
        ttk.Label(row, text="Text").pack(side="left", padx=(0, 6))
        ttk.Entry(row, textvariable=self.exact, width=26).pack(side="left", padx=(0, 10))
        ttk.Button(row, text="Find text…", command=self.find_exact).pack(side="left", padx=(0, 6))
        ttk.Button(row, text="Choose PDFs…", command=self.clean_exact).pack(side="left")

    def open_cleaner(self, paths=None):
        if paths is None:
            paths = [book.path for book in self.app.books if book.is_pdf]
        try:
            child = subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-m", "sota_folio.pdf.cleaner.gui",
                                      "--for-folio", *map(str, paths)],
                                     cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            threading.Thread(target=self._listen, args=(child,), daemon=True).start()
        except OSError as error:
            messagebox.showerror("PDF cleaner", str(error), parent=self.app.root)

    def _listen(self, child):
        """Pass on which cleaned copies were saved. Tk is only touched in the window's poll loop."""
        with child:
            for line in child.stdout:
                text = line.decode("utf-8", "replace").strip()
                if not text.startswith(CLEANER_MESSAGE):
                    continue
                try:
                    said = json.loads(text[len(CLEANER_MESSAGE):])
                    files = [(Path(source), Path(copy)) for source, copy in said["files"]]
                except (ValueError, KeyError, TypeError):
                    continue
                self.app.background.post(lambda value, error: self.app.cleaned(*value), (said["kind"], files))

    def _choose(self, marker, kind):
        if kind == "pdf" and not marker.strip():
            messagebox.showinfo("Text to remove", "Enter the text to remove first.", parent=self.app.root)
            return (), None
        if self.app.busy_message():
            return (), None
        names = filedialog.askopenfilenames(parent=self.app.root, title=f"Choose {kind.upper()} files",
                                            filetypes=[(f"{kind.upper()} files", f"*.{kind}")])
        folder = filedialog.askdirectory(parent=self.app.root, title="Save cleaned copies to") if names else ""
        return tuple(map(Path, names)) if folder else (), folder

    def repair_epubs(self):
        inputs, folder = self._choose("", "epub")
        if not inputs:
            return
        romanize = self.app.preferences.romanize

        def repair(source):
            from sota_folio.convert.pipeline import convert_book
            stem = pinyin_title(source.stem) if romanize else source.stem
            target = available_output(Path(folder), stem, ".epub", label="cleaned")
            return convert_book(source, target)

        self.app.run_tool(inputs, repair, "Cleaning EPUBs")

    def repair_kfx_notes(self):
        inputs, folder = self._choose("", "kfx")
        if not inputs:
            return

        def repair(source):
            from sota_folio.convert.pipeline import convert_book
            target = available_output(Path(folder), source.stem, ".kfx", label="cleaned")
            return convert_book(source, target, {"clean_kfx_notes": True, "remove_watermark": False,
                                                "reader_formatting": False, "optimize_images": False})

        self.app.run_tool(inputs, repair, "Repairing KFX markers")

    def clean_epubs(self):
        marker, suffix = self.marker.get(), ".azw3" if self.as_azw3.get() else ".epub"
        inputs, folder = self._choose(marker, "epub")
        if not inputs:
            return
        romanize = self.app.preferences.romanize
        compression = self.app.text_compression()

        def clean(source):
            from sota_folio.convert.epub.watermarks import clean_epub_watermarks
            stem = pinyin_title(source.stem) if romanize else source.stem
            target = available_output(Path(folder), stem, suffix, label="cleaned")
            return clean_epub_watermarks(source, target, marker, text_compression=compression)

        self.app.run_tool(inputs, clean, "Cleaning")

    def find_exact(self, book=None):
        from sota_folio.pdf.watermarks import find_pdf_watermarks
        if self.app.busy_message():
            return
        path = book.path if book else filedialog.askopenfilename(
            parent=self.app.root, title="Inspect a PDF", filetypes=[("PDF files", "*.pdf")])
        if not path:
            return
        panel = tk.Toplevel(self.app.root)
        panel.title("Find repeated text")
        panel.transient(self.app.root)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        status = ttk.Label(panel, text="Checking all pages…", padding=10)
        status.grid(row=0, column=0, sticky="w")
        choices = tk.Listbox(panel, width=76, height=14, exportselection=False)
        choices.grid(row=1, column=0, sticky="nsew", padx=10)
        scroll = ttk.Scrollbar(panel, orient="vertical", command=choices.yview)
        scroll.grid(row=1, column=1, sticky="ns")
        choices.configure(yscrollcommand=scroll.set)
        rows = []

        def choose():
            if not choices.curselection():
                return
            value = rows[choices.curselection()[0]]["text"]
            if book is None:
                self.exact.set(value)
            elif book in self.app.books and book.path == path and not book.active:
                book.change(exact_watermark=value, remove_ads=True)
                self.app.fill_panel()
                self.app.refresh()
            panel.destroy()

        select = ttk.Button(panel, text="Use selected line", command=choose, state="disabled")
        select.grid(row=2, column=0, sticky="e", padx=10, pady=10)
        choices.bind("<<ListboxSelect>>", lambda _: select.state(["!disabled"] if choices.curselection() else ["disabled"]))

        def show(items, error):
            if not panel.winfo_exists():
                return
            if error:
                status.configure(text=str(error)[:100])
                return
            rows.extend(items)
            for item in rows:
                choices.insert("end", f"{len(item['pages'])}/{item['page_count']} pages    {item['text']}")
            status.configure(text="The selected line will be removed wherever it appears." if rows
                             else "No candidates found. You can still type an exact line.")

        self.app.background.submit(lambda: find_pdf_watermarks(path), show)

    def clean_exact(self):
        marker = self.exact.get().strip()
        inputs, folder = self._choose(marker, "pdf")
        if not inputs:
            return
        romanize = self.app.preferences.romanize

        def clean(source):
            from sota_folio.pdf.watermarks import clean_pdf_watermarks
            stem = pinyin_title(source.stem) if romanize else source.stem
            return clean_pdf_watermarks(source, available_output(Path(folder), stem, ".pdf", label="cleaned"), marker)

        self.app.run_tool(inputs, clean, "Cleaning")


class ShrinkTab(ttk.Frame):
    """Smaller copies of finished Kindle books."""

    def __init__(self, parent, app):
        super().__init__(parent, padding=points(parent, 11))
        self.app = app
        self.paths = []
        self.results = {}
        gap = points(self, 9)
        self.columnconfigure(0, weight=3, uniform="half")
        self.columnconfigure(1, weight=2, uniform="half")
        self.rowconfigure(1, weight=1)

        tools = ttk.Frame(self)
        tools.grid(row=0, column=0, sticky="ew", pady=(0, points(self, 5)))
        ttk.Label(tools, text="Kindle books", style="Heading.TLabel").pack(side="left")
        ttk.Button(tools, text="Clear", command=self.clear).pack(side="right")
        ttk.Button(tools, text="Add books…", command=self.choose).pack(side="right", padx=(0, 6))
        box = ttk.Frame(self)
        box.grid(row=1, column=0, sticky="nsew")
        box.rowconfigure(0, weight=1)
        box.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(box, columns=("state",), show="tree", selectmode="browse",
                                 style="Single.Treeview")
        self.tree.column("state", stretch=False, width=points(self, 92))
        self.tree.grid(row=0, column=0, sticky="nsew")
        bar = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        bar.grid(row=0, column=1, sticky="ns")
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.bind("<<TreeviewSelect>>", lambda event: self.show_details())
        self.tree.bind("<Delete>", lambda event: self.remove())
        self.empty = tk.Label(box, text="Drop KFX or AZW3 books here, or choose Add books.", background="white",
                              foreground="#555555")

        side = ttk.Frame(self, padding=(gap, 0, 0, 0))
        side.grid(row=0, column=1, rowspan=2, sticky="nsew")
        side.columnconfigure(0, weight=1)
        side.rowconfigure(8, weight=1)
        self.fit_screen = tk.BooleanVar(value=True)
        self.kfx_mode = tk.StringVar(value=next(iter(KFX_MODES)))
        self.azw3_mode = tk.StringVar(value=next(iter(AZW3_MODES)))
        self.only_smaller = tk.BooleanVar(value=True)
        ttk.Label(side, text="Pictures in KFX books").grid(row=0, column=0, sticky="w")
        kfx = ttk.Combobox(side, textvariable=self.kfx_mode, values=tuple(KFX_MODES), state="readonly")
        kfx.grid(row=1, column=0, sticky="ew", pady=(2, 4))
        kfx.bind("<<ComboboxSelected>>", lambda event: self.refresh())
        options = ttk.Frame(side)
        options.grid(row=2, column=0, sticky="w", pady=(0, gap))
        self.extra_lossless = tk.BooleanVar(value=False)
        self.fit = ttk.Checkbutton(options, text="Fit pictures to Kindle screen", variable=self.fit_screen)
        self.fit.grid(sticky="w")
        ttk.Checkbutton(options, text="Extra lossless compression (slow)",
                        variable=self.extra_lossless).grid(sticky="w")
        ttk.Label(side, text="Pictures in AZW3 books").grid(row=3, column=0, sticky="w")
        azw3 = ttk.Combobox(side, textvariable=self.azw3_mode, values=tuple(AZW3_MODES), state="readonly")
        azw3.grid(row=4, column=0, sticky="ew", pady=(2, 4))
        azw3.bind("<<ComboboxSelected>>", lambda event: self.refresh())
        self.smaller = ttk.Checkbutton(side, text="Save only copies that get smaller", variable=self.only_smaller)
        self.smaller.grid(row=5, column=0, sticky="w", pady=(0, gap))
        wrapped(side, "KFX compression is for books made by Sōta Folio. Choose “No loss of detail” for "
                      "color-coded maps and diagrams.", style="Muted.TLabel").grid(row=6, column=0, sticky="ew")
        self.button = ttk.Button(side, text="Save smaller copies…", command=self.start)
        self.button.grid(row=7, column=0, sticky="w", pady=gap)
        self.details = wrapped(side)
        self.details.grid(row=8, column=0, sticky="new")
        self.refresh()

    def choose(self):
        names = filedialog.askopenfilenames(parent=self.app.root, title="Choose Kindle books",
                                            filetypes=[("Kindle books", "*.kfx *.azw3")])
        self.add(names)

    def add(self, names):
        if self.app.job:
            return
        for path in map(Path, names):
            if path.suffix.lower() in (".kfx", ".azw3") and path not in self.paths:
                self.paths.append(path)
        self.refresh()

    def remove(self):
        if self.tree.selection() and not self.app.job:
            path = self.paths.pop(int(self.tree.selection()[0]))
            self.results.pop(path, None)
            self.refresh()

    def clear(self):
        if not self.app.job:
            self.paths.clear()
            self.results.clear()
            self.refresh()

    def refresh(self):
        chosen = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        for index, path in enumerate(self.paths):
            self.tree.insert("", "end", iid=str(index), text=path.name,
                             values=(self.results.get(path, ("Ready", ""))[0],))
        if chosen and self.tree.exists(chosen[0]):
            self.tree.selection_set(chosen[0])
        if self.paths:
            self.empty.place_forget()
        else:
            self.empty.place(relx=.5, rely=.45, anchor="center")
        self.button.state(["!disabled" if self.paths and not self.app.job else "disabled"])
        self.fit.state(["!disabled" if KFX_MODES[self.kfx_mode.get()] else "disabled"])
        self.smaller.state(["!disabled" if AZW3_MODES[self.azw3_mode.get()] == "jpeg" else "disabled"])
        self.show_details()

    def show_details(self):
        chosen = self.tree.selection()
        self.details.configure(text=self.results.get(self.paths[int(chosen[0])], ("", ""))[1] if chosen else "")

    def start(self):
        if self.app.busy_message():
            return
        chosen = filedialog.askdirectory(parent=self.app.root, title="Save smaller copies to")
        if not chosen:
            return
        folder = Path(chosen).resolve()
        if any(folder == path.resolve().parent for path in self.paths):
            messagebox.showerror("Choose another folder", "Choose a folder that does not hold the original books.",
                                 parent=self.app.root)
            return
        kfx = dict(KFX_MODES[self.kfx_mode.get()])
        if kfx and self.fit_screen.get():
            kfx["fit_screen"] = True
        kfx["extra_lossless"] = self.extra_lossless.get()
        kfx["standard_jpegs"] = not kfx["extra_lossless"]
        azw3, only_smaller = AZW3_MODES[self.azw3_mode.get()], self.only_smaller.get()
        romanize = self.app.preferences.romanize

        def shrink(source):
            stem = pinyin_title(source.stem) if romanize else source.stem
            if source.suffix.lower() == ".kfx":
                from sota_folio.convert.kfx.images import compress_kfx_images
                return compress_kfx_images(source.resolve(), folder / source.name, **kfx)
            if azw3 == "high":
                from sota_folio.convert.azw3.high_quality import recompress_azw3_jpegs
                report = recompress_azw3_jpegs(source, folder / source.name)
                report["high_quality"] = True
                return report
            if azw3 == "jpeg":
                from sota_folio.convert.azw3.jpeg import jpeg_compatible_azw3
                target = folder / source.name if only_smaller else available_output(
                    folder, stem, ".azw3", label="JPEG compatibility")
                return jpeg_compatible_azw3(source.resolve(), target, only_smaller=only_smaller)
            from sota_folio.convert.azw3.images import compress_azw3_images
            return compress_azw3_images(source.resolve(), available_output(
                folder, stem, ".azw3", label="Yasuoban" if romanize else "compressed"),
                standard_jpegs=True, grayscale_jpegs=azw3 == "gray")

        self.results = {path: ("Waiting", "") for path in self.paths}
        self.app.start_job(self.paths, shrink, "Compressing", self.progress, self.refresh, cancel=False)
        self.refresh()

    def progress(self, event, path, value):
        if event == "started":
            result = ("Working…", "")
        elif event == "failed":
            result = ("Failed", value)
        elif event == "saved" and value.get("skipped"):
            result = ("No copy saved", value["skipped"] + "\n\n" + conversion_summary(value))
        elif event == "saved":
            result = ("Saved", f"{value['output']}\n{conversion_summary(value)}")
        else:
            result = ("Not run", "")
        self.results[path] = result
        self.refresh()


class ReadTab(ttk.Frame):
    """Open books in the offline browser reader, and the optional AI check."""

    def __init__(self, parent, app):
        super().__init__(parent, padding=points(parent, 11))
        self.app = app
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        gap = points(self, 9)
        read = section(self, "Read in your browser",
                       "Works offline with EPUB, AZW3 and unencrypted KFX. Keep Sōta Folio open while reading. "
                       "You can also drop a book here.")
        read.grid(row=0, column=0, sticky="nsew", pady=(0, gap))
        read.rowconfigure(2, weight=1)
        ttk.Button(read, text="Open a book…", command=self.choose).grid(row=1, column=0, sticky="w")
        recent = ttk.Frame(read)
        recent.grid(row=2, column=0, sticky="nsew", pady=(gap, 0))
        recent.columnconfigure(0, weight=1)
        recent.rowconfigure(1, weight=1)
        ttk.Label(recent, text="Saved in this session (double-click to read)").grid(row=0, column=0, sticky="w")
        self.tree = ttk.Treeview(recent, show="tree", selectmode="browse", height=4, style="Single.Treeview")
        self.tree.grid(row=1, column=0, sticky="nsew", pady=(3, 0))
        self.tree.bind("<Double-1>", lambda event: self.open_selected())
        self.tree.bind("<Return>", lambda event: self.open_selected())

        check = section(self, "Check a converted EPUB with AI (optional)",
                        "Looks for likely recognition mistakes and missing text. Needs your own OpenAI API key, and "
                        "sends book text only after you allow it.")
        check.grid(row=1, column=0, sticky="ew")
        ttk.Button(check, text="Set up AI check…", command=app.open_ai_review).grid(row=1, column=0, sticky="w")

    def add(self, path):
        if not self.tree.exists(str(path)):
            self.tree.insert("", 0, iid=str(path), text=Path(path).name)

    def choose(self):
        name = filedialog.askopenfilename(parent=self.app.root, title="Choose a book to read",
                                          filetypes=[("Ebooks", "*.epub *.azw3 *.kfx")])
        if name:
            self.app.open_reader(Path(name))

    def open_selected(self):
        if self.tree.selection():
            self.app.open_reader(Path(self.tree.selection()[0]))
