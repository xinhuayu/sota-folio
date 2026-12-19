"""Windows file picker for local PDF and EPUB conversion."""

import ctypes
import queue
import threading
import tkinter as tk
from ctypes import wintypes
from pathlib import Path
from tkinter import filedialog, font, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from PIL import Image, ImageTk

from sota_folio.filenames import plan_kindle_names, available_output, book_filename, folder_filename_limit, pinyin_title
from sota_folio.paths import LOGO_PATH
from sota_folio.drop import INPUTS, install as install_drop, split_drop
from sota_folio.reader.server import BrowserReader, EXTENSIONS as READER_FORMATS

from sota_folio import __version__
from sota_folio.cancellation import cancellable, ConversionCancelled

APP_NAME = "Sōta Folio"

LANGUAGES = {
    "Auto": None,
    "Simplified Chinese": "zh-Hans-CN",
    "Traditional Chinese": "zh-TW",
    "English": "en-US",
    "Keep scans without OCR": "und",
}
DEFAULT_KINDLE_FORMAT = "KFX"
LOSSLESS_IMAGES = "Lossless"
JPEG_COMPATIBILITY = "JPEG compatibility (all images)"
KFX_ADAPTIVE_INK = "Adaptive Ink (KFX)"
KFX_GRAYSCALE = "Grayscale (KFX default)"
KFX_JPEG_OPTIMIZATION = "High-quality JPEG (KFX)"
COMPRESS_MENU_LABEL = "Compress AZW3 images…"
JPEG_MENU_LABEL = "JPEG compatibility for AZW3…"
QUALITY_MENU_LABEL = "High-quality JPEG compression for AZW3…"


def display_size(size):
    if size >= 1_000_000:
        return f"{size / 1_000_000:.2f} MB"
    return f"{size / 1_000:.1f} KB"


def main():
    # Per-monitor DPI awareness v2 must be enabled before Tk creates a window.
    user32 = ctypes.windll.user32
    user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    get_window_dpi = user32.GetDpiForWindow
    get_window_dpi.argtypes = [wintypes.HWND]
    get_window_dpi.restype = wintypes.UINT

    root = tk.Tk()
    root.title(f"{APP_NAME} {__version__}")
    reader = BrowserReader()
    try:
        with Image.open(LOGO_PATH) as source:
            logo = source.convert("RGBA")
    except OSError:
        logo = None
    if logo is not None:
        # Frame the visible mark while keeping the original square PNG as the asset.
        bounds = logo.getchannel("A").point(lambda alpha: 255 if alpha >= 16 else 0).getbbox()
        logo = logo.crop(bounds) if bounds else None
    if logo is not None:
        icon = logo.copy()
        icon.thumbnail((48, 48), Image.Resampling.LANCZOS)
        root.iconphoto(True, ImageTk.PhotoImage(icon, master=root))
    root.columnconfigure(0, weight=1)
    root.rowconfigure(0, weight=1)
    root.option_add("*TCombobox*Listbox.font", "TkTextFont")
    ui_fonts = [
        font.nametofont(name, root=root) for name in ("TkDefaultFont", "TkTextFont")
    ]
    style = ttk.Style(root)
    # Windows native button borders ignore custom fills. Keep the themed label and focus ring.
    style.element_create("Cancel.border", "from", "clam", "Button.border")
    style.layout("Cancel.TButton", [
        ("Cancel.border", {"sticky": "nswe", "children": [
            ("Button.focus", {"sticky": "nswe", "children": [
                ("Button.padding", {"sticky": "nswe", "children": [
                    ("Button.label", {"sticky": "nswe"})
                ]})
            ]})
        ]})
    ])
    style.configure("Cancel.TButton", background="#963E39", foreground="#FFFFFF",
                    bordercolor="#7D332F", lightcolor="#963E39", darkcolor="#963E39")
    style.map("Cancel.TButton",
              background=[("disabled", "#ECECEC"), ("pressed", "#642925"), ("active", "#80332F")],
              foreground=[("disabled", "#595959"), ("!disabled", "#FFFFFF")],
              bordercolor=[("disabled", "#BDBDBD")],
              lightcolor=[("disabled", "#ECECEC")], darkcolor=[("disabled", "#ECECEC")])
    style.configure("TNotebook.Tab", padding=(10, 5))
    panel = ttk.Frame(root)
    panel.grid(sticky="nsew")
    panel.columnconfigure(0, weight=1)
    panel.rowconfigure(6, weight=1)
    dpi = 0
    scale_timer = None

    def refresh_display_scale():
        nonlocal dpi, scale_timer
        current_dpi = get_window_dpi(root.winfo_id())
        if current_dpi and current_dpi != dpi:
            dpi = current_dpi
            root.tk.call("tk", "scaling", dpi / 72)
            for ui_font in ui_fonts:
                ui_font.configure(family="Segoe UI", size=11)
            panel.configure(padding=root.winfo_pixels("14p"))
            if logo is not None:
                size = root.winfo_pixels("40p")
                display_logo = logo.copy()
                display_logo.thumbnail((size, size), Image.Resampling.LANCZOS)
                logo_label.image = ImageTk.PhotoImage(display_logo, master=root)
                logo_label.configure(image=logo_label.image, padding=(0, 0, root.winfo_pixels("12p"), 0))
            style.configure(
                "TButton", padding=(root.winfo_pixels("6p"), root.winfo_pixels("2p"))
            )
            style.configure(
                "Treeview",
                rowheight=ui_fonts[0].metrics("linespace") + root.winfo_pixels("5p"),
            )
            status_area.configure(
                height=ui_fonts[0].metrics("linespace") * 2 + root.winfo_pixels("6p")
            )
            queue_view.column("state", width=root.winfo_pixels("82p"))
            root.minsize(root.winfo_pixels("500p"), min(root.winfo_pixels("460p"), root.winfo_screenheight()-80))
        scale_timer = root.after(500, refresh_display_scale)

    def stop_display_updates(event):
        if event.widget is root:
            root.after_cancel(scale_timer)

    sources = ()
    selection = tk.StringVar()
    language = tk.StringVar(value="Auto")
    start_page = tk.StringVar()
    end_page = tk.StringVar()
    output_format = tk.StringVar(value=DEFAULT_KINDLE_FORMAT)
    output_hint = tk.StringVar()
    image_mode = tk.StringVar(value=KFX_GRAYSCALE)
    settings_summary = tk.StringVar()
    azw3_compression = tk.StringVar(value="palmdoc")
    keep_full_page_scans = tk.BooleanVar(value=False)
    use_pinyin = tk.BooleanVar(value=True)
    save_smaller_only = tk.BooleanVar(value=True)
    remove_watermark = tk.BooleanVar(value=True)
    reader_formatting = tk.BooleanVar(value=True)
    join_broken_paragraphs = tk.BooleanVar(value=True)
    copy_after_conversion = tk.BooleanVar(value=False)
    pdf_ocr_start = tk.StringVar(value="")
    pdf_clean_background = tk.BooleanVar(value=True)
    pdf_engine = tk.StringVar(value="auto")
    pdf_force_ocr = tk.BooleanVar(value=False)
    pdf_skip_blank = tk.BooleanVar(value=True)
    # Replacing deletes the device copy before uploading, so it is opt-in.
    replace_kindle = tk.BooleanVar(value=False)
    downloads = Path.home() / "Downloads"
    legacy_backup_folder = downloads / "Ebook Converter Kindle backups"
    backup_folder = legacy_backup_folder if legacy_backup_folder.is_dir() else downloads / "Sota Folio Kindle backups"
    kindle_backup_folder = tk.StringVar(value=str(backup_folder))
    status = tk.StringVar(value="Drop books here or choose files. Originals are kept.")
    result = queue.SimpleQueue()
    stop_requested = threading.Event()
    cancel_requested = threading.Event()
    outcomes = []
    busy = False

    previous_format = output_format.get()
    last_kfx_mode = KFX_GRAYSCALE

    def update_options():
        nonlocal previous_format, last_kfx_mode
        if previous_format != output_format.get():
            if previous_format == DEFAULT_KINDLE_FORMAT:
                last_kfx_mode = image_mode.get()
            elif output_format.get() == DEFAULT_KINDLE_FORMAT:
                image_mode.set(last_kfx_mode)
            previous_format = output_format.get()
        image_values = (LOSSLESS_IMAGES, JPEG_COMPATIBILITY)
        if output_format.get() == DEFAULT_KINDLE_FORMAT:
            image_values += (KFX_JPEG_OPTIMIZATION, KFX_GRAYSCALE, KFX_ADAPTIVE_INK)
        if image_mode.get() not in image_values:
            image_mode.set(LOSSLESS_IMAGES)
        image_menu.configure(values=image_values, state="disabled" if busy else "readonly")
        image_summary = {LOSSLESS_IMAGES: "Lossless images", JPEG_COMPATIBILITY: "JPEG images",
                         KFX_ADAPTIVE_INK: "Adaptive Ink", KFX_GRAYSCALE: "Grayscale images", KFX_JPEG_OPTIMIZATION: "High-quality JPEG optimization"}[image_mode.get()]
        settings_summary.set(" · ".join(["Reader formatting" if reader_formatting.get() else "Source styling",
                                        image_summary, "Roman-letter names" if use_pinyin.get() else "Source names"]))
        output_hint.set({"EPUB": "EPUB for KOReader and other EPUB readers", "AZW3": "AZW3 for Kindle · PalmDOC by default", "KFX": "KFX for the built-in Kindle reader · default", "HTML": "One HTML file with embedded illustrations", "Markdown": "Markdown text with a separate illustrations folder"}.get(output_format.get(), ""))
        has_epub = any(source.suffix.lower() == ".epub" for source in sources)
        has_pdf = any(source.suffix.lower() == ".pdf" for source in sources)
        has_mobi = any(source.suffix.lower() in {".mobi", ".azw3", ".azw", ".prc"} for source in sources)
        format_menu.configure(state="readonly")
        if output_format.get() not in {"KFX", "EPUB", "AZW3"}:
            copy_after_conversion.set(False)
            kindle_option.state(["disabled"])
        elif not busy:
            kindle_option.state(["!disabled"])
        convert_button.configure(text="Convert and copy…" if copy_after_conversion.get() else "Convert and save…")
        language_menu.configure(state="readonly" if has_pdf else "disabled")
        scan_option.state(["!disabled" if has_pdf else "disabled"])
        for field in (start_page_entry, end_page_entry, ocr_start_entry):
            field.state(["!disabled" if has_pdf else "disabled"])
        advanced_pdf_button.state(["!disabled" if has_pdf and not busy else "disabled"])
        watermark_option.state(["!disabled"])
        kindle_replace_option.state(["!disabled" if copy_after_conversion.get() and not busy else "disabled"])

    def choose_books(source_type=None, target_format=None):
        if source_type:
            filetypes = [("MOBI / KF8 books", ("*.mobi", "*.azw3", "*.azw", "*.prc"))] if source_type == "MOBI" else [(f"{source_type} files", f"*.{source_type.lower()}")]
        else:
            filetypes = [("Books and documents", tuple("*" + ext for ext in INPUTS))]
        chosen = filedialog.askopenfilenames(
            parent=root,
            title=f"Choose {source_type or 'book or document'} files",
            filetypes=filetypes,
        )
        if chosen:
            if target_format:
                output_format.set(target_format)
            outcomes.clear()
            select_books(tuple(Path(name) for name in chosen))

    def select_books(paths):
        nonlocal sources
        if busy:
            return
        sources = tuple(dict.fromkeys(paths))
        selection.set(str(sources[0]) if len(sources) == 1 else
                      f"{len(sources)} files selected" if sources else "")
        reset_queue(sources)
        update_options()
        status.set(f"{len(sources)} ready to convert." if sources else "Drop books here or choose files.")
        convert_button.state(["!disabled" if sources else "disabled"])
        clear_button.state(["!disabled" if sources else "disabled"])

    def receive_drop(names):
        if busy or root.grab_current() is not None:
            return
        books, kfx, skipped = split_drop(names)
        if books and kfx:
            messagebox.showinfo("Separate KFX books", "Drop KFX files separately for compression. "
                                "Drop other books together for conversion.", parent=root)
            return
        if skipped:
            messagebox.showinfo("Some items were skipped",
                                f"Skipped {len(skipped)} folders, unavailable or unsupported files.\n"
                                + "\n".join(p.name for p in skipped[:5]), parent=root)
        if kfx:
            menu = drop_menu
            menu.delete(0, "end")
            label = "Compress KFX book" if len(kfx) == 1 else f"Compress {len(kfx)} KFX books"
            menu.add_command(label=label, state="disabled")
            menu.add_separator()
            add_kfx_modes(menu, kfx)
            try:
                menu.tk_popup(*root.winfo_pointerxy())
            finally:
                menu.grab_release()
            return
        if books:
            # A finished job starts a fresh selection on the next drop.
            pending = sources if not outcomes else ()
            outcomes.clear()
            select_books(pending + books)

    def reset_queue(inputs):
        if inputs:
            drop_area.grid_remove()
            queue_view.grid()
            scrollbar.grid()
        else:
            queue_view.grid_remove()
            scrollbar.grid_remove()
            drop_area.grid()
        queue_view.delete(*queue_view.get_children())
        for index, src in enumerate(inputs):
            queue_view.insert(
                "", "end", iid=str(index), text=src.name, values=("Waiting",)
            )
        progress.configure(maximum=len(inputs), value=0)

    def run_batch(inputs, process_book):
        for index, src in enumerate(inputs):
            if stop_requested.is_set() or cancel_requested.is_set():
                result.put(("stopped", inputs[index:]))
                return
            result.put(("started", index))
            try:
                with cancellable(cancel_requested):
                    report = process_book(src)
                result.put(("finished", (src, report, None)))
            except ConversionCancelled:
                result.put(("cancelled", inputs[index:]))
                return
            except Exception as error:  # One failed book should not stop the batch.
                message = str(error)
                if getattr(error, "conversion_report", None):
                    message += "\nConversion report · " + error.conversion_report
                result.put(("finished", (src, None, message)))

    def conversion_summary(report):
        if "pdf_watermarks" in report:
            return (
                f"{report['pdf_watermarks']} text overlays removed from "
                f"{len(report['watermark_pages'])} pages"
                f"\nOutput size · {display_size(report['output_bytes'])}"
                + ("\n" + "\n".join(report["warnings"]) if report["warnings"] else "")
            )

        if "watermark_blocks" in report:
            summary = (
                f"{report['watermark_blocks']} watermark divs removed from "
                f"{report['watermark_documents']} documents"
                f"\nOutput size · {display_size(report['output_bytes'])}"
            )
            return summary + ("\n" + "\n".join(report["warnings"]) if report["warnings"] else "")
        if "original_bytes" in report:
            before, after = report["original_bytes"], report["output_bytes"]
            saved = before - after
            if "jpeg_images" in report:
                if saved > 0:
                    verb = "Would save" if report.get("skipped") else "Saved"
                    change = f"{verb} {display_size(saved)} ({saved / before:.1%})"
                elif saved < 0:
                    verb = "Would grow by" if report.get("skipped") else "Increased by"
                    change = f"{verb} {display_size(-saved)} ({-saved / before:.1%})"
                else:
                    change = "No size change"
                detail = (f"{report['jpeg_images']} existing JPEG images recompressed at high quality" if report.get("high_quality") else f"{report['jpeg_images']} PNG or SVG images converted to JPEG")
                if "ink_images" in report:
                    detail = f"{report['ink_images']} drawings compressed with Adaptive Ink"
                if "grayscale_images" in report:
                    detail = f"{report['grayscale_images']} images processed in grayscale mode"
            else:
                change = f"Saved {display_size(saved)} ({saved / before:.1%})"
                detail = f"{report['optimized_images']} images optimized without losing detail"
            summary = f"{display_size(before)} → {display_size(after)}\n{change} · {detail}"
            warnings = report.get("warnings", [])
            return summary + ("\n\n" + "\n".join(warnings) if warnings else "")
        summary = "Book converted through a clean EPUB; content and illustrations retained." if report.get("document_pipeline") else "MOBI converted; text, images and available contents retained." if report.get("mobi_input") else "Body text justified and embedded fonts removed."
        if "book_language" in report:
            summary = (
                f"Book language · {report['book_language']}\n"
                f"{report['sections']} sections · {len(report['ocr_pages'])} pages read by OCR\n"
                f"{report['images']} images retained · {report['removed_folios']} page-number lines removed\n"
                f"{len(report['folio_cleaned_image_pages'])} PDF pages with image cleanup"
            )
            skipped = len(report["skipped_scan_pages"])
            image_only = len(report["retained_image_only_pages"])
            if report.get("blank_scan_pages_skipped"):
                summary += f"\n{len(report['blank_scan_pages_skipped'])} confidently blank scans skipped"
            if report.get("ocr_start_page", 1) > 1:
                summary += f"\nOCR starts at PDF page {report['ocr_start_page']}"
            summary += (
                f"\n{skipped} redundant page scans skipped · "
                f"{image_only} image-only pages retained"
            )
        if cleanup := report.get("pdf_cleanup"):
            if cleanup["removed_pages"]:
                summary += f"\nVerified watermark removal on {len(cleanup['removed_pages'])} PDF pages"
        if details := report.get("ocr_details"):
            if details.get("paper_whitened_pages"):
                summary += f"\nPaper whitened for OCR on {len(details['paper_whitened_pages'])} pages"
            summary += (f"\nPaddleOCR · {len(details.get('paddle_pages', []))} pages"
                        f" · Medium retried {details.get('retried', 0)} regions"
                        f" · Windows · {len(details.get('windows_pages', []))} pages")
        summary += f"\nOutput size · {display_size(report['output_bytes'])}"
        if report.get("status") == "needs review":
            summary += "\nNeeds review before copying to Kindle"
        if report.get("cleanup"):
            cleanup = report["cleanup"]
            summary += f"\nCleanup · {cleanup.get('paragraphs_joined', 0)} paragraph fragments joined; {cleanup.get('promotional_blocks_removed', 0)} promotional elements removed"
            summary += f"\n{cleanup.get('promotional_links_removed', 0)} promotional links removed; {cleanup.get('fonts_removed', 0)} embedded fonts removed"
        if "jpeg_compatibility_images" in report:
            summary += f"\nJPEG compatibility · {report['jpeg_compatibility_images']} images converted"
        optimized = report.get("validation", {}).get("image_optimization")
        if optimized and optimized["bytes_saved"]:
            summary += f"\nKFX images · Saved {display_size(optimized['bytes_saved'])}"
            if "ink_images" in optimized:
                summary += f" · Adaptive Ink processed {optimized['ink_images']} drawings"
        recovered = report.get("validation", {}).get("contents_entries_recovered", 0)
        if recovered:
            summary += f"\nContents entries recovered · {recovered}"
        navigation = report.get("validation", {}).get("navigation", {})
        if navigation.get("opening_label") and not navigation.get("issues"):
            summary += f"\nKindle opening · {navigation['opening_label']}"
        if navigation.get("contents_links_retargeted"):
            summary += f"\nContents links repaired · {navigation['contents_links_retargeted']}"
        cover = report.get("validation", {}).get("cover", {})
        epub_cover = next((repair for repair in report.get("repairs", []) if repair.get("kind") == "epub_cover"), {})
        if epub_cover and cover.get("action") in {"kept", "optimized"} and epub_cover.get("action") == "generated":
            summary += "\nEPUB cover · Generated from the title and author"
        cover_label = "EPUB cover" if Path(report.get("output", "")).suffix.lower() == ".epub" else "Kindle cover"
        if cover.get("action") in {"generated", "optimized"}:
            summary += f"\n{cover_label} · {cover['action'].capitalize()} · {cover['width']} × {cover['height']} · {display_size(cover['bytes'])}"
        elif cover.get("action") == "metadata repaired":
            summary += f"\n{cover_label} · Artwork reference repaired"
        elif cover.get("pages_repaired"):
            summary += f"\n{cover_label} pages repaired · {cover['pages_repaired']}"
        if report.get("validation", {}).get("thumbnail", {}).get("status") == "embedded":
            summary += "\nAZW3 cover thumbnail · Embedded and verified"
        if report.get("assets_folder"):
            summary += "\nIllustrations folder · " + report["assets_folder"]
        if report.get("kindle_skipped"):
            summary += "\n\nKindle · Not copied: " + report["kindle_skipped"]
        elif report.get("kindle_verified"):
            action = "Replaced and verified" if report.get("kindle_replaced") else "Already present and verified" if report.get("kindle_already_present") else "Copied and verified"
            summary += "\n\nKindle · " + action + "\n" + report["kindle_copy"]
            if report.get("kindle_backup"):
                summary += "\nOriginal backup · " + report["kindle_backup"]
            if report.get("kindle_thumbnail"):
                summary += "\nLibrary cover · " + report["kindle_thumbnail"].capitalize()
            if report.get("kindle_thumbnail_warning"):
                summary += "\nLibrary cover · " + report["kindle_thumbnail_warning"]
        elif report.get("kindle_error"):
            summary += "\n\nKindle · Copy failed; local book saved: " + report["kindle_error"]
        warnings = report.get("warnings", [])
        if warnings:
            preview = "\n".join(warnings[:3])
            if len(warnings) > 3:
                preview += f"\n{len(warnings) - 3} additional notices."
            summary += "\n\nReview the converted book against the source.\n" + preview[:650]
        if report.get("report_path"):
            summary += "\n\nConversion report · " + report["report_path"]
        return summary

    def show_batch_results(outcomes, title):
        window = tk.Toplevel(root)
        window.title(title)
        window.transient(root)
        window.columnconfigure(0, weight=1)
        window.rowconfigure(1, weight=1)
        ttk.Label(window, text=status.get(), padding=8).grid(
            row=0, column=0, sticky="w"
        )
        details = ScrolledText(
            window, width=72, height=18, wrap="word", font="TkTextFont"
        )
        details.grid(row=1, column=0, sticky="nsew", padx=8)
        for src, report, error in outcomes:
            if isinstance(error, ConversionCancelled):
                details.insert("end", f"{src}\nCancelled\n\n")
            elif report is None and error is None:
                details.insert("end", f"{src}\nNot run · Batch stopped\n\n")
            elif report is None:
                details.insert("end", f"{src}\nFailed · {error}\n\n")
            else:
                result_line = (
                    f"Skipped · {report['skipped']}" if report.get("skipped")
                    else f"Saved to {report['output']}"
                )
                details.insert(
                    "end",
                    f"{src}\n{result_line}\n{conversion_summary(report)}\n\n",
                )
        details.configure(state="disabled")
        buttons = ttk.Frame(window, padding=8)
        buttons.grid(row=2, column=0)
        previews = [Path(report["output"]) for _, report, _ in outcomes
                    if report and not report.get("skipped") and report.get("output")
                    and Path(report["output"]).suffix.lower() in READER_FORMATS]
        if previews:
            ttk.Button(buttons, text="Preview in browser…", command=lambda: preview_output(previews, window)).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="Close", command=window.destroy).pack(side="left")

    def open_reader(path=None, parent=None):
        try:
            reader.open(path)
        except (OSError, ValueError) as error:
            messagebox.showerror("Browser reader", str(error), parent=parent or root)

    def preview_output(previews, parent):
        if len(previews) == 1:
            open_reader(previews[0], parent)
        else:
            path = filedialog.askopenfilename(
                parent=parent, title="Choose a saved book to preview", initialdir=previews[0].parent,
                initialfile=previews[0].name, filetypes=[("Ebooks", "*.epub *.azw3 *.kfx")],
            )
            if path:
                open_reader(path, parent)

    def check_result(inputs, activity):
        nonlocal busy
        while len(outcomes) < len(inputs):
            try:
                event, value = result.get_nowait()
            except queue.Empty:
                root.after(100, check_result, inputs, activity)
                return
            if event == "started":
                row = str(value)
                queue_view.set(row, "state", activity)
                queue_view.see(row)
                if not stop_requested.is_set():
                    status.set(f"{activity} {value + 1} of {len(inputs)} · {inputs[value].name}")
            elif event in ("cancelled", "stopped"):
                if event == "cancelled":
                    queue_view.set(str(len(outcomes)), "state", "Cancelled")
                    outcomes.append((value[0], None, ConversionCancelled()))
                    value = value[1:]
                for src in value:
                    queue_view.set(str(len(outcomes)), "state", "Not run")
                    outcomes.append((src, None, None))
            else:
                report = value[1]
                state = "Failed" if report is None else "Skipped" if report.get("skipped") else "Done"
                queue_view.set(
                    str(len(outcomes)),
                    "state",
                    state,
                )
                outcomes.append(value)
                progress.configure(value=len(outcomes))
        busy = False
        cancel_button.grid_remove()
        convert_button.grid()
        stop_button.grid_remove()
        status_area.grid_configure(columnspan=2)
        menu_bar.entryconfigure("Convert", state="normal")
        menu_bar.entryconfigure("Settings", state="normal")
        menu_bar.entryconfigure("Tools", state="normal")
        tools_menu.entryconfigure(COMPRESS_MENU_LABEL, state="normal")
        tools_menu.entryconfigure(JPEG_MENU_LABEL, state="normal")
        tools_menu.entryconfigure(QUALITY_MENU_LABEL, state="normal")
        choose_button.state(["!disabled"])
        clear_button.state(["!disabled" if sources else "disabled"])
        pinyin_option.state(["!disabled"])
        kindle_option.state(["!disabled"])
        kindle_replace_option.state(["!disabled"])
        reader_option.state(["!disabled"])
        for control in (join_option, ocr_start_entry, advanced_pdf_button):
            control.state(["!disabled"])
        convert_button.state(["!disabled" if sources else "disabled"])
        update_options()
        job = "Compression" if activity == "Compressing" else "Conversion"
        if len(outcomes) > 1:
            cancelled = sum(isinstance(error, ConversionCancelled) for _, _, error in outcomes)
            failed = sum(report is None and error is not None for _, report, error in outcomes) - cancelled
            stopped = sum(report is None and error is None for _, report, error in outcomes)
            skipped = sum(bool(report and report.get("skipped")) for _, report, _ in outcomes)
            saved = len(outcomes) - failed - skipped - stopped - cancelled
            summary = f"Saved {saved} of {len(outcomes)} books"
            if skipped:
                summary += f" · {skipped} skipped"
            if cancelled:
                summary += f" · {cancelled} cancelled"
            if stopped:
                summary += f" · {stopped} not run"
            status.set(f"{summary} · {failed} failed")
            show_batch_results(outcomes, f"{job} results")
            return
        _, report, error = outcomes[0]
        if isinstance(error, ConversionCancelled) or (report is None and error is None):
            status.set(f"{job} cancelled. No output saved.")
            return
        if report is None:
            status.set(f"{job} failed.")
            messagebox.showerror(f"{job} failed", error, parent=root)
            return
        if report.get("skipped"):
            status.set("No copy saved.")
            messagebox.showinfo(
                "Book skipped", report["skipped"] + "\n\n" + conversion_summary(report), parent=root
            )
            return
        status.set(f"Saved {Path(report['output']).name}")
        if Path(report["output"]).suffix.lower() in READER_FORMATS:
            show_batch_results(outcomes, f"{Path(report['output']).suffix[1:].upper()} saved")
            return
        messagebox.showinfo(
            f"{Path(report['output']).suffix[1:].upper()} saved",
            report["output"] + "\n\n" + conversion_summary(report),
            parent=root,
        )

    def start_job(inputs, process_book, activity, status_text):
        nonlocal busy
        settings_window.withdraw()
        busy = True
        menu_bar.entryconfigure("Convert", state="disabled")
        menu_bar.entryconfigure("Settings", state="disabled")
        menu_bar.entryconfigure("Tools", state="disabled")
        tools_menu.entryconfigure(COMPRESS_MENU_LABEL, state="disabled")
        tools_menu.entryconfigure(JPEG_MENU_LABEL, state="disabled")
        tools_menu.entryconfigure(QUALITY_MENU_LABEL, state="disabled")
        for control in (choose_button, clear_button, format_menu, language_menu, scan_option, pinyin_option, watermark_option, reader_option, join_option, image_menu, kindle_option, kindle_replace_option, start_page_entry, end_page_entry, ocr_start_entry, advanced_pdf_button, convert_button):
            control.state(["disabled"])
        status.set(status_text)
        outcomes.clear()
        stop_requested.clear()
        cancel_requested.clear()
        if activity == "Converting":
            convert_button.grid_remove()
            cancel_button.state(["!disabled"])
            cancel_button.grid()
        reset_queue(inputs)
        if len(inputs) > 1:
            status_area.grid_configure(columnspan=1)
            stop_button.state(["!disabled"])
            stop_button.grid()
        threading.Thread(target=run_batch, args=(inputs, process_book)).start()
        root.after(150, check_result, inputs, activity)

    def choose_kindle():
        from sota_folio.kindle.transfer import discover_kindles
        waiting = tk.Toplevel(root)
        waiting.title("Checking Kindle USB")
        waiting.transient(root)
        ttk.Label(waiting, text="Looking for a connected Kindle…", padding=20).pack()
        pending = queue.SimpleQueue()
        def find_devices():
            try:
                pending.put((discover_kindles(), None))
            except Exception as error:
                pending.put(([], str(error)))
        found = []
        def poll_devices():
            if not waiting.winfo_exists():
                return
            try:
                found.append(pending.get_nowait())
            except queue.Empty:
                root.after(100, poll_devices)
                return
            waiting.destroy()
        threading.Thread(target=find_devices, daemon=True).start()
        waiting.grab_set()
        root.after(100, poll_devices)
        root.wait_window(waiting)
        if not found:
            return None
        devices, error = found[0]
        if error:
            messagebox.showerror("Kindle USB connection", error, parent=root)
            return None
        if not devices:
            return None
        if len(devices) == 1:
            return devices[0]
        window = tk.Toplevel(root)
        window.title("Choose Kindle")
        window.transient(root)
        choice = tk.StringVar(value="0")
        selected = []
        form = ttk.Frame(window, padding=16)
        form.pack(fill="both", expand=True)
        ttk.Label(form, text="Save locally, then copy the finished book to this Kindle:").pack(anchor="w")
        for index, device in enumerate(devices):
            ttk.Radiobutton(form, text=device['name'], variable=choice, value=str(index)).pack(anchor="w", pady=4)
        ttk.Label(form, text="KFX / AZW3 → documents. EPUB → EPUB Books (requires KOReader).\nMatching files are reused. Differing files are backed up and replaced\nwhen the backup-and-replace option is enabled.").pack(anchor="w", pady=8)
        def accept():
            selected.append(devices[int(choice.get())])
            window.destroy()
        ttk.Button(form, text="Use this Kindle", command=accept).pack(side="left")
        ttk.Button(form, text="Cancel", command=window.destroy).pack(side="right")
        window.grab_set()
        root.wait_window(window)
        return selected[0] if selected else None

    def cleanup_options():
        window = tk.Toplevel(root)
        window.title("Book cleanup options")
        window.transient(root)
        form = ttk.Frame(window, padding=16)
        form.pack(fill="both", expand=True)
        ttk.Checkbutton(form, text="Use reader formatting: justify, indent, paragraph spacing; no forced fonts or leading", variable=reader_formatting).pack(anchor="w", pady=4)
        ttk.Checkbutton(form, text="Join clear broken words and paragraph fragments", variable=join_broken_paragraphs).pack(anchor="w", pady=4)
        ttk.Checkbutton(form, text="Remove high-confidence advertisement and watermark blocks and links", variable=remove_watermark).pack(anchor="w", pady=4)
        ttk.Label(form, text="Headings, lists, equations, tables and illustrations are protected.\nAmbiguous images are kept. Originals are never changed.\nHTML needs local images; Markdown exports include an illustrations folder.").pack(anchor="w", pady=12)
        ttk.Button(form, text="Done", command=window.destroy).pack(anchor="e")
        window.grab_set()
        root.wait_window(window)

    def pdf_ocr_options():
        window = tk.Toplevel(root)
        window.title("PDF OCR options")
        window.transient(root)
        form = ttk.Frame(window, padding=16)
        form.pack(fill="both", expand=True)
        ttk.Label(form, text="Start OCR at physical PDF page (blank = first selected page)").grid(row=0, column=0, sticky="w")
        ttk.Entry(form, textvariable=pdf_ocr_start, width=8).grid(row=1, column=0, sticky="w", pady=6)
        ttk.Label(form, text="Earlier pages are kept as images, except confidently blank scans.").grid(row=2, column=0, sticky="w")
        ttk.Checkbutton(form, text="Whiten uneven paper for OCR only (preserves original illustrations)", variable=pdf_clean_background).grid(row=3, column=0, sticky="w", pady=(12, 0))
        ttk.Checkbutton(form, text="Re-recognize scanned pages with an existing OCR layer", variable=pdf_force_ocr).grid(row=4, column=0, sticky="w", pady=4)
        ttk.Checkbutton(form, text="Skip confidently blank scanned pages", variable=pdf_skip_blank).grid(row=5, column=0, sticky="w", pady=4)
        ttk.Label(form, text="Usable existing text is normally preserved. Retained images are unchanged.").grid(row=6, column=0, sticky="w", pady=8)
        engines = ttk.LabelFrame(form, text="OCR engine", padding=8)
        engines.grid(row=7, column=0, sticky="ew")
        for value, label in (
            ("auto", "Auto · Windows OCR for text PDFs, PaddleOCR for scans"),
            ("windows", "Windows OCR only"),
            ("paddle", "PaddleOCR v6 Small with Medium retries"),
        ):
            ttk.Radiobutton(engines, text=label, variable=pdf_engine, value=value).pack(anchor="w", pady=2)
        ttk.Label(form, text="Auto chooses separately for each PDF. PaddleOCR retries uncertain lines\nwith Medium and uses Windows OCR if needed.").grid(row=8, column=0, sticky="w", pady=6)
        ttk.Checkbutton(form, text="Remove high-confidence ads and watermarks (also applies before OCR)", variable=remove_watermark).grid(row=9, column=0, sticky="w")
        ttk.Button(form, text="Preview and save a cleaned PDF…", command=preview_pdf_cleanup).grid(row=10, column=0, sticky="w", pady=6)
        ttk.Button(form, text="Done", command=window.destroy).grid(row=10, column=0, sticky="e")
        window.grab_set()
        root.wait_window(window)

    def choose_kindle_backup_folder():
        folder = filedialog.askdirectory(parent=root, title="Computer folder for original Kindle book backups", initialdir=kindle_backup_folder.get() if Path(kindle_backup_folder.get()).is_dir() else str(Path.home() / "Downloads"))
        if folder:
            kindle_backup_folder.set(folder)

    def start_kindle_conversion():
        if busy:
            return
        if not sources:
            choose_books()
        if sources:
            # Copy to the Kindle for this run only; a later "Convert and save"
            # does not inherit the copy step or a device replacement.
            output_format.set(DEFAULT_KINDLE_FORMAT)
            update_options()
            start_conversion(copy_to_device=True)

    def review_equations():
        if busy:
            return
        if len(sources) != 1 or sources[0].suffix.lower() != ".epub":
            messagebox.showinfo("Review equation images", "Choose one source EPUB first.", parent=root)
            return
        from sota_folio.convert.kfx.equations import review_images
        try:
            review = review_images(root, sources[0])
        except Exception as error:
            messagebox.showerror("Could not review images", str(error), parent=root)
            return
        if review:
            output_format.set("KFX")
            update_options()
            start_conversion(copy_to_device=False, equation_review=review)

    def start_conversion(copy_to_device=None, equation_review=None):
        if copy_to_device is None:
            copy_to_device = copy_after_conversion.get()
        if not sources or busy:
            return
        range_config = {}
        ocr_start_value = pdf_ocr_start.get().strip()
        if any(source.suffix.lower() == ".pdf" for source in sources) and ocr_start_value and (not ocr_start_value.isdecimal() or int(ocr_start_value) < 1):
            messagebox.showerror("Invalid OCR start page", "Use a whole physical PDF page number, or leave it blank.", parent=root)
            return
        ocr_options = {"ocr_engine": pdf_engine.get(), "clean_ocr_background": pdf_clean_background.get(), "skip_blank_pages": pdf_skip_blank.get()}
        if ocr_start_value:
            ocr_options["ocr_start_page"] = int(ocr_start_value)
        if pdf_force_ocr.get():
            ocr_options["ocr"] = "force"
        if any(source.suffix.lower() == ".pdf" for source in sources):
            from sota_folio.pdf.converter import validate_pdf_page_range
            import pymupdf
            try:
                for source in sources:
                    if source.suffix.lower() == ".pdf":
                        with pymupdf.open(source) as document:
                            validate_pdf_page_range(len(document), start_page.get(), end_page.get())
                if start_page.get().strip():
                    range_config["start_page"] = int(start_page.get().strip())
                if end_page.get().strip():
                    range_config["end_page"] = int(end_page.get().strip())
            except (ValueError, RuntimeError, OSError) as error:
                messagebox.showerror("Invalid PDF page range", str(error), parent=root)
                return
        device = choose_kindle() if copy_to_device else None
        if copy_to_device and device is None:
            if not messagebox.askyesno("Save locally instead?", "No Kindle is available or selected. Connect it with a USB data cable and use USB Drive Mode.\n\nConvert and save on this computer only instead?", parent=root):
                return
        src = sources[0]
        book_format = output_format.get()
        suffix = ".md" if book_format == "Markdown" else "." + book_format.lower()
        romanize = use_pinyin.get()
        replace_on_kindle = replace_kindle.get()
        backup_folder = kindle_backup_folder.get()
        replace = False
        if len(sources) > 1:
            chosen = filedialog.askdirectory(
                parent=root,
                title=f"Choose a folder for the {book_format} files",
                initialdir=src.parent,
            )
        else:
            stem = pinyin_title(src.stem) if romanize else src.stem
            limit = folder_filename_limit(src.parent)
            if limit <= len(suffix):
                limit = 240  # The save dialog can move the output to a shorter folder.
            initialfile = book_filename(stem, suffix, limit=limit)
            chosen = filedialog.asksaveasfilename(
                parent=root,
                title=f"Save {book_format}",
                initialdir=src.parent,
                initialfile=initialfile,
                defaultextension=suffix,
                filetypes=[(f"{book_format} books", f"*{suffix}")],
                confirmoverwrite=False,
            )
            if chosen:
                requested = Path(chosen)
                if requested.suffix.lower() != suffix:
                    messagebox.showerror("Invalid filename", f"Use the {suffix} extension.", parent=root)
                    return
                try:
                    if romanize:
                        chosen = available_output(requested.parent, pinyin_title(requested.stem), suffix)
                    else:
                        chosen = requested.with_name(
                            book_filename(requested.stem, suffix, limit=folder_filename_limit(requested.parent))
                        )
                except ValueError as error:
                    messagebox.showerror("Invalid filename", str(error), parent=root)
                    return
                if chosen.resolve() == src.resolve():
                    messagebox.showerror("Invalid filename", "Choose a new file to keep the source book.", parent=root)
                    return
                if chosen.exists() and copy_to_device:
                    chosen = available_output(requested.parent, requested.stem, suffix)
                elif chosen.exists():
                    replace = messagebox.askyesno(
                        f"Replace {book_format}?", f"Replace {chosen.name}?", parent=root
                    )
                    if not replace:
                        return
        if not chosen:
            return
        batch = len(sources) > 1
        tag = LANGUAGES[language.get()]
        keep_scans = keep_full_page_scans.get()
        clean_watermark = remove_watermark.get()
        clean_reader = reader_formatting.get()
        jpeg_images = image_mode.get() == JPEG_COMPATIBILITY
        adaptive_ink = image_mode.get() == KFX_ADAPTIVE_INK
        grayscale_kfx = image_mode.get() == KFX_GRAYSCALE
        optimize_kfx_jpegs = image_mode.get() == KFX_JPEG_OPTIMIZATION
        join_fragments = join_broken_paragraphs.get()
        text_compression = "palmdoc" if copy_to_device else azw3_compression.get()

        if batch and device is not None:
            limit = 240
            if device["kind"] == "folder":
                folder = Path(device["path"])
                if suffix == ".epub":
                    folder = folder.parent / "EPUB Books"
                limit = folder_filename_limit(folder)
            try:
                device_names = iter(plan_kindle_names(
                    (pinyin_title(s.stem) if romanize else s.stem for s in sources), suffix, limit))
            except ValueError as error:
                messagebox.showerror("Kindle filenames", str(error), parent=root)
                return

        def convert_one(src):
            # Reserve a slot even if this input later fails conversion.
            planned = next(device_names) if batch and device is not None else None
            from sota_folio.pdf.converter import local_path

            dest = local_path(chosen)
            if batch:
                stem = pinyin_title(src.stem) if romanize else src.stem
                dest = available_output(dest, stem, suffix)
            source = local_path(src)
            config = {"azw3_text_compression": text_compression, "remove_watermark": clean_watermark, "reader_formatting": clean_reader, "join_broken_paragraphs": join_fragments, "jpeg_compatibility": jpeg_images, "kfx_high_quality_images": optimize_kfx_jpegs, "kfx_grayscale": grayscale_kfx, "keep_color_cover": True, "kfx_adaptive_ink": adaptive_ink}
            if equation_review:
                config["equation_review"] = equation_review
            if source.suffix.lower() == ".pdf":
                if tag:
                    config["ocr_language"] = tag
                config.update(keep_full_page_scans=keep_scans)
                config.update(range_config)
                config.update(ocr_options)
                if tag == "und":
                    config.update(ocr="off", keep_full_page_scans=True)
            from sota_folio.convert.pipeline import convert_book
            report = convert_book(source, dest, config, force=replace)
            if source.suffix.lower() == ".pdf":
                book_tag = report["ocr_language"]
                report["book_language"] = (
                    "Not specified (OCR off)" if book_tag == "und"
                    else next(name for name, code in LANGUAGES.items() if code == book_tag)
                )
            if device is not None and cancel_requested.is_set():
                report["kindle_skipped"] = "Cancelled after local save. No Kindle copy started."
                report.setdefault("warnings", []).append(report["kindle_skipped"])
                return report
            if device is not None:
                from sota_folio.kindle.transfer import copy_to_kindle
                try:
                    if book_format == "KFX" and report["validation"].get("status") == "needs review":
                        report["kindle_skipped"] = "KFX checks found issues. Review the warnings before copying. The local copy and conversion report are available."
                        report.setdefault("warnings", []).append("Kindle copy skipped: " + report["kindle_skipped"])
                        return report
                    if planned:
                        target_name, numbered = planned
                    else:
                        preferred = pinyin_title(requested.stem) if romanize else requested.stem
                        target_name, numbered = book_filename(preferred, suffix), False
                    report.update(copy_to_kindle(dest, device, name=target_name,
                                  replace_existing=replace_on_kindle and not numbered, backup_folder=backup_folder))
                    if report.get("kindle_skipped"):
                        report.setdefault("warnings", []).append("Kindle copy skipped: " + report["kindle_skipped"])
                    else:
                        report.setdefault("warnings", []).append("Kindle copy verified: " + report["kindle_copy"])
                except Exception as error:
                    report["kindle_error"] = str(error)
                    report.setdefault("warnings", []).append("Local book saved; Kindle copy failed: " + str(error))
            return report

        start_job(sources, convert_one, "Converting",
                  "Checking sources and converting locally. Scanned books may take several minutes.")

    def start_kfx_compression(high_quality=False, grayscale=False, adaptive_ink=False, inputs=None, keep_color_cover=False):
        if busy:
            return
        inputs = inputs or tuple(Path(p) for p in filedialog.askopenfilenames(
            parent=root, title="Choose KFX books to compress", filetypes=[("KFX books", "*.kfx")]
        ))
        if not inputs:
            return
        chosen = filedialog.askdirectory(parent=root, title="Separate folder for smaller KFX copies",
                                         initialdir=inputs[0].parent)
        if not chosen:
            return
        folder = Path(chosen)
        if any(folder.resolve() == book.parent.resolve() for book in inputs):
            messagebox.showerror("Choose a separate folder", "Choose a folder outside the source folders.", parent=root)
            return

        def compress_one(source):
            from sota_folio.convert.kfx.images import compress_kfx_images
            from sota_folio.pdf.converter import local_path

            return compress_kfx_images(local_path(source), local_path(folder / source.name),
                                       high_quality=high_quality, grayscale=grayscale, adaptive_ink=adaptive_ink, keep_color_cover=keep_color_cover)

        start_job(inputs, compress_one, "Compressing",
                  "Checking and optimizing KFX images. Only smaller copies are saved.")
    def start_high_quality_compression():
        if busy:
            return
        inputs = tuple(Path(p) for p in filedialog.askopenfilenames(parent=root, title="Choose AZW3 books for high-quality JPEG compression", filetypes=[("AZW3 books", "*.azw3")]))
        if not inputs:
            return
        folder = filedialog.askdirectory(parent=root, title="Separate folder for smaller copies only", initialdir=inputs[0].parent)
        if not folder:
            return
        if any(Path(folder).resolve() == p.parent.resolve() for p in inputs):
            messagebox.showerror("Choose a separate folder", "The source books must stay in a different folder.", parent=root)
            return
        def compress_one(src):
            from sota_folio.convert.azw3.high_quality import recompress_azw3_jpegs
            report = recompress_azw3_jpegs(src, Path(folder) / src.name)
            report["high_quality"] = True
            return report
        start_job(inputs, compress_one, "Compressing", "Compressing JPEGs conservatively. Text-heavy diagrams stay protected; only smaller copies are saved.")

    def launch_compression(inputs, folder, jpeg_compatibility=False, only_smaller=False):
        romanize = use_pinyin.get()

        def compress_one(src):
            from sota_folio.convert.azw3.images import compress_azw3_images
            from sota_folio.pdf.converter import local_path

            source = local_path(src)
            directory = local_path(folder)
            stem = pinyin_title(src.stem) if romanize and not only_smaller else src.stem
            if jpeg_compatibility:
                from sota_folio.convert.azw3.jpeg import jpeg_compatible_azw3

                dest = directory / src.name if only_smaller else available_output(
                    directory, stem, ".azw3", label="JPEG compatibility"
                )
                return jpeg_compatible_azw3(source, dest, only_smaller=only_smaller)
            label = "Yasuoban" if romanize else "compressed"
            dest = available_output(directory, stem, ".azw3", label=label)
            return compress_azw3_images(source, dest)

        status_text = (
            "Converting PNG and SVG images to JPEG locally."
            if jpeg_compatibility else "Compressing AZW3 images locally."
        )
        start_job(inputs, compress_one, "Compressing", status_text)

    def show_jpeg_options(inputs):
        from sota_folio.pdf.converter import local_path

        window = tk.Toplevel(root)
        window.title("JPEG compatibility")
        window.transient(root)
        window.resizable(False, False)
        root_padding = root.winfo_pixels("14p")
        form = ttk.Frame(window, padding=root_padding)
        form.grid(sticky="nsew")
        form.columnconfigure(0, weight=1)
        output_folder = tk.StringVar(master=window)
        explanation = tk.StringVar(master=window)
        problem = tk.StringVar(master=window)
        selected_text = "1 AZW3 book selected" if len(inputs) == 1 else f"{len(inputs)} AZW3 books selected"
        ttk.Label(form, text=selected_text).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        ttk.Label(form, text="Output folder").grid(row=1, column=0, sticky="w", pady=(12, 4))

        def browse():
            folder = filedialog.askdirectory(
                parent=window,
                title="Choose an output folder",
                initialdir=output_folder.get() or inputs[0].parent,
            )
            if folder:
                output_folder.set(folder)
                problem.set("")
                start_button.state(["!disabled"])

        ttk.Entry(form, textvariable=output_folder, state="readonly", width=50).grid(
            row=2, column=0, sticky="ew", padx=(0, 8)
        )
        browse_button = ttk.Button(form, text="Choose folder…", command=browse)
        browse_button.grid(row=2, column=1, sticky="ew")

        def explain():
            problem.set("")
            if save_smaller_only.get():
                explanation.set("Keeps exact source filenames. Pick a folder separate from the originals.")
            else:
                explanation.set("Saves a JPEG compatibility copy for each book, even if it gets larger.")

        ttk.Checkbutton(
            form, text="Save only smaller copies", variable=save_smaller_only, command=explain
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=(12, 3))
        ttk.Label(form, textvariable=explanation, wraplength="340p").grid(
            row=4, column=0, columnspan=2, sticky="w"
        )
        ttk.Label(form, textvariable=problem, wraplength="340p").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(5, 0)
        )

        def begin():
            only_smaller = save_smaller_only.get()
            try:
                folder = local_path(output_folder.get())
                if only_smaller and any(folder == source.resolve().parent for source in inputs):
                    raise ValueError("Choose a separate folder to keep the source files untouched.")
            except (OSError, ValueError) as error:
                problem.set(str(error))
                return
            window.destroy()
            launch_compression(inputs, folder, jpeg_compatibility=True, only_smaller=only_smaller)

        buttons = ttk.Frame(form)
        buttons.grid(row=6, column=0, columnspan=2, sticky="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="left", padx=(0, 8))
        start_button = ttk.Button(buttons, text="Start batch", command=begin, state="disabled")
        start_button.pack(side="left")
        explain()
        window.bind("<Escape>", lambda event: window.destroy())
        window.grab_set()
        browse_button.focus_set()

    def start_compression(jpeg_compatibility=False):
        selected = filedialog.askopenfilenames(
            parent=root, title="Choose AZW3 books", filetypes=[("AZW3 books", "*.azw3")]
        )
        if not selected:
            return
        inputs = tuple(Path(name) for name in selected)
        if jpeg_compatibility:
            show_jpeg_options(inputs)
            return
        folder = filedialog.askdirectory(
            parent=root, title="Save compressed copies to", initialdir=inputs[0].parent
        )
        if folder:
            launch_compression(inputs, folder)

    def start_watermark_cleanup(export_azw3=False):
        if busy:
            return
        selected = filedialog.askopenfilenames(
            parent=root, title="Choose EPUB books for watermark cleanup",
            filetypes=[("EPUB books", "*.epub")],
        )
        if not selected:
            return
        marker = simpledialog.askstring(
            "Remove EPUB watermark divs",
            "Watermark text to match (case-insensitive).\n"
            "Removes whole standalone divs containing only this text.\n"
            "Output books are saved as separate copies.",
            initialvalue="oceanofpdf.com", parent=root,
        )
        if marker is None or not marker.strip():
            return
        folder = filedialog.askdirectory(parent=root, title="Save cleaned copies to")
        if not folder:
            return
        romanize = use_pinyin.get()
        text_compression = azw3_compression.get()
        def clean_one(src):
            from sota_folio.convert.epub.watermarks import clean_epub_watermarks
            stem = pinyin_title(src.stem) if romanize else src.stem
            dest = available_output(
                Path(folder), stem, ".azw3" if export_azw3 else ".epub", label="cleaned"
            )
            return clean_epub_watermarks(src, dest, marker, text_compression=text_compression)
        start_job(tuple(Path(name) for name in selected), clean_one, "Cleaning", "Removing EPUB watermark divs.")

    def preview_pdf_cleanup():
        if busy:
            return
        import subprocess
        import sys
        # A separate process keeps Tk and PyMuPDF isolated from batch conversions.
        selected = [str(p) for p in sources if p.suffix.lower() == ".pdf"]
        try:
            subprocess.Popen([sys.executable, "-B", "-X", "utf8", "-m",
                              "sota_folio.pdf.cleaner.gui", *selected],
                             cwd=Path(__file__).resolve().parents[1],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as exc:
            messagebox.showerror("PDF cleaner", str(exc), parent=root)

    def start_pdf_watermark_cleanup():
        if busy:
            return
        selected = filedialog.askopenfilenames(
            parent=root, title="Choose PDFs to inspect for text watermarks",
            filetypes=[("PDF books", "*.pdf")],
        )
        if not selected:
            return
        window = tk.Toplevel(root)
        window.title("Find and remove PDF text watermarks")
        window.transient(root)
        form = ttk.Frame(window, padding=14)
        form.pack(fill="both", expand=True)
        ttk.Label(
            form, text="Repeated text can also be a heading. Choose a candidate or enter the exact text.\n"
            "Removes matching standalone text lines and saves separate cleaned PDFs.\n"
            "Marks embedded in scanned images need separate image editing.",
            wraplength=600,
        ).pack(anchor="w")
        analysis_status = tk.StringVar(value="Inspecting PDF text…")
        ttk.Label(form, textvariable=analysis_status).pack(anchor="w", pady=8)
        candidates = tk.Listbox(form, width=86, height=9, exportselection=False)
        candidates.pack(fill="both", expand=True)
        marker = tk.StringVar()
        ttk.Label(form, text="Text to remove").pack(anchor="w", pady=(10, 0))
        ttk.Entry(form, textvariable=marker, width=65).pack(fill="x")
        def select_candidate(event):
            choice = candidates.curselection()
            if choice:
                marker.set(found[choice[0]]["text"])
        candidates.bind("<<ListboxSelect>>", select_candidate)
        found = []
        analysis = queue.SimpleQueue()
        def inspect():
            from sota_folio.pdf.watermarks import find_pdf_watermarks
            items, errors = [], []
            for name in selected:
                try:
                    items.extend((Path(name).name, item) for item in find_pdf_watermarks(name))
                except Exception as error:
                    errors.append(f"{Path(name).name}: {error}")
            analysis.put((items, errors))
        def receive():
            if not window.winfo_exists():
                return
            try:
                items, errors = analysis.get_nowait()
            except queue.Empty:
                window.after(100, receive)
                return
            save_button.state(["!disabled"])
            for book, item in items:
                found.append(item)
                examples = ", ".join(map(str, item["pages"][:5]))
                candidates.insert("end", f"{item['text']} — {len(item['pages'])}/{item['page_count']} pages "
                                  f"(e.g. {examples}) — {book}")
            analysis_status.set(
                f"{len(found)} candidates found. Select text to remove."
                if found else "No repeated text candidates found. You can enter exact overlay text."
            )
            if errors:
                analysis_status.set("Inspection notices · " + " | ".join(errors))
        def begin():
            text = marker.get().strip()
            if not text:
                messagebox.showinfo("Choose watermark text", "Select a candidate or enter its text.", parent=window)
                return
            folder = filedialog.askdirectory(parent=window, title="Save cleaned PDF copies to")
            if not folder:
                return
            romanize = use_pinyin.get()
            def clean_one(src):
                from sota_folio.pdf.watermarks import clean_pdf_watermarks
                stem = pinyin_title(src.stem) if romanize else src.stem
                dest = available_output(Path(folder), stem, ".pdf", label="cleaned")
                return clean_pdf_watermarks(src, dest, text)
            window.destroy()
            start_job(tuple(Path(name) for name in selected), clean_one,
                      "Cleaning", "Removing selected PDF text overlays.")
        buttons = ttk.Frame(form)
        buttons.pack(anchor="e", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=window.destroy).pack(side="left", padx=8)
        save_button = ttk.Button(buttons, text="Save cleaned copies", command=begin, state="disabled")
        save_button.pack(side="left")
        window.grab_set()
        window.bind("<Escape>", lambda event: window.destroy())
        threading.Thread(target=inspect, daemon=True).start()
        window.after(100, receive)

    def close():
        if busy:
            messagebox.showinfo(
                "Books are processing", "Use Cancel conversion during conversion, or wait for processing to finish.", parent=root
            )
        else:
            reader.close()
            root.destroy()

    def cancel_conversion():
        cancel_requested.set()
        stop_requested.set()
        cancel_button.state(["disabled"])
        stop_button.state(["disabled"])
        status.set("Cancelling… Any Kindle copy already underway will finish safely.")

    def stop_batch():
        stop_requested.set()
        stop_button.state(["disabled"])
        status.set("Stopping after the current book finishes.")

    def show_conversion_guide():
        messagebox.showinfo(
            "Conversion guide",
            "Choose files, select KFX, AZW3, EPUB, HTML or Markdown, then Convert and save. KFX is the default for the built-in Kindle reader. PDF, EPUB, MOBI, DOCX, TXT, Markdown and local HTML are supported. The optional settings window groups Text and images, PDF pages and OCR, and Kindle and filenames. "
            "AZW3 uses your reader’s fonts and justifies body text. PalmDOC is the default. "
            "Choose Settings → AZW3 text compression for optional compact HUFF/CDIC. EPUB input must be "
            "reflowable and free of DRM.\n\n"
            "PDF conversion compresses images without losing detail. It replaces a scan "
            "with readable text when possible and crops detected artwork or unreadable "
            "areas. Turn on Keep full-page scans alongside text to keep the full scans.\n\n"
            "Tools → Open browser reader opens local EPUB, AZW3 and unencrypted KFX. Preview in browser is also available after saving a book. Use Contents, Pages or Search to inspect it.\n\n"
            "Tools → Compress KFX images saves only smaller copies of KFX created by this app. KFX defaults to grayscale artwork with a color cover. Choose Lossless for color charts. Adaptive Ink reduces eligible grayscale JPEG drawings to 8 or 16 shades, leaving color artwork and covers alone. Contents, text and image dimensions are preserved.\n\n"
            "Tools → Compress AZW3 images makes smaller copies of existing, DRM-free "
            "AZW3 books. The results show the space saved for each book.\n\n"
            "Tools → JPEG compatibility for AZW3 makes separate copies with PNG and SVG "
            "images converted to high-quality JPEG. With Save only smaller copies checked, "
            "it uses the source filenames in a separate folder and skips larger or unchanged books.\n\n"
            "Tools → High-quality JPEG compression for AZW3 also tries existing JPEGs, protects text-heavy diagrams, and saves only smaller copies under the original filenames. Originals stay intact.\n\n"
            "Check Copy to Kindle after conversion to keep a local book and send it over USB. KFX and AZW3 go to documents. EPUB goes to EPUB Books for KOReader. When backup-and-replace is checked, differing Kindle files are backed up on this computer and replaced under the same name; otherwise they are skipped. Matching files are reused. Transfer failure retains the local output and original backup. Open Kindle and filenames to change the backup location.\n\n"
            "EPUB and MOBI conversions remove matching standalone watermark divs by default. "
            "Tools also offers EPUB cleanup with custom watermark text.\n\n"
            "Tools → Watermark tools → PDF watermark and background cleaner previews repeated text, images and paper whitening. Save a separate PDF and convert it to use your manual choices. "
            "Find and remove PDF text watermarks lists repeated overlay text. "
            "Choose the exact text, then save separate cleaned PDFs. Scanned-image marks "
            "require image editing.\n\n"
            "New filenames use Roman-letter pinyin by default, with a 240-character limit "
            "including the extension and numbering. Smaller-only copies keep their exact source names.\n\n"
            "Optional AI integrity review is in Tools. Users enter their own API key in a masked field. It sends EPUB text and selected PDF images only after permission, saves a separate report, and applies only approved text edits to new EPUB copies. Uncertain and layout issues require human review.\n\n"
            "Auto keeps usable text and chooses Windows OCR for text PDFs or PaddleOCR for scans. You can select either engine in Advanced OCR settings. Choose the book’s language "
            "if Auto picks the wrong one, or choose Keep scans without OCR. "
            "If a file stays locked, close the book in other apps or choose a new output name.",
            parent=root,
        )

    def start_ai_integrity_review():
        nonlocal busy
        if busy:
            return
        from sota_folio.review.ui import open_review
        epub_hint = next((p for p in sources if p.suffix.lower()==".epub"), None)
        pdf_hint = next((p for p in sources if p.suffix.lower()==".pdf"), None)
        if epub_hint is None:
            for source, report, error in outcomes:
                if report and str(report.get("output", "")).lower().endswith(".epub") and (pdf_hint is None or source==pdf_hint):
                    epub_hint = report["output"]
                    break
        settings_window.withdraw()
        busy = True
        try:
            open_review(root, epub_hint, pdf_hint)
        finally:
            busy = False

    def show_settings(index):
        options.select(index)
        settings_window.update_idletasks()
        x = root.winfo_rootx() + max(10, (root.winfo_width() - settings_window.winfo_reqwidth()) // 2)
        y = root.winfo_rooty() + 90
        settings_window.geometry(f"{x:+d}{y:+d}")
        settings_window.deiconify()
        settings_window.lift()

    def choose_jpeg_epub():
        choose_books("EPUB", "EPUB")
        if sources:
            image_mode.set(JPEG_COMPATIBILITY)
            show_settings(0)
            update_options()
            status.set("JPEG compatibility selected. Convert and save a separate EPUB copy.")

    menu_bar = tk.Menu(root)
    conversion_menu = tk.Menu(menu_bar, tearoff=False)
    conversion_menu.add_command(label="Choose books or documents…", command=choose_books)
    conversion_menu.add_command(label="Convert and save…", command=start_conversion)
    conversion_menu.add_command(label="Convert and copy to Kindle…", command=start_kindle_conversion)
    shortcuts = tk.Menu(conversion_menu, tearoff=False)
    for label, source_type, target in [
        ("PDF to KFX…", "PDF", "KFX"), ("PDF to EPUB…", "PDF", "EPUB"), ("PDF to AZW3…", "PDF", "AZW3"),
        ("EPUB to AZW3…", "EPUB", "AZW3"), ("EPUB to KFX…", "EPUB", "KFX"), ("MOBI to EPUB…", "MOBI", "EPUB"),
        ("MOBI / AZW3 to KFX…", "MOBI", "KFX"), ("MOBI to AZW3…", "MOBI", "AZW3"), ("Documents to EPUB…", None, "EPUB"),
        ("Clean an EPUB…", "EPUB", "EPUB"), ("EPUB to HTML…", "EPUB", "HTML"),
        ("EPUB to Markdown…", "EPUB", "Markdown")]:
        shortcuts.add_command(label=label, command=lambda st=source_type, tf=target: choose_books(st, tf))
    conversion_menu.add_separator()
    conversion_menu.add_cascade(label="Conversion shortcuts", menu=shortcuts)
    menu_bar.add_cascade(label="Convert", menu=conversion_menu)
    settings_menu = tk.Menu(menu_bar, tearoff=False)
    settings_menu.add_command(label="Text cleanup and images", command=lambda: show_settings(0))
    settings_menu.add_command(label="PDF pages and OCR", command=lambda: show_settings(1))
    settings_menu.add_command(label="Kindle and filenames", command=lambda: show_settings(2))
    settings_menu.add_command(label="Choose Kindle backup folder…", command=choose_kindle_backup_folder)
    compression_menu = tk.Menu(settings_menu, tearoff=False)
    compression_menu.add_radiobutton(label="PalmDOC · Kindle compatible (default)", variable=azw3_compression, value="palmdoc")
    compression_menu.add_radiobutton(label="HUFF/CDIC · optional compact mode", variable=azw3_compression, value="compact")
    settings_menu.add_cascade(label="AZW3 text compression", menu=compression_menu)
    menu_bar.add_cascade(label="Settings", menu=settings_menu)
    tools_menu = tk.Menu(menu_bar, tearoff=False)
    tools_menu.add_command(label="Open browser reader…", command=open_reader)
    tools_menu.add_command(label="Review equation images (EPUB to KFX)…", command=review_equations)
    tools_menu.add_separator()
    kfx_tools = tk.Menu(tools_menu, tearoff=False)
    def add_kfx_modes(menu, inputs=None):
        for label, mode in (("Grayscale artwork, keep color cover (default)…", {"grayscale": True, "keep_color_cover": True}),
                            ("Lossless compression…", {}), ("High-quality JPEG compression…", {"high_quality": True}),
                            ("Grayscale all images and covers…", {"grayscale": True}),
                            ("Adaptive Ink for line drawings…", {"adaptive_ink": True})):
            menu.add_command(label=label, command=lambda options=mode: start_kfx_compression(inputs=inputs, **options))

    drop_menu = tk.Menu(root, tearoff=False)
    add_kfx_modes(kfx_tools)
    tools_menu.add_cascade(label="Compress KFX images", menu=kfx_tools)
    tools_menu.add_command(label=COMPRESS_MENU_LABEL, command=start_compression)
    tools_menu.add_command(label=JPEG_MENU_LABEL, command=lambda: start_compression(jpeg_compatibility=True))
    tools_menu.add_command(label=QUALITY_MENU_LABEL, command=start_high_quality_compression)
    tools_menu.add_separator()
    tools_menu.add_command(label="AI integrity review (optional)…", command=start_ai_integrity_review)
    tools_menu.add_command(label="JPEG compatibility for EPUB…", command=choose_jpeg_epub)
    watermarks = tk.Menu(tools_menu, tearoff=False)
    watermarks.add_command(label="Clean EPUB watermark…", command=start_watermark_cleanup)
    watermarks.add_command(label="Clean EPUB watermark and export AZW3…", command=lambda: start_watermark_cleanup(export_azw3=True))
    watermarks.add_command(label="PDF watermark and background cleaner…", command=preview_pdf_cleanup)
    watermarks.add_command(label="Find and remove PDF text watermarks…", command=start_pdf_watermark_cleanup)
    tools_menu.add_cascade(label="Watermark tools", menu=watermarks)
    menu_bar.add_cascade(label="Tools", menu=tools_menu)
    help_menu = tk.Menu(menu_bar, tearoff=False)
    help_menu.add_command(label="Conversion guide", command=show_conversion_guide)
    menu_bar.add_cascade(label="Help", menu=help_menu)
    root.configure(menu=menu_bar)

    heading_frame = ttk.Frame(panel)
    heading_frame.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 12))
    if logo is not None:
        logo_label = ttk.Label(heading_frame)
        logo_label.pack(side="left")
        ttk.Label(heading_frame, text="Convert, clean up and prepare books for your reader.",
                  wraplength="325p").pack(side="left")
    else:
        ttk.Label(heading_frame, text=APP_NAME, font=("Segoe UI", 18, "bold")).pack(anchor="w")
        ttk.Label(heading_frame, text="Convert, clean up and prepare books for your reader.").pack(anchor="w", pady=(3, 0))
    input_frame = ttk.LabelFrame(panel, text="1. Drop books or choose files", padding=12)
    input_frame.grid(row=1, column=0, columnspan=2, sticky="ew")
    input_frame.columnconfigure(0, weight=1)
    ttk.Entry(input_frame, textvariable=selection, state="readonly", width=1).grid(row=0, column=0, sticky="ew", padx=(0, 10))
    choose_button = ttk.Button(input_frame, text="Choose files…", command=choose_books)
    choose_button.grid(row=0, column=1)
    clear_button = ttk.Button(input_frame, text="Clear", command=lambda: select_books(()), state="disabled")
    clear_button.grid(row=0, column=2, padx=(8, 0))
    input_hint = ttk.Label(input_frame, text="PDF · EPUB · MOBI / KF8 · DOCX · TXT · Markdown · HTML   |   Drop KFX separately to compress", wraplength="470p")
    input_hint.grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
    output_frame = ttk.LabelFrame(panel, text="2. Choose output", padding=12)
    output_frame.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 12))
    output_frame.columnconfigure(1, weight=1)
    format_menu = ttk.Combobox(output_frame, textvariable=output_format, values=("KFX", "AZW3", "EPUB", "HTML", "Markdown"), state="readonly", width=13)
    format_menu.grid(row=0, column=0, sticky="w", padx=(0, 12))
    format_menu.bind("<<ComboboxSelected>>", lambda event: update_options())
    ttk.Label(output_frame, textvariable=output_hint, wraplength="260p").grid(row=0, column=1, sticky="w")
    convert_button = ttk.Button(output_frame, text="Convert and save…", command=start_conversion, state="disabled")
    convert_button.grid(row=0, column=2, padx=(12, 0))
    cancel_button = ttk.Button(output_frame, text="Cancel conversion", style="Cancel.TButton", command=cancel_conversion)
    cancel_button.grid(row=0, column=2, padx=(12, 0))
    cancel_button.grid_remove()
    ttk.Label(output_frame, text="Choose the save location next. Source files stay untouched.").grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))

    settings_frame = ttk.LabelFrame(panel, text="3. Optional settings", padding=12)
    settings_frame.grid(row=3, column=0, columnspan=2, sticky="ew")
    for column in range(3):settings_frame.columnconfigure(column, weight=1)
    for column, label in enumerate(("Text and images…", "PDF pages and OCR…", "Kindle and filenames…")):
        ttk.Button(settings_frame, text=label, command=lambda index=column: show_settings(index)).grid(row=0, column=column, sticky="ew", padx=(0 if column==0 else 6, 0))
    ttk.Label(settings_frame, textvariable=settings_summary, wraplength="450p").grid(row=1, column=0, columnspan=3, sticky="w", pady=(8, 0))
    ttk.Button(settings_frame, text="AI integrity review…  ·  optional EPUB / source PDF check", command=start_ai_integrity_review).grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))
    settings_window = tk.Toplevel(root)
    settings_window.title("Conversion settings")
    settings_window.transient(root)
    settings_window.withdraw()
    settings_window.protocol("WM_DELETE_WINDOW", settings_window.withdraw)
    settings_window.resizable(True, False)
    settings_content = ttk.Frame(settings_window, padding=12)
    settings_content.pack(fill="both", expand=True)
    options = ttk.Notebook(settings_content)
    options.pack(fill="both", expand=True)
    ttk.Button(settings_content, text="Done", command=settings_window.withdraw).pack(anchor="e", pady=(10, 0))
    text_tab = ttk.Frame(options, padding=12)
    pdf_tab = ttk.Frame(options, padding=12)
    kindle_tab = ttk.Frame(options, padding=12)
    options.add(text_tab, text="Text and images")
    options.add(pdf_tab, text="PDF pages and OCR")
    options.add(kindle_tab, text="Kindle and filenames")
    reader_option = ttk.Checkbutton(text_tab, text="Reader formatting: justify, indent and space paragraphs", variable=reader_formatting, command=update_options)
    reader_option.grid(row=0, column=0, sticky="w")
    join_option = ttk.Checkbutton(text_tab, text="Repair clear broken words and paragraph fragments", variable=join_broken_paragraphs)
    join_option.grid(row=1, column=0, sticky="w", pady=(5, 0))
    watermark_option = ttk.Checkbutton(text_tab, text="Remove clearly identified ads and watermark blocks", variable=remove_watermark)
    watermark_option.grid(row=2, column=0, sticky="w", pady=(5, 8))
    images_row = ttk.Frame(text_tab)
    images_row.grid(row=3, column=0, sticky="w")
    ttk.Label(images_row, text="Images").pack(side="left", padx=(0, 12))
    image_menu = ttk.Combobox(images_row, textvariable=image_mode, values=(LOSSLESS_IMAGES, JPEG_COMPATIBILITY, KFX_JPEG_OPTIMIZATION, KFX_GRAYSCALE, KFX_ADAPTIVE_INK), state="readonly", width=32)
    image_menu.pack(side="left")
    image_menu.bind("<<ComboboxSelected>>", lambda event: update_options())
    ttk.Label(text_tab, text="Lossless keeps image detail. JPEG compatibility converts PNG and SVG.\nKFX grayscale keeps color covers. Adaptive Ink targets black-and-white drawings.", wraplength="450p").grid(row=4, column=0, sticky="w", pady=(8, 0))

    range_row = ttk.Frame(pdf_tab)
    range_row.grid(row=0, column=0, sticky="w")
    ttk.Label(range_row, text="Include pages").grid(row=0, column=0, padx=(0, 10))
    start_page_entry = ttk.Entry(range_row, textvariable=start_page, width=6, state="disabled")
    start_page_entry.grid(row=0, column=1)
    ttk.Label(range_row, text="to").grid(row=0, column=2, padx=8)
    end_page_entry = ttk.Entry(range_row, textvariable=end_page, width=6, state="disabled")
    end_page_entry.grid(row=0, column=3)
    ttk.Label(range_row, text="Blank = all · 1 = first PDF page").grid(row=0, column=4, padx=(12, 0))
    ocr_row = ttk.Frame(pdf_tab)
    ocr_row.grid(row=1, column=0, sticky="w", pady=(8, 0))
    ttk.Label(ocr_row, text="Language").pack(side="left", padx=(0, 8))
    language_menu = ttk.Combobox(ocr_row, textvariable=language, values=tuple(LANGUAGES), state="disabled", width=22)
    language_menu.pack(side="left")
    ttk.Label(ocr_row, text="Start OCR at page").pack(side="left", padx=(16, 8))
    ocr_start_entry = ttk.Entry(ocr_row, textvariable=pdf_ocr_start, width=6)
    ocr_start_entry.pack(side="left")
    scan_option = ttk.Checkbutton(pdf_tab, text="Keep full-page scans alongside recognized text", variable=keep_full_page_scans, state="disabled")
    scan_option.grid(row=2, column=0, sticky="w", pady=(8, 0))
    advanced_pdf_button = ttk.Button(pdf_tab, text="Advanced OCR and blank-page settings…", command=pdf_ocr_options)
    advanced_pdf_button.grid(row=3, column=0, sticky="w", pady=(8, 0))
    ttk.Label(pdf_tab, text="PDF inputs only. Usable existing text is normally kept.").grid(row=4, column=0, sticky="w", pady=(8, 0))

    pinyin_option = ttk.Checkbutton(kindle_tab, text="Roman-letter filenames (pinyin for Chinese titles)", variable=use_pinyin, command=update_options)
    pinyin_option.grid(row=0, column=0, sticky="w")
    kindle_option = ttk.Checkbutton(kindle_tab, text="Copy to Kindle after conversion", variable=copy_after_conversion, command=update_options)
    kindle_option.grid(row=1, column=0, sticky="w", pady=(8, 0))
    kindle_replace_option = ttk.Checkbutton(kindle_tab, text="Back up and replace an existing book under the same filename", variable=replace_kindle, state="disabled")
    kindle_replace_option.grid(row=2, column=0, sticky="w", pady=(5, 0))
    ttk.Label(kindle_tab, text="KFX (default) or AZW3 → built-in Kindle reader. EPUB → KOReader.\nA local copy is saved first. Matching Kindle files are reused; no duplicates.", wraplength="450p").grid(row=3, column=0, sticky="w", pady=(8, 0))
    ttk.Label(kindle_tab, text="Backups default to Downloads. Change the folder in Settings.").grid(row=4, column=0, sticky="w", pady=(8, 0))
    progress = ttk.Progressbar(panel, mode="determinate")
    progress.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(12, 6))
    status_area = ttk.Frame(panel, height=54)
    status_area.grid(row=5, column=0, columnspan=2, sticky="ew")
    status_area.grid_propagate(False)
    status_area.columnconfigure(0, weight=1)
    status_label = ttk.Label(status_area, textvariable=status, width=1, anchor="nw", wraplength="450p")
    status_label.grid(row=0, column=0, sticky="new")
    stop_button = ttk.Button(panel, text="Stop after current book", command=stop_batch)
    stop_button.grid(row=5, column=1, sticky="e", padx=(8, 0))
    stop_button.grid_remove()
    def wrap_status(event):
        if event.width > 1 and abs(event.width - root.winfo_pixels(status_label.cget("wraplength"))) > 1:
            status_label.configure(wraplength=event.width)
    status_label.bind("<Configure>", wrap_status)
    queue_frame = ttk.LabelFrame(panel, text="Drop files here  /  Progress", padding=6)
    queue_frame.grid(row=6, column=0, columnspan=2, sticky="nsew", pady=(4, 0))
    queue_frame.columnconfigure(0, weight=1)
    queue_frame.rowconfigure(0, weight=1)
    queue_view = ttk.Treeview(queue_frame, columns=("state",), height=2, selectmode="none")
    queue_view.heading("#0", text="Book or document")
    queue_view.heading("state", text="Status")
    queue_view.column("state", stretch=False)
    queue_view.grid(row=0, column=0, sticky="nsew")
    scrollbar = ttk.Scrollbar(queue_frame, orient="vertical", command=queue_view.yview)
    scrollbar.grid(row=0, column=1, sticky="ns")
    queue_view.configure(yscrollcommand=scrollbar.set)
    drop_area = tk.Frame(queue_frame, background="#eff6fa", highlightbackground="#51829e",
                         highlightthickness=2, cursor="hand2")
    drop_area.grid(row=0, column=0, columnspan=2, sticky="nsew")
    drop_center = tk.Frame(drop_area, background="#eff6fa")
    drop_center.place(relx=.5, rely=.5, anchor="center")
    drop_title = tk.Label(drop_center, text="Drop books here", font=("Segoe UI", 15, "bold"),
                          fg="#174866", bg="#eff6fa")
    drop_title.pack()
    drop_help = tk.Label(drop_center, text="Drag from File Explorer or click to choose files",
                         font=("Segoe UI", 10), fg="#315b70", bg="#eff6fa")
    drop_help.pack()
    for target in (drop_area, drop_center, drop_title, drop_help):
        target.bind("<Button-1>", lambda event: choose_books() if not busy else None)
    reset_queue(())
    update_options()

    refresh_display_scale()
    root.update_idletasks()
    # Set the initial client size once. The user can resize normally, while
    # changing progress text cannot make the window manager resize the app.
    root.geometry(f"{min(max(root.winfo_reqwidth(), root.winfo_pixels('560p')), root.winfo_screenwidth()-80)}x{min(max(root.winfo_reqheight(), root.winfo_pixels('555p')), root.winfo_screenheight()-100)}")
    root.bind("<Destroy>", stop_display_updates)
    root.protocol("WM_DELETE_WINDOW", close)
    try:
        install_drop(root, receive_drop)
    except (OSError, AttributeError):
        drop_title.configure(text="Click to choose books")
        drop_help.configure(text="Select one file or a batch")
        queue_frame.configure(text="Progress")
        input_frame.configure(text="1. Choose books or documents")
        input_hint.configure(text="PDF · EPUB · MOBI / AZW3 / AZW / PRC · DOCX · TXT · Markdown · HTML")
        status.set("Drag and drop unavailable. Use Choose files.")
    choose_button.focus_set()
    root.mainloop()


def run():
    try:
        main()
    except tk.TclError as error:
        ctypes.windll.user32.MessageBoxW(
            None,
            "The Windows interface could not start. Extract the entire ZIP and try again.\n\n"
            + str(error),
            f"{APP_NAME} could not open",
            0x10,
        )
        raise SystemExit(1)


if __name__ == "__main__":
    run()



