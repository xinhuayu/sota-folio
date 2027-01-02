from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from Build.test_kindle_transfer import make_covered_kfx
from sota_folio.kindle import history, transfer


class RepeatSend(TestCase):
    def test_repeat(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            docs = root / 'documents'
            docs.mkdir()
            (root / 'system').mkdir()
            device = dict(id='usb', kind='folder', path=str(docs))
            backups = root / 'backups'
            book = make_covered_kfx(root)
            report = dict(source=str(root / 'Cover source.epub'))
            def send(target):
                return history.send_book(report, target, device, (target.name, False), False, backups)
            # Emulate a separate drive for the test backup folder.
            with patch.object(history, 'preferences_file', return_value=root / 'settings.json'), \
                 patch.object(transfer, 'discover_kindles', return_value=[device]), \
                 patch.object(transfer, '_same_drive', return_value=False):
                self.assertEqual(send(book)['kindle_thumbnail'], 'added')
                thumb = next((root / 'system/thumbnails').glob('*.jpg'))
                cover = thumb.read_bytes()
                thumb.write_bytes(b'stale')
                self.assertEqual(send(book)['kindle_thumbnail'], 'refreshed')
                self.assertEqual(thumb.read_bytes(), cover)
                updated = root / 'Library cover (2).kfx'
                updated.write_bytes(book.read_bytes() + b'changed')
                with patch('sota_folio.convert.kfx.writer.make_kindle_thumbnail', return_value=None):
                    self.assertTrue(send(updated)['kindle_replaced'])
                    self.assertTrue(send(updated)['kindle_already_present'])
                    self.assertEqual(list(docs.iterdir()), [docs / book.name])
                    self.assertEqual(next(backups.rglob(book.name)).read_bytes(), book.read_bytes())
                    (docs / book.name).write_bytes(b'other book')
                    with self.assertRaisesRegex(OSError, 'changed'):
                        send(updated)
                    report['source'] = str(root / 'other.epub')
                    self.assertIn('kindle_skipped', send(book))
                    self.assertEqual((docs / book.name).read_bytes(), b'other book')


if __name__ == "__main__":
    import unittest
    unittest.main()
