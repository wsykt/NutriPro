"""Rebuild one official source from legacy PDF segments, preserving originals and all aliases."""
import argparse
from datetime import datetime,timezone
import hashlib,json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from kb_forge.source_rebuild import load_sources,inventory,select_segments,build_candidates,read_pdf,build_pdf_candidates
from kb_forge.evidence_batch import load_batch
from config.settings import resolve_chroma_db_path  # noqa: E402
from scripts.audit_knowledge_readonly import load_records
from scripts.build_kb_shadow_registry import build


def rebuild(source_id, *, legacy_db=None, catalog_path=None, output=None, pdf=None, records=None):
    legacy_db=Path(legacy_db) if legacy_db else Path(resolve_chroma_db_path())/'chroma.sqlite3'
    packaged=ROOT/'resources/knowledge_review/sources/china-official-v1.json'
    catalog_path=Path(catalog_path) if catalog_path else (packaged if packaged.is_file() else ROOT/'knowledge/sources/china-official-v1.json')
    sources,labels=load_sources(catalog_path)
    if source_id not in sources:raise ValueError('source ID not in explicit catalog')
    source=sources[source_id];records=records if records is not None else load_records(legacy_db)
    segments=select_segments(records,source,allow_empty=pdf is not None)
    pages,pdf_hash=read_pdf(pdf,source) if pdf is not None else (None,None)
    rebuilt=build_candidates(source,segments,pages)
    folder=Path(output) if output else ROOT/'test_results/kb_rebuild'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    folder.mkdir(parents=True,exist_ok=False)
    def write(name,value):
        (folder/name).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    write('source-inventory.json',inventory(records,sources,labels))
    write('original-segments.json',{'source_id':source_id,'segments':segments})
    identities={(alias['collection'],alias['id']) for segment in segments for alias in segment['aliases']}
    write('original-alias-records.json',[row for row in records if (row['collection'],row['id']) in identities])
    write('reconstructed-document.json',{'source':source,'blocks':rebuilt['blocks'],
        'missing_segment_indices':rebuilt['missing_segment_indices'],'overlaps':rebuilt['overlaps'],
        'representation':rebuilt['representation'],'pdf_file_sha256':pdf_hash,'source_pages':pages})
    primary=build_pdf_candidates(source,pages,pdf_hash) if pages is not None else {'entries':rebuilt['entries'],'excluded_pages':[]}
    if pages is not None:write('legacy-projection-review-batch.json',{'ingested':False,'entries':rebuilt['entries']})
    batch={'ingested':False,'entries':primary['entries']};write('review-batch.json',batch)
    (folder/'review_batches').mkdir()
    write('review_batches/'+source_id+'.json',batch)
    schema=json.loads((ROOT/'knowledge/schema-v2.json').read_text(encoding='utf-8'))
    validated,engine=load_batch(folder/'review-batch.json',schema)
    shadow=build(validated,folder/'shadow')
    projection='\n'.join(block['text'] for block in rebuilt['blocks'])
    report={'source_id':source_id,'source_title':source['title'],'official_landing_url':source.get('landing_url',''),
        'selected_legacy_aliases':sum(len(s['aliases']) for s in segments),'unique_segments':len(segments),
        'missing_segment_indices':rebuilt['missing_segment_indices'],'reconstructed_blocks':len(rebuilt['blocks']),
        'projection_characters':len(projection),'projection_sha256':hashlib.sha256(projection.encode()).hexdigest(),
        'legacy_segments_sha256':hashlib.sha256((folder/'original-segments.json').read_bytes()).hexdigest(),
        'original_alias_records_sha256':hashlib.sha256((folder/'original-alias-records.json').read_bytes()).hexdigest(),
        'catalog_sha256':hashlib.sha256(catalog_path.read_bytes()).hexdigest(),'review_candidates':len(validated),
        'candidates_with_extraction_warnings':sum(bool(e.get('extraction_warnings')) for e in batch['entries']),
        'located_candidates':sum(e['source_location']['state'] in ('exact_text_located','extracted_from_pdf') for e in batch['entries']),
        'legacy_projection_located_candidates':sum(e['source_location']['state']=='exact_text_located' for e in rebuilt['entries']),
        'pdf_pages':len(pages) if pages is not None else None,'excluded_pages':primary['excluded_pages'],
        'rebuild_mode':'original_pdf' if pages is not None else 'legacy_projection',
        'pdf_file_sha256':pdf_hash,'page_verification_available':pdf is not None,
        'legacy_source_declared_valid_by_user':True,'source_invalid':False,'schema_engine':engine,
        'shadow_counts':shadow['counts'],'formal_index_written':False,'model_called':False,
        'automatic_publication':False,'output':str(folder)}
    write('report.json',report)
    return report


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-id',required=True)
    parser.add_argument('--legacy-db',type=Path)
    parser.add_argument('--catalog',type=Path)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--pdf',type=Path,help='Original PDF for exact page-text comparison; no OCR numeric adoption')
    args=parser.parse_args()
    print(json.dumps(rebuild(args.source_id,legacy_db=args.legacy_db,catalog_path=args.catalog,output=args.output,pdf=args.pdf),ensure_ascii=False))


if __name__=='__main__':main()
