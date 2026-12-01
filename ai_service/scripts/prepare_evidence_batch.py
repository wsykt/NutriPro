"""Prepare a review-only evidence batch from one pilot's retrieved abstracts. No ingestion."""
import argparse
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from datetime import datetime
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config.settings import resolve_chroma_db_path  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('pilot_result', type=Path)
    args = parser.parse_args()
    result = json.loads(args.pilot_result.read_text(encoding='utf-8'))
    entries = []
    seen = set()
    db = Path(resolve_chroma_db_path()) / 'chroma.sqlite3'
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn, conn:
        conn.execute('PRAGMA query_only=ON')
        for source in result.get('evidence', {}).get('web_materials', []):
            pmid = str(source.get('pmid') or '')
            text = source.get('content') or ''
            if not pmid.isdigit() or pmid in seen or len(text.strip()) < 20: continue
            seen.add(pmid)
            existing = conn.execute('''SELECT c.name,e.embedding_id FROM collections c
                JOIN segments s ON s.collection=c.id JOIN embeddings e ON e.segment_id=s.id
                JOIN embedding_metadata m ON m.id=e.id
                WHERE m.key='chroma:document' AND m.string_value LIKE ?''', ('%' + pmid + '%',)).fetchall()
            entries.append({'id': 'pmid-' + pmid + '-abstract-v1', 'kind': 'source_excerpt',
                            'source_id': 'PMID:' + pmid, 'source_url': 'https://pubmed.ncbi.nlm.nih.gov/' + pmid + '/',
                            'title': source.get('title', ''), 'text': text,
                            'content_hash': hashlib.sha256(text.encode()).hexdigest(), 'version': 1,
                            'review_status': 'pending_review', 'derived_from': ['PMID:' + pmid],
                            'topic_tags': ['运动营养'], 'population_tags': [],
                            'limitations': 'Retrieved abstract only; applicability, topic relevance and claims require review. No automatic promotion.',
                            'existing_source_candidates': [{'collection': c, 'id': doc_id} for c, doc_id in existing]})
    folder = ROOT / 'test_results/kb_expansion' / datetime.now().strftime('%Y%m%d-%H%M%S')
    folder.mkdir(parents=True)
    (folder / 'review_batch.json').write_text(json.dumps({'ingested': False, 'entries': entries}, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'folder': str(folder), 'review_entries': len(entries),
                      'already_mentioned_in_corpus': sum(bool(e['existing_source_candidates']) for e in entries)}, ensure_ascii=False))


if __name__ == '__main__': main()
