import unittest
from services.article_medical_review import review_medical_interpretation,equal_split_check

class MedicalReviewTest(unittest.TestCase):
 def sources(self):return [
  {'pmid':'42867412','content':'Protein ranges 1.6-2.2 g/kg BW and 1.9-3.2 g/kg BW. Meal guidance during sustained energy deficits.'},
  {'pmid':'42828502','content':'The absence of direct assessments of recovery or performance limits inference.'}]
 def review(self,text):
  return review_medical_interpretation('【#COMMON_BEGIN#】\n'+text+'\n【#COMMON_END#】\n【#REF_LIST#】\n[2] Study PMID:42867412\n[4] Study PMID:42828502',self.sources(),'增肌蛋白质','健身人群')
 def codes(self,text):return {f['code'] for f in self.review(text)['findings']}
 def test_actual_source_range_omission_flagged(self):
  self.assertIn('source_dose_ranges_omitted_from_interpretation',self.codes('该声明并未给出统一的更高数值[2]。'))
 def test_negated_missing_number_claim_is_not_flagged(self):
  self.assertNotIn('source_dose_ranges_omitted_from_interpretation',self.codes('该声明并非“没有给出数值”，而是按人群给出区间[2]。'))
 def test_condition_cannot_be_removed_from_meal_claim(self):
  self.assertIn('meal_frequency_condition_needs_review',self.codes('所有训练者至少三餐[2]。'))
  self.assertNotIn('meal_frequency_condition_needs_review',self.codes('在持续能量缺口下，运动人群至少三次富含蛋白的进餐可能有益[2]。'))
 def test_no_metabolic_fate_inference_from_plateau(self):
  self.assertIn('metabolic_fate_not_established_by_ffm_plateau',self.codes('超出部分被当作能量消耗，而不是变成肌肉。'))
  self.assertNotIn('metabolic_fate_not_established_by_ffm_plateau',self.codes('不能据此认定超出部分当作能量消耗而不是变成肌肉。'))
 def test_unmeasured_portions_do_not_guarantee_target(self):
  codes=self.codes('一份食物相当于一掌心肉或一杯奶。每餐一到两份，全天自然达到参考区间。')
  self.assertIn('unmeasured_food_portion_equivalence',codes);self.assertIn('portion_count_does_not_guarantee_daily_target',codes)
 def test_arithmetic_meal_ranges_are_not_equivalent(self):
  report=equal_split_check(70,[1.4,2.0],[3,4],[25,40])
  self.assertFalse(report['stated_bounds_cover_all_splits']);self.assertAlmostEqual(140/3,report['equal_split_grams']['3'][1])
  self.assertEqual([24.5,35.0],report['equal_split_grams']['4'])
 def test_effect_modifier_not_prescriptive_upper_range(self):
  self.assertIn('moderator_association_not_a_dose_prescription',self.codes('训练多年的人应保持区间上端。'))
 def test_biomarkers_not_direct_recovery(self):
  self.assertIn('biomarkers_do_not_establish_recovery_benefit',self.codes('鹰嘴豆水解物证实可以改善恢复[4]。'))
  self.assertNotIn('biomarkers_do_not_establish_recovery_benefit',self.codes('不能据此认为鹰嘴豆水解物可以改善恢复[4]。'))
 def test_unavailable_source_not_claimed_contradiction(self):
  r=review_medical_interpretation('该声明未给出数值[2]。',[],'增肌蛋白质','健身人群')
  self.assertFalse(r['source_conditions']['diet_has_dose_ranges']);self.assertFalse(r['clinical_review_complete'])
 def test_source_fact_without_findings_is_not_approval(self):
  r=self.review('记录食物实际份量。')
  self.assertFalse(r['findings']);self.assertTrue(r['requires_review']);self.assertFalse(r['automatic_publication_allowed'])
 def test_other_topics_explicitly_not_covered(self):
  r=review_medical_interpretation('补钙建议',[],'孕期补钙','孕妇')
  self.assertFalse(r['configured']);self.assertFalse(r['coverage_complete'])

 def test_negation_in_previous_sentence_does_not_hide_claim(self):
  self.assertIn('metabolic_fate_not_established_by_ffm_plateau',self.codes('不能据此确定个人需求。超出部分当作能量消耗，而不是变成肌肉。'))
 def test_contrast_clause_does_not_inherit_negation(self):
  self.assertIn('biomarkers_do_not_establish_recovery_benefit',self.codes('不能据此确定长期效果，但是鹰嘴豆水解物证实可以改善恢复[4]。'))
 def test_condition_in_previous_sentence_does_not_cover_universal_claim(self):
  self.assertIn('meal_frequency_condition_needs_review',self.codes('减脂时需要关注能量缺口。所有训练者至少三餐[2]。'))
 def test_reference_in_other_sentence_does_not_bind_claim(self):
  codes=self.codes('该声明介绍运动营养[2]。另一篇研究没有给出数值[4]。')
  self.assertNotIn('source_dose_ranges_omitted_from_interpretation',codes)
 def test_findings_slice_original_article_exactly(self):
  text='😀不能据此推断需求。超出部分当作能量消耗，而不是变成肌肉。'
  article='【#COMMON_BEGIN#】\n'+text+'\n【#COMMON_END#】'
  r=review_medical_interpretation(article,self.sources(),'增肌蛋白质','健身人群')
  self.assertTrue(r['findings'])
  for finding in r['findings']:
   self.assertEqual(finding['text'],article[finding['article_start']:finding['article_end']])
   self.assertNotIn('😀',finding['text'])
   raw=article.encode('utf-16-le')[finding['utf16_start']*2:finding['utf16_end']*2]
   self.assertEqual(finding['text'],raw.decode('utf-16-le'))
 def test_conflicting_pmid_contents_not_combined(self):
  sources=[{'pmid':'42867412','content':'Protein 1.6-2.2 g/kg.'},{'pmid':'42867412','content':'Other population protein 1.9-3.2 g/kg.'}]
  r=review_medical_interpretation('',sources,'增肌蛋白质','健身人群')
  self.assertFalse(r['source_conditions']['diet_has_dose_ranges'])
  self.assertEqual('conflicting_source_contents',r['source_issues'][0]['code'])
 def test_identical_source_duplicates_not_conflict(self):
  sources=self.sources();r=review_medical_interpretation('',sources+sources,'增肌蛋白质','健身人群')
  self.assertFalse(r['source_issues']);self.assertTrue(r['source_conditions']['diet_has_dose_ranges'])
 def test_duplicate_reference_number_never_last_wins(self):
  article='【#COMMON_BEGIN#】\n该声明未给出数值[2]。\n【#COMMON_END#】\n【#REF_LIST#】\n[2] A PMID:999\n[2] B PMID:42867412'
  r=review_medical_interpretation(article,self.sources(),'增肌蛋白质','健身人群')
  self.assertTrue(r['reference_issues']);self.assertFalse(r['findings'])
 def test_negated_guarantee_is_not_an_asserted_guarantee(self):
  self.assertNotIn('unsupported_practice_superlative',self.codes('不能保证增肌。'))
  self.assertIn('unsupported_practice_superlative',self.codes('不能保证增肌，但是这种方案保证增肌。'))
 def test_multiple_pmids_in_one_reference_ambiguous(self):
  article='【#REF_LIST#】\n[2] PMID:42867412 and PMID:999'
  r=review_medical_interpretation(article,self.sources(),'增肌蛋白质','健身人群')
  self.assertTrue(r['reference_issues']);self.assertTrue(r['requires_review'])

if __name__=='__main__':unittest.main()
