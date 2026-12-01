"""Read-only bridge from legacy PDF aliases to user-supplied source files and exact page matches."""
import argparse,json
from collections import Counter
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from kb_forge.source_rebuild import page_matches


def reconcile(folder):
    folder=Path(folder);manifest=json.loads((folder/'batch-manifest.json').read_text())
    bindings=[];seen=set()
    for source_id,job in manifest['documents'].items():
        if job['status']!='completed':continue
        artifact=folder/job['output']
        document=json.loads((artifact/'reconstructed-document.json').read_text())
        segments=json.loads((artifact/'original-segments.json').read_text())['segments']
        for segment in segments:
            location=page_matches(segment['original_text'],document['source_pages'])
            for alias in segment['aliases']:
                key=(alias['collection'],alias['id'])
                if key in seen:raise ValueError('legacy alias associated with multiple source files')
                seen.add(key)
                bindings.append({**alias,'source_id':source_id,'source_file_sha256':document['pdf_file_sha256'],
                    'original_text_sha256':segment['original_hash'],'document_association':'declared_title_and_verified_pdf_identity',
                    'source_location':location,'review_status':'pending_review','formal_record_modified':False})
    report={'bindings':bindings,'summary':{'legacy_aliases_associated':len(bindings),
        'location_states':dict(Counter(binding['source_location']['state'] for binding in bindings)),
        'source_files':len({binding['source_file_sha256'] for binding in bindings})},
        'automatic_approval':False,'formal_index_written':False,'model_called':False}
    (folder/'legacy-source-bindings.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('folder',type=Path)
    args=parser.parse_args();print(json.dumps(reconcile(args.folder)['summary'],ensure_ascii=False))
