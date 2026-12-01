"""Known title placeholders must never become generation evidence."""
import contextlib
import io
import unittest
from hashlib import sha256
from unittest.mock import patch

import pytest

import pipeline_v32 as pipeline
from services.article_audience_scope import ArticleAudienceError
from agent.team.roles.content.adapters.fixed_evidence import FixedEvidenceError, build_pack
from services.article_evidence import literature_content_issue

class ArticleAbstractGateTest(unittest.TestCase):
 def test_known_placeholder_rejected_even_when_long(self):
  self.assertEqual('title_placeholder',literature_content_issue({'content':'研究探讨'+'A'*200+'的相关内容'}))
 def test_title_or_html_only_is_not_abstract(self):
  self.assertEqual('title_only',literature_content_issue({'title':'真实研究题目','content':'<p>真实研究题目</p>'}))
  self.assertEqual('missing_content',literature_content_issue({'content':'<p> </p>'}))
 def test_abstract_accepted_without_claiming_clinical_validation(self):
  self.assertIsNone(literature_content_issue({'title':'Study title','content':'Participants received a dietary intervention and outcomes were recorded. '*8}))
 def test_metadata_does_not_stop_multisource_fallback(self):
  metadata={'pmid':'123','title':'Study title','content':''}
  abstract=dict(metadata,content='Participants received a dietary intervention and outcomes were recorded. '*8)
  with patch.object(pipeline,'search_pubmed_online',return_value=([metadata],True,None)),patch.object(pipeline,'search_europepmc_online',return_value=([abstract],True,None)),patch.object(pipeline,'search_semanticscholar_online',side_effect=AssertionError('Should stop at valid content')),contextlib.redirect_stdout(io.StringIO()):
   records,source=pipeline.search_literature_online('fixture')
  self.assertEqual('Europe-PMC',source);self.assertEqual([abstract],records)
 def test_direct_expansion_refuses_placeholder_before_cloud_call(self):
  with patch.object(pipeline,'call_cloud') as cloud,contextlib.redirect_stdout(io.StringIO()):
   with self.assertRaisesRegex(ValueError,'metadata_only'):
    pipeline.stage2_expand('draft',[{'content':'研究探讨题目的相关内容'}],'健身人群','蛋白质',{})
   cloud.assert_not_called()
 def test_empty_evidence_stops_entire_pipeline_before_models(self):
  with contextlib.ExitStack() as stack:
   doubles={'check_ollama':(False,None),'retrieve_from_kb':[],
     'gate3_kb_preprocess':([] ,{'original':0,'after_dedup':0,'after_screen':0,'dropped':[]}),
     'resolve_pubmed_keywords':([],False),'gate2_topic_filter':([],[])}
   for name,value in doubles.items():stack.enter_context(patch.object(pipeline,name,return_value=value))
   generation=stack.enter_context(patch.object(pipeline,'gate4_regenerate_framework'))
   cloud=stack.enter_context(patch.object(pipeline,'call_cloud'))
   stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
   with self.assertRaisesRegex(ValueError,'evidence_unavailable_before_model_call'):
    pipeline.run_pipeline('健身人群','健身人群','蛋白质',[])
   generation.assert_not_called();cloud.assert_not_called()

def test_official_web_excerpt_with_registered_anchor_gets_an_article_slot():
    excerpt = "本文以一般人群为范围说明如何将不同类别的食物搭配进三餐。"
    card = {
        "document_id": "web-guide-1",
        "title": "示例官网发布页",
        "content": excerpt,
        "source_tier": "A_official",
        "allowed_usages": ["public_citation"],
        "locator": "https://agency.example/guidance#daily-meals",
    }
    assert not pipeline.build_citation_slots([], [card])
    card["verified_web_excerpt"] = {
        "section": "日常三餐", "snapshot_sha256": "a" * 64,
        "excerpt_sha256": sha256(excerpt.encode()).hexdigest(),
        "article_groups": ["普通人", "普通成年人"],
    }
    [slot] = pipeline.build_citation_slots([], [card])
    assert slot["ref_id"] == "LOCAL:web-guide-1"
    assert "LOCATOR:https://agency.example/guidance#daily-meals" in pipeline.render_reference(slot)
    assert not pipeline.build_citation_slots([], [{**card, "allowed_usages": []}])
    assert not pipeline.build_citation_slots([], [{**card, "content": excerpt * 10}])
    assert not pipeline.build_citation_slots([], [{**card, "locator": "https://agency.example/guidance"}])
    pack = build_pack(
        cards=[card], web_materials=[], citation_slots=[slot], claim_ledger={},
        topic="示例主题", group="普通人", persona="普通成年人",
    )
    with patch.object(pipeline, "call_cloud") as cloud:
        # docs/310：persona（孕妇）越出声明人群（普通人）时，写作前门禁先停，
        # 错误码可机器读取；模型调用数仍为 0。固定包自身的场景门禁仍是后一道防线。
        with pytest.raises(ArticleAudienceError) as captured:
            pipeline.run_pipeline("普通人", "孕妇", "示例主题", [], evidence_pack=pack)
        assert captured.value.decision_obj.code == "article_persona_conflict"
        cloud.assert_not_called()


if __name__=='__main__':unittest.main()
