"""Read Chroma's SQLite metadata only; never initialize Chroma or its HNSW index."""
import argparse
import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
import sys
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config.settings import resolve_chroma_db_path  # noqa: E402


def normalized(text):
    # Numbers and negation remain intact: 5g and 50g must never be merged.
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text or '')).lower()


def near_duplicates(records):
    """Bounded lexical candidates, never a deletion decision or semantic equivalence."""
    buckets = defaultdict(list)
    seen = set()
    for row in records:
        if row['collection'] == 'kb_staging': continue
        text = normalized(row['document'])
        if len(text) < 80 or text in seen: continue
        seen.add(text)
        meta = row['metadata']
        key = (row['collection'], str(meta.get('crowd') or meta.get('target_crowd') or meta.get('group') or ''),
               str(meta.get('category') or ''), str(meta.get('func_type') or ''),
               str(meta.get('direction') or ''), str(meta.get('bmi_id') or ''))
        sample = text[:2000]
        shingles = {sample[i:i+4] for i in range(len(sample)-3)}
        buckets[key].append((row, shingles))
    pairs, skipped = [], 0
    for bucket in buckets.values():
        if len(bucket) > 80:
            skipped += len(bucket)
            continue
        for i, (left, a) in enumerate(bucket):
            for right, b in bucket[i+1:]:
                score = len(a & b) / len(a | b)
                if score >= .85:
                    pairs.append({'left': {'collection': left['collection'], 'id': left['id']},
                                  'right': {'collection': right['collection'], 'id': right['id']},
                                  'lexical_similarity': round(score, 4), 'action': 'manual_review'})
    pairs.sort(key=lambda row: -row['lexical_similarity'])
    return {'pairs': pairs, 'skipped_large_bucket_documents': skipped,
            'method': '4-character Jaccard, first 2000 normalized characters, metadata buckets up to 80; threshold 0.85',
            'complete': False}


def load_records(path):
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as conn, conn:
        conn.execute('PRAGMA query_only=ON')
        conn.execute('BEGIN')
        rows = conn.execute('''SELECT c.name,e.id,e.embedding_id,m.key,m.string_value,
                              m.int_value,m.float_value,m.bool_value
                              FROM collections c JOIN segments s ON s.collection=c.id
                              JOIN embeddings e ON e.segment_id=s.id
                              LEFT JOIN embedding_metadata m ON m.id=e.id
                              ORDER BY c.name,e.id''').fetchall()
    records = {}
    for collection, internal_id, doc_id, key, *values in rows:
        row = records.setdefault(internal_id, {'collection': collection, 'id': doc_id, 'metadata': {}, 'document': ''})
        value = next((v for v in values if v is not None), None)
        if key == 'chroma:document': row['document'] = value or ''
        elif key is not None: row['metadata'][key] = value
    return list(records.values())


def audit(path):
    records = load_records(path)
    counts = Counter(row['collection'] for row in records)
    hashes = defaultdict(list)
    quality = defaultdict(Counter)
    core_docs, core_crowds = [], []
    provenance_samples = []
    for row in records:
        text, meta, collection = row['document'], row['metadata'], row['collection']
        norm = normalized(text)
        if norm: hashes[hashlib.sha256(norm.encode()).hexdigest()].append({'collection': collection, 'id': row['id']})
        else: quality[collection]['empty_document'] += 1
        if len(norm) < 20: quality[collection]['short_document'] += 1
        if not meta.get('source'): quality[collection]['missing_source'] += 1
        if not any(meta.get(k) for k in ('url', 'source_url', 'doi', 'pmid', 'source_text')):
            quality[collection]['missing_structured_locator'] += 1
        if not any(meta.get(k) for k in ('review_status', 'reviewed_by')):
            quality[collection]['missing_review_metadata'] += 1
        if collection not in ('kb_staging', 'kb_templates'):
            core_docs.append(text)
            core_crowds.append(meta.get('target_crowd') or meta.get('crowd') or '')
        if len(provenance_samples) < 12 and collection not in ('kb_staging', 'kb_templates'):
            provenance_samples.append({'id': row['id'], 'collection': collection, 'metadata_keys': sorted(meta)})
    duplicates = [{'hash': h, 'members': members} for h, members in hashes.items() if len(members) > 1]
    within_collection = [g for g in duplicates if any(n > 1 for n in Counter(m['collection'] for m in g['members']).values())]
    from kb_forge.coverage import analyze
    coverage = analyze(core_docs, core_crowds)
    return {'created_at': datetime.now().isoformat(), 'read_only': True,
            'normalization': 'NFKC + whitespace removal + lowercase; numbers preserved',
            'counts': dict(counts), 'physical_documents': len(records),
            'unique_normalized_documents': len(hashes),
            'exact_duplicate_groups': duplicates,
            'within_collection_duplicate_groups': within_collection,
            'near_duplicate_candidates': near_duplicates(records),
            'quality': {k: dict(v) for k, v in quality.items()},
            'coverage': coverage, 'metadata_samples': provenance_samples,
            'limitations': ['Lexical coverage is not evidence adequacy.', 'Cross-collection staging replicas may be intentional.',
                           'No semantic deduplication or factual truth assessment.', 'Missing structured locators may exist inside text.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, default=Path(resolve_chroma_db_path()) / 'chroma.sqlite3')
    args = parser.parse_args()
    report = audit(args.db)
    folder = ROOT / 'test_results/kb_audit' / datetime.now().strftime('%Y%m%d-%H%M%S')
    folder.mkdir(parents=True)
    (folder / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# Knowledge audit (read only)', '', '| Collection | Records |', '|---|---:|']
    lines += [f'| {key} | {value} |' for key, value in report['counts'].items()]
    lines += ['', f"Physical documents: {report['physical_documents']}",
              f"Unique non-empty normalized documents: {report['unique_normalized_documents']}",
              f"Exact duplicate groups: {len(report['exact_duplicate_groups'])}",
              f"Groups with duplicates inside a collection: {len(report['within_collection_duplicate_groups'])}",
              '', 'No deletion plan is executed. See report.json for IDs, quality and coverage.']
    (folder / 'report.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({'folder': str(folder), 'counts': report['counts'], 'physical': report['physical_documents'],
                      'unique': report['unique_normalized_documents'], 'duplicate_groups': len(report['exact_duplicate_groups']),
                      'within_collection_groups': len(report['within_collection_duplicate_groups']),
                      'coverage_lowest': report['coverage']['topics'][:6]}, ensure_ascii=False))


if __name__ == '__main__': main()
