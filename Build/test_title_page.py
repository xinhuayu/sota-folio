import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import pymupdf as pdf
from sota_folio.pdf.converter import front_metadata, convert


class TitlePage(unittest.TestCase):
    def book(self, rows):
        doc = pdf.open()
        self.addCleanup(doc.close)
        doc.new_page().insert_text((60,100), "Praise for this book")
        page=doc.new_page()
        for i,(line,size) in enumerate(rows):
            page.insert_text((60,90+50*i),line,fontsize=size)
        return doc

    def test_multiline(self):
        doc=self.book([("UNDERSTANDING",32),("AND EVALUATING",32),("AUTISM THEORY",32),
                       ("Nick Chown",18),("Jessica Kingsley Publishers",10)])
        self.assertEqual(front_metadata(doc,"UnderstandingandEvaluatingAutismTheory"),
                         ("Understanding and Evaluating Autism Theory","Nick Chown"))

    def test_subtitle(self):
        doc=self.book([("How We Age",30),("the science of longevity",16),("Coleen T. Murphy",20)])
        self.assertEqual(front_metadata(doc,"HowWeAgeTheScienceofLongevity"),
                         ("How We Age: The Science of Longevity","Coleen T. Murphy"))

    def test_publisher(self):
        doc=self.book([("A Short Title",30),("University Press",15)])
        self.assertEqual(front_metadata(doc,"AShortTitle"),("A Short Title",None))

    def test_other_books(self):
        for label in ("Also by Donald Miller", "OTHER BOOKS BY DONALD MILLER", "More by Donald Miller"):
            doc=self.book([(label,24),("Building a StoryBrand",20),("Marketing Made Simple",14)])
            self.assertEqual(front_metadata(doc,"How to Grow Your Small Business"),(None,None))

    def test_metadata_matches_filename(self):
        doc=self.book([("Another Prominent Title",30),("By Jane Doe",15)])
        doc.set_metadata(dict(title="The Original Title",author="Original Author"))
        doc.new_page().insert_text((60,100),"A paragraph with enough text to include in this sample book.")
        with TemporaryDirectory() as tmp:
            src=Path(tmp)/"The Original Title.pdf"
            doc.save(src)
            out=src.with_suffix(".epub")
            convert(src,out,dict(ocr="off",ocr_language="en-US"))
            with ZipFile(out) as z:
                xml=ET.fromstring(z.read("OEBPS/content.opf"))
                self.assertEqual(xml.find('.//{*}title').text,"The Original Title")
                self.assertEqual(xml.find('.//{*}creator').text,"Original Author")

    def test_explicit(self):
        doc=self.book([("A Short Title",30),("By Jane Doe",15)])
        self.assertEqual(front_metadata(doc,"scan001"),("A Short Title","Jane Doe"))
        doc.new_page().insert_text((60,100),"A paragraph with enough text to include in this sample book.")
        with TemporaryDirectory() as tmp:
            src=Path(tmp)/"AShortTitle.pdf"
            out=src.with_suffix(".epub")
            doc.save(src)
            convert(src,out,dict(title="Manual title",author="Other Name",ocr="off",ocr_language="en-US"))
            with ZipFile(out) as z:
                xml=ET.fromstring(z.read("OEBPS/content.opf"))
                self.assertEqual(xml.find('.//{*}title').text,"Manual title")
                self.assertEqual(xml.find('.//{*}creator').text,"Other Name")


if __name__ == "__main__":
    import unittest
    unittest.main()
