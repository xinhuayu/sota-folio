"""Native opt-in review UI with optional current-user Windows key protection."""
from pathlib import Path
import queue
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter.scrolledtext import ScrolledText
from sota_folio.review.key_store import load_key, save_key, forget_key

from sota_folio.review.integrity import (DEFAULT_MODEL, ReviewError, OpenAIClient, create_review,
                          plan_review, run_review, verify_finding, set_decision, PDFMapper,
                          save_reviewed_copy, load_review, render_evidence, write_report)


def open_review(parent, epub=None, pdf=None):
    window = tk.Toplevel(parent)
    window.title('AI integrity review · optional')
    window.transient(parent)
    # A newly created per-monitor-DPI toplevel can report primary-screen
    # dimensions before it is mapped. Do not halve the usable dialog size.
    width, height = parent.winfo_pixels('720p'), parent.winfo_pixels('525p')
    window.geometry(f'{width}x{height}')
    window.geometry(f'{parent.winfo_rootx():+d}{max(0, parent.winfo_rooty()-20):+d}')
    window.minsize(parent.winfo_pixels('600p'), parent.winfo_pixels('465p'))
    window.columnconfigure(0, weight=1)
    window.rowconfigure(0, weight=1)
    frame = ttk.Frame(window, padding=12)
    frame.grid(sticky='nsew')
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(0, weight=1)
    tabs = ttk.Notebook(frame)
    tabs.grid(row=0, column=0, sticky='nsew')
    setup, review = ttk.Frame(tabs, padding=12), ttk.Frame(tabs, padding=12)
    tabs.add(setup, text='1. Set up review')
    tabs.add(review, text='2. Inspect and approve')
    setup.columnconfigure(0, weight=1)
    review.columnconfigure(0, weight=1)
    review.rowconfigure(0, weight=1)
    review.rowconfigure(1, weight=2)
    epub_path = tk.StringVar(value=str(epub or ''))
    pdf_path = tk.StringVar(value=str(pdf or ''))
    output_parent = tk.StringVar(value=str(Path.home()/'Downloads'))
    api_key = tk.StringVar()
    saved_key = load_key()
    remembered = {'key': saved_key or ''}
    remember_key = tk.BooleanVar(value=False)
    key_status = tk.StringVar(value=('Saved key ending ' + saved_key[-4:]) if saved_key else 'No saved key')
    model = tk.StringVar(value=DEFAULT_MODEL)
    limit = tk.StringVar(value='60')
    start_page = tk.StringVar(value='1')
    consent = tk.BooleanVar(value=False)
    manual = tk.BooleanVar(value=False)
    pages_value = tk.StringVar()
    status = tk.StringVar(value='Optional: no network requests until you enter a key, allow transmission and start review.')
    local_info = tk.StringVar(value='Optional audit for unreliable text. Inspect locally to estimate requests. The local review folder stores the book full text and PDF evidence images; keep it private.')
    events = queue.SimpleQueue()
    cancel = threading.Event()
    state = {'running': False, 'report': None, 'selected': None}
    controls = []

    def choose_file(variable, title, suffix):
        value = filedialog.askopenfilename(parent=window, title=title,
                                           filetypes=[(suffix.upper()+' files', '*.'+suffix)])
        if value:
            variable.set(value)

    for row, label, variable, suffix in [(0, 'EPUB to review', epub_path, 'epub'),
                                         (2, 'Original source PDF', pdf_path, 'pdf')]:
        ttk.Label(setup, text=label).grid(row=row, column=0, columnspan=2, sticky='w', pady=(5, 4))
        entry = ttk.Entry(setup, textvariable=variable, width=1)
        entry.grid(row=row+1, column=0, sticky='ew', padx=(0, 8))
        button = ttk.Button(setup, text='Choose…', command=lambda v=variable, l=label, s=suffix: choose_file(v, l, s))
        button.grid(row=row+1, column=1)
        controls.extend((entry, button))
    ttk.Label(setup, text='Your OpenAI API key · masked, never saved to reports or packages').grid(row=4, column=0, columnspan=2, sticky='w', pady=(12, 4))
    key_entry = ttk.Entry(setup, textvariable=api_key, show='•')
    key_entry.grid(row=5, column=0, columnspan=2, sticky='ew')
    controls.append(key_entry)
    storage = ttk.Frame(setup)
    storage.grid(row=6, column=0, columnspan=2, sticky='ew', pady=(6, 0))

    def remember_changed():
        if not remember_key.get():
            return
        value = api_key.get().strip() or remembered['key']
        try:
            save_key(value)
        except (OSError, ValueError):
            remember_key.set(False)
            messagebox.showerror('Save key', 'Enter a key first. Windows must be able to protect it for your login.', parent=window)
            return
        remembered['key'] = value
        key_status.set('Saved key ending ' + value[-4:])

    def forget_saved():
        try:
            forget_key()
        except OSError:
            messagebox.showerror('Forget key', 'Windows could not delete the saved key file.', parent=window)
            return
        remembered['key'] = ''
        api_key.set('')
        remember_key.set(False)
        key_status.set('No saved key')

    remember_button = ttk.Checkbutton(storage, text='Remember this key on this computer', variable=remember_key, command=remember_changed)
    remember_button.pack(side='left')
    forget_button = ttk.Button(storage, text='Forget saved key', command=forget_saved)
    forget_button.pack(side='left', padx=10)
    ttk.Label(storage, textvariable=key_status).pack(side='left')
    controls.extend((remember_button, forget_button))
    options = ttk.Frame(setup)
    options.grid(row=7, column=0, columnspan=2, sticky='w', pady=(12, 0))
    for column, label, variable, entry_width in [(0, 'Model', model, 22), (2, 'Max API requests', limit, 7), (4, 'PDF starts at page', start_page, 7)]:
        ttk.Label(options, text=label).grid(row=0, column=column, padx=(0 if column==0 else 12, 6))
        entry = ttk.Entry(options, textvariable=variable, width=entry_width)
        entry.grid(row=0, column=column+1)
        controls.append(entry)
    ttk.Label(setup, text='Output folder · a new review subfolder is created; source books stay unchanged').grid(row=8, column=0, columnspan=2, sticky='w', pady=(12, 4))
    folder_entry = ttk.Entry(setup, textvariable=output_parent, width=1)
    folder_entry.grid(row=9, column=0, sticky='ew', padx=(0, 8))

    def choose_folder():
        value = filedialog.askdirectory(parent=window, title='Folder for separate AI review reports and evidence')
        if value:
            output_parent.set(value)
    folder_button = ttk.Button(setup, text='Choose…', command=choose_folder)
    folder_button.grid(row=9, column=1)
    controls.extend((folder_entry, folder_button))
    consent_button = ttk.Checkbutton(setup, text='Allow sending EPUB text and selected PDF page images to OpenAI. API usage may incur charges.', variable=consent)
    consent_button.grid(row=10, column=0, columnspan=2, sticky='w', pady=(16, 6))
    controls.append(consent_button)
    ttk.Label(setup, text='Remember is optional and uses Windows login protection. Forget deletes the saved key.\nEvery proposed edit waits for approval; uncertain edits need an extra manual confirmation.', wraplength=width-70).grid(row=11, column=0, columnspan=2, sticky='w')
    actions = ttk.Frame(setup)
    actions.grid(row=12, column=0, columnspan=2, sticky='ew', pady=(16, 8))
    ttk.Label(setup, textvariable=local_info, wraplength=width-70).grid(row=13, column=0, columnspan=2, sticky='nw', pady=(8, 0))

    tree = ttk.Treeview(review, columns=('kind', 'source', 'decision'), show='headings', height=5, selectmode='browse')
    tree.heading('kind', text='Issue')
    tree.heading('source', text='PDF evidence')
    tree.heading('decision', text='Your decision')
    tree.column('kind', width=140, stretch=True)
    tree.column('source', width=150, stretch=True)
    tree.column('decision', width=130, stretch=True)
    tree.grid(row=0, column=0, sticky='nsew')
    scrollbar = ttk.Scrollbar(review, command=tree.yview)
    scrollbar.grid(row=0, column=1, sticky='ns')
    tree.configure(yscrollcommand=scrollbar.set)
    detail = ScrolledText(review, height=8, wrap='word', state='disabled')
    detail.grid(row=1, column=0, columnspan=2, sticky='nsew', pady=(8, 8))
    source_row = ttk.Frame(review)
    source_row.grid(row=2, column=0, columnspan=2, sticky='ew')
    ttk.Label(source_row, text='Physical PDF pages').pack(side='left')
    pages_entry = ttk.Entry(source_row, textvariable=pages_value, width=14)
    pages_entry.pack(side='left', padx=8)
    manual_button = ttk.Checkbutton(review, text='I checked the source myself and approve this uncertain wording.', variable=manual)
    manual_button.grid(row=3, column=0, columnspan=2, sticky='w', pady=(8, 4))
    decision_row = ttk.Frame(review)
    decision_row.grid(row=4, column=0, columnspan=2, sticky='ew', pady=(4, 0))
    controls.extend((pages_entry, manual_button))

    def current_finding():
        report = state['report']
        selected = tree.selection()
        return next((f for f in report['findings'] if selected and f['id']==selected[0]), None) if report else None

    def show_finding(event=None):
        finding = current_finding()
        if not finding:
            return
        if state['selected'] != finding['id']:
            manual.set(False)
        state['selected'] = finding['id']
        pages_value.set(','.join(map(str, finding['pages'])))
        block = next(b for b in state['report']['blocks'] if b['id']==finding['block_id'])
        value = (f"{finding['kind']} · {finding['verdict']} · {finding['decision']}\n"
                 f"PDF mapping: {finding['mapping']}\n\n"
                 f"WHY FLAGGED\n{finding['reason']}\n\n"
                 f"ORIGINAL SPAN\n{finding['before'] or '(layout or missing-content flag)'}\n\n"
                 f"PROPOSED WORDING\n{finding['after'] or '(no automatic edit; manual repair required)'}\n\n"
                 f"SOURCE CHECK\n{finding.get('source_reason', 'Not checked against source images yet.')}\n\n"
                 f"SOURCE TEXT-LAYER EXCERPT (may have OCR errors)\n{finding.get('source_excerpt', '(none)')}\n\n"
                 f"EPUB CONTEXT\n{block['text'][:6000]}")
        detail.configure(state='normal')
        detail.delete('1.0', 'end')
        detail.insert('1.0', value)
        detail.configure(state='disabled')
    tree.bind('<<TreeviewSelect>>', show_finding)

    def refresh_findings():
        previous = state['selected']
        tree.delete(*tree.get_children())
        report = state['report']
        if not report:
            return
        for finding in report['findings']:
            tree.insert('', 'end', iid=finding['id'], values=(finding['kind'], finding['verdict'], finding['decision']))
        if report['findings']:
            chosen = previous if previous and tree.exists(previous) else report['findings'][0]['id']
            tree.selection_set(chosen)
            show_finding()
        else:
            detail.configure(state='normal')
            detail.delete('1.0', 'end')
            detail.insert('1.0', 'No findings were returned in the screened chunks. This is not proof that the book is error-free. Check the coverage and any errors in the report.')
            detail.configure(state='disabled')
        coverage = report['coverage']
        status.set(f"{report['state']} · screened {coverage['screened']}/{coverage['total']} chunks · {len(report['findings'])} findings · reports: {report['folder']}")

    def work(operation, done):
        if state['running']:
            return
        state['running'] = True
        cancel.clear()
        for control in controls:
            control.state(['disabled'])
        cancel_button.state(['!disabled'])
        def run():
            try:
                events.put(('done', done, operation()))
            except ReviewError as error:
                events.put(('error', str(error)))
            except Exception:
                events.put(('error', 'The operation could not finish. Check the selected files and output folder. Originals were kept.'))
        threading.Thread(target=run, daemon=True).start()
        window.after(100, poll)

    def poll():
        try:
            while True:
                event = events.get_nowait()
                if event[0] == 'progress':
                    status.set(event[1])
                    continue
                state['running'] = False
                for control in controls:
                    control.state(['!disabled'])
                cancel_button.state(['disabled'])
                if event[0] == 'error':
                    status.set('Operation stopped; originals were kept.')
                    messagebox.showerror('AI integrity review', event[1], parent=window)
                else:
                    event[1](event[2])
                return
        except queue.Empty:
            window.after(100, poll)

    def inputs():
        epub_file, pdf_file = Path(epub_path.get()), Path(pdf_path.get())
        if not epub_path.get() or not pdf_path.get() or not epub_file.is_file() or not pdf_file.is_file():
            raise ReviewError('Choose an EPUB and its original source PDF.')
        try:
            requests, first = int(limit.get()), int(start_page.get())
        except ValueError:
            raise ReviewError('Use whole numbers for the request limit and PDF start page.') from None
        if not 1 <= requests <= 500 or first < 1:
            raise ReviewError('Use 1–500 requests and a positive physical PDF start page.')
        return epub_file, pdf_file, requests, first

    def inspect():
        try:
            epub_file, pdf_file, requests, first = inputs()
        except ReviewError as error:
            messagebox.showerror('Review inputs', str(error), parent=window)
            return
        status.set('Inspecting locally. No API request is being sent.')
        def done(plan):
            state['suggested_requests'] = plan['suggested_requests']
            local_info.set(f"{plan['blocks']} text blocks · {plan['text_chunks']} screening requests plus source checks · {plan['pdf_pages']} PDF pages. "
                           + ('Source text can help locate passages. ' if plan['pdf_has_text'] else 'PDF text is absent or sparse; page suggestions may be approximate. ')
                           + f"Suggested limit: {plan['suggested_requests']} (not a cost estimate). Current cap: {requests}. A quarter of remaining requests is reserved for source checks. Local reports contain full text and page images.")
            status.set('Local inspection finished. No API request was made.')
        work(lambda: plan_review(epub_file, pdf_file, first), done)

    def credentials():
        if not consent.get():
            raise ReviewError('Allow transmission to OpenAI before starting API requests.')
        key = api_key.get().strip() or remembered['key']
        if not key:
            raise ReviewError('Enter your own API key in the masked field, or use a saved key.')
        if remember_key.get():
            try:
                save_key(key)
            except (OSError, ValueError):
                raise ReviewError('Windows could not save the key. Clear Remember to use it for this session only.') from None
            remembered['key'] = key
            key_status.set('Saved key ending ' + key[-4:])
        consent.set(False)  # Each new review or explicit recheck needs fresh permission.
        return key, model.get().strip()

    def begin():
        try:
            epub_file, pdf_file, requests, first = inputs()
            key, chosen_model = credentials()
            parent_folder = Path(output_parent.get())
            if not output_parent.get().strip():
                raise ReviewError('Choose a folder for the separate report.')
        except ReviewError as error:
            messagebox.showerror('AI review setup', str(error), parent=window)
            return
        status.set('Preparing separate report and locating source passages…')
        def operation():
            client = OpenAIClient(key, chosen_model)
            try:
                report, mapper = create_review(epub_file, pdf_file, parent_folder, chosen_model, requests, first)
                return run_review(report, mapper, client, cancel.is_set, lambda text: events.put(('progress', text)))
            finally:
                client.clear()
        def done(report):
            state['report'] = report
            tabs.select(review)
            refresh_findings()
            if report['errors']:
                messagebox.showwarning('Review saved with incomplete coverage', '\n'.join(report['errors'])+'\n\nCompleted work is saved in the separate review folder.', parent=window)
        work(operation, done)

    def reopen():
        path = filedialog.askopenfilename(parent=window, title='Open a saved Review.json', filetypes=[('Review JSON', '*.json')])
        if not path:
            return
        def done(report):
            state['report'] = report
            epub_path.set(report['epub'])
            pdf_path.set(report['pdf'])
            model.set(report['model'])
            limit.set(str(report['max_requests']))
            start_page.set(str(report['start_page']))
            tabs.select(review)
            refresh_findings()
        work(lambda: load_review(path), done)

    def continue_review():
        report = state['report']
        try:
            if report is None:
                raise ReviewError('Open a saved review first.')
            requests = int(limit.get())
            if not report['requests_used'] < requests <= 500:
                raise ReviewError('Set the request limit above the attempts already used (maximum 500), then allow transmission again.')
            key, chosen_model = credentials()
        except (ReviewError, ValueError) as error:
            messagebox.showerror('Continue review', str(error), parent=window)
            return
        report['max_requests'] = requests
        report['model'] = chosen_model
        def operation():
            client = OpenAIClient(key, chosen_model)
            try:
                mapper = PDFMapper(report['pdf'], report['start_page'], report.get('source_map'))
                return run_review(report, mapper, client, cancel.is_set, lambda text: events.put(('progress', text)))
            finally:
                client.clear()
        def done(result):
            state['report'] = result
            tabs.select(review)
            refresh_findings()
        work(operation, done)

    def use_suggestion():
        if 'suggested_requests' not in state:
            messagebox.showinfo('Request estimate', 'Use Inspect locally first. No network request is needed.', parent=window)
            return
        limit.set(str(state['suggested_requests']))

    def selected_pages():
        try:
            result = [int(x.strip()) for x in pages_value.get().split(',') if x.strip()]
        except ValueError:
            raise ReviewError('Enter one or two physical PDF pages, separated by a comma.') from None
        if not 1 <= len(result) <= 2:
            raise ReviewError('Enter one or two physical PDF pages, separated by a comma.')
        return result

    def preview():
        finding = current_finding()
        if not finding:
            return
        try:
            pages = selected_pages()
        except ReviewError as error:
            messagebox.showerror('Source pages', str(error), parent=window)
            return
        report = state['report']
        def done(evidence):
            from PIL import Image, ImageTk
            top = tk.Toplevel(window)
            top.title('Original PDF evidence · no AI changes')
            top.geometry(f"{window.winfo_pixels('705p')}x{window.winfo_pixels('525p')}")
            top.geometry(f'{window.winfo_rootx()+20:+d}{window.winfo_rooty()+20:+d}')
            notebook = ttk.Notebook(top)
            notebook.pack(fill='both', expand=True)
            top.images = []
            for entry in evidence:
                if entry['view'] != 'full page':
                    continue
                tab = ttk.Frame(notebook)
                notebook.add(tab, text=f"PDF page {entry['page']}")
                canvas = tk.Canvas(tab, background='white')
                scroll = ttk.Scrollbar(tab, orient='vertical', command=canvas.yview)
                scroll.pack(side='right', fill='y')
                canvas.pack(fill='both', expand=True)
                canvas.configure(yscrollcommand=scroll.set)
                with Image.open(Path(report['folder'])/'source-pages'/entry['filename']) as image:
                    image = image.copy()
                display_width = window.winfo_pixels('675p')
                image = image.resize((display_width, round(image.height*display_width/image.width)), Image.Resampling.LANCZOS)
                photo = ImageTk.PhotoImage(image)
                top.images.append(photo)
                canvas.create_image(0, 0, anchor='nw', image=photo)
                canvas.configure(scrollregion=(0, 0, photo.width(), photo.height()))
            status.set('Showing unchanged source PDF pages. No API request was made.')
        work(lambda: render_evidence(report['pdf'], pages, Path(report['folder'])/'source-pages', finding['before']), done)

    def recheck():
        finding = current_finding()
        if not finding:
            return
        try:
            key, chosen_model = credentials()
            pages = selected_pages()
            requests = int(limit.get())
            if not 1 <= requests <= 500:
                raise ReviewError('The request limit must be 1–500.')
        except (ReviewError, ValueError) as error:
            messagebox.showerror('Recheck source', str(error), parent=window)
            return
        report = state['report']
        report['max_requests'] = requests
        def operation():
            client = OpenAIClient(key, chosen_model)
            try:
                return verify_finding(report, finding, client, pages, cancel=cancel.is_set,
                                      progress=lambda text: events.put(('progress', text)))
            finally:
                client.clear()
        def done(result):
            manual.set(False)
            refresh_findings()
        work(operation, done)

    def decide(approved):
        finding = current_finding()
        if not finding:
            return
        try:
            set_decision(state['report'], finding['id'], approved, manual.get())
            refresh_findings()
        except ReviewError as error:
            messagebox.showinfo('Review decision', str(error), parent=window)

    def save():
        report = state['report']
        if not report:
            return
        from sota_folio.filenames import book_filename
        source = Path(report['epub'])
        chosen = filedialog.asksaveasfilename(parent=window, title='Save a separate approved EPUB copy',
                                             initialdir=source.parent, initialfile=book_filename(source.stem+' (AI reviewed)', '.epub'),
                                             defaultextension='.epub', filetypes=[('EPUB', '*.epub')])
        if not chosen:
            return
        def done(result):
            status.set(f"Saved separate EPUB · {result['approved_edits']} approved edits · {result['output']}")
            messagebox.showinfo('Reviewed copy saved', result['output']+f"\n\n{result['approved_edits']} approved text edits. Unapproved passages and originals were kept.", parent=window)
        work(lambda: save_reviewed_copy(report, chosen), done)

    for text, command in [('Inspect locally', inspect), ('Start AI review…', begin), ('Open saved review…', reopen)]:
        button = ttk.Button(actions, text=text, command=command)
        button.pack(side='left', padx=(0, 8))
        controls.append(button)
    for text, command in [('View PDF pages', preview), ('Recheck with AI', recheck)]:
        button = ttk.Button(source_row, text=text, command=command)
        button.pack(side='left', padx=(0, 8))
        controls.append(button)
    for text, command in [('Approve exact edit', lambda: decide(True)), ('Keep original', lambda: decide(False)), ('Save approved EPUB copy…', save)]:
        button = ttk.Button(decision_row, text=text, command=command)
        button.pack(side='left', padx=(0, 8))
        controls.append(button)
    continue_button = ttk.Button(decision_row, text='Continue screening / checks', command=continue_review)
    continue_button.pack(side='left', padx=(0, 8))
    controls.append(continue_button)
    suggestion_button = ttk.Button(actions, text='Use suggested limit', command=use_suggestion)
    suggestion_button.pack(side='left', padx=(0, 8))
    controls.append(suggestion_button)
    bottom = ttk.Frame(frame)
    bottom.grid(row=1, column=0, sticky='ew', pady=(10, 0))
    bottom.columnconfigure(0, weight=1)
    label = ttk.Label(bottom, textvariable=status, wraplength=width-parent.winfo_pixels('165p'), width=1)
    label.grid(row=0, column=0, sticky='ew')

    def cancel_review():
        cancel.set()
        status.set('Stopping after the current API request. Completed work will remain in the report folder.')
        cancel_button.state(['disabled'])
    cancel_button = ttk.Button(bottom, text='Cancel review', command=cancel_review, state='disabled')
    cancel_button.grid(row=0, column=1, padx=(8, 0))

    def close():
        if state['running']:
            cancel_review()
            return
        api_key.set('')
        remembered['key'] = ''
        window.destroy()
    window.protocol('WM_DELETE_WINDOW', close)
    window.update_idletasks()
    # Reapply after the first map: Windows can issue WM_DPICHANGED while
    # creating a toplevel and halve a geometry requested before that event.
    window.geometry(f'{width}x{height}')
    window.minsize(parent.winfo_pixels('600p'), parent.winfo_pixels('465p'))
    window.grab_set()
    parent.wait_window(window)
