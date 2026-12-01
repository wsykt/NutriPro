"""Resumable local-PDF rebuild coordinator. Each source keeps its own immutable attempt directory."""
import argparse
from datetime import datetime,timezone
import hashlib,json
from pathlib import Path
import sys
import uuid
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from kb_forge.source_rebuild import load_sources
from kb_forge.improvement import digest
from kb_forge.evidence_batch import load_batch
from config.settings import resolve_chroma_db_path  # noqa: E402
from scripts.audit_knowledge_readonly import load_records
from scripts.rebuild_official_knowledge import rebuild


def write_json(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix(path.suffix+'.tmp')
    temporary.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    temporary.replace(path)


def sync_candidates(manifest,output,destination):
    """Validate all updates before writing any. Save reversible copies; never approve/publish an index."""
    schema=json.loads((ROOT/'knowledge/schema-v2.json').read_text())
    planned=[];seen=set()
    for source_id,job in manifest['documents'].items():
        if job['status']!='completed':continue
        source=output/job['output']/'review-batch.json'
        records,_=load_batch(source,schema)
        name='china-diabetes-rebuilt-20261024.json' if source_id=='cn-nhc-diabetes-2023' else 'cn-rebuilt-'+source_id+'.json'
        target=destination/name
        for record in records:
            if record['id'] in seen:raise ValueError('cross-source candidate ID conflict')
            seen.add(record['id'])
        previous=json.loads(target.read_text()) if target.is_file() else {'entries':[]}
        old={entry['id']:entry for entry in previous['entries']}
        for record in records:
            item=record['metadata'];prior=old.get(item['id'])
            if prior and prior!=item and item['version']<=prior['version']:raise ValueError('candidate revision must increase before synchronization')
        planned.append((source_id,source,target,previous))
    planned_names={target.name for _,_,target,_ in planned}
    for existing in destination.glob('*.json'):
        if existing.name in planned_names:continue
        records,_=load_batch(existing,schema)
        if any(record['id'] in seen for record in records):raise ValueError('candidate ID conflicts with an unchanged batch')
    changes=[]
    for source_id,source,target,previous in planned:
        data=json.loads(source.read_text())
        if target.is_file() and previous==data:
            changes.append({'source_id':source_id,'file':target.name,'changed':False});continue
        if target.exists():write_json(output/'previous-candidates'/target.name,previous)
        write_json(target,data)
        changes.append({'source_id':source_id,'file':target.name,'changed':True,'previous_existed':bool(previous['entries']),
            'after_sha256':hashlib.sha256(target.read_bytes()).hexdigest()})
    write_json(output/'candidate-sync.json',{'destination':str(destination),'changes':changes,'formal_index_written':False})
    return changes


def run_all(folder,output,catalog_path=None,sync_to=None):
    folder=Path(folder);output=Path(output)
    catalog_path=Path(catalog_path) if catalog_path else ROOT/'knowledge/sources/china-official-v1.json'
    sources,_=load_sources(catalog_path)
    files={path.name:path for path in folder.glob('*.pdf')}
    records=load_records(Path(resolve_chroma_db_path())/'chroma.sqlite3')
    implementation=digest({name:hashlib.sha256((ROOT/name).read_bytes()).hexdigest() for name in (
        'kb_forge/source_rebuild.py','scripts/rebuild_official_knowledge.py','scripts/rebuild_source_folder.py','knowledge/schema-v2.json')})
    inputs={'catalog':hashlib.sha256(catalog_path.read_bytes()).hexdigest(),'implementation':implementation,
            'legacy_records':digest(records),'files':{name:hashlib.sha256(path.read_bytes()).hexdigest() for name,path in sorted(files.items())}}
    manifest_path=output/'batch-manifest.json'
    if manifest_path.exists():
        manifest=json.loads(manifest_path.read_text())
        if manifest['input_digest']!=digest(inputs):raise ValueError('batch inputs changed; start a new output directory')
    else:
        output.mkdir(parents=True,exist_ok=False)
        manifest={'started_at':datetime.now(timezone.utc).isoformat(),'status':'running','input_digest':digest(inputs),
            'inputs':inputs,'documents':{},'unmapped_files':sorted(set(files)-{source.get('input_file') for source in sources.values()}),
            'formal_index_written':False,'model_called':False}
        write_json(manifest_path,manifest)
    for source_id,source in sources.items():
        job=manifest['documents'].get(source_id)
        if job and job['status']=='completed':
            batch=output/job['output']/'review-batch.json'
            if not batch.is_file() or hashlib.sha256(batch.read_bytes()).hexdigest()!=job['batch_sha256']:
                raise ValueError('completed source artifact changed')
            continue
        name=source.get('input_file','')
        if not name or Path(name).name!=name:raise ValueError('source input_file must be an exact file name')
        attempt=Path('attempts')/(source_id+'-'+uuid.uuid4().hex[:10])
        manifest['documents'][source_id]={'status':'running','input_file':name,'output':str(attempt)}
        write_json(manifest_path,manifest)
        try:
            if name not in files:raise FileNotFoundError('catalog PDF unavailable')
            report=rebuild(source_id,catalog_path=catalog_path,output=output/attempt,pdf=files[name],records=records)
            if report['pdf_file_sha256']!=inputs['files'][name]:raise ValueError('input PDF changed during rebuild')
            job={'status':'completed','input_file':name,'output':str(attempt),'report':report,
                 'batch_sha256':hashlib.sha256((output/attempt/'review-batch.json').read_bytes()).hexdigest()}
            manifest['documents'][source_id]=job
            print(json.dumps({'source_id':source_id,'status':'completed','pages':report['pdf_pages'],'candidates':report['review_candidates']},ensure_ascii=False),flush=True)
        except Exception as exc:
            manifest['documents'][source_id].update(status='failed',error_code=type(exc).__name__)
            print(json.dumps({'source_id':source_id,'status':'failed','error_code':type(exc).__name__}),flush=True)
        write_json(manifest_path,manifest)
    manifest['status']='completed' if all(job['status']=='completed' for job in manifest['documents'].values()) and not manifest['unmapped_files'] else 'needs_attention'
    manifest['summary']={'sources':len(sources),'completed':sum(j['status']=='completed' for j in manifest['documents'].values()),
        'failed':sum(j['status']=='failed' for j in manifest['documents'].values()),
        'candidates':sum(j.get('report',{}).get('review_candidates',0) for j in manifest['documents'].values()),
        'pages':sum(j.get('report',{}).get('pdf_pages',0) or 0 for j in manifest['documents'].values())}
    write_json(manifest_path,manifest)
    if sync_to is not None:
        if manifest['status']!='completed':raise ValueError('all sources must validate before synchronizing candidates')
        manifest['candidate_sync']={'status':'running'};write_json(manifest_path,manifest)
        try:
            changes=sync_candidates(manifest,output,Path(sync_to))
            manifest['candidate_sync']={'status':'completed','changed_files':sum(change['changed'] for change in changes)}
        except Exception as exc:
            manifest['candidate_sync']={'status':'failed','error_code':type(exc).__name__};write_json(manifest_path,manifest)
            raise
        write_json(manifest_path,manifest)
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--folder',required=True,type=Path)
    parser.add_argument('--output',type=Path)
    parser.add_argument('--catalog',type=Path)
    parser.add_argument('--sync-candidates',action='store_true')
    args=parser.parse_args()
    output=args.output or ROOT/'test_results/kb_rebuild'/('all-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
    manifest=run_all(args.folder,output,args.catalog,ROOT/'knowledge/review_batches' if args.sync_candidates else None)
    print(json.dumps({'status':manifest['status'],'summary':manifest['summary'],'output':str(output)},ensure_ascii=False))
    if manifest['status']!='completed':raise SystemExit(1)


if __name__=='__main__':main()
