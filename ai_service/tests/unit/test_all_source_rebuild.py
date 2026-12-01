"""New-source expansion, usage isolation, and resumable batch safety."""
import hashlib,json
from pathlib import Path
import tempfile,unittest
from unittest.mock import patch
from jsonschema.exceptions import ValidationError
from kb_forge.source_rebuild import select_segments,load_sources
from kb_forge.shadow_retrieval import ShadowRetriever
from kb_forge.evidence_batch import load_batch
from scripts.build_kb_shadow_registry import source_locator
from scripts.rebuild_source_folder import run_all,sync_candidates
ROOT=Path(__file__).resolve().parents[2]


def entry(id_='one',version=1):
    text='预包装食品标准参考材料，应保留检测和标示前提，不得直接作为患者处方。'
    return {'id':id_,'version':version,'kind':'source_excerpt','title':'标准参考','text':text,
        'content_hash':hashlib.sha256(text.encode()).hexdigest(),'source_id':id_,'source_url':'',
        'source_file_sha256':'a'*64,'review_status':'pending_review','derived_from':['sha256:'+'a'*64],
        'document_class':'group_standard','retrieval_domains':['standards_reference']}


def row(id_,domain):
    item=entry(id_);item['retrieval_domains']=[domain]
    return {'document_id':id_,'collection_name':'v2_review_batch','source_id':id_,'chunk_id':id_,
        'review_status':'approved','source_status':'approved','role':'evidence_candidate',
        'locator':'pdf-sha256:'+'a'*64,'original_document':item['text'],'metadata_json':json.dumps(item)}


class AllSourceTests(unittest.TestCase):
    def test_new_pdf_can_have_no_legacy_segments(self):
        sources,_=load_sources(ROOT/'knowledge/sources/china-official-v1.json')
        self.assertEqual(select_segments([],sources['cnss-purine-026-2024'],allow_empty=True),[])
        with self.assertRaises(ValueError):select_segments([],sources['cnss-purine-026-2024'])

    def test_local_sources_require_valid_file_fingerprint_without_fabricated_url(self):
        schema=json.loads((ROOT/'knowledge/schema-v2.json').read_text())
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'batch.json';data=entry();path.write_text(json.dumps({'entries':[data]}))
            self.assertEqual(len(load_batch(path,schema)[0]),1)
            self.assertEqual(source_locator(data),'pdf-sha256:'+'a'*64)
            del data['source_file_sha256'];path.write_text(json.dumps({'entries':[data]}))
            with self.assertRaises(ValidationError):load_batch(path,schema)
        self.assertIsNone(source_locator({'source_file_sha256':'not-a-hash','source_url':''}))

    def test_body_mentioning_a_directory_is_not_removed_as_a_table_of_contents(self):
        from kb_forge.source_rebuild import build_pdf_candidates
        sources,_=load_sources(ROOT/'knowledge/sources/china-official-v1.json')
        source=sources['cn-nhc-diabetes-2023']
        text='合理选择食药物质，需要核对食药物质目录和适用条件，不能因为出现目录一词就丢弃整页正文。'
        result=build_pdf_candidates(source,[{'page':1,'text':text}],'b'*64)
        self.assertEqual(len(result['entries']),1);self.assertEqual(result['excluded_pages'],[])
        self.assertIn('食药物质目录',result['entries'][0]['text'])

    def test_reference_documents_do_not_enter_health_guidance_queries(self):
        r=ShadowRetriever([row('standard','standards_reference'),row('report','education_reference'),row('health','health_guidance')])
        self.assertEqual([h['id'] for h in r.search('标准参考')],['health'])
        self.assertEqual([h['id'] for h in r.search('标准参考',purpose='standards')],['standard'])
        self.assertEqual([h['id'] for h in r.search('标准参考',purpose='education')],['report'])
        self.assertFalse(r.search('标准参考',purpose='standards')[0]['usable_as_evidence'])

    def test_unclassified_legacy_is_not_implicitly_a_standard(self):
        item=row('legacy','health_guidance');item['metadata_json']='{}'
        self.assertEqual(ShadowRetriever([item]).search('标准参考',purpose='standards'),[])

    def test_batch_resume_does_not_redo_completed_documents_and_detects_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=root/'pdfs';folder.mkdir();catalog=root/'catalog.json';catalog.write_text('{}')
            sources={name:{'input_file':name+'.pdf'} for name in ('one','two')}
            for name in sources:(folder/(name+'.pdf')).write_bytes(('%PDF-'+name).encode())
            def fake_rebuild(source_id,**kwargs):
                out=kwargs['output'];out.mkdir(parents=True)
                (out/'review-batch.json').write_text(json.dumps({'entries':[entry(source_id)]}))
                return {'pdf_file_sha256':hashlib.sha256(kwargs['pdf'].read_bytes()).hexdigest(),'pdf_pages':1,'review_candidates':1}
            with patch('scripts.rebuild_source_folder.load_sources',return_value=(sources,{})),patch('scripts.rebuild_source_folder.load_records',return_value=[]),patch('scripts.rebuild_source_folder.rebuild',side_effect=fake_rebuild) as mocked:
                first=run_all(folder,root/'output',catalog);self.assertEqual(first['summary']['completed'],2)
                mocked.reset_mock();again=run_all(folder,root/'output',catalog);mocked.assert_not_called()
                path=root/'output'/again['documents']['one']['output']/'review-batch.json';path.write_text('tampered')
                with self.assertRaisesRegex(ValueError,'artifact changed'):run_all(folder,root/'output',catalog)

    def test_source_watcher_skips_identical_inputs_and_detects_new_unmapped_files(self):
        from scripts.watch_knowledge_sources import check_sources
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=root/'pdfs';folder.mkdir();(folder/'one.pdf').write_bytes(b'%PDF-one')
            for name in ('registry','cases','catalog'):(root/name).write_text('{}')
            manifest={'status':'completed','summary':{'completed':1},'unmapped_files':[], 'documents':{},'candidate_sync':{'status':'completed'}}
            args=(folder,root/'registry',root/'cases',root/'state.json',root/'work',root/'catalog')
            with patch('scripts.watch_knowledge_sources.run_all',return_value=manifest) as rebuild,patch('scripts.watch_knowledge_sources.run_once',return_value={'cases':1}) as evaluate:
                self.assertEqual(check_sources(*args)['status'],'completed')
                rebuild.reset_mock();evaluate.reset_mock()
                self.assertTrue(check_sources(*args)['skipped']);rebuild.assert_not_called();evaluate.assert_not_called()
                (folder/'unknown.pdf').write_bytes(b'%PDF-new')
                rebuild.return_value={**manifest,'status':'needs_attention','unmapped_files':['unknown.pdf']}
                result=check_sources(*args);self.assertEqual(result['status'],'needs_attention')
                self.assertEqual(result['unmapped_files'],['unknown.pdf']);evaluate.assert_not_called()
                self.assertTrue(check_sources(*args)['skipped'])

    def test_sync_prevalidates_all_revisions_before_writing_and_retains_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);destination=root/'live';destination.mkdir();output=root/'out';output.mkdir()
            manifest={'documents':{}}
            for name in ('one','two'):
                folder=output/name;folder.mkdir();(folder/'review-batch.json').write_text(json.dumps({'entries':[entry(name)]}))
                manifest['documents'][name]={'status':'completed','output':name}
            old=entry('two');old['title']='旧标题';target=destination/'cn-rebuilt-two.json'
            target.write_text(json.dumps({'entries':[old]}))
            with self.assertRaisesRegex(ValueError,'revision must increase'):sync_candidates(manifest,output,destination)
            self.assertFalse((destination/'cn-rebuilt-one.json').exists())
            new=entry('two',2);(output/'two/review-batch.json').write_text(json.dumps({'entries':[new]}))
            sync_candidates(manifest,output,destination)
            self.assertEqual(json.loads((output/'previous-candidates/cn-rebuilt-two.json').read_text())['entries'][0]['title'],'旧标题')
            self.assertEqual(json.loads(target.read_text())['entries'][0]['version'],2)


if __name__=='__main__':unittest.main()
