import json
import unittest
from services.article_plan import BOUNDARY
from services.article_scope import ensure_shared_scope
from services.article_claims import PROFILE,build_claim_ledger,check_core_claim_charts,normalize_core_claim_charts
from services.article_paragraphs import paragraph_claim_report

class ArticleScopeTest(unittest.TestCase):
 def setUp(self):self.ledger=build_claim_ledger([],'增肌蛋白质','健身人群');self.plan={'scope_text':BOUNDARY}
 def test_deep_only_warning_is_promoted_to_shared_editorial_scope(self):
  article='【#ALL_INTRO#】引言\n【#COMMON_BEGIN#】正文\n【#COMMON_END#】\n【#DEEP_PLUS_BEGIN#】'+BOUNDARY
  changed,report=ensure_shared_scope(article,self.plan,True)
  self.assertTrue(report['applied']);self.assertIn(BOUNDARY,changed.split('【#COMMON_BEGIN#】')[0])
  self.assertFalse(paragraph_claim_report(changed,self.ledger)['view_scope_report']['findings'])
 def test_scope_insertion_is_idempotent(self):
  article='【#ALL_INTRO#】引言\n【#COMMON_BEGIN#】正文\n【#COMMON_END#】'
  first,_=ensure_shared_scope(article,self.plan,True);second,report=ensure_shared_scope(first,self.plan,True)
  self.assertEqual(first,second);self.assertFalse(report['applied'])
 def test_other_topics_not_forced_to_adult_protein_scope(self):
  article='儿童营养'
  self.assertEqual(article,ensure_shared_scope(article,self.plan,False)[0])
 def test_duplicate_markers_not_silently_repaired(self):
  article='【#ALL_INTRO#】【#ALL_INTRO#】【#COMMON_BEGIN#】【#COMMON_END#】'
  changed,report=ensure_shared_scope(article,self.plan,True)
  self.assertEqual(article,changed);self.assertEqual('ambiguous_mother_structure',report['status'])
 def chart(self,label='去脂体重折点',source='PMID:28698222'):
  return '```chart\ntype: range\ntitle: 蛋白质图\nunit: g/kg/day\nbasis: 每日\nsource: '+source+'\n参考 | 1.4 | 2.0\n'+label+' | 1.62 | 1.62\n```'
 def test_mixed_statistical_roles_require_supported_chart_contract(self):
  self.assertTrue(check_core_claim_charts(self.chart(),self.ledger))
 def bound_ledger(self):
  config=json.loads(PROFILE.read_text(encoding='utf-8'))
  return build_claim_ledger([{'pmid':c['source_pmid'],'content':' '.join(c['source_fragments'])} for c in config['claims']],'增肌蛋白质','健身人群')
 def test_exact_bound_values_become_table_without_changing_numbers(self):
  text=self.chart(source='PMID:28642676; PMID:28698222')
  changed,report=normalize_core_claim_charts(text,self.bound_ledger())
  self.assertEqual(1,report['transformed']);self.assertNotIn('```chart',changed)
  self.assertIn('1.4—2.0',changed);self.assertIn('1.62',changed);self.assertIn('非个人阈值',changed)
 def test_unbound_or_changed_values_not_auto_transformed(self):
  text=self.chart(source='PMID:28642676; PMID:28698222')
  self.assertEqual(text,normalize_core_claim_charts(text,self.ledger)[0])
  modified=text.replace('1.62 | 1.62','2.2 | 2.2')
  self.assertEqual(modified,normalize_core_claim_charts(modified,self.bound_ledger())[0])
 def test_table_conversion_is_idempotent(self):
  first,_=normalize_core_claim_charts(self.chart(source='PMID:28642676; PMID:28698222'),self.bound_ledger())
  second,report=normalize_core_claim_charts(first,self.bound_ledger())
  self.assertEqual(first,second);self.assertEqual(0,report['transformed'])
 def test_same_kind_ranges_not_rejected(self):
  self.assertFalse(check_core_claim_charts(self.chart(label='固定参考').replace('1.62 | 1.62','1.5 | 1.9'),self.ledger))
 def test_unit_spelling_variants_are_format_not_semantic(self):
  """实测样本把 g/kg/day 写成「g/kg体重/天」，不能因此让转换静默失效"""
  from services.article_claims import canonical_unit
  for raw in ('g/kg/day','g/kg/d','g/kg/天','g/kg/日','g/kg体重/天','g/kg体重/日'):
   self.assertEqual('g/kg/day',canonical_unit(raw))
 def test_chinese_weight_unit_still_converts_claim_chart(self):
  text=self.chart(source='PMID:28642676; PMID:28698222').replace('unit: g/kg/day','unit: g/kg体重/天')
  changed,report=normalize_core_claim_charts(text,self.bound_ledger())
  self.assertEqual(1,report['transformed']);self.assertNotIn('```chart',changed)

if __name__=='__main__':unittest.main()
