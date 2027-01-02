import unittest
import pymupdf as pdf
from sota_folio.pdf.converter import find_headings


class PrintedContents(unittest.TestCase):
    def fixture(self):
        doc = pdf.open()
        self.addCleanup(doc.close)
        toc = doc.new_page()
        toc.insert_text((60, 90), "CONTENTS", fontsize=18)
        titles = ["1. First idea", "2. Second idea", "3. Third idea",
                  "4. Fourth idea", "References", "Author Index"]
        for i,title in enumerate(titles):
            y = 150 + i*44
            if i==2:
                toc.insert_text((70,y), "3. Third")
                y += 14
                title="idea"
            toc.insert_text((70,y), title)
            toc.insert_text((460,y), str(i+1))
        for i,title in enumerate(titles):
            page=doc.new_page()
            page.insert_text((60,110), title, fontsize=20)
            if title=="References":
                page.insert_text((60,160),"Chapter 1",fontsize=17)
            page.insert_text((60,200),"The body of the book.\nAnother paragraph here.\nContinued here.")
        return doc,titles

    def test_complete_and_partial(self):
        doc,titles=self.fixture()
        cfg={}
        headings,_,_=find_headings(doc,cfg,set(range(1,8)),[])
        self.assertEqual([h['title'] for h in headings],['Contents']+titles)
        self.assertEqual(cfg['_linked_contents'],[1])
        cfg={}
        find_headings(doc,cfg,set(range(1,7)),[])
        self.assertNotIn('_linked_contents',cfg)

    def test_no_contents(self):
        doc,titles=self.fixture()
        doc.delete_page(0)
        headings,_,_=find_headings(doc,{},set(range(1,7)),[])
        self.assertIn('References',[h['title'] for h in headings])
        self.assertNotIn('Chapter 1',[h['title'] for h in headings])


if __name__ == "__main__":
    import unittest
    unittest.main()
