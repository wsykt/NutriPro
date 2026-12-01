"""Check actual derived view text and reference resolution, never clinical approval."""
import re


def review_actual_views(views, references, profile):
    if profile not in ('protein','vitamin-d'):
        raise ValueError('unknown_view_profile')
    if set(views) != {'short','medium','long'}:
        raise ValueError('three_actual_views_required')
    numbers=[m.group(1) for line in references for m in [re.match(r'^\[(\d+)\]',line)] if m]
    findings=[];rows={}
    if len(numbers)!=len(set(numbers)):
        findings.append({'code':'duplicate_reference_number'})
    for name,parts in views.items():
        content=parts.get('content') or ''
        summary=parts.get('summary') or ''
        citations=set(re.findall(r'\[(\d+)\]',content+'\n'+summary))
        unresolved=sorted(citations-set(numbers))
        scope=(bool(re.search(r'健康.{0,12}成人|健康.{0,12}成年人',content)) and
               bool(re.search(r'未成年人|儿童',content)) and
               bool(re.search(r'孕|妊娠',content)) and '限制蛋白' in content) if profile=='protein' else (
               bool(re.search(r'19[–—~-]74',content)) and
               '妊娠' in content and '哺乳' in content and '不直接套用' in content)
        if not content.strip():findings.append({'view':name,'code':'empty_actual_view'})
        if not scope:findings.append({'view':name,'code':'required_scope_not_detected'})
        if unresolved:findings.append({'view':name,'code':'unresolved_citations','numbers':unresolved})
        rows[name]={'scope_detected':scope,'unresolved_citations':unresolved,
                    'body_non_whitespace':len(re.sub(r'\s','',content)),
                    'han_characters':len(re.findall(r'[\u4e00-\u9fff]',content)),
                    'summary_non_whitespace':len(re.sub(r'\s','',summary)),
                    'cited_reference_numbers':sorted(citations)}
    return {'basis':'actual_java_split_text','views':rows,'findings':findings,
            'limited_checks_pass':not findings,'coverage_complete':False,
            'clinical_review_complete':False,'publication_allowed':False}
