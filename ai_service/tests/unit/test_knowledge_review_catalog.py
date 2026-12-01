import hashlib,json
from pathlib import Path
import tempfile
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from routers.knowledge_review import router,get_catalog
from services.knowledge_review_catalog import KnowledgeReviewCatalog


class ReviewCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.folder=Path(self.tmp.name)
        root=Path(__file__).resolve().parents[2]
        self.schema=root/'knowledge/schema-v2.json'
        source=json.loads((root/'knowledge/review_batches/official-foundations-20261024.json').read_text(encoding='utf-8'))
        self.batch=self.folder/'official.json';self.batch.write_text(json.dumps(source),encoding='utf-8')
        self.catalog=KnowledgeReviewCatalog(self.folder,self.schema)
        app=FastAPI();app.include_router(router);app.dependency_overrides[get_catalog]=lambda:self.catalog
        self.client=TestClient(app)

    def test_real_batch_counts_filtering_and_pagination(self):
        data=self.catalog.browse(size=3)
        self.assertEqual(data['summary'],{'records':8,'sources':2,'statuses':{'pending_review':8}})
        self.assertEqual(len(data['items']),3);self.assertEqual(data['total_pages'],3)
        self.assertFalse(data['publication_available']);self.assertFalse(data['live_index_checked'])
        self.assertEqual(self.catalog.browse(q='钠')['total'],1)
        self.assertEqual(self.catalog.browse(status='approved')['total'],0)
        self.assertEqual(self.catalog.browse(page=99)['items'],[])

    def test_details_keep_provenance_and_unknown_id_cannot_read_a_path(self):
        row=self.catalog.detail('who-diet-salt-v1')
        self.assertEqual(row['population_tags'],['成人'])
        self.assertIn('source_quote',row);self.assertEqual(row['batch'],'official')
        self.assertIsNone(self.catalog.detail('../../schema-v2.json'))

    def test_bad_hash_and_duplicate_ids_do_not_become_empty_success(self):
        data=json.loads(self.batch.read_text());data['entries'][0]['text']+='篡改'
        self.batch.write_text(json.dumps(data))
        self.assertEqual(self.client.get('/api/v1/knowledge/review-batches').status_code,503)
        data['entries'][0]['content_hash']=hashlib.sha256(data['entries'][0]['text'].encode()).hexdigest()
        self.batch.write_text(json.dumps(data));(self.folder/'copy.json').write_text(json.dumps(data))
        self.assertEqual(self.client.get('/api/v1/knowledge/review-batches').status_code,503)

    def test_invalid_schema_is_reported_as_unavailable_not_an_empty_library(self):
        data=json.loads(self.batch.read_text());data['entries'][0]['title']=123
        self.batch.write_text(json.dumps(data))
        response=self.client.get('/api/v1/knowledge/review-batches')
        self.assertEqual(response.status_code,503)
        self.assertNotIn(str(self.folder),response.text)

    def test_http_parameters_and_missing_details(self):
        self.assertEqual(self.client.get('/api/v1/knowledge/review-batches?size=51').status_code,422)
        self.assertEqual(self.client.get('/api/v1/knowledge/review-batches?status=anything').status_code,422)
        self.assertEqual(self.client.get('/api/v1/knowledge/review-batches/missing').status_code,404)
        response=self.client.get('/api/v1/knowledge/review-batches?q=钠')
        self.assertEqual(response.status_code,200);self.assertEqual(response.json()['data']['total'],1)

    def test_read_only_files_and_absent_directory_fail_closed(self):
        before=self.batch.read_bytes();self.catalog.browse();self.catalog.detail('who-diet-salt-v1')
        self.assertEqual(before,self.batch.read_bytes())
        self.catalog.directory=self.folder/'missing'
        self.assertEqual(self.client.get('/api/v1/knowledge/review-batches').status_code,503)
        self.assertFalse(self.catalog.directory.exists())

    def test_string_review_flag_is_rejected_at_server_boundary(self):
        data=json.loads(self.batch.read_text());data['entries'][0]['source_check']['clinical_review_complete']='false'
        self.batch.write_text(json.dumps(data))
        self.assertEqual(self.client.get('/api/v1/knowledge/review-batches').status_code,503)

    def test_improvement_status_is_read_only_and_corruption_does_not_hide_candidates(self):
        path=self.folder/'improvement.db';self.catalog.improvement_db=path
        result=self.client.get('/api/v1/knowledge/review-batches').json()['data']
        self.assertEqual(result['improvement']['reason'],'not_run');self.assertFalse(path.exists())
        path.write_text('broken database')
        response=self.client.get('/api/v1/knowledge/review-batches')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['data']['improvement']['reason'],'unavailable')
        self.assertEqual(response.json()['data']['total'],8)

    def test_local_originals_are_counted_by_file_and_source_class_filter_is_validated(self):
        data=json.loads(self.batch.read_text());data['entries']=data['entries'][:2]
        for index,entry in enumerate(data['entries']):
            entry['source_url']='';entry['source_file_sha256']=str(index+1)*64;entry['document_class']='group_standard'
        self.batch.write_text(json.dumps(data))
        result=self.client.get('/api/v1/knowledge/review-batches?document_class=group_standard')
        self.assertEqual(result.status_code,200)
        body=result.json()['data'];self.assertEqual(body['summary']['sources'],2)
        self.assertEqual(body['file_sources'],2);self.assertEqual(body['unlinked_records'],2)
        self.assertEqual(self.client.get('/api/v1/knowledge/review-batches?document_class=action_report').json()['data']['total'],0)
        self.assertEqual(self.client.get('/api/v1/knowledge/review-batches?document_class=invalid').status_code,422)

    def test_packaged_resources_survive_an_existing_runtime_knowledge_volume(self):
        import shutil
        packaged=self.folder/'resources/knowledge_review'
        (packaged/'batches').mkdir(parents=True)
        shutil.copyfile(self.schema,packaged/'schema-v2.json')
        shutil.copyfile(self.batch,packaged/'batches/official.json')
        # Simulate an old mounted knowledge volume without the new review schema/assets.
        (self.folder/'knowledge').mkdir()
        (self.folder/'knowledge/schema-v2.json').write_text('invalid old volume schema')
        catalog=KnowledgeReviewCatalog(root=self.folder)
        self.assertEqual(catalog.browse()['summary']['records'],8)
        self.assertEqual(catalog.directory,packaged/'batches')


if __name__=='__main__':unittest.main()
