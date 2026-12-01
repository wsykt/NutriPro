"""Different chunks from one source must survive multi-agent evidence handoff."""
import sys,types
from unittest.mock import patch
import pipeline_v32 as pipeline
from agent.team.roles.content.adapters.fixed_evidence import build_pack,validate_pack


def retrieve(rows):
    module=types.ModuleType('vector.retriever')
    module.retriever=types.SimpleNamespace(hybrid_retrieve=lambda *a,**k:rows)
    with patch.dict(sys.modules,{'vector.retriever':module}), \
         patch('services.knowledge_policy.filter_hits',side_effect=lambda hits,**kw:(hits,{})), \
         patch.object(pipeline,'_registry_locator_index',return_value=({},{})):
        return pipeline.retrieve_from_kb('fixture','普通成年人')


def test_same_pdf_different_chunks_have_unique_card_ids_and_valid_pack():
    rows=[{'_id':'pdf_guide_chunk1','content':'Whole grains and legumes are examples.','metadata':{'source':'same.pdf'}},
          {'_id':'pdf_guide_chunk2','content':'Vegetables and fruits offer different options.','metadata':{'source':'same.pdf'}}]
    cards=retrieve(rows)
    assert {c['card_id'] for c in cards}=={'pdf_guide_chunk1','pdf_guide_chunk2'}
    assert {c['title'] for c in cards}=={'same.pdf'}
    for index,card in enumerate(cards,1):
        card.update(locator=f'same.pdf#p{index}',source_file='same.pdf',page=str(index),allowed_usages=['public_citation'])
    slots=pipeline.build_citation_slots([],cards)
    pack=build_pack(cards=cards,web_materials=[],citation_slots=slots,claim_ledger={},topic='fixture',group='普通成年人')
    validate_pack(pack,expected_topic='fixture',expected_group='普通成年人',require_citable=False)


def test_absent_document_id_uses_stable_content_identity_not_shared_source():
    rows=[{'content':'First distinct fact about whole grains.','metadata':{'source':'same.pdf'}},
          {'content':'Another unrelated vegetable example.','metadata':{'source':'same.pdf'}}]
    first=retrieve(rows);second=retrieve(rows)
    assert len({c['card_id'] for c in first})==2
    assert [c['card_id'] for c in first]==[c['card_id'] for c in second]
