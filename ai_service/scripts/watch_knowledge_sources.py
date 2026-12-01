"""Observe local source revisions, rebuild pending candidates and run shadow checks. No models/index publication."""
import argparse
from datetime import datetime,timezone
import hashlib,json
from pathlib import Path
import sys,time
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from kb_forge.improvement import digest
from scripts.rebuild_source_folder import run_all,write_json
from scripts.run_knowledge_cycle import run_once

IMPLEMENTATION=digest({str(path.relative_to(ROOT)):hashlib.sha256(path.read_bytes()).hexdigest() for path in (
    Path(__file__),ROOT/'scripts/rebuild_source_folder.py',ROOT/'scripts/rebuild_official_knowledge.py',
    ROOT/'scripts/run_knowledge_cycle.py',ROOT/'kb_forge/source_rebuild.py',ROOT/'kb_forge/improvement.py',
    ROOT/'kb_forge/shadow_retrieval.py',ROOT/'scripts/build_kb_shadow_registry.py',ROOT/'services/knowledge_review_catalog.py')})


def check_sources(folder,registry,cases,state_file,work_dir,catalog=None):
    folder,registry,cases,state_file,work_dir=map(Path,(folder,registry,cases,state_file,work_dir))
    catalog=Path(catalog) if catalog else ROOT/'knowledge/sources/china-official-v1.json'
    previous={}
    try:
        if state_file.exists():
            try:
                decoded=json.loads(state_file.read_text())
                if isinstance(decoded,dict):previous=decoded
            except ValueError:pass

        if not folder.is_dir():raise FileNotFoundError('source folder unavailable')
        files=sorted(folder.glob('*.pdf'))
        inputs={'files':{path.name:hashlib.sha256(path.read_bytes()).hexdigest() for path in files},
            'catalog':hashlib.sha256(catalog.read_bytes()).hexdigest(),'cases':hashlib.sha256(cases.read_bytes()).hexdigest(),
            'registry':hashlib.sha256(registry.read_bytes()).hexdigest(),
            'schema':hashlib.sha256((ROOT/'knowledge/schema-v2.json').read_bytes()).hexdigest(),'implementation':IMPLEMENTATION}
        fingerprint=digest(inputs)
        if previous.get('input_digest')==fingerprint and previous.get('status') in ('completed','needs_attention'):
            return {'skipped':True,'reason':'unchanged_inputs','last_status':previous['status']}
        state={'status':'running','input_digest':fingerprint,'started_at':datetime.now(timezone.utc).isoformat(),
               'formal_index_written':False,'model_called':False,'automatic_publication':False}
        write_json(state_file,state)
        work_dir.mkdir(parents=True,exist_ok=True);output=work_dir/fingerprint[:24]
        manifest=run_all(folder,output,catalog)
        state.update(rebuild_summary=manifest['summary'],artifact=str(output))
        if manifest['status']!='completed':
            state.update(status='needs_attention',unmapped_files=manifest['unmapped_files'],
                failed_sources=[sid for sid,job in manifest['documents'].items() if job['status']!='completed'])
        else:
            # Reuse validated per-document artifacts. Only the pending files are synchronized.
            manifest=run_all(folder,output,catalog,ROOT/'knowledge/review_batches')
            report=run_once(registry,cases,skip_unchanged=True)
            state.update(status='completed',candidate_sync=manifest.get('candidate_sync'),improvement=report)
        state['finished_at']=datetime.now(timezone.utc).isoformat();write_json(state_file,state)
        return state
    except Exception as exc:
        state={'status':'failed','input_digest':locals().get('fingerprint'),
               'finished_at':datetime.now(timezone.utc).isoformat(),'error_code':type(exc).__name__,
               'formal_index_written':False,'model_called':False,'automatic_publication':False}
        write_json(state_file,state)
        raise


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--folder',required=True,type=Path)
    parser.add_argument('--registry',required=True,type=Path)
    parser.add_argument('--cases',type=Path,default=ROOT/'knowledge/eval/china-sources-v1.json')
    parser.add_argument('--state-file',type=Path,default=ROOT/'data/knowledge_source_watch.json')
    parser.add_argument('--work-dir',type=Path,default=ROOT/'test_results/kb_source_watch')
    parser.add_argument('--watch',action='store_true')
    parser.add_argument('--interval',type=int,default=300)
    args=parser.parse_args()
    if not 30<=args.interval<=86400:parser.error('interval must be 30..86400')
    last_error=None
    while True:
        try:
            result=check_sources(args.folder,args.registry,args.cases,args.state_file,args.work_dir)
            if not result.get('skipped'):print(json.dumps(result,ensure_ascii=False),flush=True)
            last_error=None
        except Exception as exc:
            if type(exc).__name__!=last_error:print(json.dumps({'status':'failed','error_code':type(exc).__name__}),flush=True)
            last_error=type(exc).__name__
            if not args.watch:raise SystemExit(1)
        if not args.watch:return
        time.sleep(args.interval)


if __name__=='__main__':main()
