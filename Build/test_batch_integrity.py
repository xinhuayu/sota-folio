"""Local regression checks for source content, parallel exports and Kindle planning."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase, main
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image
from Build.test_window import make_pdf, pump
from sota_folio import books
from sota_folio.convert.checks import compare_epub
from sota_folio.convert.documents import W, write_document_epub
from sota_folio.convert.export import export_epub
from sota_folio.convert.pipeline import convert_book
from sota_folio.kindle import history, transfer


class Integrity(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        env = patch.dict(os.environ, LOCALAPPDATA=str(self.d / 'local'))
        env.start()
        self.addCleanup(env.stop)

    def test_receipts_win_in_either_completion_order(self):
        for index, order in enumerate(((0, 1), (1, 0))):
            docs = self.d / str(index)
            docs.mkdir()
            device = dict(id=str(index), kind='folder', path=str(docs))
            sources = [self.d / k / 'same.pdf' for k in 'BA']
            targets = [self.d / (k + '.azw3') for k in 'BA']
            for t in targets:
                t.write_bytes(t.name.encode())
            def send(i, plan):
                result = history.send_book(dict(source=str(sources[i])), targets[i], device,
                                           plan, True, self.d / 'backup')
                self.assertTrue(result['kindle_verified'])
            with patch.object(transfer, 'discover_kindles', return_value=[device]), \
                    patch.object(transfer, '_same_drive', return_value=False):
                send(1, ('same.azw3', False))
                plans = history.plan_batch(sources, ['same', 'same'], device, '.azw3')
                self.assertEqual([r[0] for r in plans], ['same (2).azw3', 'same.azw3'])
                for i in order:
                    send(i, plans[i])
                for t, plan in zip(targets, plans):
                    history.verify_batch_copy(device, t, plan[0], transfer._hash(t))
                (docs / plans[0][0]).write_bytes(b'unexpected')
                with self.assertRaises(OSError):
                    history.verify_batch_copy(device, targets[0], plans[0][0], transfer._hash(targets[0]))
                history.remember(history.receipt(sources[0], device, '.azw3'), 'SAME.azw3', 'bad')
                with self.assertRaises(ValueError):
                    history.plan_batch(sources, ['same', 'same'], device, '.azw3')

    def test_rules(self):
        source = self.d / 'rules.md'
        source.write_text('---\n\n# First part\n\nPreserve this opening.\n\n---\n\n# Second part\n\nKeep this too.')
        out = source.with_suffix('.epub')
        convert_book(source, out)
        with ZipFile(out) as z:
            body = z.read('OEBPS/book.xhtml')
            self.assertIn(b'Preserve this opening.', body)
            self.assertIn(b'Keep this too.', body)
        result = convert_book(source, source.with_suffix('.kfx'))
        self.assertFalse(result['validation']['missing_contents_entries'])

    def test_docx_links(self):
        doc = self.d / 'navigation.docx'
        with ZipFile(doc, 'w') as z:
            z.writestr('word/document.xml', f"""<w:document xmlns:w="{W}"><w:body>
            <w:p><w:hyperlink w:anchor="_Toc123"><w:r><w:t>Contents jump</w:t></w:r></w:hyperlink></w:p>
            <w:p><w:bookmarkStart w:id="1" w:name="_Toc123"/><w:r><w:t>Chapter 1</w:t></w:r>
            <w:bookmarkEnd w:id="1"/></w:p><w:p><w:r><w:t>This is a paragraph of text.</w:t></w:r></w:p>
            </w:body></w:document>""")
            z.writestr('[Content_Types].xml','<Types/>')
        for suffix in ('.epub', '.kfx'):
            target = doc.with_suffix(suffix)
            result = convert_book(doc, target)
            self.assertFalse(any(x['kind']=='broken_link' for x in result['repairs']))
            if suffix == '.epub':
                with ZipFile(target) as z:
                    body = z.read('OEBPS/book.xhtml')
                    self.assertIn(b'id="_Toc123"', body)
                    self.assertIn(b'href="#_Toc123"', body)

    def test_windows_and_mixed_coverage(self):
        pdf = self.d / 'pages.pdf'
        make_pdf(pdf)
        dest = pdf.with_suffix('.epub')
        with patch('sota_folio.authors.run_worker') as run:
            convert_book(pdf, dest, dict(ocr_engine='windows', ocr_language='en-US'))
            run.assert_not_called()
        missing = 'An absent sentence with enough normal prose to qualify for comparison to the original page.'
        mixed = self.d / 'mixed.epub'
        with ZipFile(dest) as src, ZipFile(mixed,'w') as dst:
            for n in src.namelist():
                data = src.read(n)
                if n.endswith('source-map.json'):
                    data = json.dumps(dict(image_only_pages=[],pages={
                        '1':dict(lines=[dict(text=missing)]),
                        '2':dict(lines=[dict(text=missing,in_figure=True)])}))
                dst.writestr(n,data)
        for key in ('text_table_pages','rendered_artwork_pages'):
            result = compare_epub({}, mixed, {'pdf_cleanup':{}, key:[1,2]})
            self.assertEqual(result['low_coverage_pages'], [1])
            self.assertEqual(result['pdf_pages_checked'], 1)

    def test_parallel_assets_caption_and_start(self):
        source = self.d / 'chart.html'
        Image.new('RGB',(120,120),'gray').save(self.d/'chart.png')
        source.write_text('<html><body><img src="chart.png" alt="chart"/><table><caption>Units in thousands</caption>'
                          '<tr><td>36</td></tr></table><ol start="8"><li>Eight</li><li>Nine</li></ol></body></html>')
        epub = source.with_suffix('.epub')
        write_document_epub(source, epub)
        gate, mkdir = Barrier(2,timeout=15), Path.mkdir
        def synchronized(folder,*args,**kwargs):
            if folder.name.endswith(' assets'):
                gate.wait()
            return mkdir(folder,*args,**kwargs)
        def export(i):
            target = self.d / ('x'*90+str(i)+'.md')
            result = export_epub(epub,target)
            text = target.read_text('utf8')
            self.assertIn('Units in thousands',text)
            self.assertIn('8. Eight',text)
            self.assertIn('9. Nine',text)
            path = Path(result['assets_folder'])
            self.assertTrue(list(path.glob('*.png')))
            return path
        with patch.object(Path,'mkdir',synchronized), ThreadPoolExecutor(2) as pool:
            self.assertEqual(len(set(pool.map(export,range(2)))),2)

    def test_status(self):
        b = books.Book(self.d/'a.txt')
        b.saved.add('.epub')
        b.reports['.epub'] = dict(status='passed',repairs=[dict(kind='epub_cover')])
        self.assertEqual(books.status_text(b,'.epub'),'Saved with repairs')
        b.reports['.epub']['repairs'].append(dict(kind='broken_link',replacement=None))
        self.assertEqual(books.status_text(b,'.epub'),'Needs review')

    def test_confirmation_and_review_gate(self):
        from sota_folio import app
        from unittest.mock import Mock
        window = Mock()
        book = books.Book(self.d/'chapter.pdf')
        with patch.object(app.messagebox,'askyesno',return_value=False) as ask:
            self.assertTrue(app.App.confirm_transfers(window,{book:('free.kfx',False,None)},False,'backup'))
            ask.assert_not_called()
            self.assertFalse(app.App.confirm_transfers(window,{book:('known.kfx',False,'digest')},False,'backup'))
            self.assertIn('known.kfx',ask.call_args.args[1])
            self.assertIn('backup',ask.call_args.args[1])
        report = dict(status='passed',repairs=[dict(kind='broken_link',replacement=None)])
        with patch.object(history,'send_book') as send:
            app.copy_report(report,self.d/'chapter.kfx',{},('chapter.kfx',False),False,'backup',False)
            send.assert_not_called()
            self.assertEqual(report['transfer_status'],'skipped')

    def test_queue_to_simulated_kindle(self):
        import tkinter as tk
        from sota_folio import app
        root = tk.Tk()
        root.withdraw()
        window = app.App(root)
        self.addCleanup(window.close)
        docs = self.d / 'documents'
        docs.mkdir()
        device = dict(id='fake', kind='folder', path=str(docs))
        window.output_format.set("EPUB")
        window.format_changed()
        window.copy_to_kindle.set(True)
        window.replace_on_kindle.set(True)
        window.preferences.backup_folder = str(self.d / 'backup')
        sources = [self.d / k / 'Sample.txt' for k in 'BA']
        for source in sources:
            source.parent.mkdir()
            source.write_text("A unique section of text for this test book. Edition " + source.parent.name)
        previous = self.d / 'EPUB Books' / 'Sample.epub'
        previous.parent.mkdir()
        previous.write_bytes(b'previous')
        history.remember(history.receipt(sources[1], device, '.epub'), previous.name,
                         transfer._hash(previous))
        window.add_books(sources)
        with (patch.object(window, 'choose_kindle', return_value=device),
              patch.object(app.messagebox, 'askyesno', return_value=True) as ask,
              patch.object(transfer, 'discover_kindles', return_value=[device]),
              patch.object(transfer, '_same_drive', return_value=False),
              patch.object(history, 'verify_batch_copy', wraps=history.verify_batch_copy) as verify):
            window.convert()
            pump(root, lambda: window.job is None, 120)
            ask.assert_called_once()
            self.assertEqual(verify.call_count, 2)
            self.assertEqual((previous.parent / 'Sample (2).epub').read_bytes(),
                             sources[0].with_suffix('.epub').read_bytes())
            self.assertEqual(previous.read_bytes(), sources[1].with_suffix('.epub').read_bytes())
            self.assertEqual(next((self.d/'backup').rglob('Sample.epub')).read_bytes(), b'previous')

    def test_folder_and_lock(self):
        import tkinter as tk
        from sota_folio import app
        from Build.test_redesign import buttons
        root=tk.Tk()
        root.withdraw()
        window=app.App(root)
        self.addCleanup(window.close)
        source=self.d/'draft.txt'
        source.write_text('A chapter of prose for testing the destination folder.')
        window.output_format.set('EPUB')
        window.format_changed()
        window.add_books([source])
        b=window.books[0]
        window.show(b)
        window.convert()
        for widget in (window.folder_button,window.format_chooser,window.kindle_button):
            self.assertTrue(widget.instate(['disabled']))
        pump(root,lambda:window.job is None,60)
        self.assertTrue(source.with_suffix('.epub').exists(),b.error)
        dest=self.d/'new'
        dest.mkdir()
        window.set_folder(str(dest))
        next(iter(buttons(window.result_area,'Convert again to this folder'))).invoke()
        pump(root,lambda:window.job is None,60)
        self.assertTrue((dest/'draft.epub').exists(),b.error)
        self.assertTrue(source.with_suffix('.epub').exists())
        self.assertFalse(window.format_chooser.instate(['disabled']))


if __name__ == '__main__':
    main()
