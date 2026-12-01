"""Generate exactly one candidate from an existing article; never write health.db."""
import argparse
from contextlib import closing
import hashlib
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--article-id', type=int, required=True)
    parser.add_argument('--generate', action='store_true', help='Make one real pipeline run')
    parser.add_argument('--resume-checkpoint', type=Path, help='Recover an already validated same-baseline pilot without calling a model')
    parser.add_argument('--food-id', type=int, action='append', default=[], help='Explicit approved food record IDs for grounded charts (max 12)')
    parser.add_argument('--backend-url', help='Backend catalog URL override for isolated integration tests')
    args = parser.parse_args()
    db = ROOT.parent / 'backend-health/data/health.db'
    with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute('SELECT * FROM article WHERE id=?', (args.article_id,)).fetchone()
        if row is None:
            raise SystemExit('Article does not exist')
        original = dict(row)
    folder = ROOT / 'test_results/article_pilot' / (str(args.article_id) + '-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    folder.mkdir(parents=True)
    (folder / 'original.json').write_text(json.dumps(original, ensure_ascii=False, indent=2), encoding='utf-8')
    feedback = ('保留原主题和人群。按速读行动建议、深度原理与实操、综述证据与局限分层；'
                '旧稿缺少可核验的图表口径与来源时，仅用本次检索证据重建，禁止臆造数值；'
                '参考文献与正文角标逐一对应，不承诺治疗效果。')
    manifest = {'article_id': args.article_id, 'topic': original['topic'],
                'original_sha256': hashlib.sha256(json.dumps(original, sort_keys=True).encode()).hexdigest(),
                'correction_feedback': feedback, 'database_written': False, 'status': 'prepared'}
    manifest_file = folder / 'manifest.json'
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print('Pilot folder:', folder, flush=True)
    if not args.generate and not args.resume_checkpoint:
        return
    try:
        if args.resume_checkpoint:
            checkpoint=args.resume_checkpoint.resolve()
            allowed=(ROOT/'test_results/article_pilot').resolve()
            if not checkpoint.is_relative_to(allowed):raise ValueError('checkpoint_outside_pilot_outputs')
            previous=json.loads((checkpoint.parent/'original.json').read_text(encoding='utf-8'))
            previous_hash=hashlib.sha256(json.dumps(previous,sort_keys=True).encode()).hexdigest()
            if previous_hash!=manifest['original_sha256']:raise ValueError('checkpoint_original_changed')
            result=json.loads((checkpoint/'validated-result.json').read_text(encoding='utf-8'))
            state=json.loads((checkpoint/'state.json').read_text(encoding='utf-8'))
            if state.get('status')!='validated':raise ValueError('checkpoint_not_validated')
            digest=hashlib.sha256(result['article'].encode()).hexdigest()
            if digest!=result.get('paragraph_claim_report',{}).get('article_sha256'):raise ValueError('checkpoint_article_changed')
            ledger_digest=hashlib.sha256(json.dumps(result.get('claim_ledger'),sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            if ledger_digest!=result.get('paragraph_claim_report',{}).get('claim_ledger_sha256'):raise ValueError('checkpoint_evidence_context_changed')
            context=json.loads((checkpoint/'inputs.json').read_text(encoding='utf-8'))
            if context.get('topic')!=original['topic']:raise ValueError('checkpoint_topic_mismatch')
            if result.get('input_sha256'):
                from services.article_checkpoints import fingerprint
                if fingerprint(context) != result['input_sha256']:
                    raise ValueError('checkpoint_inputs_changed')
            manifest['recovered_from_checkpoint']=str(checkpoint)
            manifest['model_called']=False
        else:
            import pipeline_v32 as pipeline
            pipeline.OUTPUT_DIR=str(folder)
            dataset = None
            if args.food_id:
                from services.food_evidence import fetch_catalog_dataset
                dataset = fetch_catalog_dataset(args.food_id, args.backend_url)
                (folder / 'food-dataset.json').write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding='utf-8')
            result = pipeline.run_pipeline(original.get('audience') or '普通人',
                                           original.get('audience') or '普通人', original['topic'], [],
                                           correction_feedback=feedback, food_dataset=dataset)
        if not result:
            raise RuntimeError('Pipeline returned no candidate')
        (folder / 'candidate.md').write_text(result['article'], encoding='utf-8')
        (folder / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding='utf-8')
        # Technical checks can pass without proving that a claim is medically sound.
        manifest['status'] = 'candidate_needs_review'
        manifest['technical_checks_passed'] = bool(result.get('validation', {}).get('pass'))
        manifest['validation'] = result.get('validation')
        print('Pilot status:', manifest['status'], flush=True)
    except Exception as exc:
        manifest['status'] = 'failed'
        manifest['error_type'] = type(exc).__name__
        if hasattr(exc, 'checkpoint_path'):
            manifest['checkpoint_path'] = exc.checkpoint_path
        if hasattr(exc, 'retrieval_report'):
            manifest['retrieval_report'] = exc.retrieval_report
        raise
    finally:
        manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    main()
