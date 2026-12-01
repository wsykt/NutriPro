"""Real planning control-flow with offline doubles must preserve paid output on later failure."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import pipeline_v32 as pipeline
from services.article_checkpoints import new_run,save

class ArticleCheckpointTest(unittest.TestCase):
 def fixture(self,folder,draft,stage3_failure=False,report_failure=False):
  stack=contextlib.ExitStack();self.addCleanup(stack.close)
  source={'pmid':'123','title':'Protein exercise','content':'Participants performed resistance exercise. '*8}
  doubles={'check_ollama':(False,None),'retrieve_from_kb':[],
   'gate3_kb_preprocess':([] ,{'original':0,'after_dedup':0,'after_screen':0,'dropped':[]}),
   'resolve_pubmed_keywords':(['fixture'],False),'search_literature_online':([source],'fixture'),
   'gate2_topic_filter':([source],[]),'supplement_core_evidence':([source],{'status':'fixture'}),'stage2_expand':draft,
   'verify_pmids_in_article':(draft,{'total':4,'verified':4,'fake':[]}),
   'standardize_references':draft}
  for name,value in doubles.items():stack.enter_context(patch.object(pipeline,name,return_value=value))
  stack.enter_context(patch.object(pipeline,'OUTPUT_DIR',folder));stack.enter_context(patch.object(pipeline.time,'sleep'))
  stack.enter_context(patch.object(pipeline,'call_cloud',side_effect=AssertionError('Unexpected extra cloud call')))
  stack.enter_context(patch.object(pipeline,'call_ollama',side_effect=AssertionError('Local unavailable')))
  stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
  if stage3_failure:stack.enter_context(patch.object(pipeline,'stage3_validate',side_effect=RuntimeError('validator failed')))
  if report_failure:stack.enter_context(patch.object(pipeline,'open',create=True,side_effect=OSError('report failed')))
 def draft(self):return (Path(__file__).resolve().parents[3]/'docs/samples/母稿-增肌蛋白质-修订V3-待审.md').read_text(encoding='utf-8')
 def test_new_plan_path_completes_without_legacy_branch_variable(self):
  with tempfile.TemporaryDirectory() as tmp:
   self.fixture(tmp,self.draft());result=pipeline.run_pipeline('健身人群','健身人群','增肌蛋白质',[])
   self.assertEqual('evidence_plan_then_single_draft',result['generation_strategy'])
   checkpoint=Path(result['checkpoint_path'])
   self.assertTrue((checkpoint/'validated-result.json').exists())
   self.assertEqual('validated',json.loads((checkpoint/'state.json').read_text())['status'])
 def test_validation_failure_does_not_lose_model_text(self):
  with tempfile.TemporaryDirectory() as tmp:
   self.fixture(tmp,self.draft(),stage3_failure=True)
   with self.assertRaisesRegex(RuntimeError,'validator failed'):pipeline.run_pipeline('健身人群','健身人群','增肌蛋白质',[])
   folder=next(Path(tmp).glob('run-*'))
   self.assertEqual(self.draft(),(folder/'raw-draft.md').read_text(encoding='utf-8'))
 def test_report_failure_has_recoverable_validated_result(self):
  with tempfile.TemporaryDirectory() as tmp:
   self.fixture(tmp,self.draft(),report_failure=True)
   with self.assertRaisesRegex(OSError,'report failed'):pipeline.run_pipeline('健身人群','健身人群','增肌蛋白质',[])
   folder=next(Path(tmp).glob('run-*'))
   recovered=json.loads((folder/'validated-result.json').read_text(encoding='utf-8'))
   self.assertTrue(recovered['article'].startswith('【#META#】'))
   self.assertTrue(recovered['validation']['claim_requires_review'])
   self.assertEqual(self.draft(),(folder/'raw-draft.md').read_text(encoding='utf-8'))
 def test_no_draft_has_explicit_failure_not_published_plan(self):
  with tempfile.TemporaryDirectory() as tmp:
   self.fixture(tmp,None)
   with self.assertRaisesRegex(ValueError,'drafting_failed') as error:pipeline.run_pipeline('健身人群','健身人群','增肌蛋白质',[])
   folder=Path(error.exception.checkpoint_path)
   self.assertEqual('draft_failed',json.loads((folder/'state.json').read_text())['status'])
   self.assertFalse((folder/'raw-draft.md').exists())
 def test_checkpoint_path_cannot_escape_run_folder(self):
  with tempfile.TemporaryDirectory() as tmp:
   folder=new_run(tmp)
   with self.assertRaises(ValueError):save(folder,'../escape.json',{})

 def test_complete_input_context_and_report_are_per_run(self):
  with tempfile.TemporaryDirectory() as tmp:
   self.fixture(tmp,self.draft())
   dataset={'dataset_id':'food-dataset:fixture','basis':'每100克可食部','rows':[]}
   first=pipeline.run_pipeline('健身人群','健身人群','增肌蛋白质',[],correction_feedback='保留边界',food_dataset=dataset)
   second=pipeline.run_pipeline('健身人群','健身人群','增肌蛋白质',[])
   self.assertNotEqual(first['output_file'],second['output_file'])
   folder=Path(first['checkpoint_path']);context=json.loads((folder/'inputs.json').read_text(encoding='utf-8'))
   self.assertEqual(dataset,context['food_dataset'])
   self.assertEqual('保留边界',context['correction_feedback'])
   self.assertEqual('健身人群',context['group'])
   self.assertTrue(context['planning'])
   self.assertEqual(folder,Path(first['output_file']).parent)
   self.assertEqual(folder.name,first['checkpoint_id'])
   self.assertEqual(64,len(first['input_sha256']))
 def test_plan_failure_has_checkpoint_and_failure_stage(self):
  with tempfile.TemporaryDirectory() as tmp:
   self.fixture(tmp,self.draft())
   with patch.object(pipeline,'stage1_build_plan',side_effect=RuntimeError('plan failed')):
    with self.assertRaisesRegex(RuntimeError,'plan failed') as error:pipeline.run_pipeline('健身人群','健身人群','增肌蛋白质',[])
   folder=Path(error.exception.checkpoint_path)
   state=json.loads((folder/'state.json').read_text())
   self.assertEqual('failed',state['status'])
   self.assertEqual('evidence_ready',state['failed_stage'])
 def test_validation_error_exposes_saved_output_without_regeneration(self):
  with tempfile.TemporaryDirectory() as tmp:
   self.fixture(tmp,self.draft(),stage3_failure=True)
   with self.assertRaises(RuntimeError) as error:pipeline.run_pipeline('健身人群','健身人群','增肌蛋白质',[])
   folder=Path(error.exception.checkpoint_path)
   self.assertTrue((folder/'raw-draft.md').exists())
   self.assertEqual('draft_received',json.loads((folder/'state.json').read_text())['failed_stage'])

if __name__=='__main__':unittest.main()
