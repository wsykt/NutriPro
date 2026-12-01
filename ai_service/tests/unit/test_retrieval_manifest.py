import tempfile
import unittest
from pathlib import Path
from eval.retrieval_manifest import corpus_manifest, tree_manifest

class RetrievalManifestTest(unittest.TestCase):
 def test_order_independent_but_content_sensitive(self):
  base=corpus_manifest(['a','b'],['one','two'],[{},{}])
  self.assertEqual(base,corpus_manifest(['b','a'],['two','one'],[{},{}]))
  self.assertNotEqual(base,corpus_manifest(['a','b'],['changed','two'],[{},{}]))
  self.assertNotEqual(base,corpus_manifest(['a','b'],['one','two'],[{'version':2},{}]))
 def test_duplicate_and_truncated_corpus_rejected(self):
  for args in [([],[],[]),(['a','a'],['x','y'],[{},{}]),(['a'],[],[{}])]:
   with self.assertRaises(ValueError):corpus_manifest(*args)
 def test_model_weights_and_config_both_bound(self):
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp);(p/'config.json').write_text('{}');(p/'model.bin').write_bytes(b'old')
   old=tree_manifest(p);(p/'model.bin').write_bytes(b'new')
   self.assertNotEqual(old['sha256'],tree_manifest(p)['sha256'])
   self.assertEqual(2,len(old['files']))

class GoldCoverageTest(unittest.TestCase):
 def test_unavailable_gold_is_not_rewritten_or_excluded(self):
  from eval.retrieval_manifest import gold_key_coverage
  items=[{'id':'a','type':'evidence','relevant_ids':['doc#target']},
         {'id':'b','type':'evidence','relevant_ids':['doc#missing']},
         {'id':'c','type':'refuse'}]
  r=gold_key_coverage(items,['doc#target','doc#different'])
  self.assertEqual(2,r['total']);self.assertEqual(1,r['target_key_available'])
  self.assertEqual(['b'],r['missing_case_ids']);self.assertEqual(.5,r['strict_key_upper_bound'])
  self.assertFalse(r['ready_for_retrieval_quality_interpretation'])
  self.assertEqual(['doc#missing'],items[1]['relevant_ids'])
