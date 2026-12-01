"""Source-preserving reconstruction of legacy PDF extracts, never a live-index migration."""
from collections import Counter, defaultdict
from io import BytesIO
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from urllib.parse import urlsplit

OFFICIAL_HOSTS={'www.nhc.gov.cn','www.chinanutri.cn','www.chinacdc.cn','cdcp.gd.gov.cn'}


def sha(text):return hashlib.sha256(text.encode('utf-8')).hexdigest()


def normalized(text):
    return re.sub(r'\s+','',unicodedata.normalize('NFKC',text))


def title_key(text):return normalized(text).replace('《','').replace('》','')


def load_sources(path):
    data=json.loads(Path(path).read_text(encoding='utf-8'))
    sources,labels={},{}
    for source in data['sources']:
        if not re.fullmatch(r'[a-z0-9][a-z0-9-]+',source['id']) or source['id'] in sources:raise ValueError('invalid or duplicate source ID')
        for key in ('landing_url','document_url','supporting_url'):
            if key not in source:continue
            url=urlsplit(source[key])
            if url.scheme!='https' or url.hostname not in OFFICIAL_HOSTS or url.username or url.password or url.port not in (None,443):
                raise ValueError('source URL must use an explicitly allowed official host')
        for label in source['legacy_source_labels']:
            key=title_key(label)
            if key in labels and labels[key]!=source['id']:raise ValueError('ambiguous source label')
            labels[key]=source['id']
        sources[source['id']]=source
    return sources,labels


def inventory(records,sources,labels):
    groups=defaultdict(list)
    for row in records:groups[str(row['metadata'].get('source') or '')].append(row)
    result=[]
    for label,rows in sorted(groups.items()):
        source_id=labels.get(title_key(label))
        result.append({'legacy_label':label,'aliases':len(rows),'collections':dict(Counter(row['collection'] for row in rows)),
            'pdf_aliases':sum(row['id'].startswith('pdf_') for row in rows),'official_source_id':source_id,
            'provenance_state':'official_landing_identified' if source_id else 'not_mapped_in_this_batch',
            'association_basis':'declared_source_label_only','source_invalid':False,'page_text_verified':False})
    return result


def select_segments(records,source,allow_empty=False):
    labels={title_key(label) for label in source['legacy_source_labels']}
    groups=defaultdict(list);families=set()
    for row in records:
        if title_key(str(row['metadata'].get('source') or '')) not in labels:continue
        # Generated templates or manually authored summaries are not PDF extraction evidence.
        if row['collection'] not in ('kb_crowd','kb_guide','kb_staging'):continue
        match=re.fullmatch(r'(pdf_.+)_(\d+)',row['id'])
        if not match:continue
        families.add(match.group(1));groups[int(match.group(2))].append(row)
    if not groups:
        if allow_empty:return []
        raise ValueError('no matching legacy PDF segments')
    if len(families)!=1:raise ValueError('multiple PDF import families require explicit reconciliation')
    segments=[]
    for index,aliases in sorted(groups.items()):
        if len({row['document'] for row in aliases})!=1:raise ValueError('same segment index has conflicting original text')
        text=aliases[0]['document']
        segments.append({'index':index,'original_text':text,'original_hash':sha(text),
            'aliases':[{'collection':row['collection'],'id':row['id']} for row in sorted(aliases,key=lambda row:(row['collection'],row['id']))]})
    return segments


def reconstruct(segments,min_overlap=32):
    """Remove only exact normalized overlaps, never concatenate over missing segment ordinals."""
    if not segments:return [],[],[]
    blocks=[];previous=None;overlaps=[]
    for segment in segments:
        text=normalized(segment['original_text'])
        if not text:raise ValueError('empty PDF segment')
        if previous is None or segment['index']!=previous+1:
            blocks.append({'text':text,'spans':[{'start':0,'end':len(text),'index':segment['index']} ]})
        else:
            block=blocks[-1];overlap=0
            for width in range(min(len(block['text']),len(text)),min_overlap-1,-1):
                if block['text'].endswith(text[:width]):overlap=width;break
            start=len(block['text'])-overlap
            block['text']+=text[overlap:]
            block['spans'].append({'start':start,'end':len(block['text']),'index':segment['index']})
            overlaps.append({'left_index':previous,'right_index':segment['index'],'exact_normalized_overlap':overlap})
        previous=segment['index']
    maximum=max(segment['index'] for segment in segments)
    missing=sorted(set(range(maximum+1))-{segment['index'] for segment in segments})
    return blocks,missing,overlaps


def page_matches(text,pages):
    """Return exact normalized full-text occurrences, including cross-page spans; no fuzzy attribution."""
    query=normalized(text)
    if len(query)<40:return {'state':'insufficient_text','locations':[]}
    joined='';spans=[];previous_page=None
    for page in pages:
        if type(page['page']) is not int or page['page']<1 or (previous_page is not None and page['page']!=previous_page+1):
            raise ValueError('PDF pages must be consecutive physical page numbers')
        previous_page=page['page']
        start=len(joined);joined+=normalized(page['text']);spans.append((page['page'],start,len(joined)))
    locations=[];start=0
    while True:
        pos=joined.find(query,start)
        if pos<0:break
        end=pos+len(query)
        locations.append([page for page,left,right in spans if left<end and right>pos]);start=pos+1
    return {'state':'exact_text_located' if len(locations)==1 else 'ambiguous_repeated_text' if locations else 'not_located',
            'locations':locations}


def extraction_warnings(text):
    # Detect possible page/footer numbers inside words; never delete or reinterpret them.
    words=('导致','也可','可以','不同','根据','需要','合理','适当','成人','患者','原则','建议','指南','营养','四种','血糖','肥胖','食品')
    findings=[]
    for word in words:
        for match in re.finditer(re.escape(word[0])+r'\d{1,3}'+re.escape(word[1:]),text):
            findings.append({'kind':'possible_inline_page_number','text':match.group(),'offset':match.start(),
                             'action':'check_original_pdf_without_automatic_numeric_cleanup'})
    return sorted(findings,key=lambda item:item['offset'])


def chunk_ranges(text,limit=600):
    start=0
    while start<len(text):
        end=min(len(text),start+limit)
        if end<len(text):
            boundaries=[m.end() for m in re.finditer(r'[。！？；]',text[start:end]) if m.end()>=limit//2]
            if boundaries:end=start+boundaries[-1]
        if len(text)-end<20:end=len(text)
        yield start,end
        start=end


def build_candidates(source,segments,pages=None):
    blocks,missing,overlaps=reconstruct(segments)
    segment_lookup={segment['index']:segment for segment in segments}
    entries=[]
    for block_index,block in enumerate(blocks):
        text=block['text'];body_start=0;anchor=normalized(source.get('content_start_anchor',''))
        if block_index==0 and anchor and '目录' in text[:500]:
            first=text.find(anchor);second=text.find(anchor,first+len(anchor)) if first>=0 else -1
            if second>=0:body_start=second
        for start,end in chunk_ranges(text[body_start:]):
            start+=body_start;end+=body_start;excerpt=text[start:end]
            if len(excerpt)<20:continue
            parents=[segment_lookup[span['index']] for span in block['spans'] if span['start']<end and span['end']>start]
            aliases=[alias for parent in parents for alias in parent['aliases']]
            location=page_matches(excerpt,pages) if pages is not None else {'state':'original_pdf_unavailable','locations':[]}
            content_hash=sha(excerpt)
            entries.append({'id':source['id']+'-b'+str(block_index)+'-o'+str(start)+'-'+content_hash[:16],'kind':'guideline_excerpt',
                'source_id':source['id'],'source_url':source.get('document_url') or source.get('landing_url',''),
                'title':source['title']+' · 重建片段 '+str(len(entries)+1),'text':excerpt,'content_hash':content_hash,
                'review_status':'pending_review','version':1,'derived_from':[alias['collection']+':'+alias['id'] for alias in aliases],
                'population_tags':source['population_tags'],'topic_tags':['中国官方食养指南','存量重建'],
                'representation':'normalized_legacy_pdf_projection','legacy_aliases':aliases,
                'legacy_segment_hashes':[parent['original_hash'] for parent in parents],
                'source_landing_url':source.get('landing_url',''),'publisher':source['publisher'],'edition':source['edition'],
                'source_section':'原文重建，章节层级待核对','source_location':location,
                'extraction_warnings':extraction_warnings(excerpt),
                'source_check':{'publisher_page_read':bool(source.get('landing_checked_at')),'clinical_review_complete':False},
                'limitations':source['scope']+' 保留用户已确认有效的官方文档内容；本轮重建来源链路。未核对的PDF页码不推造，表格结构与人群适用性待验证，不自动发布。'})
    return {'entries':entries,'blocks':blocks,'segments':segments,'missing_segment_indices':missing,'overlaps':overlaps,
            'representation':'normalized_legacy_pdf_projection','pdf_file_hash':None,
            'full_document_verified':False,'automatic_publication':False}


def read_pdf(path,source):
    # Optional offline tooling already available in this environment; no full AI/model initialization.
    from PyPDF2 import PdfReader
    path=Path(path);raw=path.read_bytes()
    if not raw.startswith(b'%PDF-'):raise ValueError('not a PDF file')
    reader=PdfReader(BytesIO(raw))
    pages=[{'page':index+1,'text':page.extract_text() or ''} for index,page in enumerate(reader.pages)]
    text=normalized(''.join(page['text'] for page in pages))
    if normalized(source['title']) not in text or normalized(source['publisher']) not in text:
        raise ValueError('PDF title/publisher do not match declared source')
    if source.get('standard_id'):
        compact=lambda value:re.sub(r'[—–−-]','',normalized(value))
        if compact(source['standard_id']) not in compact(text):raise ValueError('PDF standard identifier does not match declared edition')
    return pages,hashlib.sha256(raw).hexdigest()


def build_pdf_candidates(source,pages,pdf_hash):
    """Rebuild from user-supplied source pages; locations come from extraction, not title similarity."""
    entries=[];excluded=[]
    for page in pages:
        text=normalized(page['text'])
        if len(text)<20 or (len(text)<100 and normalized(source['title']) in text) or (text.startswith('目录') and re.search(r'\.{3,}|…{2,}',text)):
            excluded.append({'page':page['page'],'reason':'cover_navigation_or_short_text','characters':len(text)})
            continue
        for start,end in chunk_ranges(text):
            excerpt=text[start:end]
            if len(excerpt)<20:continue
            content_hash=sha(excerpt)
            entries.append({'id':source['id']+'-p'+str(page['page'])+'-o'+str(start)+'-'+content_hash[:16],
                'kind':'guideline_excerpt' if source.get('document_class','national_food_guidance')=='national_food_guidance' else 'source_excerpt','source_id':source['id'],
                'source_url':source.get('document_url') or source.get('landing_url',''),
                'title':source['title']+' · PDF第'+str(page['page'])+'页', 'text':excerpt,'content_hash':content_hash,
                'review_status':'pending_review','version':source.get('candidate_version',1),
                'document_class':source.get('document_class','national_food_guidance'),
                'retrieval_domains':source.get('retrieval_domains',['health_guidance']),
                'automatic_numeric_ingest':False,
                'derived_from':['sha256:'+pdf_hash+'#page='+str(page['page'])],
                'population_tags':source['population_tags'],'topic_tags':['中国来源原件','原件重建',source.get('document_class','national_food_guidance')],
                'representation':'normalized_user_supplied_pdf_extract','source_file_sha256':pdf_hash,
                'source_page_text_sha256':sha(page['text']),'normalized_page_offsets':{'start':start,'end':end},
                'source_landing_url':source.get('landing_url',''),'publisher':source['publisher'],'edition':source['edition'],
                'source_section':'PDF物理第'+str(page['page'])+'页，章节层级待核对',
                'source_location':{'state':'extracted_from_pdf','locations':[[page['page']]]},
                'neighbor_pages':[number for number in (page['page']-1,page['page']+1) if 1<=number<=len(pages)],
                'extraction_warnings':extraction_warnings(excerpt),
                'source_check':{'publisher_page_read':bool(source.get('landing_checked_at')),'clinical_review_complete':False},
                'limitations':source['scope']+' 来源为用户提供的官方PDF原件；页码为物理页而非印刷页码。表格列关系及跨页适用条件须结合原页上下文核对，不从扁平文本自动生成成分数值或个体处方。'})
    return {'entries':entries,'excluded_pages':excluded}
