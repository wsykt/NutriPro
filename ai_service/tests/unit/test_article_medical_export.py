"""Exports must preserve untrusted article text as inert text and remain offline."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from scripts.export_article_medical_review import render_report,main

class MedicalExportTest(unittest.TestCase):
 def test_html_escapes_article_and_reference_issues(self):
  report={'findings':[{'code':'<b>x</b>','text':'<script>alert(1)</script>','reason':'& unsafe','article_start':0,'article_end':26}],
          'reference_issues':[{'reference':'<img src=x onerror=alert(1)>'}]}
  html=render_report(report)
  self.assertNotIn('<script>',html);self.assertNotIn('<img',html)
  self.assertIn('&lt;script&gt;',html);self.assertIn('&amp; unsafe',html)
 def test_offline_cli_reports_conflict_without_changing_inputs(self):
  with tempfile.TemporaryDirectory() as folder:
   root=Path(folder);article=root/'article.md';evidence=root/'evidence.json';out=root/'out'
   article.write_text('【#COMMON_BEGIN#】\n正文。\n【#COMMON_END#】',encoding='utf-8')
   evidence.write_text(json.dumps({'evidence':{'web_materials':[{'pmid':'42867412','content':'First version'},{'pmid':'42867412','content':'Different version'}]}}),encoding='utf-8')
   before=[article.read_bytes(),evidence.read_bytes()]
   argv=['export','--article',str(article),'--evidence-result',str(evidence),'--output-dir',str(out),'--topic','增肌蛋白质']
   with patch('sys.argv',argv),contextlib.redirect_stdout(io.StringIO()):main()
   report=json.loads((out/'review.json').read_text(encoding='utf-8'))
   self.assertEqual('conflicting_source_contents',report['source_issues'][0]['code'])
   self.assertFalse(report['model_called']);self.assertFalse(report['database_written']);self.assertFalse(report['clinical_review_complete'])
   self.assertEqual(before,[article.read_bytes(),evidence.read_bytes()]);self.assertTrue((out/'review.html').is_file())

if __name__=='__main__':unittest.main()
