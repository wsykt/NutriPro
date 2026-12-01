"""Paragraph mapping is traceability, not medical entailment or actual Java rendering."""
import json
import unittest
from services.article_claims import PROFILE,build_claim_ledger,audit_article_claims
from services.article_paragraphs import paragraphs,paragraph_claim_report,audit_view_texts

class ArticleParagraphTest(unittest.TestCase):
 def setUp(self):
  config=json.loads(PROFILE.read_text(encoding='utf-8'))
  self.records=[{'pmid':c['source_pmid'],'content':' '.join(c['source_fragments'])} for c in config['claims']]
  self.ledger=build_claim_ledger(self.records,'增肌蛋白质','健身人群')
  self.ref='\n【#REF_LIST#】\n[1] Study. PMID:28642676\n[2] Study. PMID:28698222'
 def test_raw_offsets_crlf_emoji_and_utf16_offsets(self):
  text='【#COMMON_BEGIN#】\r\n  😀全天参考1.4—2.0克/公斤/天[1]。  \r\n【#COMMON_END#】'+self.ref
  report=paragraph_claim_report(text,self.ledger)
  node=report['paragraphs'][0]
  self.assertEqual(node['text'],text[node['start']:node['end']])
  self.assertEqual(node['text'],text.encode('utf-16-le')[node['utf16_start']*2:node['utf16_end']*2].decode('utf-16-le'))
  self.assertGreater(node['utf16_end']-node['utf16_start'],node['end']-node['start'])
 def test_matching_fragment_and_citation_still_pending(self):
  text='【#COMMON_BEGIN#】\n全天参考1.4—2.0克/公斤/天[1]。\n【#COMMON_END#】'+self.ref
  node=paragraph_claim_report(text,self.ledger)['paragraphs'][0]
  self.assertEqual('located_and_cited_pending_review',node['status'])
  self.assertFalse(node['claims'][0]['clinical_review_complete'])
 def test_wrong_citation_and_missing_fragment_need_review(self):
  text='【#COMMON_BEGIN#】\n全天参考1.4—2.0克/公斤/天[2]。\n【#COMMON_END#】'+self.ref
  report=paragraph_claim_report(text,self.ledger)
  self.assertEqual('needs_review',report['paragraphs'][0]['status'])
  self.assertIn('matching_source_citation_missing',report['paragraphs'][0]['claims'][0]['risk_codes'])
  missing=build_claim_ledger([],'增肌蛋白质','健身人群')
  self.assertIn('source_fragment_not_uniquely_located',paragraph_claim_report(text,missing)['paragraphs'][0]['claims'][0]['risk_codes'])
 def test_uncovered_text_not_labeled_supported(self):
  text='【#COMMON_BEGIN#】\n安排训练与休息。\n【#COMMON_END#】'+self.ref
  self.assertEqual('outside_current_claim_coverage',paragraph_claim_report(text,self.ledger)['paragraphs'][0]['status'])
 def test_meta_refs_code_and_table_do_not_become_prose_claims(self):
  text='【#META#】\n说明：1.62\n【#COMMON_BEGIN#】\n```chart\n\n数值 | 1.62\n```\n\n| 统计 | 1.62 |\n\n正常段落。\n【#COMMON_END#】'+self.ref
  report=paragraph_claim_report(text,self.ledger)
  self.assertFalse(any(n['claims'] for n in report['paragraphs']))
  self.assertEqual(['code','table','prose'],[n['kind'] for n in report['paragraphs']])
 def test_header_without_blank_line_keeps_body(self):
  nodes,_=paragraphs('【#COMMON_BEGIN#】\n## 标题\n全天参考1.4—2.0克/公斤/天[1]。\n【#COMMON_END#】')
  self.assertEqual(['heading','prose'],[n['kind'] for n in nodes])
 def test_table_without_blank_lines_not_mixed_with_prose(self):
  nodes,_=paragraphs('【#COMMON_BEGIN#】\n正文。\n| 数据 | 1.62 |\n后文。\n【#COMMON_END#】')
  self.assertEqual(['prose','table','prose'],[n['kind'] for n in nodes])
 def test_scope_in_summary_alone_does_not_cover_body(self):
  text='【#SUMMARY_FAST#】面向健康成人。未成年人需专业评估。\n【#COMMON_BEGIN#】正文。\n【#COMMON_END#】'+self.ref
  report=paragraph_claim_report(text,self.ledger)['view_scope_report']
  self.assertFalse(report['projection_includes_summaries'])
  self.assertFalse(report['views']['short']['adult_scope_signal_found'])
 def test_duplicate_text_ids_unique_and_unrelated_insertion_stable(self):
  text='【#COMMON_BEGIN#】\n相同段落。\n\n相同段落。\n【#COMMON_END#】'
  nodes,_=paragraphs(text);self.assertNotEqual(nodes[0]['paragraph_id'],nodes[1]['paragraph_id'])
  changed=text.replace('相同段落。','插入段落。\n\n相同段落。',1)
  after,_=paragraphs(changed)
  self.assertEqual(nodes[0]['paragraph_id'],after[1]['paragraph_id'])
 def test_revision_hash_changes_even_when_paragraph_id_stable(self):
  text='【#COMMON_BEGIN#】\n段落。\n【#COMMON_END#】'+self.ref
  a=paragraph_claim_report(text,self.ledger);b=paragraph_claim_report(text+'\n',self.ledger)
  self.assertNotEqual(a['article_sha256'],b['article_sha256'])
  self.assertEqual(a['paragraphs'][0]['paragraph_id'],b['paragraphs'][0]['paragraph_id'])
 def test_unclear_structure_is_reported(self):
  nodes,issues=paragraphs('【#COMMON_BEGIN#】\n段落\n【#COMMON_BEGIN#】\n```\n未关闭')
  self.assertEqual({'duplicate_marker','unclosed_code_fence'},{i['code'] for i in issues})
 def test_16_to_22_range_is_not_a_breakpoint(self):
  report=audit_article_claims('参考范围1.6—2.2克/公斤/天[2]。'+self.ref,self.ledger)
  self.assertFalse(report['uses'])
 def test_negation_in_previous_clause_does_not_hide_positive_risk(self):
  report=audit_article_claims('不能保证效果；力量增益在1.6克/公斤/天达到平台[2]。'+self.ref,self.ledger)
  self.assertIn('possible_ffm_to_strength_extrapolation',[f['code'] for f in report['findings']])
 def test_finding_offsets_exact_after_leading_spaces(self):
  text='【#COMMON_BEGIN#】\n   额外补充1.4—2.0克/公斤/天[1]。  \n【#COMMON_END#】'+self.ref
  report=paragraph_claim_report(text,self.ledger)
  self.assertTrue(report['findings'])
  for finding in report['findings']:self.assertEqual(finding['text'],text[finding['article_start']:finding['article_end']])
 def test_scope_only_in_long_does_not_cover_short(self):
  views={'short':'安排蛋白质。','medium':'安排蛋白质。','long':'面向健康成人。未成年人需专业评估。'}
  report=audit_view_texts(views)
  self.assertTrue(any(f['view']=='short' for f in report['findings']))
  self.assertFalse(any(f['view']=='long' for f in report['findings']))
 def test_section_projection_is_explicitly_not_java_output(self):
  text='【#COMMON_BEGIN#】\n面向健康成人，特殊人群需专业评估。\n【#COMMON_END#】'+self.ref
  report=paragraph_claim_report(text,self.ledger)
  self.assertTrue(report['view_scope_report']['requires_actual_java_split_verification'])
  self.assertFalse(report['clinical_review_complete']);self.assertFalse(report['publication_allowed'])

if __name__=='__main__':unittest.main()
