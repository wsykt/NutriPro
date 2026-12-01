"""Offline regression for evidence-first mother-draft generation, without model/network calls."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import pipeline_v32 as pipeline
from services.chart_lint import build_prompt_rules, lint_for_length

class ArticleGenerationPolicyTest(unittest.TestCase):
    def prompts(self, local=True, dataset=None):
        captured={}
        def capture(prompt,*args,**kwargs):
            captured[len(captured)]=prompt
            return 'fixture draft'
        with patch.object(pipeline,'call_ollama',side_effect=capture),patch.object(pipeline,'call_cloud',side_effect=capture),contextlib.redirect_stdout(io.StringIO()):
            pipeline.stage1_build_framework([], '健身人群','蛋白质',local,'fixture',{})
            pipeline.stage2_expand('fixture draft',[],'健身人群','蛋白质',{},food_dataset=dataset)
        return list(captured.values())

    def test_summary_contract_keeps_citations_and_conditions(self):
        prompt=self.prompts()[1]
        for clause in ('短摘要也必须保留对应引用', '宁可减少建议数量', '不能删除适用人群和条件', '不自动继承相邻句的引证'):
            self.assertIn(clause,prompt)

    def test_no_fabricated_proportions_or_chart_quota_in_either_stage(self):
        for local in (True,False):
            for prompt in self.prompts(local):
                for obsolete in ('写2张','区写1张','不足3张','第 3 张','没有确切数字时用比例','没有确切数字时改用能说清的比例'):
                    self.assertNotIn(obsolete,prompt)
                self.assertIn('允许0张',prompt)
                self.assertIn('比例',prompt)

    def test_metadata_and_reference_count_do_not_pad_sources(self):
        template=pipeline.build_mother_format('健身人群','蛋白质')
        self.assertNotIn('参考文献6~8条',template)
        self.assertNotIn('权威来源：中国居民膳食指南2022',template)
        self.assertIn('实际使用',template)

    def test_no_data_is_not_a_chart_error_for_any_length(self):
        for length in ('short','medium','long'):
            self.assertEqual([],lint_for_length('没有足够定量证据，使用文字说明。',length).errors)

    def test_bad_chart_is_still_rejected(self):
        text='```chart\ntype: bar\ntitle: 示例\n甲 | 10\n乙 | 20\n```'
        self.assertTrue(lint_for_length(text,'long').errors)

    def test_single_article_prompt_also_disallows_guessing(self):
        prompt=build_prompt_rules(with_tags=False)
        self.assertIn('允许0张',prompt)
        self.assertNotIn('没有确切数字时改用能说清的比例',prompt)

    def test_stage2_still_requires_explicit_food_dataset(self):
        self.assertIn('禁止制作每100克定量食物图',self.prompts()[1])
        self.assertIn('food_ids',self.prompts(dataset={'dataset_id':'fixture-v1','rows':[]})[1])

    def test_pipeline_never_invents_guides_from_metadata(self):
        sample=Path(__file__).resolve().parents[3]/'docs/samples/母稿-增肌蛋白质-修订V3-待审.md'
        draft=sample.read_text(encoding='utf-8').replace('参考来源：','权威来源：中国居民膳食指南2022、WHO；')
        with tempfile.TemporaryDirectory() as tmp,contextlib.ExitStack() as stack:
            doubles={'check_ollama':(False,None),'retrieve_from_kb':[],
                # 论断绑定闸门要求参考文献能在本次检索证据里定位到来源与原文片段
                # （docs/212），所以这里必须给出这 4 篇的真实证据记录，
                # 否则会被正确地判为 reference_source_not_in_evidence。
                'gate3_kb_preprocess':([
                    {'pmid':'28642676','title':'ISSN Position Stand: protein and exercise','provenance_type':'official_primary',
                     'content':'an overall daily protein intake in the range of 1.4-2.0 g protein/kg body weight/day is sufficient for most exercising individuals'},
                    {'pmid':'28698222','title':'Protein supplementation meta-regression','provenance_type':'official_primary',
                     'content':'Protein supplementation beyond total protein intakes of 1.62 g/kg/day resulted in no further resistance-training-induced gains in fat-free mass'},
                    {'pmid':'35187864','title':'Protein intake and muscle mass meta-analysis','provenance_type':'official_primary',
                     'content':'Higher protein intakes typically about 1.6-2.4 g/kg/day support muscle mass in healthy adults'},
                    {'pmid':'24299050','title':'Protein timing meta-analysis','provenance_type':'official_primary',
                     'content':'The effect of protein timing on muscle strength and hypertrophy remains context dependent'},
                ] ,{'original':4,'after_dedup':4,'after_screen':4,'dropped':[]}),
                'resolve_pubmed_keywords':([],False),'gate2_topic_filter':([],[]),
                'gate4_regenerate_framework':(draft,None),'stage2_expand':draft,
                'verify_pmids_in_article':(draft,{'total':4,'verified':4,'fake':[]}),
                'standardize_references':draft}
            for name,value in doubles.items():stack.enter_context(patch.object(pipeline,name,return_value=value))
            forbid=lambda *a,**k: (_ for _ in ()).throw(AssertionError('Unexpected network/model or source injection'))
            for name in ('call_cloud','call_ollama','search_literature_online','ensure_official_guides'):
                stack.enter_context(patch.object(pipeline,name,side_effect=forbid))
            stack.enter_context(patch.object(pipeline,'OUTPUT_DIR',tmp))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            result=pipeline.run_pipeline('健身人群','健身人群','蛋白质',[],planning=False)
            # 本例的 4 条证据是同行评议期刊（ISSN 立场声明 / Morton Meta 回归 /
            # 蛋白摄入 Meta 分析 / 蛋白时机 Meta 分析），按现行分级政策是
            # B_peer_reviewed：可对外引用，但 numeric_basis 只允许 A_official
            # （config/knowledge_source_policy.json → usages.numeric_basis）。
            # 母稿含"1.62 克/公斤""1.4-2.0 g/kg"等数值结论，因此这里**应当**
            # 被 claim_numeric_basis_not_allowed 硬拦；A 级原件的放行对照见
            # tests/unit/test_article_claim_binding.py。
            self.assertFalse(result['validation']['pass'])
            self.assertTrue(any('claim_numeric_basis_not_allowed' in str(e)
                                for e in result['validation']['structure_errors']))
            self.assertTrue(result['validation']['claim_requires_review'])
            self.assertTrue(result['claim_ledger']['configured'])
            self.assertFalse(result['claim_review']['clinical_review_complete'])
            self.assertTrue(result['paragraph_claim_report']['paragraphs'])
            self.assertIn('paragraph_claim_summary',result['validation'])
            self.assertEqual(4,result['gate5_report']['ref_final'])
            self.assertNotIn('World Health Organization (WHO). Healthy diet.',result['article'])

if __name__=='__main__':unittest.main()
