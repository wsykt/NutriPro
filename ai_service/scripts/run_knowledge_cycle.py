"""Validate candidate files, audit shadow coverage and persist repeatable improvement rounds."""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
import tempfile
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from kb_forge.improvement import ImprovementStore, digest
from kb_forge.shadow_retrieval import ShadowRetriever, load_registry
from services.knowledge_review_catalog import KnowledgeReviewCatalog
from scripts.build_kb_shadow_registry import build

# A running process records the implementation it actually loaded, not files edited later.
IMPLEMENTATION = digest({str(path.relative_to(ROOT)):hashlib.sha256(path.read_bytes()).hexdigest() for path in (
    ROOT/'kb_forge/improvement.py', ROOT/'kb_forge/shadow_retrieval.py', ROOT/'kb_forge/evidence_batch.py',
    ROOT/'services/knowledge_review_catalog.py', ROOT/'scripts/build_kb_shadow_registry.py',
    ROOT/'scripts/audit_knowledge_readonly.py', Path(__file__))})


def prepare_inputs(registry, cases_path, store, batch_directory=None, *, skip_unchanged=False):
    catalog=KnowledgeReviewCatalog(directory=batch_directory)
    entries=catalog.entries()
    cases_raw=cases_path.read_bytes()
    manifest={'candidate_digest':digest(entries), 'cases_sha256':hashlib.sha256(cases_raw).hexdigest(),
              'schema_sha256':hashlib.sha256(catalog.schema_path.read_bytes()).hexdigest(),
              'registry_sha256':hashlib.sha256(registry.read_bytes()).hexdigest(),
              'implementation':IMPLEMENTATION, 'mode':'shadow_only'}
    snapshot=store.snapshot()
    if skip_unchanged and (snapshot.get('last_run') or {}).get('status')=='completed' and snapshot.get('last_manifest_digest')==digest(manifest):
        return None
    # Overlay newly validated candidates in an isolated temporary registry. This lets
    # future batches participate in preview without rebuilding or editing the base.
    incoming_ids={entry['id'] for entry in entries}
    rows=[row for row in load_registry(registry) if not (
        row['collection_name']=='v2_review_batch' and row['document_id'] in incoming_ids)]
    with tempfile.TemporaryDirectory(prefix='knowledge-candidate-preview-') as tmp:
        folder=Path(tmp)/'overlay'
        build([{'collection':'v2_review_batch','id':entry['id'],'document':entry['text'],'metadata':entry} for entry in entries],folder)
        rows.extend(load_registry(folder/'registry.sqlite3'))
    if hashlib.sha256(registry.read_bytes()).hexdigest()!=manifest['registry_sha256']:
        raise ValueError('shadow_registry_changed_during_read')
    return entries, json.loads(cases_raw)['cases'], ShadowRetriever(rows), manifest


def run_once(registry, cases_path, state_db=None, batch_directory=None, *, skip_unchanged=False):
    store=ImprovementStore(state_db)
    try:
        prepared=prepare_inputs(registry,cases_path,store,batch_directory,skip_unchanged=skip_unchanged)
    except Exception as exc:
        store.record_preflight_failure(type(exc).__name__)
        raise
    if prepared is None:return {'skipped':True,'reason':'unchanged_inputs'}
    return store.run(*prepared)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--registry',required=True,type=Path)
    parser.add_argument('--cases',required=True,type=Path)
    parser.add_argument('--state-db',type=Path)
    parser.add_argument('--batch-directory',type=Path)
    parser.add_argument('--watch',action='store_true',help='Poll local reviewed batch inputs; unchanged rounds remain quiet. No web/model calls.')
    parser.add_argument('--interval',type=int,default=300)
    args=parser.parse_args()
    if not 30 <= args.interval <= 86400:parser.error('interval must be 30..86400 seconds')
    while True:
        try:
            report=run_once(args.registry,args.cases,args.state_db,args.batch_directory,skip_unchanged=args.watch)
            if not report.get('skipped'):print(json.dumps(report,ensure_ascii=False),flush=True)
        except Exception as exc:
            # Report the failure category without dumping health content, paths or credentials.
            print(json.dumps({'status':'failed','error_code':type(exc).__name__}),file=sys.stderr,flush=True)
            if not args.watch:raise SystemExit(1)
        if not args.watch:return
        time.sleep(args.interval)


if __name__=='__main__':main()
