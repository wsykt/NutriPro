"""Evidence-linked writing plans. Model output is a proposal, never a new evidence source."""
from copy import deepcopy
import json
from hashlib import sha256
from services.article_materials import source_excerpt

SECTIONS=('COMMON','DEEP_PLUS','DEBATE_ZONE')
BOUNDARY='本文面向规律抗阻训练的健康成人；未成年人、妊娠期以及需限制蛋白质的人群不直接套用，应由专业人员评估。'

def source_id(record,index):
    if record.get('pmid'):return 'PMID:'+str(record['pmid'])
    if record.get('doi'):return 'DOI:'+str(record['doi']).lower()
    content=str(record.get('content') or '')
    return 'LOCAL:'+str(record.get('card_id') or index)+':'+sha256(content.encode()).hexdigest()[:12]

def build_plan_seed(kb_cards,web_materials,ledger,topic,audience):
    catalog=[];seen=set()
    for i,record in enumerate((web_materials+kb_cards)[:10]):
        sid=source_id(record,i)
        if sid in seen:continue
        seen.add(sid)
        try:
            preview,preview_report=source_excerpt(record,600)
        except ValueError:
            preview='';preview_report={'mode':'metadata_only_preview_budget_insufficient'}
        catalog.append({'source_id':sid,'title':str(record.get('title') or ''),
                        'content_sha256':sha256(str(record.get('content') or '').encode()).hexdigest(),
                        'excerpt':preview,'preview_report':preview_report})
    allowed=[c['claim_id'] for c in ledger['claims'] if c['binding_status']=='located_pending_review']
    questions={
        'COMMON':['适用人群与不直接套用的情况是什么？','如何区分全天总量与额外补充？','如何将建议衔接日常进餐？'],
        'DEEP_PLUS':['食物与补充剂如何计入总量？','有哪些可核验的实操例子与例外？'],
        'DEBATE_ZONE':['研究的人群、结局和不确定性是什么？','哪些问题本次证据不能回答？']}
    if not ledger.get('configured'):
        questions = {
            'COMMON': ['本文适用和不适用的人群是什么？', '本主题的基本作用、日常行动与风险边界是什么？'],
            'DEEP_PLUS': ['如何在常见生活情景中使用这些信息？', '有哪些条件、误读与需要专业评估的例外？'],
            'DEBATE_ZONE': ['研究回答的结局、证据局限与尚不能回答的问题是什么？']}
    plan={'schema_version':1,'topic':topic,'audience':audience,
          'scope_text':BOUNDARY if ledger.get('configured') else '仅讨论本次材料明确支持的人群；特殊情况需个体化评估。',
          'sections':[{'section':section,'questions':questions[section],
                       'source_ids':[r['source_id'] for r in catalog], 'claim_ids':allowed} for section in SECTIONS],
          'missing_evidence':[c['claim_id'] for c in ledger['claims'] if c['binding_status']!='located_pending_review']}
    return plan,catalog

def validate_plan(plan,seed):
    if not isinstance(plan,dict):return ['plan_not_object']
    errors=[]
    if set(plan)!=set(seed):errors.append('unexpected_plan_fields')
    if type(plan.get('schema_version')) is not int:errors.append('invalid_schema_type')
    for key in ('schema_version','topic','audience','scope_text'):
        if plan.get(key)!=seed[key]:errors.append(key+'_changed')
    sections=plan.get('sections')
    if not isinstance(sections,list) or [s.get('section') if isinstance(s,dict) else None for s in sections]!=list(SECTIONS):
        return errors+['invalid_section_order']
    sources=set(seed['sections'][0]['source_ids']);claims=set(seed['sections'][0]['claim_ids'])
    for section in sections:
        if set(section)!={'section','questions','source_ids','claim_ids'}:errors.append('unexpected_section_fields')
        questions=section.get('questions')
        if not isinstance(questions,list) or not 1<=len(questions)<=6 or any(not isinstance(q,str) or not q.strip() or len(q)>200 for q in questions):errors.append('invalid_questions')
        for key,allowed in [('source_ids',sources),('claim_ids',claims)]:
            values=section.get(key)
            if not isinstance(values,list) or any(not isinstance(v,str) or v not in allowed for v in values):errors.append('unknown_'+key)
        if sources and not section.get('source_ids'):errors.append('section_without_sources')
    if plan.get('missing_evidence')!=seed['missing_evidence']:errors.append('missing_evidence_changed')
    return list(dict.fromkeys(errors))

def parse_plan(raw,seed):
    text=str(raw or '').strip()
    if text.startswith('```json') and text.endswith('```'):text=text[7:-3].strip()
    try:plan=json.loads(text)
    except (ValueError,TypeError):return deepcopy(seed),{'origin':'deterministic_fallback','errors':['invalid_json'],'model_plan_accepted':False}
    errors=validate_plan(plan,seed)
    return (deepcopy(seed),{'origin':'deterministic_fallback','errors':errors,'model_plan_accepted':False}) if errors else (
        plan,{'origin':'local_model','errors':[],'model_plan_accepted':True})
