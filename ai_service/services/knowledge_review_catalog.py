"""Read validated review-batch files, independently of the live vector database."""
from collections import Counter
import json
from pathlib import Path
from kb_forge.evidence_batch import load_batch
from kb_forge.improvement import ImprovementStore, default_path

ROOT=Path(__file__).resolve().parents[1]
STATES={'pending_review','approved','rejected','retired'}


class KnowledgeReviewCatalog:
    def __init__(self, directory=None, schema_path=None, root=None, improvement_db=None):
        base=Path(root) if root is not None else ROOT
        self.improvement_db=Path(improvement_db) if improvement_db is not None else (base/'data/knowledge_improvement.db' if root is not None else default_path())
        packaged=base/'resources/knowledge_review'
        default_directory=packaged/'batches' if packaged.is_dir() else base/'knowledge/review_batches'
        default_schema=packaged/'schema-v2.json' if packaged.is_dir() else base/'knowledge/schema-v2.json'
        self.directory=Path(directory) if directory is not None else default_directory
        self.schema_path=Path(schema_path) if schema_path is not None else default_schema

    def entries(self):
        if not self.directory.is_dir():raise FileNotFoundError('review directory unavailable')
        schema=json.loads(self.schema_path.read_text(encoding='utf-8'))
        entries,seen=[],set()
        for path in sorted(self.directory.glob('*.json')):
            records,_=load_batch(path,schema)
            for record in records:
                entry=dict(record['metadata'])
                if entry['id'] in seen:raise ValueError('duplicate cross-batch entry ID')
                seen.add(entry['id']);entry['batch']=path.stem
                entries.append(entry)
        return entries

    def browse(self,page=0,size=12,q='',status='',kind='',document_class=''):
        if type(page) is not int or page<0 or type(size) is not int or not 1<=size<=50:raise ValueError('invalid pagination')
        if not isinstance(q,str) or len(q)>80:raise ValueError('invalid query')
        if status and status not in STATES:raise ValueError('invalid review status')
        if document_class not in ('','national_food_guidance','group_standard','action_report','unclassified'):raise ValueError('invalid document class')
        entries=self.entries()
        needle=q.strip().casefold()
        filtered=[entry for entry in entries if (not status or entry['review_status']==status)
            and (not kind or entry['kind']==kind) and (not document_class or entry.get('document_class','unclassified')==document_class) and (not needle or needle in ' '.join([
                entry['title'],entry['text'],entry['source_id'],*entry.get('topic_tags',[])]).casefold())]
        return {'items':filtered[page*size:(page+1)*size], 'page':page,'size':size,
            'total':len(filtered),'total_pages':(len(filtered)+size-1)//size,
            'summary':{'records':len(entries),'sources':len({('pdf:'+entry['source_file_sha256']) if entry.get('source_file_sha256') else ('url:'+entry['source_url']) for entry in entries}),
                       'statuses':dict(Counter(entry['review_status'] for entry in entries))},
            'source_classes':dict(Counter(entry.get('document_class','unclassified') for entry in entries)),
            'file_sources':len({entry['source_file_sha256'] for entry in entries if entry.get('source_file_sha256')}),
            'unlinked_records':sum(not entry['source_url'] for entry in entries),
            'kinds':sorted({entry['kind'] for entry in entries}),
            'improvement':ImprovementStore(self.improvement_db).snapshot(),
            'scope':'review_batch_files','live_index_checked':False,'publication_available':False}

    def detail(self,entry_id):
        return next((entry for entry in self.entries() if entry['id']==entry_id),None)
