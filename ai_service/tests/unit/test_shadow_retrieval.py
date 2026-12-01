"""Standalone unittest runner also works without the full AI/model dependency environment."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from kb_forge.shadow_retrieval import ShadowRetriever, load_registry, tokens
from scripts.build_kb_shadow_registry import build


def row(id_, *, status='approved', source='approved', role='evidence_candidate', chunk=None, locator='url:https://example.org/source', meta=None):
    return {'document_id':id_, 'collection_name':'kb_guide', 'source_id':'source-'+id_, 'chunk_id':chunk or id_,
            'review_status':status, 'source_status':source, 'role':role, 'locator':locator,
            'original_document':'成人每天食盐少于5克，不是钠5克。', 'metadata_json':json.dumps(meta or {})}


class ShadowRetrievalTests(unittest.TestCase):
    def test_both_approval_states_and_locator_are_required(self):
        retriever=ShadowRetriever([row('ok'),row('alias-pending',status='pending_review'),
            row('source-pending',source='pending_review'),row('missing-source',locator=None)])
        hits=retriever.search('食盐')
        self.assertEqual([h['id'] for h in hits],['ok'])
        self.assertTrue(hits[0]['usable_as_evidence'])

    def test_preview_never_claims_publishable_and_still_excludes_rejected(self):
        hits=ShadowRetriever([row('pending',status='pending_review'),row('reject',status='rejected')]).search('食盐',preview=True)
        self.assertEqual([h['id'] for h in hits],['pending'])
        self.assertFalse(hits[0]['usable_as_evidence'])

    def test_templates_and_staging_cannot_leak_into_evidence(self):
        r=ShadowRetriever([row('template',role='template'),row('staging',role='staging'),
                           row('disguised',meta={'kind':'answer_template'})])
        self.assertEqual(r.search('食盐'),[])
        hits=r.search('食盐',purpose='template')
        self.assertEqual(len(hits),2)
        self.assertTrue(all(not hit['usable_as_evidence'] for hit in hits))

    def test_dedup_keeps_only_eligible_provenance(self):
        r=ShadowRetriever([row('a',chunk='same'),row('b',chunk='same'),row('reject',chunk='same',status='rejected')])
        hits=r.search('食盐')
        self.assertEqual(len(hits),1)
        self.assertEqual({a['id'] for a in hits[0]['aliases']},{'a','b'})

    def test_population_filter_preserves_applicability(self):
        r=ShadowRetriever([row('adult',meta={'population_tags':['成人']}),row('general',meta={'population_tags':['通用']})])
        self.assertEqual([hit['id'] for hit in r.search('食盐',population='儿童')],['general'])

    def test_invalid_query_and_limits_are_not_silently_coerced(self):
        r=ShadowRetriever([])
        self.assertEqual(r.search(''),[])
        for k in (True,0,51):
            with self.assertRaises(ValueError):r.search('食盐',top_k=k)
        with self.assertRaises(ValueError):r.search('a'*301)
        self.assertNotEqual(tokens('5克'),tokens('50克'))

    def test_single_chinese_character_matches_inside_words_without_bypassing_review(self):
        sodium = row('sodium')
        sodium['original_document'] = '减少钠摄入有助于控制膳食中的钠含量。'
        unrelated = row('unrelated')
        unrelated['original_document'] = '每天适量运动。'
        pending = dict(sodium, document_id='pending', chunk_id='pending', review_status='pending_review')
        r = ShadowRetriever([sodium, unrelated, pending])
        self.assertEqual([h['id'] for h in r.search('钠')], ['sodium'])
        self.assertEqual({h['id'] for h in r.search('钠', preview=True)}, {'sodium', 'pending'})
        self.assertTrue(all(not h['usable_as_evidence'] for h in r.search('钠', preview=True)))
        self.assertEqual(r.search('锌'), [])
        self.assertEqual([h['id'] for h in r.search('钠摄入')], ['sodium'])

    def test_registry_is_read_only_and_missing_path_is_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/'shadow'
            build([{'collection':'v2_review_batch','id':'template','document':'成人食盐参考模板',
                    'metadata':{'kind':'answer_template','source_url':'https://example.org/source'}}],folder)
            path=folder/'registry.sqlite3'; before=path.read_bytes()
            rows=load_registry(path)
            self.assertEqual(rows[0]['role'],'template')
            self.assertEqual(ShadowRetriever(rows).search('食盐',preview=True),[])
            self.assertEqual(before,path.read_bytes())
            missing=Path(tmp)/'missing.db'
            with self.assertRaises(sqlite3.OperationalError):load_registry(missing)
            self.assertFalse(missing.exists())

    def test_batch_schema_hashes_and_population_are_explicit(self):
        import hashlib
        from kb_forge.evidence_batch import validator_for
        root=Path(__file__).resolve().parents[2]
        batch=json.loads((root/'knowledge/review_batches/official-foundations-20261024.json').read_text(encoding='utf-8'))
        schema=json.loads((root/'knowledge/schema-v2.json').read_text(encoding='utf-8'))
        self.assertEqual(len(batch['entries']),8)
        for entry in batch['entries']:
            validator_for(schema)[0].validate(entry)
            self.assertEqual(hashlib.sha256(entry['text'].encode()).hexdigest(),entry['content_hash'])
            self.assertEqual(entry['review_status'],'pending_review')
        salt=next(e for e in batch['entries'] if e['id']=='who-diet-salt-v1')
        self.assertEqual(salt['population_tags'],['成人'])

    def test_unsupported_new_schema_features_fail_in_old_environment(self):
        import jsonschema
        from unittest.mock import patch
        from kb_forge.evidence_batch import validator_for
        with patch.object(jsonschema,'Draft202012Validator',None,create=True):
            with self.assertRaises(ValueError):
                validator_for({'$schema':'https://json-schema.org/draft/2020-12/schema','unevaluatedProperties':False})

    def test_tampered_or_duplicate_batch_entries_fail_before_registry_write(self):
        from kb_forge.evidence_batch import load_batch
        root=Path(__file__).resolve().parents[2]
        batch=json.loads((root/'knowledge/review_batches/official-foundations-20261024.json').read_text(encoding='utf-8'))
        schema=json.loads((root/'knowledge/schema-v2.json').read_text(encoding='utf-8'))
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'batch.json'
            batch['entries'].append(dict(batch['entries'][0]))
            path.write_text(json.dumps(batch),encoding='utf-8')
            with self.assertRaises(ValueError):load_batch(path,schema)
            batch['entries'].pop();batch['entries'][0]['text']+='changed'
            path.write_text(json.dumps(batch),encoding='utf-8')
            with self.assertRaises(ValueError):load_batch(path,schema)


if __name__=='__main__': unittest.main()
