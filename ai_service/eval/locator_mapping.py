"""Propose locator mappings from frozen chunks, never rewrite gold or approve sources."""
import hashlib
import re
from eval.knowledge_gate import ref_key, usable_evidence
from eval.retrieval_manifest import digest_json


def propose_mappings(items, records, limit=5):
    if type(limit) is not int or limit < 1:
        raise ValueError('invalid_candidate_limit')
    ids=[r['id'] for r in records]
    if len(ids)!=len(set(ids)):
        raise ValueError('duplicate_chunk_id')
    by_path={}
    for row in records:
        by_path.setdefault(row['id'].partition('#')[0],[]).append(row)
    mappings=[]
    for case in usable_evidence(items):
        for locator in case.get('relevant_ids',[]):
            path,_,anchor=locator.partition('#')
            pool=by_path.get(path,[])
            page=re.match(r'^page=(\d+)(?:\s+(.*))?$',anchor)
            phrase=(page.group(2) or '').strip() if page else anchor.strip()
            stripped_phrase=re.sub(r'^\d+(?:\.\d+)*\s+(?=[\u4e00-\u9fff])', '', phrase)
            candidates=[]
            for row in pool:
                cid=row['id'];body=row['text']
                if page and not re.match(r'^page='+page.group(1)+r'(?:#\d+)?$',cid.partition('#')[2]):
                    continue
                matched_phrase=phrase
                basis='chunk_body'
                if cid==locator:
                    method='exact_id'
                elif ref_key(cid)==ref_key(locator):
                    method='normalized_key'
                elif phrase and phrase.casefold() in body.casefold():
                    method='full_locator_phrase'
                elif not page and phrase and phrase.casefold() in cid.partition('#')[2].casefold():
                    method='heading_phrase';basis='chunk_anchor'
                elif not page and stripped_phrase!=phrase and stripped_phrase.casefold() in cid.partition('#')[2].casefold():
                    method='numbered_heading_phrase';basis='chunk_anchor';matched_phrase=stripped_phrase
                elif not page and stripped_phrase!=phrase and stripped_phrase.casefold() in body.casefold():
                    method='numbered_body_phrase';matched_phrase=stripped_phrase
                elif page and not phrase:
                    method='page_only'
                else:
                    continue
                spans=[{'start':m.start(),'end':m.end()} for m in re.finditer(re.escape(matched_phrase),body,re.I)] if matched_phrase and basis=='chunk_body' else []
                start=spans[0]['start'] if spans else 0
                excerpt_start=max(0,start-120)
                candidates.append({'chunk_id':cid,'method':method,
                    'content_sha256':hashlib.sha256(body.encode()).hexdigest(),
                    'matched_phrase':matched_phrase,'match_basis':basis,
                    'literal_spans':spans,'offset_basis':'python_unicode_codepoints_in_frozen_chunk',
                    'excerpt_start':excerpt_start,'excerpt':body[excerpt_start:excerpt_start+1000]})
            rank={'exact_id':0,'normalized_key':1,'full_locator_phrase':2,'heading_phrase':3,'numbered_heading_phrase':4,'numbered_body_phrase':5,'page_only':6}
            candidates.sort(key=lambda r:(rank[r['method']],r['chunk_id']))
            mappings.append({'case_id':case['id'],'query':case.get('query'),
                'original_locator':locator,'same_path_chunk_count':len(pool),
                'status':'candidate_found' if candidates else ('path_not_in_snapshot' if not pool else 'locator_unresolved'),
                'candidate_count':len(candidates),'ambiguous':len(candidates)>1,
                'candidates':candidates[:limit],'truncated':len(candidates)>limit,
                'review_status':'pending','original_source_verified':False,
                'eligible_for_scoring':False})
    return {'schema_version':'locator-proposals-v2','dataset_sha256':digest_json(items),
        'corpus_sha256':digest_json(sorted(records,key=lambda r:r['id'])),
        'scope':'frozen_chunk_location_only_not_original_document_verification',
        'automatic_activation_allowed':False,'mappings':mappings}
