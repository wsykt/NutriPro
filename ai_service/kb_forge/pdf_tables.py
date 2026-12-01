"""Review-only table candidates. Preserve detector ambiguity; never fill merged cells."""
import re


def extract_tables(page, blocks):
    captions=[]
    for block in blocks:
        for line in block['lines']:
            if re.match(r'^\s*表\s*\d+\s+',line['text']):
                captions.append({'block_id':block['block_id'],'bbox':line['bbox'],'text':line['text']})
    try:
        finder=page.find_tables()
        tables=[]
        for index,table in enumerate(finder.tables):
            values=table.extract()
            cells=[]
            for row_index,row in enumerate(table.rows):
                for col_index,bbox in enumerate(row.cells):
                    value=values[row_index][col_index] if row_index<len(values) and col_index<len(values[row_index]) else None
                    cells.append({'row':row_index,'column':col_index,
                        'bbox':list(bbox) if bbox is not None else None,'raw_text':value,
                        'state':'unresolved_merged_or_missing' if bbox is None or value is None else ('empty' if value=='' else 'extracted'),
                        'numeric_value':None})
            flags=['structure_requires_visual_review','units_and_footnotes_unverified']
            if any(c['state']=='unresolved_merged_or_missing' for c in cells):
                flags.append('merged_or_missing_cells')
            tables.append({'table_id':f'p{page.number+1}-t{index+1}',
                'bbox':list(table.bbox),'row_count':table.row_count,'column_count':table.col_count,
                'cells':cells,'header_candidate':{'names':list(table.header.names),
                    'bbox':list(table.header.bbox),'external':table.header.external},
                'page_context_block_ids':[b['block_id'] for b in blocks],
                'quality_flags':flags,'review_status':'pending','eligible_for_numeric_use':False,
                'cross_page_link':None})
        flags=[]
        if len(captions)>len(tables):flags.append('possible_missed_table_or_caption_count_mismatch')
        return {'status':'candidates_extracted' if tables else 'no_table_detected_not_proof_of_absence',
            'detector':'pymupdf.find_tables_default','tables':tables,'caption_candidates':captions,
            'quality_flags':flags,'review_status':'pending'}
    except Exception as exc:
        return {'status':'extraction_failed','error_type':type(exc).__name__,
            'tables':[],'caption_candidates':captions,'quality_flags':['manual_table_review_required'],
            'review_status':'pending'}
