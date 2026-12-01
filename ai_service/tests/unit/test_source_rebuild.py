import copy,json
from pathlib import Path
import tempfile,unittest
from kb_forge.source_rebuild import load_sources,inventory,select_segments,reconstruct,page_matches,build_candidates,sha
ROOT=Path(__file__).resolve().parents[2]
def row(index,text,collection='kb_crowd',source='成人糖尿病食养指南（2023年版）'):
    return {'id':'pdf_diabetes_'+str(index),'collection':collection,'document':text,'metadata':{'source':source}}

class SourceRebuildTests(unittest.TestCase):
    def setUp(self):
        self.sources,self.labels=load_sources(ROOT/'knowledge/sources/china-official-v1.json')
        self.source=self.sources['cn-nhc-diabetes-2023']

    def test_mapping_does_not_claim_invalidity_or_page_verification(self):
        result=inventory([row(0,'正文'),row(0,'正文',source='成人糖尿病食养指南（2024年版）')],self.sources,self.labels)
        self.assertEqual(sum(r['official_source_id'] is not None for r in result),1)
        self.assertTrue(all(not r['source_invalid'] and not r['page_text_verified'] for r in result))

    def test_catalog_rejects_nonofficial_hosts_and_conflicting_aliases(self):
        base=json.loads((ROOT/'knowledge/sources/china-official-v1.json').read_text())
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'catalog.json'
            for url in ['http://www.nhc.gov.cn/test','https://www.nhc.gov.cn.evil.example/test','https://user@www.nhc.gov.cn/test']:
                data=copy.deepcopy(base);data['sources'][0]['landing_url']=url;path.write_text(json.dumps(data))
                with self.assertRaises(ValueError):load_sources(path)
            data=copy.deepcopy(base);data['sources'][1]['legacy_source_labels']+=data['sources'][0]['legacy_source_labels'];path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):load_sources(path)

    def test_aliases_preserved_without_mutating_originals(self):
        text='同一个官方原文片段，原始标点和空 格必须保留。'
        rows=[row(0,text),row(0,text,'kb_staging')];before=copy.deepcopy(rows)
        segments=select_segments(rows,self.source)
        self.assertEqual(len(segments),1);self.assertEqual(len(segments[0]['aliases']),2)
        self.assertEqual(rows,before);self.assertEqual(segments[0]['original_hash'],sha(text))

    def test_ordinal_conflicts_and_multiple_import_families_fail(self):
        with self.assertRaises(ValueError):select_segments([row(0,'每日5克'),row(0,'每日50克','kb_staging')],self.source)
        other=row(1,'另一导入批次');other['id']='pdf_second_1'
        with self.assertRaises(ValueError):select_segments([row(0,'正文'),other],self.source)

    def test_exact_overlap_removed_but_gaps_remain_separate(self):
        common='这是一段长于三十二个字符的重叠原文用于验证只删除完全相同的连续文本并保留数值五克。'
        segments=select_segments([row(0,'开头。'+common),row(1,common+'后文。'),row(3,'缺口后的内容。')],self.source)
        blocks,missing,overlaps=reconstruct(segments)
        self.assertEqual(missing,[2]);self.assertEqual(len(blocks),2)
        self.assertEqual(blocks[0]['text'].count(common),1);self.assertEqual(overlaps[0]['exact_normalized_overlap'],len(common))

    def test_page_match_handles_boundaries_and_refuses_quantity_changes(self):
        text='这段指南原文需要结合疾病类型和适用人群核对每日食盐5克的口径，不可自动推导处方。'
        pages=[{'page':2,'text':text[:22]},{'page':3,'text':text[22:]}]
        self.assertEqual(page_matches(text,pages),{'state':'exact_text_located','locations':[[2,3]]})
        self.assertEqual(page_matches(text.replace('5克','50克'),pages)['state'],'not_located')
        with self.assertRaises(ValueError):page_matches(text,[pages[0],{'page':4,'text':text[22:]}])

    def test_repeated_text_is_ambiguous_and_short_text_is_insufficient(self):
        text='这段足够长的指南文字在两处章节重复出现，因此不能只因字面相同就随意认定唯一页码或出处。'
        self.assertEqual(page_matches(text,[{'page':1,'text':text},{'page':2,'text':text}])['state'],'ambiguous_repeated_text')
        self.assertEqual(page_matches('5克',[{'page':1,'text':'5克'}])['state'],'insufficient_text')

    def test_inline_page_number_is_flagged_without_editing_or_reinterpreting_it(self):
        from kb_forge.source_rebuild import extraction_warnings
        text='旧提取内容导9致句子中出现页码，但每日5克不能被当成页码删除。'
        segments=select_segments([row(0,text)],self.source)
        result=build_candidates(self.source,segments)
        from kb_forge.source_rebuild import normalized
        self.assertEqual(result['entries'][0]['text'],normalized(text))
        self.assertEqual(segments[0]['original_text'],text)
        self.assertEqual([w['text'] for w in extraction_warnings(text)],['导9致'])

    def test_original_pdf_rebuild_has_exact_page_offsets_and_skips_cover(self):
        from kb_forge.source_rebuild import build_pdf_candidates,normalized
        pages=[{'page':1,'text':self.source['title']+'国家卫生健康委办公厅'},
               {'page':2,'text':'这是一段原PDF正文，内容保留原有计量条件及人群适用范围，不能自动作为个体处方。'}]
        result=build_pdf_candidates(self.source,pages,'a'*64)
        self.assertEqual(result['excluded_pages'][0]['page'],1)
        item=result['entries'][0]
        self.assertEqual(item['source_location'],{'state':'extracted_from_pdf','locations':[[2]]})
        self.assertEqual(item['text'],normalized(pages[1]['text']))
        self.assertEqual(item['source_file_sha256'],'a'*64)
        self.assertEqual(item['derived_from'],['sha256:'+'a'*64+'#page=2'])
        self.assertEqual(item['review_status'],'pending_review')

    def test_pdf_hash_and_parser_use_the_same_immutable_byte_snapshot(self):
        from kb_forge.source_rebuild import read_pdf
        from unittest.mock import patch
        from types import SimpleNamespace
        import hashlib
        raw=b'%PDF-original-byte-snapshot'
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'source.pdf';path.write_bytes(raw)
            def parse(stream):
                self.assertEqual(stream.getvalue(),raw)
                path.write_bytes(b'%PDF-changed-after-read')
                return SimpleNamespace(pages=[SimpleNamespace(extract_text=lambda:self.source['title']+self.source['publisher'])])
            with patch('PyPDF2.PdfReader',side_effect=parse):pages,fingerprint=read_pdf(path,self.source)
            self.assertEqual(fingerprint,hashlib.sha256(raw).hexdigest());self.assertEqual(pages[0]['page'],1)

    def test_candidates_keep_lineage_without_fabricating_hash_or_pages(self):
        segments=select_segments([row(0,'糖尿病膳食指导需要结合个体情况，在专业人员指导下合理计划餐次并监测血糖。')],self.source)
        result=build_candidates(self.source,segments);entry=result['entries'][0]
        self.assertEqual(entry['review_status'],'pending_review')
        self.assertEqual(entry['source_location']['state'],'original_pdf_unavailable')
        self.assertIn('kb_crowd:pdf_diabetes_0',entry['derived_from']);self.assertIsNone(result['pdf_file_hash'])
        self.assertFalse(result['automatic_publication']);self.assertEqual(entry['population_tags'],['成人2型糖尿病患者'])

if __name__=='__main__':unittest.main()
