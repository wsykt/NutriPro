import unittest
from eval.retrieval_report import build_report
from eval.knowledge_gate import GateResult

class RetrievalReportTest(unittest.TestCase):
 def cases(self):
  return [{'id':'a','type':'evidence','relevant_ids':['doc#目标']},
          {'id':'b','type':'evidence','relevant_ids':['other#目标']},
          {'id':'c','type':'evidence','status':'blocked','relevant_ids':[]},
          {'id':'d','type':'refuse'}]
 def test_missing_result_keeps_denominator_and_order(self):
  r=build_report(self.cases(),{'a':['doc#别段','doc#目标']},5)
  self.assertEqual(2,r['total']);self.assertEqual(1,r['strict_hit'])
  self.assertEqual(['doc#别段','doc#目标'],[x['id'] for x in r['cases'][0]['retrieved']])
  self.assertEqual('missing_result',r['cases'][1]['retrieval_status'])
  self.assertFalse(r['complete']);self.assertFalse(r['activation_evaluated'])
 def test_nonfive_k_not_mislabeled(self):
  r=build_report(self.cases(),{'a':['doc#别段','doc#目标'],'b':[]},1)
  self.assertNotIn('strict_hit_at_5',r);self.assertEqual(0,r['strict_hit_at_k'])
  self.assertEqual(1,r['file_level_hit']);self.assertEqual(1,r['top_k'])
 def test_invalid_inputs_rejected(self):
  for k in (0,-1,True):
   with self.assertRaises(ValueError):build_report(self.cases(),{},k)
  with self.assertRaises(ValueError):build_report([],{},5)
  with self.assertRaises(ValueError):build_report(self.cases()+[self.cases()[0]],{},5)
 def test_gate_note_uses_real_denominator(self):
  note=GateResult(passed=False,denominator=108).to_report()['hit_at_5_note']
  self.assertIn('108',note);self.assertNotIn('/ 40',note)
