"""Content fingerprints for diagnostic retrieval runs; not an activation signature."""
import hashlib
import json
from pathlib import Path


def digest_json(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()


def file_hash(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def tree_manifest(path):
    root = Path(path)
    files = {p.relative_to(root).as_posix(): file_hash(p)
             for p in sorted(root.rglob('*')) if p.is_file()}
    if not files:
        raise ValueError('empty_manifest_directory')
    return {'files': files, 'sha256': digest_json(files)}


def corpus_manifest(ids, documents, metadatas):
    if len(ids) != len(documents) or len(ids) != len(metadatas):
        raise ValueError('corpus_column_length_mismatch')
    if not ids or len(set(ids)) != len(ids):
        raise ValueError('empty_or_duplicate_corpus_ids')
    records = sorted(zip(ids, documents, metadatas), key=lambda row: row[0])
    return {'count': len(records), 'sha256': digest_json(records),
            'scope': 'sorted_id_document_metadata_not_embeddings'}


def gold_key_coverage(items, corpus_ids):
    """Flag impossible exact-key matches without relabeling gold or dropping cases."""
    from eval.knowledge_gate import ref_key, usable_evidence
    keys = {ref_key(value) for value in corpus_ids}
    rows = [{"case_id":case["id"], "target_key_available":any(
        ref_key(value) in keys for value in case.get("relevant_ids", []))}
        for case in usable_evidence(items)]
    available = sum(row['target_key_available'] for row in rows)
    return {"total":len(rows), "target_key_available":available,
            "missing_case_ids":[row['case_id'] for row in rows if not row['target_key_available']],
            "strict_key_upper_bound": available / len(rows) if rows else None,
            "ready_for_retrieval_quality_interpretation":bool(rows) and available==len(rows),
            "note":"Missing keys may reflect locator/chunk mismatch or missing content; not a clinical judgment."}
