"""Narrow, review-only claim ledger. It does not perform general medical entailment."""
from copy import deepcopy
import hashlib
import json
import math
import re
import unicodedata
from pathlib import Path
from services.article_materials import plain_abstract, topic_profile

PROFILE=Path(__file__).resolve().parents[1]/'config/article_claims/protein-resistance-v1.json'

def normalized(text):
    text=unicodedata.normalize('NFKC',str(text or '')).translate(str.maketrans({'–':'-','—':'-','−':'-'}))
    return re.sub(r'\s+',' ',text).strip().casefold()

def build_claim_ledger(records,topic,audience,profile_path=None):
    profile=topic_profile(topic,audience)
    if profile!='adult_resistance_protein':
        return {'schema_version':1,'profile':profile,'configured':False,'claims':[],
                'clinical_review_complete':False,'automatic_publication_allowed':False}
    path=Path(profile_path) if profile_path else PROFILE
    raw=path.read_bytes();config=json.loads(raw)
    if config.get('profile')!=profile or config.get('review_status')!='pending_review':
        raise ValueError('unsupported_or_unreviewed_claim_profile_configuration')
    claims=[];seen=set()
    for template in config['claims']:
        if template['claim_id'] in seen:raise ValueError('duplicate_claim_id')
        seen.add(template['claim_id']);entry=deepcopy(template);bindings=[]
        for source in records:
            pmid=str(source.get('pmid') or '')
            if not pmid and str(source.get('source_id','')).upper().startswith('PMID:'):
                pmid=str(source['source_id']).split(':',1)[1]
            if pmid!=entry['source_pmid']:continue
            content=str(source.get('content') or '');norm=normalized(plain_abstract(content))
            fragments=[]
            for quote in entry['source_fragments']:
                target=normalized(quote)
                if not target:raise ValueError('empty_claim_source_fragment')
                spans=[{'start':m.start(),'end':m.end()} for m in re.finditer(re.escape(target),norm)]
                if not spans:break
                fragments.append({'text':quote,'normalized_spans':spans})
            if len(fragments)==len(entry['source_fragments']):
                bindings.append({'source_pmid':pmid,'source_content_sha256':hashlib.sha256(content.encode()).hexdigest(),
                    'normalized_content_sha256':hashlib.sha256(norm.encode()).hexdigest(),
                    'offset_basis':'nfkc_casefold_whitespace_collapsed_plain_abstract',
                    'fragments':fragments,'ambiguous':any(len(f['normalized_spans'])!=1 for f in fragments)})
        entry['bindings']=bindings
        entry['binding_status']='missing_fragment'
        if bindings:entry['binding_status']='ambiguous_fragment' if len(bindings)!=1 or any(b['ambiguous'] for b in bindings) else 'located_pending_review'
        # Locating a quote must never approve either the source or the claim.
        entry['review_status']='pending_review';claims.append(entry)
    return {'schema_version':1,'profile':profile,'configured':True,'profile_version':config['version'],
            'profile_sha256':hashlib.sha256(raw).hexdigest(),'claims':claims,
            'clinical_review_complete':False,'automatic_publication_allowed':False}


def canonical_unit(unit):
    # 单位写法是格式差异，不是语义差异：同一个 g/kg/天 被模型写成
    # 「g/kg体重/天」「g/kg/日」时，不能因此让核心论断图表转换判成"单位不符"。
    aliases={'g/kg/day','g/kg/d','g/kg/天','g/kg/日','g/kg体重/天','g/kg体重/日',
             '克/公斤体重/天','克/公斤/天','克/千克/天'}
    value=normalized(unit).replace(' ','')
    return 'g/kg/day' if value in aliases else value


def validate_assertion(assertion,ledger):
    """Compare explicitly supplied fields only; do not infer that a sentence is supported."""
    claim=next((c for c in ledger['claims'] if c['claim_id']==assertion.get('claim_id')),None)
    if claim is None:return {'errors':['unknown_claim_id'],'field_consistent':False,'clinical_review_complete':False,'publication_allowed':False}
    errors=[]
    if claim['binding_status']!='located_pending_review':errors.append('source_fragment_not_uniquely_located')
    for field in ('source_pmid','population','quantity_kind','outcome'):
        if assertion.get(field)!=claim.get(field):errors.append(field+'_mismatch')
    if canonical_unit(assertion.get('unit'))!=canonical_unit(claim['unit']):errors.append('unit_mismatch')
    values=assertion.get('values')
    choices=[claim['values']]+claim.get('allowed_rounded_values',[])
    numeric=isinstance(values,list) and all(type(v) in (int,float) and math.isfinite(v) for v in values)
    if not numeric or not any(len(values)==len(choice) and all(abs(a-b)<1e-9 for a,b in zip(values,choice)) for choice in choices):
        errors.append('numeric_values_mismatch')
    return {'claim_id':claim['claim_id'],'errors':errors,'field_consistent':not errors,
            'review_status':'pending_review','clinical_review_complete':False,'publication_allowed':False}


def _universal_threshold_risk(sentence):
    """Narrow clause-level screen, never general semantic or clinical approval."""
    for clause in re.split(r'但是|但|然而|不过|可是|却', sentence):
        # A refutation only scopes over this clause, never a later contrast.
        if re.search(r'(?:是|属于)(?:对[^。；]{0,30})?(?:误读|错误理解|错误解读)[。；.!！]?$', clause.strip()):
            continue
        for match in re.finditer(r'所有人|每个人|人人|一律', clause):
            prefix = clause[max(0,match.start()-12):match.start()]
            if re.search(r'(?:并非|不是|不代表|不能认为|不能据此认定|不适用于|不适合|未必适合)\s*$', prefix):
                continue
            return True
    return False


def audit_article_claims(article,ledger):
    """Find limited lexical risk patterns; absence of findings is NOT semantic approval."""
    if not ledger.get('configured'):
        return {'configured':False,'findings':[],'requires_review':False,'clinical_review_complete':False,
                'scope':'unconfigured_no_claim_coverage'}
    parts=article.split('【#REF_LIST#】',1)
    body=parts[0];findings=[];uses=[];references={}
    for number,text in re.findall(r'^\[(\d+)\]([^\n]*)',parts[1] if len(parts)>1 else '',re.M):
        pmid=re.search(r'PMID\s*[:：]\s*(\d+)',text,re.I)
        doi=re.search(r'DOI\s*[:：]\s*(10[.]\S+)',text,re.I)
        references[number]={'pmid':pmid.group(1) if pmid else '', 'doi':doi.group(1).rstrip('.,;') if doi else ''}
    patterns=[('protein-total-daily-range',r'(?<!\d)1[.]4\s*[-—–~～至]\s*2[.]0(?!\d)'),
              ('protein-ffm-breakpoint',r'(?<!\d)1[.]6(?:2)?(?!\d)(?!\s*[-—–~～至]\s*\d)')]
    claims={c['claim_id']:c for c in ledger['claims']}
    for claim_id,pattern in patterns:
        for match in re.finditer(pattern,body):
            delimiters='。！？；;\n'
            left=max(body.rfind(d,0,match.start()) for d in delimiters)+1
            ends=[body.find(d,match.end()) for d in delimiters if body.find(d,match.end())>=0]
            right=min(ends)+1 if ends else len(body)
            raw_sentence=body[left:right]
            leading=len(raw_sentence)-len(raw_sentence.lstrip())
            trailing=len(raw_sentence.rstrip())
            right=left+trailing;left+=leading
            sentence=body[left:right];reasons=[]
            if claims[claim_id]['binding_status']!='located_pending_review':reasons.append('source_fragment_not_uniquely_located')
            cited=[references.get(n,{}) for n in re.findall(r'\[(\d+)\]',sentence)]
            if not any(ref.get('pmid')==claims[claim_id]['source_pmid'] or ref.get('doi')==claims[claim_id]['source_doi'] for ref in cited):
                reasons.append('matching_source_citation_missing')
            if re.search(r'毫克|(?<![a-z])mg(?![a-z])',sentence,re.I):reasons.append('possible_unit_mismatch')
            if re.search(r'儿童|青少年|孕妇|妊娠|肾病',sentence) and not re.search(r'不(?:能|应|适用)|不可|需.*(?:评估|指导)',sentence):
                reasons.append('possible_population_extrapolation')
            if claim_id=='protein-total-daily-range':
                # Specific positive construction; negative forms remain manual review, not a hard error.
                if re.search(r'(?<!不)(?<!非)(?<!不是)(?<!无需)额外(?:补充|摄入|增加)',sentence):reasons.append('possible_total_vs_additional_confusion')
            elif re.search(r'力量',sentence) and re.search(r'平台|上限|阈值',sentence):
                if not re.search(r'不能|不应|并非|不是|不代表|不可',sentence):reasons.append('possible_ffm_to_strength_extrapolation')
            if _universal_threshold_risk(sentence):
                reasons.append('possible_individual_threshold_overreach')
            use={'claim_id':claim_id,'article_start':left,'article_end':right,'text':sentence,
                 'binding_status':claims[claim_id]['binding_status']}
            uses.append(use)
            for reason in reasons:findings.append(dict(use,code=reason,severity='manual_review'))
    return {'configured':True,'profile':ledger['profile'],'findings':findings,'uses':uses,
            'requires_review':True,'clinical_review_complete':False,
            'scope':'two_core_claims_lexical_screen_not_general_entailment',
            'coverage_complete':False,'automatic_publication_allowed':False}


def prompt_claim_constraints(ledger):
    """Do not inject unlocated numeric claims into the model as if they were evidence."""
    panel=[]
    for claim in ledger['claims']:
        if claim['binding_status']=='located_pending_review':
            panel.append({key:claim[key] for key in ('claim_id','statement','source_pmid','source_fragments','population','quantity_kind','outcome','values','unit','limits','review_status')})
        else:
            panel.append({'claim_id':claim['claim_id'],'binding_status':claim['binding_status'],
                          'instruction':'本次未唯一定位该论断的来源片段，不得沿用其数字或扩展结论。'})
    return json.dumps({'claims':panel,'clinical_review_complete':False,
                       'instruction':'已定位片段仍待审核；不得把总量改成额外补充，不得改人群、单位或结局。'},ensure_ascii=False)


def check_core_claim_charts(article,ledger):
    """Current range renderer has no contract for combining recommendation bands and breakpoints."""
    if not ledger.get('configured'):return []
    from services.chart_lint import CHART_FENCE,parse_block
    errors=[]
    for index,match in enumerate(CHART_FENCE.finditer(article),1):
        spec=parse_block(match.group(1))
        if not spec or spec.get('type')!='range':continue
        rows=spec.get('rows',[])
        if not any(re.search(r'折点|转折点|平台点|breakpoint',str(row.get('label','')),re.I) for row in rows):continue
        if not ('28698222' in str(spec.get('source','')) or re.search(r'蛋白|去脂体重|FFM',str(spec.get('title',''))+' '+str(rows),re.I)):continue
        points=any(row.get('max')==row.get('value') for row in rows)
        intervals=any(isinstance(row.get('max'),(int,float)) and isinstance(row.get('value'),(int,float)) and row['max']>row['value'] for row in rows)
        if points and intervals:errors.append('核心论断图表%d混用推荐区间与统计折点；当前range渲染契约不支持，请改证据表或分别展示'%index)
    return errors


def normalize_core_claim_charts(article,ledger):
    """Only the exact two source-bound core values may become a typed evidence table."""
    from services.chart_lint import CHART_FENCE,parse_block
    claims={c['claim_id']:c for c in ledger.get('claims',[])}
    required=('protein-total-daily-range','protein-ffm-breakpoint')
    report={'transformed':0,'model_called':False,'review_status':'pending_review'}
    if any(key not in claims or claims[key]['binding_status']!='located_pending_review' for key in required):return article,report
    def replace(match):
        spec=parse_block(match.group(1))
        if not spec or spec.get('type')!='range' or canonical_unit(spec.get('unit'))!='g/kg/day' or spec.get('basis')!='每日':return match.group(0)
        rows=spec.get('rows',[])
        if len(rows)!=2:return match.group(0)
        mapped=[]
        for row in rows:
            if re.search(r'折点|转折点|平台点|breakpoint',str(row.get('label','')),re.I):
                expected=claims[required[1]]['values'][0]
                if row.get('value')!=expected or row.get('max')!=expected:return match.group(0)
                role='去脂体重分析折点（非个人阈值）';values=str(expected)
            else:
                bounds=claims[required[0]]['values']
                if [row.get('value'),row.get('max')]!=bounds:return match.group(0)
                role='立场声明参考区间';values=str(bounds[0])+'—'+str(bounds[1])
            mapped.append((str(row.get('label','')).replace('|','\\|'),values,role))
        if len({row[2] for row in mapped})!=2:return match.group(0)
        if any(claims[key]['source_pmid'] not in str(spec.get('source','')) for key in required):return match.group(0)
        table='| 条目 | 数值（'+str(spec['unit'])+'） | 证据含义 |\n|---|---|---|\n'
        table+='\n'.join('| '+label+' | '+values+' | '+role+' |' for label,values,role in mapped)
        table+='\n\n口径：每日全天总摄入。来源：'+str(spec['source'])+'。区间和折点性质不同，不作为同一种推荐值比较。'
        report['transformed']+=1
        return table
    changed=CHART_FENCE.sub(replace,article)
    return changed,report
