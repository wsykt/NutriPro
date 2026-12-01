"""A-stage offline tests. Synthetic abstracts exercise selection, not medical conclusions."""
from copy import deepcopy
import contextlib
import io
import sys
import types
import unittest
from unittest.mock import patch
import pipeline_v32 as pipeline
from services.article_materials import build_evidence_pack,filter_for_article,source_excerpt

class ArticleMaterialsTest(unittest.TestCase):
 def abstract(self):
  return 'Background: '+('Background sentence. '*60)+'Methods: Adults undertook resistance training. Results: RESULT_AT_END was observed. Conclusions: CONCLUSION_AT_END needs qualification. Limitations: LIMIT_AT_END is uncertain.'
 def test_results_conclusions_limits_survive_budget(self):
  excerpt,report=source_excerpt({'content':self.abstract()},500)
  for word in ('RESULT_AT_END','CONCLUSION_AT_END','LIMIT_AT_END','Adults'):self.assertIn(word,excerpt)
  self.assertLessEqual(len(excerpt),500);self.assertTrue(report['truncated'])
 def test_html_headings_preserved(self):
  text='<h4>Methods</h4><p>Adults trained.</p><h4>Results</h4><p>Outcome changed.</p><h4>Conclusions</h4><p>Interpret cautiously.</p>'
  excerpt,report=source_excerpt({'content':text},1000)
  self.assertIn('conclusions',report['sections_present']);self.assertIn('Interpret cautiously.',excerpt);self.assertNotIn('<h4>',excerpt)
 def test_unstructured_abstract_keeps_opening_and_tail(self):
  text='OPENING describes participants. '+('Middle context. '*60)+'TAIL warns about generalization.'
  excerpt,report=source_excerpt({'content':text},200)
  self.assertIn('OPENING',excerpt);self.assertIn('TAIL',excerpt)
  self.assertEqual('unstructured_opening_and_tail',report['mode'])
 def test_does_not_cut_decimal_or_critical_sentence(self):
  with self.assertRaisesRegex(ValueError,'critical_section'):
   source_excerpt({'content':'Background: '+('B '*200)+'Results: '+('Long '+('x'*400))+' 1.62 units. Conclusions: Cautious.'},200)
 def test_pack_has_total_budget_preserves_original_and_hash(self):
  rows=[{'pmid':str(i),'content':self.abstract()} for i in range(4)];before=deepcopy(rows)
  pack=build_evidence_pack(rows,total_budget=2400,per_source_limit=1000)
  self.assertEqual(rows,before);self.assertLessEqual(pack['report']['selected_characters'],2400)
  self.assertEqual(rows[0]['content'],pack['records'][0]['content'])
  self.assertEqual(64,len(pack['records'][0]['excerpt_report']['source_sha256']))
 def test_bad_budget_fails_before_generation(self):
  with self.assertRaisesRegex(ValueError,'too_many_sources'):build_evidence_pack([{'content':'A'}]*10,total_budget=100)
 def test_protein_profile_rejects_creatine_and_old_age_title(self):
  rows=[{'title':'Protein supplementation and resistance training','content':'Adults trained.'},
        {'title':'Creatine supplementation in sport','content':'Protein was discussed.'},
        {'title':'Protein and exercise with aging','content':'Older adults trained.'}]
  for audience in ('健身人群','健身用户','运动人群'):
   kept,report=filter_for_article(rows,'增肌蛋白质摄入',audience)
   self.assertEqual([rows[0]],kept);self.assertEqual(2,len(report['dropped']))
 def test_local_population_metadata_is_not_ignored(self):
  rows=[{'title':'Protein and exercise','content':'Exercise and protein evidence.','group':'老年人'}]
  kept,report=filter_for_article(rows,'增肌蛋白质','健身人群')
  self.assertEqual([],kept);self.assertEqual('explicit_population_requires_separate_scope',report['dropped'][0]['reason'])
 def test_fitness_alias_reaches_vector_population_filter(self):
  capture={}
  def search(query,**kwargs):capture.update(kwargs);return []
  module=types.ModuleType('vector.retriever');module.retriever=types.SimpleNamespace(hybrid_retrieve=search)
  with patch.dict(sys.modules,{'vector.retriever':module}),contextlib.redirect_stdout(io.StringIO()):
   report={};pipeline.retrieve_from_kb('蛋白质','健身人群',diagnostics=report)
  self.assertEqual('健身人群',capture['target_crowd']);self.assertEqual('no_matches',report['status'])
 def test_creatine_topic_is_not_subject_to_protein_rules(self):
  rows=[{'title':'Creatine supplementation in sport','content':'Details'}]
  kept,report=filter_for_article(rows,'肌酸运动补充','健身人群')
  self.assertEqual(rows,kept);self.assertFalse(report['configured'])
 def test_unknown_topic_is_explicit_not_silently_validated(self):
  _,report=filter_for_article([{'title':'Example'}],'血糖管理','糖尿病患者')
  self.assertEqual('unconfigured',report['profile']);self.assertFalse(report['clinical_review_complete'])
 def test_actual_stage2_prompt_contains_tail_not_first_300_only(self):
  row={'pmid':'123','title':'Protein and resistance exercise','content':self.abstract()};captured={}
  def cloud(prompt,*args,**kwargs):captured['prompt']=prompt;return 'fixture'
  with patch.object(pipeline,'call_cloud',side_effect=cloud),contextlib.redirect_stdout(io.StringIO()):
   pipeline.stage2_expand('framework',[row],'健身人群','增肌蛋白质',{})
  self.assertIn('CONCLUSION_AT_END',captured['prompt']);self.assertIn('LIMIT_AT_END',captured['prompt'])
  self.assertIn('选文报告',captured['prompt'])
 def test_europepmc_keeps_source_beyond_1000(self):
  text=self.abstract()+' END_OF_SOURCE'
  payload={'resultList':{'result':[{'pmid':'123','title':'Protein exercise','abstractText':text}]}}
  with patch.object(pipeline,'_fetch_json',return_value=(payload,None)):
   rows,ok,_=pipeline.search_europepmc_online('fixture')
  self.assertTrue(ok);self.assertEqual(text,rows[0]['content'])
 def test_source_diagnostics_distinguish_outage_from_no_matches(self):
  names=('search_pubmed_online','search_europepmc_online','search_semanticscholar_online','search_crossref_online')
  for response,expected in [(([],False,'unavailable'),'unavailable'),(([],True,None),'no_usable_content')]:
   with contextlib.ExitStack() as stack:
    for name in names:stack.enter_context(patch.object(pipeline,name,return_value=response))
    stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
    report={};pipeline.search_literature_online('fixture',diagnostics=report)
   self.assertEqual(expected,report['status']);self.assertEqual(4,len(report['attempts']))
 def test_local_retrieval_reports_failure_instead_of_empty_matches(self):
  with patch.dict(sys.modules,{'vector.retriever':None}),contextlib.redirect_stdout(io.StringIO()):
   report={};self.assertEqual([],pipeline.retrieve_from_kb('fixture','健身人群',diagnostics=report))
  # 2026-11-14：检索契约把"依赖/模型不可用"单列为 unavailable（仍不是"没有知识"）。
  self.assertEqual('unavailable',report['status']);self.assertEqual('ModuleNotFoundError',report['error_type'])

if __name__=='__main__':unittest.main()
