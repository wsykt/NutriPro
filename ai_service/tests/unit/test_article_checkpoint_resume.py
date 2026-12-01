import contextlib
from contextlib import closing
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT=Path(__file__).resolve().parents[2]/'scripts/pilot_article_upgrade.py'

class PilotResumeTest(unittest.TestCase):
 def setup_case(self,tmp):
  root=Path(tmp)/'ai_service';db=root.parent/'backend-health/data/health.db';db.parent.mkdir(parents=True)
  with closing(sqlite3.connect(db)) as conn, conn:conn.execute('create table article(id integer primary key, topic text, audience text)');conn.execute("insert into article values(74,'增肌蛋白质','健身人群')")
  previous={'id':74,'topic':'增肌蛋白质','audience':'健身人群'}
  pilot=root/'test_results/article_pilot/previous';checkpoint=pilot/'run-fixture';checkpoint.mkdir(parents=True)
  (pilot/'original.json').write_text(json.dumps(previous),encoding='utf-8')
  article='已完成验证的待审候选'
  ledger={'claims':[],'clinical_review_complete':False}
  result={'article':article,'claim_ledger':ledger,'validation':{'pass':True,'claim_requires_review':True},'paragraph_claim_report':{'article_sha256':hashlib.sha256(article.encode()).hexdigest(),'claim_ledger_sha256':hashlib.sha256(json.dumps(ledger,sort_keys=True,ensure_ascii=False).encode()).hexdigest()}}
  for name,data in [('inputs.json',{'topic':'增肌蛋白质'}),('state.json',{'status':'validated'}),('validated-result.json',result)]:
   (checkpoint/name).write_text(json.dumps(data),encoding='utf-8')
  spec=importlib.util.spec_from_file_location('pilot_resume_fixture',SCRIPT);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);module.ROOT=root
  return root,checkpoint,module,db
 def execute(self,module,checkpoint):
  with patch.object(sys,'argv',['pilot','--article-id','74','--resume-checkpoint',str(checkpoint)]),patch.dict(sys.modules,{'pipeline_v32':None}),contextlib.redirect_stdout(io.StringIO()):module.main()
 def test_resume_requires_no_model_import_and_preserves_database(self):
  with tempfile.TemporaryDirectory() as tmp:
   root,checkpoint,module,db=self.setup_case(tmp);before=db.read_bytes();self.execute(module,checkpoint)
   folders=[p for p in (root/'test_results/article_pilot').iterdir() if p.name!='previous'];self.assertEqual(1,len(folders))
   manifest=json.loads((folders[0]/'manifest.json').read_text(encoding='utf-8'))
   self.assertFalse(manifest['model_called']);self.assertEqual('candidate_needs_review',manifest['status']);self.assertEqual(before,db.read_bytes())
 def test_changed_original_rejected(self):
  with tempfile.TemporaryDirectory() as tmp:
   _,checkpoint,module,db=self.setup_case(tmp)
   with closing(sqlite3.connect(db)) as conn, conn:conn.execute("update article set topic='已变化' where id=74")
   with self.assertRaisesRegex(ValueError,'original_changed'):self.execute(module,checkpoint)
 def test_changed_evidence_context_rejected(self):
  with tempfile.TemporaryDirectory() as tmp:
   _,checkpoint,module,_=self.setup_case(tmp);path=checkpoint/'validated-result.json';data=json.loads(path.read_text());data['claim_ledger']['claims']=['changed'];path.write_text(json.dumps(data))
   with self.assertRaisesRegex(ValueError,'evidence_context_changed'):self.execute(module,checkpoint)
 def test_incomplete_checkpoint_not_recovered(self):
  with tempfile.TemporaryDirectory() as tmp:
   _,checkpoint,module,_=self.setup_case(tmp);(checkpoint/'state.json').write_text(json.dumps({'status':'draft_received'}))
   with self.assertRaisesRegex(ValueError,'not_validated'):self.execute(module,checkpoint)
 def test_tampered_candidate_rejected(self):
  with tempfile.TemporaryDirectory() as tmp:
   _,checkpoint,module,_=self.setup_case(tmp);path=checkpoint/'validated-result.json';data=json.loads(path.read_text());data['article']='changed';path.write_text(json.dumps(data))
   with self.assertRaisesRegex(ValueError,'article_changed'):self.execute(module,checkpoint)

 def test_new_checkpoint_input_digest_detects_food_context_changes(self):
  from services.article_checkpoints import fingerprint
  with tempfile.TemporaryDirectory() as tmp:
   _,checkpoint,module,_=self.setup_case(tmp)
   inputs={'topic':'增肌蛋白质','food_dataset':{'dataset_id':'approved-fixture'}}
   path=checkpoint/'validated-result.json';result=json.loads(path.read_text(encoding='utf-8'))
   result['input_sha256']=fingerprint(inputs);path.write_text(json.dumps(result),encoding='utf-8')
   (checkpoint/'inputs.json').write_text(json.dumps(inputs),encoding='utf-8')
   self.execute(module,checkpoint)
   inputs['food_dataset']['dataset_id']='changed'
   (checkpoint/'inputs.json').write_text(json.dumps(inputs),encoding='utf-8')
   with self.assertRaisesRegex(ValueError,'checkpoint_inputs_changed'):self.execute(module,checkpoint)

if __name__=='__main__':unittest.main()
