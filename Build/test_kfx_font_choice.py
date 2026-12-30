"""KFX font policy works independently of reader formatting."""
from pathlib import Path
from sota_folio.books import Book, Settings, conversion_config, settings_from, shared_values
from sota_folio.convert.epub.cleanup import clean_css, clean_tree
from xml.etree import ElementTree as ET

def test_fonts():
    src = '@font-face{font-family:Example;src:url(face.ttf)} @media screen {p{font-family:Example;font-style:italic;font-weight:bold}}'
    for keep in (True, False):
        settings = settings_from(shared_values(Settings(keep_embedded_fonts=keep)))
        cfg = conversion_config(Book(Path('sample.epub'),settings), '.kfx')
        assert cfg['keep_embedded_fonts'] == keep
        for reader in (True, False):
            css = clean_css(src,reader,keep,kfx=True)
            assert ('font-face' in css) == keep
            assert ('font-family' in css) == keep
            assert 'italic' in css and 'bold' in css
            tree = ET.fromstring('<html><body><p style="font-family:Example;text-decoration:underline">正文</p></body></html>')
            clean_tree(tree,reader=reader,kfx=True,join=False,keep_fonts=keep)
            style = tree.find('.//p').get('style')
            assert ('font-family' in style) == keep and 'underline' in style
    assert not Settings().keep_embedded_fonts
    assert 'font-family' in clean_css(src,reader=False)

if __name__ == '__main__':
    test_fonts()
