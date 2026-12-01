"""Compare lexical shadow views on explicit development cases, without LLM or live retrieval calls."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from kb_forge.shadow_retrieval import ShadowRetriever, load_registry


def score(hits, case):
    relevant=set(case['relevant_ids'])
    for rank, hit in enumerate(hits,1):
        if any(a['id'] in relevant and (not case.get('relevant_collection') or a['collection']==case['relevant_collection']) for a in hit['aliases']):
            return {'hit_at_5':1,'reciprocal_rank_at_5':1/rank}
    return {'hit_at_5':0,'reciprocal_rank_at_5':0}


def evaluate(registry, cases):
    rows=load_registry(registry)
    legacy=[row for row in rows if row['collection_name']!='v2_review_batch']
    modes=[('flat_legacy_lexical',legacy,{'flat':True}),
           ('dedup_legacy_preview',legacy,{'preview':True}),
           ('expanded_preview',rows,{'preview':True}),('approved_evidence_only',rows,{})]
    report={'live_retrieval_called':False,'model_called':False,'active_source_written':False,
            'method':'Chinese bigram / ASCII-token BM25; four offline lexical views. Not a live-vector or medical-quality evaluation.',
            'registry':str(registry),'case_count':len(cases),'modes':{}}
    for name,corpus,options in modes:
        retriever=ShadowRetriever(corpus)
        results=[]
        for case in cases:
            hits=retriever.search(case['query'],5,**options)
            results.append({'case_id':case['id'],'scope':case['scope'],'query':case['query'],**score(hits,case),
                            'ids':[h['id'] for h in hits],'result_count':len(hits)})
        metrics={}
        for scope in ('new_coverage','legacy_regression'):
            subset=[r for r in results if r['scope']==scope]
            metrics[scope]={'cases':len(subset),'hit_at_5':sum(r['hit_at_5'] for r in subset)/max(len(subset),1),
                           'mrr_at_5':sum(r['reciprocal_rank_at_5'] for r in subset)/max(len(subset),1)}
        report['modes'][name]={'metrics':metrics,'cases':results}
    return report


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('registry',type=Path)
    p.add_argument('--cases',type=Path,default=ROOT/'knowledge/eval/shadow-foundations-v1.json')
    p.add_argument('--output',type=Path)
    args=p.parse_args()
    report=evaluate(args.registry,json.loads(args.cases.read_text(encoding='utf-8'))['cases'])
    folder=args.output or ROOT/'test_results/kb_retrieval'/datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    folder.mkdir(parents=True,exist_ok=False)
    (folder/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'folder':str(folder),'case_count':report['case_count'],
                      'metrics':{name:data['metrics'] for name,data in report['modes'].items()}},ensure_ascii=False))


if __name__=='__main__':main()
