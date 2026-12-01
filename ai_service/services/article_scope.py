"""Apply validated editorial scope in the shared introduction, without changing research facts."""
from hashlib import sha256
import re
from services.article_paragraphs import scope_signals

def ensure_shared_scope(article,plan,configured):
    report={'applied':False,'source':'validated_article_plan.scope_text','model_called':False}
    if not configured or plan is None:return article,dict(report,status='not_applicable')
    scope=plan.get('scope_text')
    if not isinstance(scope,str) or not scope.strip():raise ValueError('missing_validated_scope_text')
    if article.count('【#ALL_INTRO#】')!=1 or article.count('【#COMMON_BEGIN#】')!=1 or article.count('【#COMMON_END#】')!=1:
        return article,dict(report,status='ambiguous_mother_structure')
    intro=re.search(r'【#ALL_INTRO#】([\s\S]*?)(?=【#|$)',article)
    common=re.search(r'【#COMMON_BEGIN#】([\s\S]*?)【#COMMON_END#】',article)
    shared=(intro.group(1) if intro else '')+'\n'+(common.group(1) if common else '')
    if all(scope_signals(shared).values()):return article,dict(report,status='shared_scope_detected')
    if scope in shared:return article,dict(report,status='exact_scope_already_present')
    repaired=article.replace('【#ALL_INTRO#】','【#ALL_INTRO#】\n\n'+scope+'\n',1)
    report.update(applied=True,status='inserted_shared_editorial_scope',
      before_sha256=sha256(article.encode()).hexdigest(),after_sha256=sha256(repaired.encode()).hexdigest())
    return repaired,report
