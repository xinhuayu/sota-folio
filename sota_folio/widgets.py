"""Small Tk helpers shared by the window and its tabs."""

import tkinter as tk
from tkinter import ttk


def points(widget, value):
    return widget.winfo_pixels(f"{value}p")


def wrapped(parent, text="", **options):
    """A label that wraps to the width it is given.

    It asks for one character of width, whatever the text. If it asked for the width
    of its wrapped text, its parent could follow, re-wrap it, and never settle.
    """
    label = ttk.Label(parent, text=text, justify="left", anchor="w", width=1, **options)
    def fit(event):
        width = max(event.width, 60)
        if str(label.cget("wraplength")) != str(width):
            label.configure(wraplength=width)

    label.bind("<Configure>", fit)
    return label


class ScrollFrame(ttk.Frame):
    """A vertical scroller. Put content in .body."""

    def __init__(self, parent, **options):
        super().__init__(parent, **options)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0,
                                background=ttk.Style(self).lookup("TFrame", "background"))
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self._moved)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        # Always keep room for the bar. If showing it narrowed the text, the new
        # wrapping could hide it again, and the two would alternate forever.
        self.columnconfigure(1, minsize=self.bar.winfo_reqwidth())
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.body = ttk.Frame(self.canvas)
        self.body.columnconfigure(0, weight=1)
        item = self.canvas.create_window(0, 0, window=self.body, anchor="nw",
                                         width=points(self, 200))
        self.body.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=(0, 0, e.width, e.height)))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(item, width=e.width))
        self.canvas.bind("<Enter>", lambda e: self.canvas.bind_all("<MouseWheel>", self._wheel))
        self.canvas.bind("<Leave>", lambda e: self.canvas.unbind_all("<MouseWheel>"))

    def _moved(self, first, last):
        if float(first) <= 0 and float(last) >= 1:
            self.bar.grid_remove()
        else:
            self.bar.grid(row=0, column=1, sticky="ns")
        self.bar.set(first, last)

    def _wheel(self, event):
        # Leave other windows and open drop-down lists alone.
        if str(event.widget).startswith(str(self)) and self.canvas.yview() != (0.0, 1.0):
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

    def to_top(self):
        self.canvas.yview_moveto(0)


def set_enabled(widget, enabled):
    """Enable or disable every control inside a frame."""
    for child in widget.winfo_children():
        if isinstance(child, (ttk.Button, ttk.Entry, ttk.Checkbutton)):
            child.state(["!disabled" if enabled else "disabled"])
        set_enabled(child, enabled)
