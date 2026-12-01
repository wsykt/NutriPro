"""Isolated meal service: real Java + Python HTTP, deterministic intake, no LLM.

Only writes a fresh database copy and its own output directory. Never resets an
existing admin account or uses credentials from .env. Stops only owned processes.
"""
from __future__ import annotations

import argparse
import copy
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]


def fingerprint(path):
    with sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True) as conn:
        conn.execute('BEGIN')
        hashes = {}
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            sql_name = '"' + name.replace('"', '""') + '"'
            rows = [json.dumps(row, ensure_ascii=False, default=lambda x: {'bytes': x.hex()})
                    for row in conn.execute('SELECT * FROM ' + sql_name)]
            hashes[name] = {'rows': len(rows), 'sha256': hashlib.sha256('\n'.join(sorted(rows)).encode()).hexdigest()}
        return hashes


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--out', required=True)
    parser.add_argument('--java', default=r'C:\Program Files\Java\jdk1.8.0_341\bin\java.exe')
    parser.add_argument('--java-port', type=int, default=18084)
    parser.add_argument('--python-port', type=int, default=18085)
    args = parser.parse_args()
    for port in (args.java_port, args.python_port):
        with socket.socket() as s:
            if s.connect_ex(('127.0.0.1', port)) == 0:
                raise SystemExit(f'Port {port} already in use; refusing to stop another process')
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=False)
    source = ROOT / 'backend-health/data/health.db'
    before = fingerprint(source)
    db = out / 'health-isolated.db'
    with sqlite3.connect(source.as_uri() + '?mode=ro', uri=True) as src, sqlite3.connect(db) as dest:
        src.backup(dest)
    # Explicit synthetic food values in the COPY only; not verified food evidence.
    with sqlite3.connect(db) as conn:
        ids = [r[0] for r in conn.execute('SELECT food_id FROM food ORDER BY food_id LIMIT 3')]
        for food_id, name, calorie, protein, fiber in zip(ids,
                ['验证米饭', '验证鸡蛋(生)', '验证鸡蛋(煮)'], [100, 140, 150], [2, 12, 13], [None, 0, 0]):
            conn.execute("UPDATE food SET food_name=?,calorie=?,protein=?,fat=2,carb=10,diet_fiber=?,status='approved' WHERE food_id=?",
                         (name, calorie, protein, fiber, food_id))
    token = secrets.token_urlsafe(32)
    env = os.environ.copy()
    env.update(HEALTH_DB_PATH=str(db), AI_SERVICE_URL=f'http://127.0.0.1:{args.python_port}',
               AI_INTERNAL_TOKEN=token, JWT_SECRET=secrets.token_urlsafe(48),
               DATA_DIR=str(out / 'py-data'), BACKEND_BASE_URL=f'http://127.0.0.1:{args.java_port}',
               CONNECTOR_WRITE_ENABLED='true', DATA_TOOLS_ENABLED='true')
    # Set the process environment BEFORE importing settings/routers.
    os.environ.update(env)
    sys.path.insert(0, str(ROOT / 'ai_service'))
    import requests
    import uvicorn
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from routers import connector_write
    from agent.team.roles.personal.adapters import intake, nutrition
    from config.settings import settings
    settings.INTERNAL_API_TOKEN = token
    settings.BACKEND_BASE_URL = env['BACKEND_BASE_URL']
    settings.CONNECTOR_WRITE_ENABLED = True
    settings.DATA_TOOLS_ENABLED = True
    app = FastAPI()
    app.include_router(connector_write.router)

    @app.middleware('http')
    async def internal_auth(request: Request, call_next):
        if not secrets.compare_digest(request.headers.get('X-Internal-Token', ''), token):
            return JSONResponse(status_code=401, content={'error': 'internal token required'})
        return await call_next(request)

    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=args.python_port, log_level='warning'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    log = (out / 'java.log').open('w', encoding='utf-8')
    jar = ROOT / 'backend-health/target/health-backend-1.0.0.jar'
    java = subprocess.Popen([args.java, '-jar', str(jar), f'--server.port={args.java_port}',
        f'--spring.datasource.url=jdbc:sqlite:{db.as_posix()}', '--app.demo-seed=false',
        f'--upload.path={(out / "uploads").as_posix()}', '--spring.jpa.show-sql=false'],
        cwd=str(ROOT / 'backend-health'), env=env, stdout=log, stderr=subprocess.STDOUT)
    checks = []
    completed = False
    def unwrap(response):
        value = response.json()
        for _ in range(4):
            if isinstance(value, dict) and isinstance(value.get("data"), dict):
                value = value["data"]
            else:
                break
        return value
    def check(name, passed, detail=None):
        checks.append({'name': name, 'passed': bool(passed), 'detail': detail})
        (out / 'checks-progress.json').write_text(json.dumps(checks, ensure_ascii=False, indent=2), encoding='utf-8')
        if not passed: raise AssertionError(name + ': ' + str(detail))
    base = env['BACKEND_BASE_URL']
    try:
        for _ in range(120):
            if java.poll() is not None: raise RuntimeError('Java exited; inspect isolated java.log')
            try:
                if requests.get(base + '/api/health', timeout=1).status_code == 200: break
            except requests.RequestException: pass
            time.sleep(1)
        else: raise RuntimeError('Java startup timeout')
        def register():
            response = requests.post(base + '/api/auth/register', json={
                'username': 'meal_' + secrets.token_hex(4), 'password': secrets.token_urlsafe(16),
                'gender': '男', 'age': 30, 'height': 170, 'weight': 65}, timeout=15)
            response.raise_for_status()
            data = response.json()['data']
            return data['user_id'], {'Authorization': 'Bearer ' + data['access_token']}
        uid, auth = register()
        other, other_auth = register()
        with sqlite3.connect(db) as conn:
            initial = conn.execute('SELECT count(*) FROM diet_meal WHERE user_id=?', (uid,)).fetchone()[0]
        proposal = intake.run({'message': '帮我记录今天午餐吃了100克验证鸡蛋和150克验证米饭'},
                              {'actor_id': uid, 'subject_id': uid})['output']
        check('proposal_does_not_write', proposal['write_performed'] is False)
        check('variants_require_choice', proposal.get('requires_selection') is True, proposal.get('blocked'))
        with sqlite3.connect(db) as conn:
            check('no_meal_before_confirmation', conn.execute('SELECT count(*) FROM diet_meal WHERE user_id=?', (uid,)).fetchone()[0] == initial)
        action = proposal['proposed_actions'][0]
        items = copy.deepcopy(action['items'])
        for item in items:
            if item.get('candidates'):
                choice = next(c for c in item['candidates'] if c['food_name'] == '验证鸡蛋(煮)')
                item['food_id'] = choice['food_id']
                item['matched_name'] = choice['food_name']
        payload = {'connector': 'diet_add', 'params': action['params'], 'items': items}
        url = base + '/api/ai/connector/write/confirm'
        first = requests.post(url, headers=auth, json=payload, timeout=30)
        check('java_python_java_confirm_http', first.status_code == 200, first.text[:500])
        data = unwrap(first)
        meal_id = data['meal_id']
        replay = requests.post(url, headers=auth, json=payload, timeout=30)
        check('repeated_confirmation_reuses_meal', replay.status_code == 200 and unwrap(replay)['meal_id'] == meal_id)
        changed = copy.deepcopy(payload)
        changed['items'][0]['eat_weight'] = 300
        conflict = requests.post(url, headers=auth, json=changed, timeout=30)
        check('same_token_changed_content_rejected', conflict.status_code == 409, conflict.text[:200])
        with sqlite3.connect(db) as conn:
            check('one_meal_two_items', conn.execute('SELECT count(*) FROM diet_meal WHERE user_id=?', (uid,)).fetchone()[0] == initial + 1
                  and conn.execute('SELECT count(*) FROM diet_item WHERE meal_id=?', (meal_id,)).fetchone()[0] == 2)
        analysis_url = base + f'/api/diet/meal/{meal_id}/analysis'
        analysis = requests.get(analysis_url, headers=auth, timeout=15)
        check('read_authoritative_meal_snapshot', analysis.status_code == 200, analysis.text[:250])
        snap = unwrap(analysis)
        check('actual_weighted_values', abs(snap['nutrition']['totals']['calorie'] - 300) < .01
              and abs(snap['nutrition']['totals']['protein'] - 16) < .01, snap['nutrition']['totals'])
        denied = requests.get(analysis_url, headers=other_auth, timeout=15)
        check('other_account_cannot_read_meal', denied.status_code in (403, 404), denied.status_code)
        read_again = requests.get(analysis_url, headers=auth, timeout=15)
        check('repeat_read_keeps_snapshot', unwrap(read_again)['snapshot_digest'] == snap['snapshot_digest'])
        described = nutrition.run({'scope': 'meal', 'keys': ['calorie', 'protein'],
                                  'items': [snap['nutrition']['totals']]},
                                 {'actor_id': uid, 'subject_id': uid})['output']
        check('meal_is_not_daily_adequacy', described['reference_check'] is None
              and described['reference_scope']['reason'] == 'single_meal_not_daily_intake')
        (out / 'meal-snapshot.json').write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding='utf-8')
        (out / 'personal-nutrition.json').write_text(json.dumps(described, ensure_ascii=False, indent=2), encoding='utf-8')
        completed = True
    finally:
        java.terminate()
        try: java.wait(timeout=20)
        except subprocess.TimeoutExpired: java.kill(); java.wait(timeout=10)
        server.should_exit = True
        thread.join(timeout=10)
        log.close()
        log_path = out / 'java.log'
        log_path.write_text(log_path.read_text(encoding='utf-8', errors='replace').replace(token, '[TEST_TOKEN_REDACTED]'), encoding='utf-8')
        after = fingerprint(source)
        result = {'checks': checks, 'all_pass': completed and bool(checks) and all(c['passed'] for c in checks),
                  'formal_database_unchanged': before == after, 'formal_before': before,
                  'formal_after': after, 'java_jar_sha256': digest_file(jar),
                  'scope': 'real Java HTTP + Python connector router + real personal adapters; isolated database and synthetic food values',
                  'real_model_calls': 0, 'browser': 'separate fixture check, not this script',
                  'owned_java_stopped': java.poll() is not None, 'owned_python_stopped': not thread.is_alive()}
        (out / 'results.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    if before != after: raise RuntimeError('Formal database content changed during verification; no rollback attempted')
    print(json.dumps({'checks': len(checks), 'all_pass': True, 'formal_unchanged': True}))


def digest_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


if __name__ == '__main__':
    main()
