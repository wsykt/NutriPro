import unittest
from copy import deepcopy
from eval.locator_mapping import propose_mappings

class LocatorMappingTest(unittest.TestCase):
 def case(self,locator):return [{'id':'q','type':'evidence','query':'fixture','relevant_ids':[locator]}]
 def test_literal_full_phrase_proposes_without_approving(self):
  items=self.case('a#目标句');before=deepcopy(items)
  r=propose_mappings(items,[{'id':'a#page=2','text':'前文。目标句。后文'}])['mappings'][0]
  self.assertEqual('full_locator_phrase',r['candidates'][0]['method'])
  span=r['candidates'][0]['literal_spans'][0]
  self.assertEqual('目标句','前文。目标句。后文'[span['start']:span['end']])
  self.assertFalse(r['eligible_for_scoring']);self.assertEqual('pending',r['review_status'])
  self.assertEqual(items,before)
 def test_same_text_in_other_document_is_not_evidence(self):
  r=propose_mappings(self.case('a#目标'),[{'id':'b#目标','text':'目标'}])['mappings'][0]
  self.assertEqual('path_not_in_snapshot',r['status'])
 def test_page_prefix_never_matches_page_twenty(self):
  rows=[{'id':'a#page=2#2','text':'目标句'},{'id':'a#page=20','text':'目标句'}]
  r=propose_mappings(self.case('a#page=2 目标句'),rows)['mappings'][0]
  self.assertEqual(1,r['candidate_count']);self.assertEqual('a#page=2#2',r['candidates'][0]['chunk_id'])
 def test_repeated_anchors_remain_distinct_and_ambiguous(self):
  rows=[{'id':'a#结论#2','text':'第二段'},{'id':'a#结论#3','text':'第三段'}]
  r=propose_mappings(self.case('a#结论'),rows,1)['mappings'][0]
  self.assertTrue(r['ambiguous']);self.assertTrue(r['truncated']);self.assertEqual(2,r['candidate_count'])
 def test_short_probe_does_not_qualify(self):
  r=propose_mappings(self.case('a#血液透析蛋白质推荐'),[{'id':'a#x','text':'血液透析其他信息'}])['mappings'][0]
  self.assertEqual('locator_unresolved',r['status'])
 def test_duplicates_rejected(self):
  with self.assertRaises(ValueError):propose_mappings(self.case('a#x'),[{'id':'a#x','text':'1'},{'id':'a#x','text':'2'}])

class HeadingLocatorTest(unittest.TestCase):
 def test_numbered_term_can_locate_bilingual_heading(self):
  case=[{'id':'q','type':'evidence','relevant_ids':['a#3.2 低钠食品']}]
  r=propose_mappings(case,[{'id':'a#低钠食品foodswithlow-sodiumcontent','text':'术语定义。'}])['mappings'][0]
  self.assertEqual(1,r['candidate_count']);self.assertFalse(r['eligible_for_scoring'])
  self.assertEqual('numbered_heading_phrase',r['candidates'][0]['method'])
 def test_numeric_range_is_not_a_section_number(self):
  case=[{'id':'q','type':'evidence','relevant_ids':['a#1.0-1.2 克']}]
  r=propose_mappings(case,[{'id':'a#克','text':'克'}])['mappings'][0]
  self.assertEqual(0,r['candidate_count'])
 def test_heading_match_does_not_fake_body_offsets(self):
  case=[{'id':'q','type':'evidence','relevant_ids':['a#表2 标题']}]
  r=propose_mappings(case,[{'id':'a#表2 标题与注释','text':'正文'}])['mappings'][0]
  self.assertEqual([],r['candidates'][0]['literal_spans'])
  self.assertEqual('chunk_anchor',r['candidates'][0]['match_basis'])

 def test_numbered_body_phrase_preserves_actual_span(self):
  body='前文。家庭减盐总目标。后文'
  case=[{'id':'q','type':'evidence','relevant_ids':['a#5.1 家庭减盐总目标']}]
  c=propose_mappings(case,[{'id':'a#page=6','text':body}])['mappings'][0]['candidates'][0]
  self.assertEqual('numbered_body_phrase',c['method'])
  span=c['literal_spans'][0];self.assertEqual('家庭减盐总目标',body[span['start']:span['end']])
