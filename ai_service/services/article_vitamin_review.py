"""Narrow vitamin-D risk screen, not general entailment or clinical approval."""
from decimal import Decimal
from hashlib import sha256
import re
import unicodedata
from services.article_paragraphs import paragraphs

VERSION = 'vitamin-d-screen-v1'


def is_vitamin_d_topic(topic):
    return bool(re.search(r'维生素\s*[DdＤｄ]|vitamin\s*d\b', str(topic or ''), re.I))


def _refuted(text):
    # Scope is one contrast clause, never an entire paragraph.
    return bool(re.search(r'^误读[一二三四五六七八九十\d]*[：:]|不能(?:说|认为|据此|把|将)|不应(?:说|认为|把|将)|'
                          r'不代表|并不意味着|不是说|不等于|不可(?:据此|理解为)', text))


def review_vitamin_d(article, records):
    findings=[]
    def emit(code, text, start, reason):
        findings.append({'code':code,'text':text,'reason':reason,
            'article_start':start,'article_end':start+len(text),
            'utf16_start':len(article[:start].encode('utf-16-le'))//2,
            'utf16_end':len(article[:start+len(text)].encode('utf-16-le'))//2,
            'severity':'manual_review','clinical_review_complete':False})
    nodes,structure=paragraphs(article)
    scanned=0
    for node in nodes:
        if node['kind']!='prose':continue
        for sentence in re.finditer(r'[^。！？；;\n]+[。！？；;]?', node['text']):
            # A preceding negation cannot excuse an assertion after "但".
            value=sentence.group(0)
            boundaries=[0]+[m.start() for m in re.finditer(r'但是|然而|不过|但(?!是)',value)]+[len(value)]
            for left,right in zip(sorted(set(boundaries)),sorted(set(boundaries))[1:]):
                raw=value[left:right]
                text=raw.strip()
                if not text:continue
                scanned+=1
                start=node['start']+sentence.start()+left+len(raw)-len(raw.lstrip())
                negative=_refuted(text)
                rules=[
                    ('symptom_is_not_diagnosis',r'(?:疲劳|乏力).{0,18}(?:说明|就是|证明|表示).{0,12}(?:缺乏|缺少|缺维)',
                     '单一症状不能直接诊断缺乏，需结合临床背景。'),
                    ('universal_supplement_or_test',r'(?:所有人|每个人|人人|一律).{0,16}(?:必须|都要|都应|无需|不用|不必).{0,12}(?:补|检测|筛查)',
                     '核对年龄、人群和既定检测/治疗指征，不把限定建议写成普遍结论。'),
                    ('insufficient_evidence_is_not_ineffective',r'证据不足.{0,12}(?:说明|证明|意味着).{0,10}(?:无效|没用|不能检测)',
                     '证据不足与已证实无效是不同判断。'),
                    ('upper_limit_is_not_target',r'上限.{0,20}(?:就是|当作|作为).{0,12}(?:推荐量|目标|推荐目标)',
                     '可耐受最高摄入量不是推荐摄入目标。'),
                    ('fixed_sun_exposure_guarantee',r'(?:晒|日晒).{0,12}\d+\s*分钟.{0,15}(?:保证|一定|所有人|人人)',
                     '日晒合成存在个体和环境差异，不能承诺统一分钟数。'),
                    ('trial_not_treatment_guidance',r'(?:骨质疏松|确诊缺乏).{0,18}(?:无需|不用|不必).{0,12}(?:治疗|补充)',
                     '一般人群预防试验不能否定确诊患者的治疗。'),
                ]
                for code,pattern,reason in rules:
                    if not negative and re.search(pattern,text):emit(code,text,start,reason)
                norm=unicodedata.normalize('NFKC',text)
                # Only explicit conversion assertions, not nearby unrelated quantities.
                for conversion in re.finditer(r'(\d+(?:\.\d+)?)\s*(?:微克|μg|mcg)\s*(?:维生素D)?\s*(?:=|等于|相当于)\s*(\d+(?:\.\d+)?)\s*(?:IU|国际单位)',norm,re.I):
                    if not negative and Decimal(conversion.group(1))*40 != Decimal(conversion.group(2)):
                        emit('vitamin_d_unit_conversion_mismatch',text,start,'维生素D的1微克对应40IU；只校验显式算式，不推导个人剂量。')
                if not negative and re.search(r'(?:所有人|人人|一律).{0,18}(?:低于|超过|达到).{0,12}\d+\s*(?:ng/mL|nmol/L)',text,re.I):
                    emit('universal_blood_threshold',text,start,'检测浓度阈值不能脱离临床背景泛化。')
                if not negative and re.search(r'(?:建议|应当|必须|所有人).{0,12}(?:每天|每日).{0,8}\d+(?:\.\d+)?\s*(?:IU|国际单位|微克|μg|mcg)',norm,re.I):
                    emit('dose_requires_source_and_population',text,start,'具体补充剂剂量须核对来源、人群和用途；此规则不设统一治疗剂量。')
    return {'configured':True,'profile':'general_adult_vitamin_d','rules_version':VERSION,
        'article_sha256':sha256(article.encode()).hexdigest(),'findings':findings,
        'source_issues':[] if records else [{'code':'vitamin_evidence_not_provided','severity':'manual_review'}],
        'reference_issues':[],'structure_findings':structure,'scanned_clauses':scanned,
        'requires_review':True,'coverage_complete':False,'clinical_review_complete':False,
        'automatic_publication_allowed':False,'scope':'limited_lexical_risks_and_explicit_unit_arithmetic_not_source_entailment'}
