"""Read an explicit SQLite snapshot and emit pending locator proposals only."""
import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from eval.locator_mapping import propose_mappings
from eval.retrieval_manifest import file_hash


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot-db',type=Path,required=True)
    parser.add_argument('--dataset',type=Path,required=True)
    parser.add_argument('--collection',default='kb_v5')
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    db=args.snapshot_db.resolve()
    if args.out.resolve() in (db,args.dataset.resolve()):
        parser.error('output must not overwrite input')
    before=file_hash(db)
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as conn:
        rows=conn.execute("""select e.embedding_id,m.string_value from embeddings e
            join embedding_metadata m on m.id=e.id join segments s on e.segment_id=s.id
            join collections c on s.collection=c.id
            where c.name=? and m.key='chroma:document'""",(args.collection,)).fetchall()
    if not rows:raise ValueError('empty_snapshot_collection')
    items=json.loads(args.dataset.read_text(encoding='utf-8'))['items']
    report=propose_mappings(items,[{'id':key,'text':text} for key,text in rows])
    if file_hash(db)!=before:raise ValueError('snapshot_changed')
    report.update(snapshot_sha256=before,collection=args.collection,
        code_hashes={str(p.relative_to(Path(__file__).resolve().parents[1])):file_hash(p)
                    for p in [Path(__file__).resolve(),Path(__file__).resolve().parents[1]/'eval/locator_mapping.py']})
    report['counts']=dict(Counter(row['status'] for row in report['mappings']))
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report['counts'],ensure_ascii=False))

if __name__=='__main__':main()
