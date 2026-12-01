"""Deterministic article-topic routing and budgeted source excerpts, not clinical review."""
from copy import deepcopy
from hashlib import sha256
from html import unescape
import re

_LABELS = {
 'background':'background','objective':'background','objectives':'background','目的':'background','背景':'background',
 'methods':'methods','method':'methods','方法':'methods',
 'results':'results','result':'results','findings':'results','结果':'results',
 'conclusion':'conclusions','conclusions':'conclusions','interpretation':'conclusions','结论':'conclusions',
 'limitations':'limitations','limitation':'limitations','局限':'limitations','局限性':'limitations',
}
_LABEL_PATTERN='|'.join(sorted(_LABELS,key=len,reverse=True))

def plain_abstract(raw):
    text = str(raw or '')
    text = re.sub(r'<(?:h[1-6]|b|strong)[^>]*>\s*('+_LABEL_PATTERN+r')\s*</(?:h[1-6]|b|strong)>',r'\n\1: ',text,flags=re.I)
    text = re.sub(r'<(?:p|div|br|/p|/div)\b[^>]*>','\n',text,flags=re.I)
    text = unescape(re.sub(r'<[^>]*>',' ',text))
    return re.sub(r'[ \t]+',' ',text).strip()

def topic_profile(topic, audience):
    topic=str(topic or '')
    if re.search(r'蛋白|protein',topic,re.I) and (
        re.search(r'增肌|抗阻|肌肉|训练|muscle|resistance|exercise',topic,re.I)
        or str(audience or '') in ('健身人群','健身用户','运动人群','运动用户','增肌人群','健身','运动')):
        return 'adult_resistance_protein'
    return 'unconfigured'

def filter_for_article(records, topic, audience):
    """Pilot profile is deliberately narrow; unknown topics are explicitly unconfigured."""
    profile=topic_profile(topic,audience)
    kept,dropped=[],[]
    for record in records:
        reason=None
        title=str(record.get('title') or record.get('orig_title') or '')
        content=plain_abstract(record.get('content'))
        if profile=='adult_resistance_protein':
            population = ' '.join(str(record.get(key) or '') for key in ('group','sub_group','population_tags'))
            if re.search(r'老年|孕妇|妊娠|青少年|儿童|婴幼儿|elderly|older adults?|pregnan|adolescent|children',population,re.I) and not re.search(r'老年|儿童|青少年|妊娠|孕|older|aging|adolescent',str(topic),re.I):
                reason='explicit_population_requires_separate_scope'
            elif re.search(r'creatine|肌酸',title,re.I) and not re.search(r'creatine|肌酸',str(topic),re.I):
                reason='different_intervention_creatine'
            elif re.search(r'aging|ageing|elderly|older adults?|geriatric|老年|婴幼儿|pregnan|children|adolescent',title,re.I) and not re.search(r'老年|儿童|青少年|妊娠|孕|older|aging|adolescent',str(topic),re.I):
                reason='different_population_requires_separate_scope'
            elif not re.search(r'protein|蛋白',title+' '+content,re.I):
                reason='missing_protein_focus'
            elif not re.search(r'resistance|exercise|training|muscle|抗阻|运动|训练|肌肉',title+' '+content,re.I):
                reason='missing_training_context'
        if reason:
            dropped.append({'id':record.get('id') or record.get('card_id') or record.get('pmid',''),
                            'title':title,'reason':reason})
        else:kept.append(record)
    return kept,{'profile':profile,'configured':profile!='unconfigured','input':len(records),'kept':len(kept),'dropped':dropped,'clinical_review_complete':False}

def _sentences(text):
    # Decimal points are not sentence boundaries. Long sentences are never cut mid-number.
    return [x.strip() for x in re.split(r'(?<=[.!?])\s+(?=[A-Z])|(?<=[。！？])',text) if x.strip()]

def numbered_excerpt(text,budget,raw):
    markers=list(re.finditer(r'(?<!\d)(\d{1,2})\)\s+',text))
    numbers=[int(m.group(1)) for m in markers]
    if len(markers)<3 or numbers!=list(range(1,len(numbers)+1)):return None
    items=[text[m.start():markers[i+1].start() if i+1<len(markers) else len(text)].strip() for i,m in enumerate(markers)]
    preface=text[:markers[0].start()].strip()
    priority=[];required=[]
    for index,value in enumerate(items):
        protein=bool(re.search(r'protein|蛋白',value,re.I))
        dose=bool(re.search(r'g\s*/\s*kg|克[／/]公斤|克[／/]千克',value,re.I))
        score=200*int(protein and dose)+80*int(protein)+20*int(bool(re.search(r'meal|energy deficit|hypocalor|餐|能量缺口',value,re.I)))
        priority.append((-score,index))
        if protein and dose:required.append(index)
    notice='[摘要节选；未选条目不能据此推断原文没有相关建议。]'
    chosen=[];used=len(notice)+1
    for index in required:
        if used+len(items[index])+2>budget:raise ValueError('numbered_abstract_budget_omits_dose_conditions')
        chosen.append(index);used+=len(items[index])+2
    # Scope/preface is useful, but must not displace dose statements and their conditions.
    include_preface=bool(preface) and used+len(preface)+2<=budget
    if include_preface:used+=len(preface)+2
    for _,index in sorted(priority):
        if index in chosen:continue
        if used+len(items[index])+2<=budget:chosen.append(index);used+=len(items[index])+2
    excerpt='\n'.join([notice]+([preface] if include_preface else [])+[items[i] for i in sorted(chosen)])
    if len(excerpt)>budget:raise ValueError('excerpt_budget_exceeded')
    return excerpt,{'source_sha256':sha256(raw.encode()).hexdigest(),'source_characters':len(raw),
        'plain_characters':len(text),'selected_characters':len(excerpt),'truncated':True,
        'mode':'numbered_complete_statements','sections_present':['numbered_positions'],
        'sections_omitted':[],'statement_numbers_selected':[i+1 for i in sorted(chosen)],
        'statement_numbers_omitted':[i+1 for i in range(len(items)) if i not in chosen],
        'omission_marker_inserted':True,'clinical_review_complete':False}

def source_excerpt(record, budget):
    raw=str(record.get('content') or '')
    text=plain_abstract(raw)
    matches=list(re.finditer(r'(?<!\w)('+_LABEL_PATTERN+r')\s*[:：]\s*',text,re.I))
    sections=[]
    if matches:
        if text[:matches[0].start()].strip():sections.append(('background',text[:matches[0].start()].strip()))
        for i,match in enumerate(matches):
            end=matches[i+1].start() if i+1<len(matches) else len(text)
            sections.append((_LABELS[match.group(1).lower()],text[match.end():end].strip()))
    else:sections=[('unstructured',text)]
    if len(text)<=budget:
        return text,{'source_sha256':sha256(raw.encode()).hexdigest(),'source_characters':len(raw),
          'plain_characters':len(text),'selected_characters':len(text),'truncated':False,
          'mode':'full_abstract','sections_present':list(dict.fromkeys(k for k,_ in sections)),
          'sections_omitted':[],'clinical_review_complete':False}
    if not matches:
        numbered=numbered_excerpt(text,budget,raw)
        if numbered is not None:return numbered
    candidates=[]
    for index,(key,body) in enumerate(sections):
        for n,sentence in enumerate(_sentences(body)):
            candidates.append((index,n,key,sentence))
    selected={};used=0
    def take(item):
        nonlocal used
        index,n,key,sentence=item
        overhead=len(key)+4 if index not in selected else 6
        cost=len(sentence)+overhead
        if used+cost>budget:return False
        selected.setdefault(index,[]).append((n,sentence));used+=cost;return True
    if matches:
        # Preserve at least one complete sentence per key section, then round-robin fill.
        order={'conclusions':0,'results':1,'limitations':2,'methods':3,'background':4}
        for index in sorted(range(len(sections)),key=lambda i:(order.get(sections[i][0],5),i)):
            first=next((item for item in candidates if item[0]==index),None)
            if first:take(first)
        required={k for k,b in sections if b and k in ('results','conclusions','limitations')}
        included={sections[i][0] for i in selected}
        if required-included:raise ValueError('abstract_budget_omits_critical_section')
        for item in sorted(candidates,key=lambda x:(x[1],order.get(x[2],5),x[0])):
            if item[0] in selected and any(n==item[1] for n,_ in selected[item[0]]):continue
            take(item)
    else:
        # Unknown section structure: explicitly preserve complete opening AND final sentences.
        if not candidates:raise ValueError('abstract_has_no_complete_excerpt')
        if not take(candidates[-1]):raise ValueError('abstract_budget_cannot_preserve_tail_sentence')
        if len(candidates)>1 and not take(candidates[0]):raise ValueError('abstract_budget_cannot_preserve_opening_sentence')
        for item in candidates[1:-1]:take(item)
    rendered=[]
    for index,items in sorted(selected.items()):
        ordered=sorted(items);parts=[];previous=None
        for number,sentence in ordered:
            if previous is not None:parts.append(' […] ' if number>previous+1 else ' ')
            parts.append(sentence);previous=number
        body=''.join(parts)
        rendered.append((sections[index][0]+': ' if matches else '')+body)
    excerpt='\n'.join(rendered)
    if len(excerpt)>budget:raise ValueError('excerpt_budget_exceeded')
    omitted=[key for i,(key,body) in enumerate(sections) if body and i not in selected]
    return excerpt,{'source_sha256':sha256(raw.encode()).hexdigest(),'source_characters':len(raw),
       'plain_characters':len(text),'selected_characters':len(excerpt),'truncated':True,
       'mode':'structured_complete_sentences' if matches else 'unstructured_opening_and_tail',
       'sections_present':list(dict.fromkeys(k for k,_ in sections)), 'sections_omitted':omitted,
       'omitted_sentences':len(candidates)-sum(len(v) for v in selected.values()),
       'omission_marker_inserted':any(' […] ' in part for part in rendered),
       'clinical_review_complete':False}

def build_evidence_pack(records,total_budget=12000,per_source_limit=2400):
    if type(total_budget) is not int or type(per_source_limit) is not int or total_budget<1 or per_source_limit<1:
        raise ValueError('invalid_abstract_budget')
    if not records:return {'records':[],'report':{'sources':0,'selected_characters':0,'total_budget':total_budget,'clinical_review_complete':False}}
    budget=min(per_source_limit,total_budget//len(records))
    if budget<200:raise ValueError('too_many_sources_for_abstract_budget')
    packed=[]
    for record in records:
        excerpt,report=source_excerpt(record,budget)
        item=deepcopy(record)
        # Original content remains in evidence snapshots; prompt text is explicitly separate.
        item['prompt_excerpt']=excerpt;item['excerpt_report']=report
        packed.append(item)
    return {'records':packed,'report':{'sources':len(packed),'total_budget':total_budget,
       'per_source_budget':budget,'selected_characters':sum(len(r['prompt_excerpt']) for r in packed),
       'truncated_sources':sum(r['excerpt_report']['truncated'] for r in packed),
       'clinical_review_complete':False}}
