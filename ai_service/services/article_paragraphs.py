"""Read-only paragraph provenance and limited scope signals; never medical approval."""
from collections import Counter
from hashlib import sha256
import json
import re
from services.article_claims import audit_article_claims

_SECTIONS={'ALL_INTRO':('short','medium','long'),'COMMON':('short','medium','long'),
 'DEEP_PLUS':('medium','long'),'DEBATE_ZONE':('long',),'CONCLUDE_FAST':('short',),
 'CONCLUDE_DEEP':('medium',),'CONCLUDE_ALL':('long',),
 'SUMMARY_FAST':('short',),'SUMMARY_DEEP':('medium',),'SUMMARY_ALL':('long',)}
_MARKER=re.compile(r'【#([A-Z_]+)#】')

def _kind(text):
    if text.startswith(('```','~~~')):return 'code'
    if text.lstrip().startswith('|'):return 'table'
    if re.match(r'^#{1,6}\s',text):return 'heading'
    return 'prose'

def paragraphs(article):
    markers=list(_MARKER.finditer(article));out=[];issues=[];occurrences=Counter()
    if not markers:
        segments=[('BODY',0,len(article))];issues.append({'code':'unmarked_body'})
    else:
        counts=Counter(m.group(1) for m in markers)
        issues.extend({'code':'duplicate_marker','marker':name} for name,count in counts.items() if count>1)
        segments=[(m.group(1),m.end(),markers[i+1].start() if i+1<len(markers) else len(article)) for i,m in enumerate(markers)]
    for tag,start,end in segments:
        if tag.endswith('_END') or tag in ('META','REF_LIST'):continue
        section=tag[:-6] if tag.endswith('_BEGIN') else tag
        text=article[start:end];offset=start;block_start=None;fence=None
        def emit(a,b):
            raw=article[a:b];left=len(raw)-len(raw.lstrip());right=len(raw.rstrip())
            if right<=left:return
            a+=left;b=a+right-left;value=article[a:b]
            digest=sha256((section+'\0'+value).encode()).hexdigest()[:16]
            occurrences[digest]+=1
            out.append({'paragraph_id':'p-'+digest+'-'+str(occurrences[digest]),'section':section,
                'start':a,'end':b,'utf16_start':len(article[:a].encode('utf-16-le'))//2,
                'utf16_end':len(article[:b].encode('utf-16-le'))//2,
                'kind':_kind(value),'text':value,'content_sha256':sha256(value.encode()).hexdigest(),
                'view_membership':list(_SECTIONS.get(section,())),'is_summary':section.startswith('SUMMARY_')})
        for line in text.splitlines(keepends=True):
            stripped=line.strip();match=re.match(r'^(`{3,}|~{3,})',stripped)
            if match:
                token=match.group(1)
                if fence is None:
                    if block_start is not None:emit(block_start,offset)
                    block_start=offset;fence=token
                elif token[0]==fence[0] and len(token)>=len(fence):
                    emit(block_start,offset+len(line));block_start=None;fence=None
            elif fence is None and re.match(r'^#{1,6}\s',stripped):
                if block_start is not None:emit(block_start,offset)
                emit(offset,offset+len(line));block_start=None
            elif fence is None and stripped.startswith('|') and block_start is not None and not article[block_start:offset].lstrip().startswith('|'):
                emit(block_start,offset);block_start=offset
            elif fence is None and block_start is not None and article[block_start:offset].lstrip().startswith('|') and stripped and not stripped.startswith('|'):
                emit(block_start,offset);block_start=offset
            elif not stripped and fence is None:
                if block_start is not None:emit(block_start,offset);block_start=None
            elif block_start is None:block_start=offset
            offset+=len(line)
        if block_start is not None:emit(block_start,end)
        if fence is not None:issues.append({'code':'unclosed_code_fence','section':section})
    return out,issues

def scope_signals(text):
    adult=bool(re.search(r'健康成人|成年人|(?:面向|适用).{0,12}成人|healthy adults?',text,re.I))
    special=bool(re.search(r'未成年人|儿童|妊娠|孕妇|肾病|限制蛋白质|特殊人群',text))
    caution=bool(re.search(r'不(?:能|应|宜|适用)|不可|不直接|个体化|专业|评估|指导',text))
    return {'adult_scope_signal_found':adult,'exclusion_or_individualization_signal_found':special and caution}

def audit_view_texts(views,configured=True,basis='caller_supplied_view_text'):
    result={};findings=[]
    if not configured:return {'configured':False,'views':{},'findings':[],'clinical_review_complete':False}
    for name,text in views.items():
        signals=scope_signals(text);result[name]=signals
        for key,found in signals.items():
            if not found:findings.append({'code':key.replace('_found','_not_detected'),'view':name,'severity':'manual_review'})
    return {'configured':True,'basis':basis,'views':result,'findings':findings,
            'clinical_review_complete':False,'coverage_complete':False,'publication_allowed':False}

def paragraph_claim_report(article,ledger):
    nodes,issues=paragraphs(article);parts=article.split('【#REF_LIST#】',1)
    refs='\n【#REF_LIST#】\n'+(parts[1] if len(parts)>1 else '')
    counts=Counter();all_findings=[];all_uses=[]
    for node in nodes:
        if node['kind']!='prose':
            node.update(status='excluded_from_prose_claim_screen',claims=[]);counts[node['status']]+=1;continue
        review=audit_article_claims(node['text']+refs,ledger)
        uses=review.get('uses',[]);claims=[]
        for use in uses:
            start=node['start']+use['article_start'];end=node['start']+use['article_end']
            if article[start:end]!=use['text']:raise ValueError('paragraph_claim_offset_mismatch')
            all_uses.append(dict(use,paragraph_id=node['paragraph_id'],article_start=start,article_end=end))
        for claim_id in dict.fromkeys(use['claim_id'] for use in uses):
            matching=[u for u in uses if u['claim_id']==claim_id]
            findings=[f for f in review['findings'] if f['claim_id']==claim_id]
            codes=list(dict.fromkeys(f['code'] for f in findings))
            binding=matching[0]['binding_status']
            status='located_and_cited_pending_review' if binding=='located_pending_review' and not codes else 'needs_review'
            claims.append({'claim_id':claim_id,'status':status,'source_binding_status':binding,
                           'risk_codes':codes,'clinical_review_complete':False})
            for finding in findings:
                start=node['start']+finding['article_start'];end=node['start']+finding['article_end']
                # Explicitly verify offsets before handing them to a UI or another agent.
                if article[start:end]!=finding['text']:raise ValueError('paragraph_claim_offset_mismatch')
                all_findings.append(dict(finding,paragraph_id=node['paragraph_id'],article_start=start,article_end=end))
        node['claims']=claims
        node['status']='outside_current_claim_coverage' if not claims else (
            'needs_review' if any(c['status']=='needs_review' for c in claims) else 'located_and_cited_pending_review')
        counts[node['status']]+=1
    projected={view:'\n\n'.join(n['text'] for n in nodes if view in n['view_membership'] and n['kind']!='code' and not n['is_summary'])
               for view in ('short','medium','long')}
    boundary=audit_view_texts(projected,ledger.get('configured',False),basis='mother_section_membership_before_java_cleanup')
    boundary['requires_actual_java_split_verification']=True
    boundary['projection_includes_summaries']=False
    return {'article_sha256':sha256(article.encode()).hexdigest(),
            'claim_ledger_sha256':sha256(json.dumps(ledger,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),'offset_unit':'python_unicode_code_points',
            'frontend_offset_unit':'utf16_code_units','paragraphs':nodes,'structure_findings':issues,
            'status_counts':dict(counts),'findings':all_findings,'uses':all_uses,'view_scope_report':boundary,
            'configured':bool(ledger.get('configured')),'coverage_complete':False,
            'clinical_review_complete':False,'requires_review':bool(ledger.get('configured')),
            'publication_allowed':False,'scope':'prose_two_core_claims_and_lexical_scope_signals'}
