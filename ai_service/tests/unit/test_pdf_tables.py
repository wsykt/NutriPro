import unittest
from types import SimpleNamespace as NS
from kb_forge.pdf_tables import extract_tables

class PdfTablesTest(unittest.TestCase):
 def blocks(self):return [{'block_id':'p1-b0','lines':[{'text':'表 1 示例','bbox':[0,0,1,1]},{'text':'表 2 示例','bbox':[0,2,1,3]}]}]
 def test_merged_cells_not_filled_and_missing_table_flagged(self):
  t=NS(bbox=(0,0,100,100),row_count=2,col_count=2,
   rows=[NS(cells=[(0,0,50,50),(50,0,100,50)]),NS(cells=[None,(50,50,100,100)])],
   header=NS(names=['列1','列2'],bbox=(0,0,100,50),external=False),
   extract=lambda:[['mg/100g','值'],[None,'0']])
  result=extract_tables(NS(number=0,find_tables=lambda:NS(tables=[t])),self.blocks())
  self.assertIn('possible_missed_table_or_caption_count_mismatch',result['quality_flags'])
  table=result['tables'][0];self.assertEqual(['p1-b0'],table['page_context_block_ids'])
  self.assertIsNone(table['cells'][2]['raw_text']);self.assertEqual('0',table['cells'][3]['raw_text'])
  self.assertIsNone(table['cells'][3]['numeric_value']);self.assertFalse(table['eligible_for_numeric_use'])
 def test_detector_failure_not_empty_success(self):
  def fail():raise RuntimeError('fixture')
  self.assertEqual('extraction_failed',extract_tables(NS(find_tables=fail),self.blocks())['status'])
 def test_no_table_is_not_asserted_as_absence(self):
  r=extract_tables(NS(find_tables=lambda:NS(tables=[])),self.blocks())
  self.assertEqual('no_table_detected_not_proof_of_absence',r['status'])
