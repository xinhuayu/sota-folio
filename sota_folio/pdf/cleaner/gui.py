"""A small window: add files, look at what was found, tick, remove and save."""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk

import json
import sys
from sota_folio.cancellation import cancellable
from sota_folio.drop import install
from sota_folio.filenames import CLEANED
from sota_folio.paths import CLEANER_MESSAGE

def is_output(path):
    return bool(CLEANED.search(path.stem))


def tell_folio(kind, files):
    """Report saved copies to the Sōta Folio window that opened this one."""
    try:
        print(CLEANER_MESSAGE + json.dumps({"kind": kind, "files": [[str(a), str(b)] for a, b in files]}), flush=True)
    except (AttributeError, OSError, ValueError):
        pass        # that window has been closed

from ..preprocess import automatic_candidate
from .background import STRENGTHS
from .core import PAPER_SUFFIX, SUFFIX, default_output, find_watermarks, preview, remove_watermarks

OFF, ON = "\u2610", "\u2611"
START = "Add PDF files to begin."
REVIEW = "Automatic choices are checked. Review the result before saving. Light cleanup is safest for faint details."


def count(n, word) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def pdfs_in(paths) -> list[Path]:
    """Keep PDF files; a folder stands for the PDFs directly inside it."""
    found = []
    for path in map(Path, paths):
        if path.is_dir():
            found += sorted(p for p in path.iterdir() if p.is_file()
                            and p.suffix.lower() == ".pdf" and not is_output(p))
        elif path.suffix.lower() == ".pdf":
            found.append(path)
    return found


class App(ttk.Frame):
    def __init__(self, root, for_folio=False):
        super().__init__(root, padding=8)
        self.for_folio = for_folio      # opened from the conversion window
        self.root = root
        self.files = {}  # tree row -> path
        self.marks = {}  # tree row -> Candidate
        self.ticked = set()
        self.done = set()  # files saved with the present choices
        self.folder = None
        self.notes = {}  # file row -> message that replaces the item count
        self.busy = 0
        self.saving = 0  # files still to be saved in this run
        self.wanted = None  # row whose preview should be on screen
        self.page, self.page_count = 1, 1
        self.ticket = 0  # number of the latest preview asked for
        self.photo = None
        self.font = font.nametofont("TkDefaultFont")
        self.resize_job = None
        # One worker does all PDF work: PyMuPDF must not run in two threads.
        self.jobs, self.results = queue.Queue(), queue.Queue()
        threading.Thread(target=self._work, daemon=True).start()
        self._build()
        self.cancel = threading.Event()
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        try:
            install(root, self.dropped)
            self.can_drop = True
        except (AttributeError, OSError):
            self.can_drop = False
        self.after(50, self._poll)

    # ---- layout
    def _build(self):
        self.root.title("Sōta Folio · PDF watermark and background cleaner")
        self.pack(fill="both", expand=True)
        scale = self.winfo_fpixels("1i") / 96
        pad = int(6 * scale)
        bold = font.Font(font=self.font)
        bold.configure(weight="bold")
        self.bold = bold  # Tk forgets a font nobody refers to
        ttk.Style(self).configure("Step.TLabelframe.Label", font=bold)

        def step(text):
            return ttk.LabelFrame(self, text=f" {text} ", style="Step.TLabelframe", padding=pad)

        add = step("Step 1: Add PDF files")
        add.pack(fill="x")
        self.add_button = ttk.Button(add, text="Add files...", command=self.add_files)
        self.add_button.pack(side="left")
        ttk.Label(add, text="or drag files or folders onto this window").pack(side="left", padx=pad * 2)
        self.clear_button = ttk.Button(add, text="Start over", command=self.clear)
        self.clear_button.pack(side="right")

        save = step("Step 3: Save cleaned copies (your originals are not changed)")
        save.pack(side="bottom", fill="x")
        self.status = tk.StringVar(value=START)
        ttk.Label(save, textvariable=self.status).pack(side="bottom", fill="x", pady=(pad, 0))
        self.go = ttk.Button(save, command=self.run)
        self.go.pack(side="right", ipadx=pad * 2, ipady=pad // 2)
        self.custom = tk.BooleanVar(value=False)
        ttk.Label(save, text="Save in:").pack(side="left")
        self.same_button = ttk.Radiobutton(save, text="same folder as the original", value=False,
                                           variable=self.custom, command=self.same_folder)
        self.same_button.pack(side="left", padx=pad)
        self.other_button = ttk.Radiobutton(save, text="another folder...", value=True,
                                            variable=self.custom, command=self.choose_folder)
        self.other_button.pack(side="left", padx=pad)

        pick = step("Step 2: Tick what to remove")
        pick.pack(fill="both", expand=True, pady=pad)
        panes = ttk.PanedWindow(pick, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left, right = ttk.Frame(panes), ttk.Frame(panes)
        self.everywhere = tk.BooleanVar(value=False)
        self.every_button = ttk.Checkbutton(left, variable=self.everywhere,
                                            text="When I tick an item, do the same in every file that has it")
        paper = ttk.Frame(left)
        paper.pack(side="bottom", fill="x", pady=(pad, 0))
        self.whiten = tk.BooleanVar(value=False)
        self.whiten_button = ttk.Checkbutton(paper, variable=self.whiten, command=self._paper_changed,
                                             text="Whiten the grey or yellow background of scanned pages")
        self.whiten_button.pack(side="left")
        self.strength = tk.StringVar(value="light")
        self.strength_box = ttk.Combobox(paper, textvariable=self.strength, values=list(STRENGTHS),
                                         state="readonly", width=8)
        self.strength_box.pack(side="left", padx=pad)
        self.strength_box.bind("<<ComboboxSelected>>", lambda e: self._paper_changed())
        table = ttk.Frame(left)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=("pages", "what"), selectmode="browse")
        for column, title, width in (("#0", "Found in your files", 320), ("pages", "Pages", 60),
                                     ("what", "What it probably is", 270)):
            self.tree.heading(column, text=title, anchor="w")
            self.tree.column(column, width=int(width * scale), stretch=column != "pages")
        scroll = ttk.Scrollbar(table, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Button-1>", self._click)
        self.tree.bind("<space>", lambda e: self.toggle(self.tree.focus()) or "break")
        self.tree.bind("<Delete>", lambda e: self.drop_file(self.tree.focus()))
        self.tree.bind("<Button-3>", self._menu)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.show())
        self.menu = tk.Menu(self, tearoff=False)

        self.this = tk.BooleanVar(value=False)
        self.this_button = ttk.Checkbutton(right, text="Remove this item (in the red box)",
                                           variable=self.this, command=self._tick_this)
        self.this_button.pack(side="bottom", anchor="w", pady=(pad, 0))
        look = ttk.Frame(right)
        look.pack(fill="x", pady=(0, pad))
        self.result = tk.BooleanVar(value=False)
        ttk.Label(look, text="Show:").pack(side="left")
        for text, value in (("original", False), ("result", True)):
            ttk.Radiobutton(look, text=text, value=value, variable=self.result,
                            command=self.show).pack(side="left", padx=(pad, 0))
        self.next_button = ttk.Button(look, text=">", width=3, command=lambda: self.turn(1))
        self.next_button.pack(side="right")
        self.page_label = ttk.Label(look)
        self.page_label.pack(side="right", padx=pad)
        self.back_button = ttk.Button(look, text="<", width=3, command=lambda: self.turn(-1))
        self.back_button.pack(side="right")
        self.canvas = tk.Canvas(right, width=int(400 * scale), height=int(380 * scale),
                                background="#808080", highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", self._resized)
        panes.add(left, weight=3)
        panes.add(right, weight=2)
        self.refresh()

    def refresh(self):
        """Make every label and button agree with the current state."""
        def enable(widget, yes):
            widget.state(["!disabled" if yes else "disabled"])

        work = self._work_list()
        n = sum(len(chosen) for _, _, chosen in work)
        files = f" from {len(work)} files" if len(work) > 1 else ""
        if n:
            text = f"Remove {count(n, 'item')}{files}" + (", whiten" if self.whiten.get() else "") + " and save"
        elif work:
            text = f"Whiten {count(len(work), 'file')} and save"
        else:
            text = "Saved" if self.done else "Nothing ticked yet"
        self.go.configure(text=text)
        enable(self.go, work and not self.busy)
        enable(self.whiten_button, not self.saving)
        self.strength_box.configure(state="readonly" if self.whiten.get() and not self.saving else "disabled")
        shown = bool(self._file(self.wanted))
        self.page_label.configure(text=f"page {self.page} of {self.page_count}" if shown else "")
        enable(self.back_button, shown and self.page > 1)
        enable(self.next_button, shown and self.page < self.page_count)
        enable(self.add_button, not self.saving)
        enable(self.clear_button, self.files and not self.busy)
        for widget in (self.same_button, self.other_button):
            enable(widget, not self.saving)
        for row, cand in self.marks.items():
            self.tree.item(row, text=f"{ON if row in self.ticked else OFF} {cand.label}")
        for row in self.files:
            items = self.tree.get_children(row)
            note = self.notes.get(row)
            if note is None:
                note = f"{sum(i in self.ticked for i in items)} of {count(len(items), 'item')} ticked"
            self.tree.item(row, values=("", note))
        self.this_button.configure(text="Remove selected item" if self.result.get() else "Remove this item (in the red box)")
        self.this.set(self.wanted in self.ticked)
        enable(self.this_button, self.wanted in self.marks and not self.saving)
        if len(self.files) > 1:
            self.every_button.pack(side="bottom", anchor="w", pady=(6, 0))
        else:
            self.every_button.pack_forget()

    # ---- worker thread
    def _work(self):
        while True:
            job = self.jobs.get()
            if job is None:
                return
            kind, row, func, args = job
            if kind == "preview" and row != self.ticket:
                continue  # the user has moved on
            try:
                with cancellable(self.cancel):
                    self.results.put((kind, row, func(*args), None))
            except Exception as exc:
                self.results.put((kind, row, None, exc))

    def _submit(self, kind, row, func, *args):
        if kind != "preview":
            self.busy += 1
        self.jobs.put((kind, row, func, args))

    def _poll(self):
        while True:
            try:
                kind, row, result, error = self.results.get_nowait()
            except queue.Empty:
                break
            if kind not in ("preview", "progress"):
                self.busy -= 1
            getattr(self, "_done_" + kind)(row, result, error)
            if kind not in ("preview", "progress"):
                self.refresh()
        self.after(50, self._poll)

    # ---- files
    def close(self):
        self.cancel.set()
        if self.busy:
            self.status.set("Stopping PDF work safely…")
            self.after(100, self.close)
        else:
            self.jobs.put(None)
            self.root.destroy()

    def dropped(self, paths):
        if self.saving:
            self.status.set("Still saving. Please drop the files again when it has finished.")
            return
        files = pdfs_in(paths)
        if files:
            self.add_files(files)
        else:
            self.status.set("No PDF files in what was dropped.")

    def add_files(self, paths=None):
        if paths is None:
            paths = filedialog.askopenfilenames(parent=self.root, title="Choose PDF files",
                                                filetypes=[("PDF files", "*.pdf")])
        known = {p.resolve() for p in self.files.values()}
        for path in map(Path, paths):
            if path.resolve() in known:
                continue
            known.add(path.resolve())
            row = self.tree.insert("", "end", text=path.name, open=True, values=("", ""))
            self.files[row] = path
            self.notes[row] = "looking for watermarks..."
            self.status.set("Looking for repeated text and images...")
            self._submit("scan", row, find_watermarks, path)
        self.refresh()

    def _done_scan(self, row, found, error):
        if error:
            self.notes[row] = f"cannot use this file: {error}"
        else:
            for cand in found:
                what = "Likely a watermark" if cand.likely else "Probably a header, footer or logo"
                if cand.hints:
                    what += f" ({', '.join(cand.hints)})"
                child = self.tree.insert(row, "end", values=(len(cand.pages), what))
                self.marks[child] = cand
                if automatic_candidate(cand):
                    self.ticked.add(child)
            if found:
                del self.notes[row]
                if not self.tree.selection():
                    first = self.tree.get_children(row)[0]
                    self.tree.selection_set(first)
                    self.tree.focus(first)
            else:
                self.notes[row] = "no repeated text or image found"
                if not self.tree.selection():
                    self.tree.selection_set(row)
                    self.tree.focus(row)
        if self.busy == 0:
            self.status.set(REVIEW if self.marks else "No watermark was found. For scanned pages you can still whiten the background.")

    def drop_file(self, row):
        """Take a file off the list. The file itself is not touched."""
        row = self.tree.parent(row) or row
        if row not in self.files or self.busy:
            return
        for child in self.tree.get_children(row):
            self.marks.pop(child)
            self.ticked.discard(child)
        del self.files[row]
        self.done.discard(row)
        self.notes.pop(row, None)
        self.tree.delete(row)
        if not self.files:
            self.status.set(START)
        self.show()

    def clear(self):
        for row in list(self.files):
            self.drop_file(row)

    def _menu(self, event):
        row = self.tree.identify_row(event.y)
        if not row or self.busy:
            return
        name = self.files[self.tree.parent(row) or row].name
        self.menu.delete(0, "end")
        self.menu.add_command(label=f"Take {name} off this list", command=lambda: self.drop_file(row))
        self.menu.tk_popup(event.x_root, event.y_root)

    # ---- ticks
    def toggle(self, row):
        if row not in self.marks or self.saving:
            return
        on = row not in self.ticked
        rows = [row]
        if self.everywhere.get():
            same = self.marks[row].signature
            rows = [r for r, cand in self.marks.items() if cand.signature == same and set(cand.hints) == set(self.marks[row].hints)]
        (self.ticked.update if on else self.ticked.difference_update)(rows)
        for changed in rows:
            self.done.discard(self.tree.parent(changed))
            self.notes.pop(self.tree.parent(changed), None)
        self.refresh()
        if self.result.get():
            self.show()

    def _tick_this(self):
        if self.wanted in self.marks and self.this.get() != (self.wanted in self.ticked):
            self.toggle(self.wanted)

    def _click(self, event):
        row = self.tree.identify_row(event.y)
        if row in self.marks and self.tree.identify_column(event.x) == "#0":
            # Find where the label starts; its first character is the tick box.
            start = next((x for x in range(self.tree.winfo_width())
                          if "text" in self.tree.identify_element(x, event.y)), None)
            box = self.font.measure(OFF + " ")
            if start is not None and start - box // 2 <= event.x < start + box:
                self.toggle(row)

    def _paper_changed(self):
        self.done.clear()
        if self.whiten.get():
            self.result.set(True)  # show what it does
        self.show()

    # ---- preview
    def _file(self, row):
        """The file row that a row belongs to, or None."""
        row = self.tree.parent(row) or row if row and self.tree.exists(row) else None
        return row if row in self.files else None

    def _choices(self, row):
        """What would be done to a file: chosen items and background strength."""
        chosen = [self.marks[c] for c in self.tree.get_children(row) if c in self.ticked]
        return chosen, self.strength.get() if self.whiten.get() else None

    def turn(self, step):
        self.page = min(max(1, self.page + step), self.page_count)
        self.show()

    def _resized(self, _event):
        if self.resize_job:
            self.after_cancel(self.resize_job)
        self.resize_job = self.after(200, self.show)

    def show(self):
        row = (self.tree.selection() or (None,))[0]
        file = self._file(row)
        if row != self.wanted:
            if row in self.marks:
                self.page = self.marks[row].pages[0]
            elif file != self._file(self.wanted):
                self.page = 1
            self.page_count = max(self.page, self.page_count if file == self._file(self.wanted) else 1)
        self.wanted = row
        self.refresh()
        self.ticket += 1
        if not file:
            self.canvas.delete("all")
            self.canvas.create_text(self.canvas.winfo_width() // 2, self.canvas.winfo_height() // 2,
                                    fill="white", text="Select an item on the left to see it here"
                                    if self.files else "Drop PDF files here" if self.can_drop else "")
            return
        size = max(50, self.canvas.winfo_width() - 16), max(50, self.canvas.winfo_height() - 16)
        self._submit("preview", self.ticket, preview, self.files[file], self.page, *size,
                     None if self.result.get() else self.marks.get(row), self._choices(file) if self.result.get() else None)

    def _done_preview(self, ticket, result, error):
        if ticket != self.ticket:
            return
        self.canvas.delete("all")
        if error:
            self.canvas.create_text(10, 10, anchor="nw", fill="white", text=f"No preview: {error}")
            return
        png, boxes, self.page_count = result
        self.photo = tk.PhotoImage(data=png)
        x = (self.canvas.winfo_width() - self.photo.width()) // 2
        self.canvas.create_image(x, 8, anchor="nw", image=self.photo)
        for x0, y0, x1, y1 in boxes:
            self.canvas.create_rectangle(x + x0 - 3, y0 + 5, x + x1 + 3, y1 + 11, outline="red", width=2)
        self.refresh()

    # ---- remove and save
    def choose_folder(self):
        folder = filedialog.askdirectory(parent=self.root, title="Save cleaned copies in")
        if folder:
            self.folder = Path(folder)
            self.other_button.configure(text=f"another folder: {self.folder}")
        elif self.folder is None:  # cancelled, and nothing was chosen before
            self.custom.set(False)

    def same_folder(self):
        self.folder = None
        self.other_button.configure(text="another folder...")

    def _work_list(self):
        work = [(row, path, self._choices(row)[0]) for row, path in self.files.items()
                if row not in self.done and not self.notes.get(row, "").startswith("cannot")]
        return [item for item in work if item[2] or self.whiten.get()]

    def run(self):
        work = self._work_list()
        if not work or self.busy:
            return
        self.outcome, self.copies = [], []
        self.saving = len(work)
        self.status.set(f"Cleaning, saving and checking {count(len(work), 'file')}...")
        for row, path, chosen in work:
            self.notes[row] = "saving..."
            self._submit("save", row, self._save, path, *self._choices(row), self.folder, row)
        self.refresh()

    def _save(self, path, chosen, background, folder, row):
        # Runs in the worker, one file at a time, so automatic names cannot clash.
        output = default_output(path, folder, SUFFIX if chosen else PAPER_SUFFIX)

        def progress(stage, page, pages):
            if page % 5 == 0 or page == pages:
                self.results.put(("progress", row, (stage, page, pages), None))

        return remove_watermarks(path, chosen, output, background, progress)

    def _done_progress(self, row, pages, _error):
        self.tree.item(row, values=("", "{} page {} of {}".format(*pages)))

    def _done_save(self, row, report, error):
        name = self.files[row].name
        if error:
            note, line = f"error: {error}", f"{name}: failed, {error}"
        elif report.ok:
            note, line = f"saved: {report.output.name}", f"{name}: saved as {report.output}"
        else:
            note = f"CHECK: {report.problems}"
            line = f"{name}: saved as {report.output}, but {report.problems}"
        if report and report.pages_whitened:
            line += f"\nBackground whitened on {count(len(report.pages_whitened), 'page')}."
        elif report and self.whiten.get():
            line += "\nNo grey or yellow background was found to whiten."
        self.notes[row] = note
        if not error:  # pressing Save again does not make a second copy
            self.done.add(row)
            if report.ok:
                self.copies.append((self.files[row], report.output))
        self.outcome.append((not error and report.ok, line))
        self.saving -= 1
        if self.saving == 0 and not self.cancel.is_set():
            good = sum(ok for ok, _ in self.outcome)
            self.status.set(f"Finished: {good} of {count(len(self.outcome), 'file')} saved and checked.")
            self.refresh()
            lines = "\n\n".join(line for _, line in self.outcome)
            if self.for_folio and self.copies:
                tell_folio("saved", self.copies)
                copies = "cleaned copy" if len(self.copies) == 1 else f"{len(self.copies)} cleaned copies"
                if messagebox.askyesno("Use the cleaned PDF?", f"{lines}\n\nUse the {copies} for conversion instead "
                                       "of the original? Your settings stay, and the original file is not changed.",
                                       parent=self.root):
                    tell_folio("use", self.copies)
                return
            box = messagebox.showinfo if good == len(self.outcome) else messagebox.showwarning
            box("Finished", lines, parent=self.root)


def main() -> int:
    try:  # sharp text on high-resolution Windows screens
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (ImportError, AttributeError, OSError):
        pass
    root = tk.Tk()
    scale = root.winfo_fpixels("1i") / 96
    root.geometry(f"{min(root.winfo_screenwidth()-32, int(1120 * scale))}x{min(root.winfo_screenheight()-90, int(700 * scale))}")
    style = ttk.Style(root)
    style.configure("Treeview", rowheight=int(24 * scale))
    names = [name for name in sys.argv[1:] if name != "--for-folio"]
    app = App(root, for_folio="--for-folio" in sys.argv[1:])
    if names:
        app.dropped(names)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
