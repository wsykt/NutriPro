"""Execute actual retired endpoint bodies without importing runtime stores/models."""
import ast
import asyncio
import json
from pathlib import Path
import unittest
from fastapi.responses import JSONResponse

class LegacyKnowledgeWriteBoundaryTest(unittest.TestCase):
    def functions(self):
        path=Path(__file__).resolve().parents[2]/'routers/knowledge.py'
        names={'knowledge_ingest','knowledge_acquire','_fetch_and_ingest'}
        nodes=[]
        for node in ast.parse(path.read_text(encoding='utf-8')).body:
            if isinstance(node,ast.AsyncFunctionDef) and node.name in names:
                node.decorator_list=[];nodes.append(node)
        self.assertEqual(3,len(nodes))
        def forbidden(*args,**kwargs):raise AssertionError('network/model/formal writes forbidden')
        scope={'JSONResponse':JSONResponse,'ingest_document':forbidden,'guard_input':forbidden}
        exec(compile(ast.Module(body=nodes,type_ignores=[]),str(path),'exec'),scope)
        return scope
    def check(self,response):
        self.assertEqual(410,response.status_code)
        data=json.loads(response.body)
        self.assertFalse(data['success']);self.assertEqual(0,data['ingested'])
        self.assertFalse(data['candidate_created']);self.assertFalse(data['publication_allowed'])
    def test_ingest_never_writes_arbitrary_content(self):
        self.check(asyncio.run(self.functions()['knowledge_ingest']({'content':'unreviewed text','source_type':'official'})))
    def test_acquire_rejects_before_any_url_fetch(self):
        self.check(asyncio.run(self.functions()['knowledge_acquire']({'url':'http://127.0.0.1/private'})))
    def test_old_internal_helper_also_cannot_write(self):
        self.check(asyncio.run(self.functions()['_fetch_and_ingest']('http://example.invalid','adult')))
