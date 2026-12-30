"""Library report and confirmed repairs in the main window."""
from pathlib import Path
from queue import SimpleQueue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from sota_folio.kindle import audit, repair
from sota_folio.widgets import points, wrapped


def size(n):
    if n is None:
        return "—"
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


FILTERS = {
    "All books": lambda r: True,
    "Problems": lambda r: r["severity"] == "Problem",
    "Minor warnings": lambda r: r["severity"] == "Minor",
    "Needs checking": lambda r: r["severity"] == "Check",
    "Repairable": lambda r: r.get("eligible"),
    "Unknown authors": lambda r: r.get("unknown_author"),
    "Optional fixes": lambda r: r.get("eligible") and r.get("optional"),
    "Repair results": lambda r: r.get("result"),
    "Review": lambda r: r["severity"] in ("Problem","Check"),
    "Text and notes": lambda r: r.get("editorial") or r.get("cautions") or audit.category(r) == "Missing or damaged text",
    "Broken links": lambda r: r["links"],
    "Reading links": lambda r: audit.category(r) == "Reading links",
    "Cover links": lambda r: audit.category(r) == "Cover links",
    "Image issues": lambda r: r["images"],
    "Duplicates": lambda r: r["duplicate"],
    "KFX savings": lambda r: r["saved"],
    "Limited checks": lambda r: r["status"] in ("Protected", "Limited"),
}


class AuditTab(ttk.Frame):
    def __init__(self, parent, app):
        pad = points(parent, 8)
        super().__init__(parent, padding=pad)
        self.app = app
        self.running = False
        self.rows = []
        self.pending = SimpleQueue()
        self.order = None
        self.measure = tk.BooleanVar(self, False)
        self.summary = tk.StringVar(self, "Scan a connected Kindle or choose a library folder. Books stay unchanged.")
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        bar = ttk.Frame(self)
        bar.grid(row=0, column=0, sticky="ew")
        self.usb = ttk.Button(bar, text="Scan Kindle", command=self.kindle)
        self.folder = ttk.Button(bar, text="Scan folder…", command=self.choose)
        self.quick = tk.BooleanVar(self, False)
        self.option = ttk.Checkbutton(bar, text="Lossless KFX savings", variable=self.measure,
                                      command=lambda: self.quick.set(False) if not self.measure.get() else None)
        self.quick_option = ttk.Checkbutton(bar, text="Quick estimate", variable=self.quick,
                                           command=lambda: self.measure.set(True) if self.quick.get() else None)
        for control in (self.usb, self.folder, self.option, self.quick_option):
            control.pack(side="left", padx=(0, pad))
        self.save = ttk.Button(bar, text="Export CSV…", command=self.export, state="disabled")
        self.save.pack(side="right")
        wrapped(self, textvariable=self.summary).grid(row=1, column=0, sticky="ew", pady=pad)
        line = ttk.Frame(self)
        line.grid(row=2, column=0, sticky="ew", pady=(0, pad))
        self.mode = ttk.Combobox(line, values=list(FILTERS), width=16, state="readonly")
        self.mode.current(0)
        self.mode.pack(side="left", padx=(0, pad))
        self.mode.bind("<<ComboboxSelected>>", self.refresh)
        self.fix = ttk.Button(line, text="Repair & replace…", command=self.repair_books, state="disabled")
        self.fix.pack(side="right")
        ttk.Label(line, text="Select optional fixes or filter by Unknown authors for batch credit repairs.").pack(side="left")
        cols = (("title", "Book", 152), ("format", "Type", 47), ("severity", "Severity", 69),
                ("links", "Links", 43), ("images", "Images", 52), ("duplicate", "Duplicate", 68),
                ("size", "Size", 70), ("saved", "Potential saving", 95))
        self.tree = ttk.Treeview(self, columns=[key for key, *_ in cols], show="headings", selectmode="extended", height=7)
        for key, label, width in cols:
            self.tree.heading(key, text=label, command=lambda k=key: self.sort(k))
            self.tree.column(key, width=points(self, width), stretch=key == "title",
                             anchor="w" if key == "title" else "center")
        self.tree.grid(row=3, column=0, sticky="nsew")
        self.tree.bind("<<TreeviewSelect>>", self.detail)
        for axis, row, column, sticky in (("y", 3, 1, "ns"), ("x", 4, 0, "ew")):
            scroll = ttk.Scrollbar(self, orient="vertical" if axis == "y" else "horizontal",
                                   command=getattr(self.tree, axis + "view"))
            scroll.grid(row=row, column=column, sticky=sticky)
            self.tree.configure(**{axis + "scrollcommand": scroll.set})
        self.details = ScrolledText(self, height=5, width=1, wrap="word", font="TkDefaultFont",
                                    state="disabled", relief="flat", padx=pad, pady=pad//2)
        self.details.grid(row=5, column=0, sticky="ew", pady=(pad, 0))

    def kindle(self):
        if self.app.busy_message():
            return
        device = self.app.choose_kindle()
        if device:
            self.start(device)
        else:
            messagebox.showinfo("Kindle audit", "No Kindle selected. Connect by USB or use Scan folder.", parent=self)

    def choose(self):
        if not self.app.busy_message():
            folder = filedialog.askdirectory(parent=self, title="Choose the Kindle documents folder or a backup")
            if folder:
                self.start(dict(kind="folder", path=folder, name=folder))

    def start(self, device):
        self.device = device
        self.fix.state(["disabled"])
        self.rows.clear()
        self.running = True
        self.outcome = "Complete"
        self.order = None
        self.mode.current(0)
        self.refresh()
        self.detail()
        self.source = device["name"]
        self.summary.set("Finding books · " + self.source)
        for control in (self.usb, self.folder, self.option, self.quick_option, self.save):
            control.state(["disabled"])
        measure = "quick" if self.quick.get() else self.measure.get()
        def run(_):
            audit.scan(device, measure, lambda action, value: self.pending.put((action, value)))
        self.app.start_job([Path("Library")], run, "Auditing", self.event, self.done)

    def event(self, event, item, value):
        if event == "failed":
            self.outcome = "Incomplete · " + value
        elif event in ("cancelled", "not run"):
            self.outcome = "Cancelled"

    def drain(self):
        while not self.pending.empty():
            action, value = self.pending.get()
            if action == "status":
                self.app.job_text = value
                self.summary.set(value)
            else:
                self.rows.append(value)
                self.add(len(self.rows)-1)

    def done(self):
        self.drain()
        self.running = False
        audit.duplicates(self.rows)
        for row in self.rows:
            row["eligible"] = self.outcome == "Complete" and repair.eligible(row, self.device)
        self.fix.configure(state="normal" if any(r["eligible"] for r in self.rows) else "disabled")
        self.refresh()
        for control in (self.usb, self.folder, self.option, self.quick_option):
            control.state(["!disabled"])
        if self.rows:
            self.save.state(["!disabled"])
        def count(level):
            return sum(r["severity"] == level for r in self.rows)
        review = f"{count('Problem')} reading problems · {count('Minor')} minor · {count('Check')} to check · {sum(r['eligible'] for r in self.rows)} repairable"
        limited = sum(bool(FILTERS["Limited checks"](r)) for r in self.rows)
        matches = sum(bool(r["duplicate"]) for r in self.rows)
        saved = [r["saved"] for r in self.rows if r["saved"] is not None]
        result = f"{len(self.rows)} files · {review} · {limited} limited · {matches} with duplicate matches"
        if self.measure.get():
            if self.quick.get():
                result += " · Estimate"
            result += f" · {size(sum(saved))} across {len(saved)} KFX files" if saved else " · No KFX measured"
        self.summary.set(f"{self.outcome} · {result}\n{self.source}")

    def add(self, index):
        r = self.rows[index]
        if FILTERS[self.mode.get()](r):
            def count(key):
                return len(r[key]) if r[key] or r["checks"].startswith(("Archive", "PDF")) else "—"
            self.tree.insert("", "end", iid=str(index), values=(r["title"], r["format"], r["severity"],
                             count("links"), count("images"), r["duplicate"], size(r["size"]), size(r["saved"])))

    def sort(self, key):
        self.order = (key, self.order != (key, True))
        self.refresh()

    def refresh(self, event=None):
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        indices = list(range(len(self.rows)))
        if self.order:
            key, reverse = self.order
            def value(i):
                v = self.rows[i][key]
                return len(v) if isinstance(v, list) else -1 if v is None else v
            indices.sort(key=value, reverse=reverse)
        for index in indices:
            self.add(index)
        self.tree.selection_set([i for i in selected if self.tree.exists(i)])
        self.detail()

    def detail(self, event=None):
        selected = self.tree.selection()
        lines = []
        if selected:
            r = self.rows[int(selected[0])]
            lines = [r["path"], " · ".join(filter(None, (r["title"], r["author"], audit.category(r)))), r["checks"]]
            if r.get("result"):
                lines.insert(0, r["result"])
            lines.extend(r.get("reasons", []))
            lines.extend(r.get("cautions", []))
            if not r.get("eligible"):
                lines.extend(r.get("editorial", []))
            if r.get("eligible"):
                if r.get("optional"):
                    if r.get("unknown_author") and r.get("metadata_only"):
                        lines.append("Optional · included in the Unknown authors batch.")
                    else:
                        lines.append("Optional · skipped in bulk repairs unless explicitly selected.")
                lines.append(r["plan"])
            elif r.get("secondary_only"):
                lines.append("Check a front-matter shortcut or return link beside readable note text.")
            elif r["severity"] == "Minor":
                lines.append("Minor issue. No automatic change.")
            elif r["severity"] == "Problem":
                lines.append("Manual review required. No verified automatic repair for this file or location.")
            if r["saved"] is not None:
                lines.append(f"Potential saving · {r['saved']:,} bytes ({r['saved']/r['size']:.1%})")
            for field, label in (("issues", "Review"), ("links", "Link"), ("images", "Image"), ("matches", "Match")):
                lines.extend(f"{label} · {item}" for item in r.get(field, []))
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", "\n".join(lines))
        self.details.configure(state="disabled")

    def repair_books(self):
        if self.running or self.app.busy_message():
            return
        ids = self.tree.selection() or self.tree.get_children()
        batch = {Path(r["path"]): r for i in ids if (r := self.rows[int(i)]).get("eligible")}
        if not batch:
            messagebox.showinfo("Audit", "No eligible books selected. Try the Repairable filter.", parent=self)
            return
        if not self.tree.selection():
            if self.mode.get() == "Unknown authors":
                batch = {p:r for p,r in batch.items() if r.get("correction") and
                         r.get("metadata_only") and not r.get("hosts")}
            else:
                batch = {p:r for p,r in batch.items() if not r.get("optional")}
            if not batch:
                messagebox.showinfo("Audit", "Select an optional repair explicitly to apply it.", parent=self)
                return
        online = [r for r in batch.values() if r.get("hosts")]
        hosts = sorted({host for r in online for host in r["hosts"]})
        if online and not messagebox.askyesno("Download linked images?",
                f"{len(online)} books need images or table panels from\n\n"+"\n".join(hosts)+
                "\n\nThese sites will see your IP address and requested image paths, which may identify "
                "the books. No book files are uploaded.\n\nChoose No to skip these books and keep offline repairs.",
                parent=self, default="no"):
            batch = {p:r for p,r in batch.items() if not r.get("hosts")}
            if not batch:
                return
        preview = "\n".join(f"{p.name} · {r['plan']}" for p, r in list(batch.items())[:9])
        if len(batch) > 9:
            preview += f"\n… and {len(batch)-9} more"
        if not messagebox.askyesno("Repair and replace", f"Replace {len(batch)} books in {self.source}?\n\n"
                f"{preview}\n\nOriginal filenames are kept. Rebuilding can change layout and reading positions. "
                f"Kindle covers are refreshed where available.\n\nBackups in {repair.BACKUPS}",
                parent=self, default="no"):
            return
        self.running = True
        for c in (self.fix, self.usb, self.folder, self.option, self.quick_option, self.save):
            c.state(["disabled"])
        completed = []
        def event(kind, item, value):
            row = batch[item]
            if kind == "started":
                self.summary.set("Repairing · "+item.name)
            elif kind == "saved":
                row.update(value)
                completed.append(value)
            else:
                row["result"] = f"{kind} · {value or ''}"
        def done():
            self.outcome = "Rescan required"
            self.mode.set("Repair results")
            self.done()
            warnings = sum("Thumbnail not verified" in r["issues"] for r in completed)
            self.summary.set(f"{len(completed)} of {len(batch)} replaced · {warnings} thumbnail warnings · "
                             "Select a result for details. Scan again before further repairs.")
        def run(item):
            row = batch[item]
            if row.get("hosts"):
                return repair.replace(row, self.device, allowed_hosts=set(hosts).intersection(row["hosts"]))
            return repair.replace(row, self.device)
        self.app.start_job(list(batch), run,
                           "Repairing", event, done)

    def export(self):
        path = filedialog.asksaveasfilename(parent=self, initialfile="Kindle audit.csv", defaultextension=".csv",
                                            filetypes=[("CSV report", "*.csv")])
        if path:
            try:
                if Path(path).suffix.lower() != ".csv":
                    raise ValueError("Choose a CSV file.")
                audit.export(path, self.rows)
            except (ValueError, OSError) as exc:
                messagebox.showerror("Export failed", str(exc), parent=self)
