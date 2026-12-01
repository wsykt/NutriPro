"""Model plans are bounded, evidence-linked proposals; invalid plans require no extra cloud call."""
from copy import deepcopy
import json
import contextlib
import io
from pathlib import Path
import unittest
from unittest.mock import patch
import pipeline_v32 as pipeline
from services.article_claims import build_claim_ledger
from services.article_plan import build_plan_seed,parse_plan,validate_plan

class ArticlePlanTest(unittest.TestCase):
 def setUp(self):
  self.ledger=build_claim_ledger([],'增肌蛋白质','健身人群')
  self.sources=[{'pmid':'123','title':'Protein exercise','content':'Participants performed resistance exercise. '*8}]
  self.seed,self.catalog=build_plan_seed([],self.sources,self.ledger,'增肌蛋白质','健身人群')
 def test_seed_is_valid_and_input_is_unchanged(self):
  before=deepcopy(self.sources)
  self.assertEqual([],validate_plan(self.seed,self.seed));self.assertEqual(before,self.sources)
 def test_unknown_source_or_claim_is_not_accepted(self):
  for key,value in [('source_ids','PMID:999'),('claim_ids','invented')]:
   plan=deepcopy(self.seed);plan['sections'][0][key]=[value]
   self.assertIn('unknown_'+key,validate_plan(plan,self.seed))
 def test_model_cannot_remove_population_boundary(self):
  plan=deepcopy(self.seed);plan['scope_text']='适合所有人'
  self.assertIn('scope_text_changed',validate_plan(plan,self.seed))
 def test_invalid_json_uses_seed_without_model_repair(self):
  plan,report=parse_plan('I cannot provide JSON',self.seed)
  self.assertEqual(self.seed,plan);self.assertEqual('deterministic_fallback',report['origin'])
 def test_section_order_and_missing_evidence_cannot_change(self):
  plan=deepcopy(self.seed);plan['sections'].reverse()
  self.assertIn('invalid_section_order',validate_plan(plan,self.seed))
  plan=deepcopy(self.seed);plan['missing_evidence']=[]
  self.assertIn('missing_evidence_changed',validate_plan(plan,self.seed))
 def test_extra_model_fields_are_not_new_evidence(self):
  plan=deepcopy(self.seed);plan['invented_source_text']='unsupported claim'
  self.assertIn('unexpected_plan_fields',validate_plan(plan,self.seed))
 def test_boolean_schema_version_is_not_integer_version(self):
  plan=deepcopy(self.seed);plan['schema_version']=True
  self.assertIn('invalid_schema_type',validate_plan(plan,self.seed))
 def test_json_code_fence_is_accepted(self):
  plan,report=parse_plan('```json\n'+json.dumps(self.seed,ensure_ascii=False)+'\n```',self.seed)
  self.assertEqual(self.seed,plan);self.assertTrue(report['model_plan_accepted'])
 def test_no_local_model_does_not_spend_cloud_on_plan(self):
  with patch.object(pipeline,'call_cloud',side_effect=AssertionError('No paid planning')):
   plan,report=pipeline.stage1_build_plan([],self.sources,self.ledger,'健身人群','增肌蛋白质',False,None,{})
  self.assertEqual('local_model_unavailable',report['errors'][0])
 def test_stage2_receives_format_and_plan_not_fake_initial_article(self):
  capture={}
  def cloud(prompt,*args,**kwargs):capture['prompt']=prompt;return 'fixture'
  with patch.object(pipeline,'call_cloud',side_effect=cloud),contextlib.redirect_stdout(io.StringIO()):
   pipeline.stage2_expand(json.dumps(self.seed),self.sources,'健身人群','增肌蛋白质',{},article_plan=self.seed)
  self.assertIn('结构化写作计划（不是初稿或证据）',capture['prompt'])
  self.assertIn('【#COMMON_BEGIN#】',capture['prompt'])
  self.assertNotIn('严禁修改、打乱、新增、删减原有文章框架',capture['prompt'])
 def test_failed_drafting_cannot_fall_back_to_plan_json(self):
  with contextlib.ExitStack() as stack:
   doubles={'check_ollama':(False,None),'retrieve_from_kb':[],
    'gate3_kb_preprocess':([] ,{'original':0,'after_dedup':0,'after_screen':0,'dropped':[]}),
    'resolve_pubmed_keywords':(['fixture'],False),'search_literature_online':(self.sources,'fixture'),
    'gate2_topic_filter':(self.sources,[]),'supplement_core_evidence':(self.sources,{'status':'fixture'}),'stage1_build_plan':(self.seed,{'origin':'fixture'}),'stage2_expand':None}
   for name,value in doubles.items():stack.enter_context(patch.object(pipeline,name,return_value=value))
   stack.enter_context(patch.object(pipeline.time,'sleep'));stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
   with self.assertRaisesRegex(ValueError,'drafting_failed_no_fallback'):
    pipeline.run_pipeline('健身人群','健身人群','增肌蛋白质',[])

if __name__=='__main__':unittest.main()
