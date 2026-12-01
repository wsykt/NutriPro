"""Two-claim ledger and explicit field checks; fixture fragments are not reviewed evidence."""
from copy import deepcopy
import json
import math
import unittest
from services.article_claims import PROFILE,build_claim_ledger,normalized,validate_assertion,audit_article_claims,prompt_claim_constraints

class ArticleClaimsTest(unittest.TestCase):
 def setUp(self):
  self.config=json.loads(PROFILE.read_text(encoding='utf-8'))
  self.records=[{'pmid':c['source_pmid'],'title':'Fixture fragments only','content':' '.join(c['source_fragments'])} for c in self.config['claims']]
  self.ledger=build_claim_ledger(self.records,'增肌蛋白质摄入','健身人群')
 def assertion(self,index=0):
  c=self.ledger['claims'][index]
  return {k:deepcopy(c[k]) for k in ('claim_id','source_pmid','population','quantity_kind','outcome','values','unit')}
 def test_unique_fragment_location_preserves_original_hash_and_pending(self):
  before=deepcopy(self.records)
  for claim,source in zip(self.ledger['claims'],self.records):
   self.assertEqual('located_pending_review',claim['binding_status'])
   for fragment in claim['bindings'][0]['fragments']:
    span=fragment['normalized_spans'][0]
    self.assertEqual(normalized(fragment['text']),normalized(source['content'])[span['start']:span['end']])
   self.assertEqual('pending_review',claim['review_status'])
  self.assertEqual(before,self.records);self.assertFalse(self.ledger['automatic_publication_allowed'])
 def test_same_quote_wrong_pmid_is_not_bound(self):
  rows=deepcopy(self.records);rows[0]['pmid']='999'
  ledger=build_claim_ledger(rows,'增肌蛋白质','健身人群')
  self.assertEqual('missing_fragment',ledger['claims'][0]['binding_status'])
 def test_same_pmid_wrong_content_is_not_bound(self):
  rows=deepcopy(self.records);rows[0]['content']='Study title is not the cited fragment.'
  ledger=build_claim_ledger(rows,'增肌蛋白质','健身人群')
  self.assertEqual('missing_fragment',ledger['claims'][0]['binding_status'])
 def test_repeated_fragment_is_ambiguous_not_auto_selected(self):
  rows=deepcopy(self.records);rows[0]['content']*=2
  ledger=build_claim_ledger(rows,'增肌蛋白质','健身人群')
  self.assertEqual('ambiguous_fragment',ledger['claims'][0]['binding_status'])
 def test_conflicting_duplicate_source_records_are_not_merged(self):
  ledger=build_claim_ledger(self.records+[self.records[0]],'增肌蛋白质','健身人群')
  self.assertEqual('ambiguous_fragment',ledger['claims'][0]['binding_status'])
 def test_consistent_fields_still_not_medically_approved(self):
  report=validate_assertion(self.assertion(),self.ledger)
  self.assertTrue(report['field_consistent']);self.assertFalse(report['publication_allowed'])
 def test_additional_not_equivalent_to_total(self):
  a=self.assertion();a['quantity_kind']='additional_supplement'
  self.assertIn('quantity_kind_mismatch',validate_assertion(a,self.ledger)['errors'])
 def test_strength_not_equivalent_to_ffm(self):
  a=self.assertion(1);a['outcome']='muscle_strength'
  self.assertIn('outcome_mismatch',validate_assertion(a,self.ledger)['errors'])
 def test_children_not_equivalent_to_exercising_adults(self):
  a=self.assertion();a['population']='children'
  self.assertIn('population_mismatch',validate_assertion(a,self.ledger)['errors'])
 def test_milligrams_not_equivalent_to_grams(self):
  a=self.assertion();a['unit']='mg/kg/day'
  self.assertIn('unit_mismatch',validate_assertion(a,self.ledger)['errors'])
 def test_unit_alias_is_accepted(self):
  a=self.assertion();a['unit']='克/公斤体重/天'
  self.assertTrue(validate_assertion(a,self.ledger)['field_consistent'])
 def test_point_rounding_allowed_but_not_arbitrary_values(self):
  a=self.assertion(1);a['values']=[1.6]
  self.assertTrue(validate_assertion(a,self.ledger)['field_consistent'])
  a['values']=[2.2]
  self.assertIn('numeric_values_mismatch',validate_assertion(a,self.ledger)['errors'])
 def test_nan_and_boolean_are_not_numeric_evidence(self):
  for value in (math.nan,True,'1.62'):
   a=self.assertion(1);a['values']=[value]
   self.assertIn('numeric_values_mismatch',validate_assertion(a,self.ledger)['errors'])
 def test_missing_or_unknown_assertion_has_no_approval(self):
  self.assertIn('unknown_claim_id',validate_assertion({'claim_id':'invented'},self.ledger)['errors'])
  missing=build_claim_ledger([],'增肌蛋白质','健身人群')
  self.assertIn('source_fragment_not_uniquely_located',validate_assertion(self.assertion(),missing)['errors'])
 def test_unlocated_numbers_not_injected_as_prompt_evidence(self):
  missing=build_claim_ledger([],'增肌蛋白质','健身人群');panel=prompt_claim_constraints(missing)
  self.assertNotIn('1.62',panel);self.assertNotIn('1.4',panel)
 def test_free_text_finds_outcome_risk_but_never_claims_complete_coverage(self):
  text='肌肉量和力量增益在1.6克/公斤/天附近达到平台[1]。\n【#REF_LIST#】\n[1] Study. PMID:28698222'
  report=audit_article_claims(text,self.ledger)
  self.assertIn('possible_ffm_to_strength_extrapolation',[f['code'] for f in report['findings']])
  self.assertFalse(report['coverage_complete']);self.assertTrue(report['requires_review'])
 def test_negative_boundary_not_flagged_as_positive_outcome_claim(self):
  text='1.62克/公斤/天不是力量上限[1]。\n【#REF_LIST#】\n[1] Study. PMID:28698222'
  report=audit_article_claims(text,self.ledger)
  self.assertNotIn('possible_ffm_to_strength_extrapolation',[f['code'] for f in report['findings']])
 def test_wrong_citation_is_not_support(self):
  text='全天蛋白参考1.4—2.0克/公斤/天[1]。\n【#REF_LIST#】\n[1] Other study. PMID:999'
  report=audit_article_claims(text,self.ledger)
  self.assertIn('matching_source_citation_missing',[f['code'] for f in report['findings']])
 def test_other_topics_have_no_false_claim_coverage(self):
  ledger=build_claim_ledger(self.records,'孕期补钙','孕妇')
  self.assertFalse(ledger['configured']);self.assertEqual([],ledger['claims'])

class ThresholdContextTest(unittest.TestCase):
 setUp = ArticleClaimsTest.setUp
 def test_refutation_is_not_positive_threshold(self):
  text='把 1.62 当作所有人的"硬上限"，或把 2.0 当作"必须吃满"，都是对两类证据的误读。'
  report=audit_article_claims(text,self.ledger)
  self.assertNotIn('possible_individual_threshold_overreach',[f['code'] for f in report['findings']])
  self.assertIn('matching_source_citation_missing',[f['code'] for f in report['findings']])
  self.assertTrue(report['requires_review'])
 def test_unrelated_negation_does_not_hide_overreach(self):
  for text in ['不需要买补剂，但所有人必须达到1.62克/公斤/天。','把1.62当作所有人的上限是误读，但所有人必须达到1.62。']:
   self.assertIn('possible_individual_threshold_overreach',[f['code'] for f in audit_article_claims(text,self.ledger)['findings']])
 def test_direct_negation_stays_negative(self):
  for text in ['1.62不是每个人的硬阈值。','并非所有人必须达到1.62。']:
   self.assertNotIn('possible_individual_threshold_overreach',[f['code'] for f in audit_article_claims(text,self.ledger)['findings']])

if __name__=='__main__':unittest.main()
