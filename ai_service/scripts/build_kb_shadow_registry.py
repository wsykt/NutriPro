"""Build a review-only SQLite snapshot and migration manifest; active Chroma stays read-only."""
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import sys
import argparse
from datetime import datetime

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config.settings import resolve_chroma_db_path  # noqa: E402
from scripts.audit_knowledge_readonly import load_records, normalized
from kb_forge.near_duplicates import find_candidates
from contextlib import closing


def source_locator(meta):
    # Only explicit identifiers are canonicalized. Never extract incidental numbers from body text.
    pmid = str(meta.get('pmid') or '').strip()
    declared = str(meta.get('source_id') or '')
    if not pmid and re.fullmatch(r'PMID:\d+', declared, flags=re.I): pmid = declared.split(':')[1]
    if pmid.isdigit(): return 'pmid:' + pmid
    doi = str(meta.get('doi') or '').strip().lower()
    doi = re.sub(r'^https?://(?:dx\.)?doi.org/', '', doi)
    if re.fullmatch(r'10\.\d{4,9}/\S+', doi): return 'doi:' + doi
    file_hash = str(meta.get('source_file_sha256') or '')
    if re.fullmatch(r'[a-f0-9]{64}', file_hash): return 'pdf-sha256:' + file_hash
    url = str(meta.get('source_url') or meta.get('url') or '').strip()
    if url.startswith('https://'): return 'url:' + url.split('#')[0]
    return None


def build(records, folder):
    folder.mkdir(parents=True, exist_ok=False)
    # New file only; never open a supplied arbitrary destination database for mutation.
    db = folder / 'registry.sqlite3'
    manifest = {'active_source_written': False, 'retrieval_switched': False,
                'all_records_require_review': True, 'source_records': len(records), 'aliases': [],
                'limitations': ['Content identity is not evidence equivalence.', 'Unknown source IDs remain record-specific.']}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript('''CREATE TABLE source(source_id TEXT PRIMARY KEY, locator TEXT, label TEXT, review_status TEXT NOT NULL);
            CREATE TABLE chunk(chunk_id TEXT PRIMARY KEY, normalized_hash TEXT NOT NULL, text TEXT NOT NULL);
            CREATE TABLE alias(collection_name TEXT, document_id TEXT, chunk_id TEXT NOT NULL, source_id TEXT NOT NULL,
                role TEXT NOT NULL, metadata_json TEXT NOT NULL, original_document TEXT NOT NULL,
                review_status TEXT NOT NULL, PRIMARY KEY(collection_name,document_id));
            CREATE INDEX alias_chunk ON alias(chunk_id);''')
        for row in records:
            meta = row['metadata']
            collection, document_id = row['collection'], row['id']
            locator = source_locator(meta)
            source_id = hashlib.sha256((locator or collection + ':' + document_id).encode()).hexdigest()
            digest = hashlib.sha256(normalized(row['document']).encode()).hexdigest()
            # Empty records have individual identities, not a shared empty evidence chunk.
            chunk_id = digest if row['document'].strip() else hashlib.sha256((collection + ':' + document_id).encode()).hexdigest()
            role = 'template' if collection == 'kb_templates' or meta.get('kind') == 'answer_template' else ('staging' if collection == 'kb_staging' else 'evidence_candidate')
            conn.execute('INSERT OR IGNORE INTO source VALUES(?,?,?,?)',
                         (source_id, locator, str(meta.get('source') or ''), 'pending_review'))
            conn.execute('INSERT OR IGNORE INTO chunk VALUES(?,?,?)', (chunk_id, digest, row['document']))
            conn.execute('INSERT INTO alias VALUES(?,?,?,?,?,?,?,?)',
                         (collection, document_id, chunk_id, source_id, role, json.dumps(meta, ensure_ascii=False), row['document'], 'pending_review'))
            manifest['aliases'].append({'collection': collection, 'id': document_id, 'chunk_id': chunk_id,
                                        'source_id': source_id, 'role': role})
        manifest['counts'] = {table: conn.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]
                              for table in ('source', 'chunk', 'alias')}
        if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok': raise RuntimeError('snapshot integrity check failed')
    (folder / 'migration-manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--review-batch', type=Path, action='append', default=[], help='Optional v2 batch; remains pending in shadow only')
    args = parser.parse_args()
    records = load_records(Path(resolve_chroma_db_path()) / 'chroma.sqlite3')
    from kb_forge.evidence_batch import load_batch
    schema = json.loads((ROOT / 'knowledge/schema-v2.json').read_text(encoding='utf-8'))
    validation_engines = []
    for review_batch in args.review_batch:
        entries, engine = load_batch(review_batch, schema)
        records.extend(entries)
        validation_engines.append(engine)
    folder = ROOT / 'test_results/kb_shadow' / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    manifest = build(records, folder)
    manifest['batch_validation_engines'] = validation_engines
    (folder / 'migration-manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    report = find_candidates(records)
    (folder / 'near-duplicates.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'folder': str(folder), 'counts': manifest['counts'], 'near_pairs': len(report['pairs']),
                      'comparisons': report['candidate_comparisons'], 'large_buckets_skipped': 0}, ensure_ascii=False))


if __name__ == '__main__': main()
