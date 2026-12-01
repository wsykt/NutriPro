"""Durability and publication-boundary regression tests; no model/vector runtime needed."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch, Mock
from kb_forge.improvement import ImprovementStore
from kb_forge.shadow_retrieval import ShadowRetriever
from services.mode_router import ModeRouter
from contextlib import closing


def entry(id_='candidate', text='减少钠摄入的官方来源概述，需要核对适用人群与条件。'):
    return {'id':id_, 'version':1, 'kind':'source_excerpt', 'title':'钠摄入', 'text':text,
        'content_hash':hashlib.sha256(text.encode()).hexdigest(), 'source_url':'https://example.org/source',
        'source_id':'official', 'review_status':'pending_review','derived_from':[]}


def retriever(status='pending_review'):
    item=entry()
    return ShadowRetriever([{'document_id':item['id'],'collection_name':'v2_review_batch','source_id':'official',
        'chunk_id':'c','review_status':status,'source_status':status,'role':'evidence_candidate',
        'locator':'url:'+item['source_url'],'original_document':item['text'],'metadata_json':json.dumps(item)}])


class ImprovementTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'ledger.db';self.store=ImprovementStore(self.path)
        self.cases=[{'id':'sodium','query':'钠摄入','relevant_ids':['candidate']}]

    def run_cycle(self, entries=None, cases=None, status='pending_review'):
        return self.store.run(entries if entries is not None else [entry()], cases if cases is not None else self.cases,
                              retriever(status), {'test':True})

    def test_snapshot_does_not_create_database(self):
        self.assertEqual(self.store.snapshot()['reason'],'not_run');self.assertFalse(self.path.exists())

    def test_rerun_is_idempotent_and_durable_after_reopening(self):
        first=self.run_cycle();second=self.run_cycle()
        self.assertEqual(first['candidates_added'],1);self.assertEqual(second['candidates_added'],0)
        self.assertEqual(second['candidates_unchanged'],1)
        result=ImprovementStore(self.path).snapshot()
        self.assertEqual(result['candidate_versions'],1);self.assertEqual(result['last_run']['status'],'completed')
        self.assertEqual(result['last_completed_report']['awaiting_evidence_review'],1)
        self.assertFalse(result['automatic_publication']);self.assertFalse(result['live_index_written'])

    def test_missing_relevant_hit_is_not_disguised_as_review_success(self):
        report=self.run_cycle(cases=[{'id':'missing','query':'糖尿病膳食','relevant_ids':['missing']}])
        self.assertEqual(report['retrieval_gaps'],1);self.assertEqual(report['awaiting_evidence_review'],0)

    def test_version_conflict_rolls_back_whole_candidate_commit_and_is_recorded(self):
        self.run_cycle();changed=entry();changed['source_url']='https://example.org/changed'
        with self.assertRaisesRegex(ValueError,'candidate_version_conflict'):
            self.run_cycle(entries=[entry('new-before-conflict'),changed])
        snapshot=self.store.snapshot()
        self.assertEqual(snapshot['candidate_versions'],1);self.assertEqual(snapshot['last_run']['status'],'failed')
        self.assertEqual(snapshot['last_completed_report']['candidates_added'],1)

    def test_explicit_new_version_retains_previous_metadata(self):
        self.run_cycle();new=entry();new['version']=2;new['limitations']='新增适用限制'
        self.run_cycle(entries=[new]);self.assertEqual(self.store.snapshot()['candidate_versions'],2)
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM improvement_candidate WHERE version=1').fetchone()[0],1)

    def test_exact_text_duplicate_is_flagged_but_never_merged(self):
        second=entry('other-source');second['source_url']='https://another.example.org/source'
        report=self.run_cycle(entries=[entry(),second])
        self.assertEqual(report['exact_duplicate_groups'][0]['records'],2)
        self.assertEqual(self.store.snapshot()['candidate_versions'],2)

    def test_duplicate_case_labels_fail_and_leave_previous_success_visible(self):
        self.run_cycle()
        with self.assertRaises(ValueError):self.run_cycle(cases=self.cases*2)
        self.assertEqual(self.store.snapshot()['last_run']['status'],'failed')
        self.assertEqual(self.store.snapshot()['last_completed_report']['cases'],1)

    def test_gap_snapshot_updates_after_strict_evidence_exists(self):
        self.run_cycle();self.run_cycle(status='approved')
        snapshot=self.store.snapshot()
        self.assertEqual(snapshot['findings'],[])
        self.assertEqual(snapshot['last_completed_report']['awaiting_evidence_review'],0)

    def test_generated_content_is_fingerprinted_without_storing_private_text(self):
        text='患者：张伟，手机13800138000，糖尿病相关建议仅供测试。'
        for _ in range(2):self.store.record_generation('qa',text,'C_direct')
        with closing(sqlite3.connect(self.path)) as conn, conn:
            self.assertEqual(conn.execute('SELECT COUNT(*),MAX(occurrences) FROM generation_signal').fetchone(),(1,2))
            self.assertNotIn('13800138000','\n'.join(conn.iterdump()))
        self.assertFalse(self.store.record_generation('article',text,'C_direct')['ingested'])

    def test_watch_skips_identical_inputs_but_rechecks_changed_case_file(self):
        from scripts.run_knowledge_cycle import run_once
        from scripts.build_kb_shadow_registry import build
        batch_dir=Path(self.tmp.name)/'batches';batch_dir.mkdir()
        (batch_dir/'batch.json').write_text(json.dumps({'entries':[entry()]}))
        cases_path=Path(self.tmp.name)/'cases.json';cases_path.write_text(json.dumps({'cases':self.cases}))
        shadow=Path(self.tmp.name)/'shadow'
        build([{'collection':'v2_review_batch','id':'candidate','document':entry()['text'],'metadata':entry()}],shadow)
        registry=shadow/'registry.sqlite3'
        self.store.record_generation('qa','用于测试仅有生成信号但尚无验证任务时也能启动循环。','C_direct')
        first=run_once(registry,cases_path,self.path,batch_dir,skip_unchanged=True)
        self.assertEqual(first['candidates_added'],1)
        self.assertEqual(run_once(registry,cases_path,self.path,batch_dir,skip_unchanged=True)['reason'],'unchanged_inputs')
        cases_path.write_text(json.dumps({'cases':[{'id':'new','query':'未覆盖疾病','relevant_ids':['missing']}]}))
        changed=run_once(registry,cases_path,self.path,batch_dir,skip_unchanged=True)
        self.assertEqual(changed['retrieval_gaps'],1);self.assertEqual(changed['candidates_added'],0)

    def test_new_batch_enters_preview_without_changing_the_base_registry(self):
        from scripts.run_knowledge_cycle import run_once
        from scripts.build_kb_shadow_registry import build
        folder=Path(self.tmp.name);batch_dir=folder/'batches';batch_dir.mkdir()
        new=entry('new-topic','儿童体重评估必须核对适用年龄及生长参照，不能套用成人界限。')
        (batch_dir/'new.json').write_text(json.dumps({'entries':[new]}))
        cases_path=folder/'cases.json';cases_path.write_text(json.dumps({'cases':[{'id':'child','query':'儿童体重生长参照','relevant_ids':['new-topic']}]}))
        build([{'collection':'v2_review_batch','id':'candidate','document':entry()['text'],'metadata':entry()}],folder/'shadow')
        registry=folder/'shadow/registry.sqlite3';before=registry.read_bytes()
        result=run_once(registry,cases_path,self.path,batch_dir)
        self.assertEqual(result['awaiting_evidence_review'],1);self.assertEqual(result['retrieval_gaps'],0)
        self.assertEqual(registry.read_bytes(),before)

    def test_source_deficit_is_detected_from_actual_registry_not_only_gold_cases(self):
        r=retriever();r.rows[0]['locator']=None
        result=self.store.run([entry()],self.cases,r,{'test':True})
        self.assertEqual(result['source_audit']['records_without_locator'],1)
        reasons={finding['reason'] for finding in self.store.snapshot()['findings']}
        self.assertIn('source_locator_missing',reasons)

    def test_preflight_failure_is_persisted_without_exposing_file_paths(self):
        from scripts.run_knowledge_cycle import run_once
        with self.assertRaises(FileNotFoundError):
            run_once(Path(self.tmp.name)/'missing-shadow.db',Path(self.tmp.name)/'missing-cases.json',
                     self.path,Path(self.tmp.name)/'missing-batches')
        snapshot=self.store.snapshot()
        self.assertEqual(snapshot['last_run']['status'],'failed')
        self.assertEqual(snapshot['last_run']['error_code'],'FileNotFoundError')
        self.assertEqual(snapshot['candidate_versions'],0)
        self.assertNotIn(self.tmp.name,json.dumps(snapshot))

    def test_mode_router_cannot_call_live_ingest_merge_or_legacy_fallback(self):
        router=ModeRouter();router._auto_ingest=True;router._retriever=Mock();router._llm=Mock()
        router._dedup_service=Mock();router._ingest_c_result_legacy=Mock(side_effect=AssertionError('must not call'))
        with patch.dict(os.environ, {'KB_IMPROVEMENT_DB':str(self.path)}):
            result=router._ingest_c_result('qa','一段足够长的生成回答，不应成为自动发布的知识依据。','C_fallback',
                                          question='个人问题',user_profile={'private':'not stored'})
        self.assertFalse(result['ingested']);self.assertEqual(result['action'],'review_signal_recorded')
        router._retriever.add.assert_not_called();router._dedup_service.check_and_ingest.assert_not_called()
        router._ingest_c_result_legacy.assert_not_called()
        with patch('kb_forge.improvement.ImprovementStore.record_generation',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):router._ingest_c_result('qa','足够长的内容用于测试磁盘满后不允许降级写正式库。','C_direct')
        router._ingest_c_result_legacy.assert_not_called()


if __name__=='__main__':unittest.main()
