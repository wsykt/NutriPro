"""Durable, deterministic knowledge improvement ledger. No live-index or model writes."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid

ROOT = Path(__file__).resolve().parents[1]


def default_path():
    path = Path(os.getenv('KB_IMPROVEMENT_DB', str(Path(os.getenv('DATA_DIR', str(ROOT / 'data'))) / 'knowledge_improvement.db')))
    return path if path.is_absolute() else ROOT / path


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def digest(value):
    return hashlib.sha256(encoded(value).encode('utf-8')).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat()


class ImprovementStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else default_path()

    def connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys=ON')
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS improvement_run (
                id TEXT PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT,
                status TEXT NOT NULL, manifest_json TEXT NOT NULL, report_json TEXT, error_code TEXT);
            CREATE TABLE IF NOT EXISTS improvement_candidate (
                id TEXT NOT NULL, version INTEGER NOT NULL, metadata_hash TEXT NOT NULL,
                content_hash TEXT NOT NULL, source_url TEXT NOT NULL, metadata_json TEXT NOT NULL,
                first_run TEXT NOT NULL REFERENCES improvement_run(id), PRIMARY KEY(id,version));
            CREATE INDEX IF NOT EXISTS improvement_candidate_hash ON improvement_candidate(content_hash);
            CREATE TABLE IF NOT EXISTS improvement_finding (
                run_id TEXT NOT NULL REFERENCES improvement_run(id), case_id TEXT NOT NULL,
                reason TEXT NOT NULL, detail_json TEXT NOT NULL, PRIMARY KEY(run_id,case_id,reason));
            CREATE TABLE IF NOT EXISTS generation_signal (
                fingerprint TEXT PRIMARY KEY, func_type TEXT NOT NULL, trigger_route TEXT NOT NULL,
                first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, occurrences INTEGER NOT NULL);
        ''')
        return conn

    def record_preflight_failure(self, error_code):
        stamp = now()
        with closing(self.connect()) as conn, conn:
            conn.execute('INSERT INTO improvement_run(id,started_at,finished_at,status,manifest_json,error_code) VALUES(?,?,?,?,?,?)',
                (uuid.uuid4().hex, stamp, stamp, 'failed', encoded({'phase':'preflight'}), error_code))

    def record_generation(self, func_type, result, trigger_route):
        """Record only a fingerprint, never a patient's query/profile or generated health text."""
        if func_type not in ('qa', 'diet_plan', 'food_recommend', 'exercise'):
            return {'action': 'skipped', 'ingested': False}
        if result is None or result == {} or result == [] or (isinstance(result, str) and len(result.strip()) < 20):
            return {'action': 'skipped', 'ingested': False}
        key = digest([func_type, trigger_route, result])
        stamp = now()
        with closing(self.connect()) as conn, conn:
            conn.execute('''INSERT INTO generation_signal VALUES(?,?,?,?,?,1)
                ON CONFLICT(fingerprint) DO UPDATE SET last_seen=excluded.last_seen,
                occurrences=generation_signal.occurrences+1''', (key, func_type, trigger_route, stamp, stamp))
        return {'action': 'review_signal_recorded', 'fingerprint': key, 'ingested': False,
                'target': 'knowledge_improvement', 'content_stored': False}

    def run(self, entries, cases, retriever, manifest):
        """One atomic candidate/findings commit. Failed attempts remain visible; reruns are idempotent."""
        run_id = uuid.uuid4().hex
        with closing(self.connect()) as conn:
            with conn:
                conn.execute('INSERT INTO improvement_run(id,started_at,status,manifest_json) VALUES(?,?,?,?)',
                             (run_id, now(), 'running', encoded(manifest)))
            try:
                if not isinstance(entries, list) or not entries:
                    raise ValueError('empty_candidate_batch')
                if not isinstance(cases, list) or not cases:
                    raise ValueError('empty_evaluation_cases')
                seen = set()
                findings = []
                for case in cases:
                    if not isinstance(case.get('id'), str) or not case['id'] or case['id'] in seen:
                        raise ValueError('duplicate_or_invalid_case_id')
                    seen.add(case['id'])
                    expected = case.get('relevant_ids')
                    if not isinstance(expected, list) or not expected or not all(isinstance(x,str) and x for x in expected):
                        raise ValueError('missing_relevance_labels')
                    options = {'population': case.get('population'), 'purpose':case.get('purpose','evidence')}
                    preview = retriever.search(case['query'], preview=True, **options)
                    strict = retriever.search(case['query'], **options)
                    def matches(hits):
                        return any(alias['id'] in expected and (not case.get('relevant_collection') or
                            alias['collection'] == case['relevant_collection']) for hit in hits for alias in hit['aliases'])
                    reason = None if matches(strict) else ('awaiting_evidence_review' if matches(preview) else 'retrieval_gap')
                    if reason:
                        findings.append((case['id'], reason, {'expected_ids':expected,
                            'preview_ids':[hit['id'] for hit in preview], 'strict_ids':[hit['id'] for hit in strict],
                            'next_action':'review_sources_and_applicability' if reason=='awaiting_evidence_review' else 'collect_source_or_fix_retrieval'}))
                source_audit = {
                    'records_without_locator':sum(not row['locator'] for row in retriever.rows),
                    'sources_requiring_review':len({row['source_id'] for row in retriever.rows if row['source_status']!='approved'}),
                    'records_requiring_review':sum(row['review_status']!='approved' for row in retriever.rows),
                }
                if source_audit['records_without_locator']:
                    findings.append(('source-provenance', 'source_locator_missing', {
                        'records':source_audit['records_without_locator'], 'next_action':'collect_explicit_source_identifiers_without_guessing'}))
                added, unchanged = 0, 0
                with conn:
                    seen_entries = set()
                    for entry in entries:
                        identity = (entry['id'], entry['version'])
                        if entry['id'] in seen_entries:
                            raise ValueError('duplicate_candidate_id')
                        seen_entries.add(entry['id'])
                        fingerprint = digest(entry)
                        old = conn.execute('SELECT metadata_hash FROM improvement_candidate WHERE id=? AND version=?', identity).fetchone()
                        if old:
                            if old['metadata_hash'] != fingerprint:
                                raise ValueError('candidate_version_conflict')
                            unchanged += 1
                            continue
                        latest = conn.execute('SELECT MAX(version) FROM improvement_candidate WHERE id=?', (entry['id'],)).fetchone()[0]
                        if latest is not None and entry['version'] <= latest:
                            raise ValueError('candidate_version_not_increasing')
                        conn.execute('INSERT INTO improvement_candidate VALUES(?,?,?,?,?,?,?)',
                            (*identity, fingerprint, entry['content_hash'], entry['source_url'], encoded(entry), run_id))
                        added += 1
                    for case_id, reason, detail in findings:
                        conn.execute('INSERT INTO improvement_finding VALUES(?,?,?,?)', (run_id, case_id, reason, encoded(detail)))
                    report = {'run_id':run_id, 'candidates_added':added, 'candidates_unchanged':unchanged,
                        'cases':len(cases), 'retrieval_gaps':sum(reason=='retrieval_gap' for _,reason,_ in findings),
                        'awaiting_evidence_review':sum(reason=='awaiting_evidence_review' for _,reason,_ in findings),
                        'source_audit':source_audit, 'exact_duplicate_groups':self._duplicates(conn), 'live_index_written':False, 'model_called':False}
                    conn.execute("UPDATE improvement_run SET status='completed',finished_at=?,report_json=? WHERE id=?", (now(), encoded(report), run_id))
                return report
            except Exception as exc:
                with conn:
                    conn.execute("UPDATE improvement_run SET status='failed',finished_at=?,error_code=? WHERE id=?", (now(), type(exc).__name__, run_id))
                raise

    @staticmethod
    def _duplicates(conn):
        # Different IDs remain separate, even for exact text. Source/applicability may differ.
        return [dict(row) for row in conn.execute('''SELECT content_hash, COUNT(*) AS records FROM improvement_candidate c
            WHERE version=(SELECT MAX(version) FROM improvement_candidate WHERE id=c.id)
            GROUP BY content_hash HAVING COUNT(*)>1 ORDER BY content_hash''')]

    def snapshot(self):
        if not self.path.is_file():
            return {'available':False, 'reason':'not_run', 'live_index_written':False}
        try:
            with closing(sqlite3.connect(self.path.resolve().as_uri()+'?mode=ro', uri=True, timeout=2)) as conn:
                conn.row_factory = sqlite3.Row
                conn.execute('PRAGMA query_only=ON')
                last = conn.execute('SELECT id,started_at,finished_at,status,error_code FROM improvement_run ORDER BY rowid DESC LIMIT 1').fetchone()
                complete = conn.execute("SELECT id,report_json,manifest_json FROM improvement_run WHERE status='completed' ORDER BY rowid DESC LIMIT 1").fetchone()
                return {'available':True, 'last_run':dict(last) if last else None,
                    'last_completed_report':json.loads(complete['report_json']) if complete else None,
                    'last_manifest_digest':digest(json.loads(complete['manifest_json'])) if complete else None,
                    'candidate_versions':conn.execute('SELECT COUNT(*) FROM improvement_candidate').fetchone()[0],
                    'generation_signals':conn.execute('SELECT COUNT(*) FROM generation_signal').fetchone()[0],
                    'findings':[dict(row) for row in conn.execute('SELECT case_id,reason,detail_json FROM improvement_finding WHERE run_id=? ORDER BY case_id', (complete['id'],))] if complete else [],
                    'live_index_written':False, 'automatic_publication':False}
        except (sqlite3.Error, ValueError, OSError):
            return {'available':False, 'reason':'unavailable', 'live_index_written':False}
