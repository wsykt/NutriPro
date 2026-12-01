"""Offline, source-preserving PDF layout extraction. No OCR, indexing or approval."""
import hashlib
from pathlib import Path
import re
from eval.retrieval_manifest import digest_json

EXTRACTOR_VERSION = 'pdf-layout-v1'


def extract_layout(path, *, with_tables=False):
    import pymupdf
    path=Path(path)
    original=path.read_bytes()
    source_hash=hashlib.sha256(original).hexdigest()
    pages=[]
    with pymupdf.open(stream=original,filetype='pdf') as document:
        if document.needs_pass:
            raise ValueError('encrypted_pdf_requires_password')
        for index,page in enumerate(document):
            layout=page.get_text('dict',sort=False)
            blocks=[]
            for ordinal,block in enumerate(layout['blocks']):
                if block['type']!=0:
                    continue
                lines=[]
                for line in block.get('lines',[]):
                    spans=[{key:span.get(key) for key in ('text','bbox','font','size','flags')}
                           for span in line['spans']]
                    lines.append({'bbox':line['bbox'],'dir':line.get('dir'),
                                  'text':''.join(s['text'] for s in spans),'spans':spans})
                raw='\n'.join(line['text'] for line in lines)
                warnings=[]
                if '\ufffd' in raw:warnings.append('replacement_character')
                if re.search(r'(^|\n)\s*表\s*\d+',raw):warnings.append('table_caption_candidate')
                if re.search(r'(^|\n)\s*\d+(?:\.\d+)+\s+',raw):warnings.append('numbered_heading_candidate')
                blocks.append({'block_id':f'{source_hash[:16]}-p{index+1}-b{ordinal}',
                    'bbox':block['bbox'],'raw_text':raw,'text_sha256':hashlib.sha256(raw.encode()).hexdigest(),
                    'lines':lines,'quality_flags':warnings,'semantic_role':'unclassified'})
            text_count=sum(len(b['raw_text'].strip()) for b in blocks)
            image_count=sum(b['type']==1 for b in layout['blocks'])
            status='text_available' if text_count else ('image_only_needs_ocr' if image_count else 'no_extractable_text_needs_visual_check')
            table_report = None
            if with_tables:
                from kb_forge.pdf_tables import extract_tables
                table_report = extract_tables(page,blocks)
            pages.append({'pdf_page':index+1,'printed_page':None,'width':page.rect.width,
                'height':page.rect.height,'rotation':page.rotation,
                'coordinate_basis':'pymupdf_unrotated_page_points',
                'unrotated_page_bounds':list(page.rect * page.derotation_matrix),
                'status':status,'text_characters':text_count,'image_count':image_count,
                'blocks':blocks,'reading_order':'extractor_native_unverified',
                'tables_status':table_report['status'] if table_report else 'not_extracted',
                'table_report':table_report,'ocr_status':'not_run','review_status':'pending'})
    result={'schema_version':EXTRACTOR_VERSION,'source_file':str(path.resolve()),
        'source_sha256':source_hash,'source_version_id':source_hash,
        'extractor':{'name':'PyMuPDF','version':pymupdf.VersionBind,'sort':False,'with_tables':with_tables,'table_contract':'pdf-tables-v1' if with_tables else None},
        'page_count':len(pages),'pages':pages,'review_status':'pending',
        'original_source_authenticity_verified':False,'automatic_activation_allowed':False}
    result['extraction_sha256']=digest_json({k:v for k,v in result.items() if k!='source_file'})
    return result


def write_layout(path,output, *, with_tables=False):
    import json
    output=Path(output)
    if output.resolve()==Path(path).resolve():raise ValueError('cannot_overwrite_source')
    result=extract_layout(path,with_tables=with_tables)
    output.parent.mkdir(parents=True,exist_ok=True)
    # Never replace a reviewed or previously extracted artifact silently.
    with output.open('x',encoding='utf-8') as stream:
        json.dump(result,stream,ensure_ascii=False,indent=2)
    return result
