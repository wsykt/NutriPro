import tempfile
import unittest
from pathlib import Path
import pymupdf
from kb_forge.pdf_layout import extract_layout,write_layout

class PdfLayoutTest(unittest.TestCase):
 def create(self,folder):
  path=Path(folder)/'fixture.pdf'
  with pymupdf.open() as doc:
   page=doc.new_page();page.insert_text((40,60),'3.2 Source heading')
   page.insert_text((40,90),'Dose 1.0-1.2 mg; raw evidence.')
   page=doc.new_page()
   pix=pymupdf.Pixmap(pymupdf.csRGB,(0,0,2,2),False);pix.clear_with(255)
   page.insert_image(pymupdf.Rect(0,0,80,80),pixmap=pix)
   doc.new_page();doc.save(path)
  return path
 def test_preserves_text_geometry_and_distinct_empty_states(self):
  with tempfile.TemporaryDirectory() as tmp:
   path=self.create(tmp);before=path.read_bytes();r=extract_layout(path)
   self.assertEqual(3,r['page_count']);self.assertEqual(before,path.read_bytes())
   self.assertIn('1.0-1.2 mg',' '.join(b['raw_text'] for b in r['pages'][0]['blocks']))
   self.assertEqual('image_only_needs_ocr',r['pages'][1]['status'])
   self.assertEqual('no_extractable_text_needs_visual_check',r['pages'][2]['status'])
   self.assertEqual(4,len(r['pages'][0]['blocks'][0]['bbox']))
   self.assertIsNone(r['pages'][0]['printed_page']);self.assertFalse(r['automatic_activation_allowed'])
 def test_repeatable_hash_and_no_overwrite(self):
  with tempfile.TemporaryDirectory() as tmp:
   path=self.create(tmp);out=Path(tmp)/'out.json'
   a=write_layout(path,out);b=extract_layout(path)
   self.assertEqual(a['extraction_sha256'],b['extraction_sha256'])
   with self.assertRaises(FileExistsError):write_layout(path,out)
   with self.assertRaises(ValueError):write_layout(path,path)
 def test_changed_source_changes_version(self):
  with tempfile.TemporaryDirectory() as tmp:
   path=self.create(tmp);a=extract_layout(path)
   with pymupdf.open(path) as doc:
    doc[0].insert_text((40,120),'changed');doc.saveIncr()
   b=extract_layout(path);self.assertNotEqual(a['source_version_id'],b['source_version_id'])
