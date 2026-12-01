"""Isolated HTTP verification: 饮食多 Agent（知衡 → 食记 → 确认 → Java → 量衡）.

Only touches a fresh copy of the database and its own output directory.
Deterministic adapters, no LLM calls, no production writes.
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
WORKFLOW_ID = 'personal_diet_record_v1'


def fingerprint(path):
    with sqlite3.connect(Path(path).resolve().as_uri() + '?mode=ro', uri=True) as conn:
        conn.execute('BEGIN')
        hashes = {}
        for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
            sql_name = '"' + name.replace('"', '""') + '"'
            rows = [json.dumps(row, ensure_ascii=False, default=lambda x: {'bytes': x.hex()})
                    for row in conn.execute('SELECT * FROM ' + sql_name)]
            hashes[name] = {'rows': len(rows),
                            'sha256': hashlib.sha256('\n'.join(sorted(rows)).encode()).hexdigest()}
        return hashes


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--out', required=True)
    parser.add_argument('--java', default=r'C:\Program Files\Java\jdk-21.0.10\bin\java.exe')
    parser.add_argument('--java-port', type=int, default=18086)
    parser.add_argument('--python-port', type=int, default=18087)
    parser.add_argument('--serve-seconds', type=int, default=0,
                        help='验证通过后保留隔离服务，供桌面浏览器检查')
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
    # Synthetic values in the copy only; not verified food evidence.
    with sqlite3.connect(db) as conn:
        ids = [r[0] for r in conn.execute('SELECT food_id FROM food ORDER BY food_id LIMIT 3')]
        for food_id, name, calorie, protein, fiber in zip(
                ids, ['验证米饭', '验证鸡蛋(生)', '验证鸡蛋(煮)'], [100, 140, 150], [2, 12, 13], [None, 0, 0]):
            conn.execute(
                "UPDATE food SET food_name=?,calorie=?,protein=?,fat=2,carb=10,diet_fiber=?,"
                "status='approved' WHERE food_id=?",
                (name, calorie, protein, fiber, food_id))
    token = secrets.token_urlsafe(32)
    data_dir = out / 'py-data'
    env = os.environ.copy()
    env.update(
        HEALTH_DB_PATH=str(db),
        AI_SERVICE_URL=f'http://127.0.0.1:{args.python_port}',
        AI_INTERNAL_TOKEN=token,
        JWT_SECRET=secrets.token_urlsafe(48),
        DATA_DIR=str(data_dir),
        BACKEND_BASE_URL=f'http://127.0.0.1:{args.java_port}',
        CONNECTOR_WRITE_ENABLED='true',
        DATA_TOOLS_ENABLED='true',
        NUTRIPRO_TEAM_RUN_ENABLED='true',
        NUTRIPRO_TEAM_RUN_ROLES='personal.intake,personal.nutrition',
        NUTRIPRO_WORKFLOWS_ENABLED=WORKFLOW_ID,
        PYTHONIOENCODING='utf-8',
    )
    # Must be set before importing settings/routers.
    os.environ.update(env)
    sys.path.insert(0, str(ROOT / 'ai_service'))
    import requests
    import uvicorn
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse
    from routers import connector_write, personal_diet
    from config.settings import settings

    settings.INTERNAL_API_TOKEN = token
    settings.BACKEND_BASE_URL = env['BACKEND_BASE_URL']
    settings.CONNECTOR_WRITE_ENABLED = True
    settings.DATA_TOOLS_ENABLED = True

    app = FastAPI()
    app.include_router(personal_diet.router)
    app.include_router(connector_write.router)

    @app.middleware('http')
    async def internal_auth(request: Request, call_next):
        if not secrets.compare_digest(request.headers.get('X-Internal-Token', ''), token):
            return JSONResponse(status_code=401, content={'error': 'internal token required'})
        return await call_next(request)

    def start_python():
        server = uvicorn.Server(uvicorn.Config(
            app, host='127.0.0.1', port=args.python_port, log_level='warning'))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        return server, thread

    server, thread = start_python()
    log = (out / 'java.log').open('w', encoding='utf-8')
    jar = ROOT / 'backend-health/target/health-backend-1.0.0.jar'
    java = subprocess.Popen([
        args.java, '-jar', str(jar), f'--server.port={args.java_port}',
        f'--spring.datasource.url=jdbc:sqlite:{db.as_posix()}', '--app.demo-seed=false',
        f'--upload.path={(out / "uploads").as_posix()}', '--spring.jpa.show-sql=false',
        '--health.rate-limit.team-max=100', '--health.rate-limit.ai-max=300'],
        cwd=str(ROOT / 'backend-health'), env=env, stdout=log, stderr=subprocess.STDOUT)
    checks = []
    completed = False
    base = env['BACKEND_BASE_URL']

    def unwrap(response):
        value = response.json()
        for _ in range(4):
            if isinstance(value, dict) and isinstance(value.get('data'), dict):
                value = value['data']
            else:
                break
        return value

    def check(name, passed, detail=None):
        checks.append({'name': name, 'passed': bool(passed), 'detail': detail})
        (out / 'checks-progress.json').write_text(
            json.dumps(checks, ensure_ascii=False, indent=2), encoding='utf-8')
        if not passed:
            raise AssertionError(name + ': ' + str(detail))

    def meal_count(uid):
        with sqlite3.connect(db) as conn:
            return conn.execute(
                'SELECT count(*) FROM diet_meal WHERE user_id=?', (uid,)).fetchone()[0]

    def api(method, path, token_header, **kwargs):
        return requests.request(method, base + path, headers=token_header,
                                timeout=60, **kwargs)

    try:
        for _ in range(120):
            if java.poll() is not None:
                raise RuntimeError('Java exited; inspect isolated java.log')
            try:
                if requests.get(base + '/api/health', timeout=1).status_code == 200:
                    break
            except requests.RequestException:
                pass
            time.sleep(1)
        else:
            raise RuntimeError('Java startup timeout')

        def register():
            username = 'diet_' + secrets.token_hex(4)
            password = secrets.token_urlsafe(16)
            response = requests.post(base + '/api/auth/register', json={
                'username': username,
                'password': password,
                'gender': '男', 'age': 30, 'height': 170, 'weight': 65}, timeout=15)
            response.raise_for_status()
            data = response.json()['data']
            return data['user_id'], {'Authorization': 'Bearer ' + data['access_token']}, username, password

        uid, auth, username, password = register()
        other, other_auth, _, _ = register()
        prefix = '/api/ai/team/personal/diet'
        initial = meal_count(uid)

        # 1) 正常发起：生熟不明 → 等待选择，未写库
        created = api('POST', prefix + '/runs', auth, json={
            'message': '帮我记录今天午餐吃了100克验证鸡蛋和150克验证米饭'})
        check('start_run_http', created.status_code == 200, created.text[:500])
        run = unwrap(created)
        run_id = run['run_id']
        check('run_processing_or_waiting',
              run['display_state'] in ('processing', 'waiting_user_confirm'), run['display_state'])
        check('intake_waiting_for_choice',
              run['display_state'] == 'waiting_user_confirm'
              and any('鸡蛋' in str(item.get('food_name')) for item in run['proposal']['items'])
              and any(item.get('candidates') for item in run['proposal']['items']),
              run.get('proposal'))
        check('pending_variant_reason',
              any(item.get('kind') == 'food_choice' for item in run['pending']), run.get('pending'))
        check('no_meal_before_confirm', meal_count(uid) == initial)
        check('agent_states_waiting',
              run['agent_states']['chief']['state'] == 'waiting'
              and run['agent_states']['personal.intake']['state'] == 'waiting'
              and run['agent_states']['personal.nutrition']['state'] == 'not_participated',
              run['agent_states'])

        # 2) 数量不明 → 等待补充，不静默估计
        qty = api('POST', prefix + '/runs', auth, json={
            'message': '今天午餐吃了一份验证米饭'})
        qty_run = unwrap(qty)
        check('quantity_review_required',
              qty_run['display_state'] == 'waiting_user_confirm'
              and any('quantity' in str(item.get('kind')) for item in qty_run['pending']),
              {'state': qty_run['display_state'], 'pending': qty_run.get('pending')})

        # 3) 取消后不得有迟到写入
        cancelled = api('POST', f'{prefix}/runs/{qty_run["run_id"]}/cancel', auth)
        check('cancel_http', cancelled.status_code == 200
              and unwrap(cancelled)['status'] == 'cancelled', cancelled.text[:300])
        check('no_meal_after_cancel', meal_count(uid) == initial)

        # 4) 用户确认写库（既有 connector → Java）
        action = run['proposal']
        items = copy.deepcopy(run['proposal']['items'])
        for item in items:
            if item.get('candidates'):
                choice = next(c for c in item['candidates']
                              if c['food_name'] == '验证鸡蛋(煮)')
                item['food_id'] = choice['food_id']
                item['matched_name'] = choice['food_name']
        payload = {'connector': 'diet_add', 'params': action['params'], 'items': items}
        confirmed = api('POST', '/api/ai/connector/write/confirm', auth, json=payload)
        check('confirm_write_http', confirmed.status_code == 200, confirmed.text[:500])
        meal_id = unwrap(confirmed)['meal_id']
        replay = api('POST', '/api/ai/connector/write/confirm', auth, json=payload)
        check('repeated_confirm_same_meal',
              replay.status_code == 200 and unwrap(replay)['meal_id'] == meal_id)
        check('one_meal_only', meal_count(uid) == initial + 1)

        # 3b) 已取消的 run 不能再接收真实 meal_id（取消后没有迟到写入）
        late = api('POST', f'{prefix}/runs/{qty_run["run_id"]}/meal', auth,
                   json={'meal_id': meal_id})
        check('cancelled_run_rejects_late_meal', late.status_code == 409, late.text[:300])
        late_view = unwrap(api('GET', f'{prefix}/runs/{qty_run["run_id"]}', auth))
        check('cancelled_run_has_no_meal',
              late_view.get('meal') is None and meal_count(uid) == initial + 1,
              late_view.get('meal'))

        # 5) 交接 meal_id → 量衡读取快照
        attached = api('POST', f'{prefix}/runs/{run_id}/meal', auth,
                       json={'meal_id': meal_id})
        check('attach_meal_http', attached.status_code == 200, attached.text[:500])
        ready = unwrap(attached)
        (out / 'attach-preview.json').write_text(
            json.dumps(ready, ensure_ascii=False, indent=2), encoding='utf-8')
        check('nutrition_result_available',
              ready['display_state'] in ('nutrition_ready', 'partial')
              and ready.get('nutrition') is not None,
              {'state': ready.get('display_state'), 'nutrition': bool(ready.get('nutrition'))})
        check('missing_nutrients_not_zero',
              'dha' not in ready['nutrition']['nutrient_sum']['totals']
              and any(row.get('key') == 'dha' for row in ready['missing']),
              {'totals': ready['nutrition']['nutrient_sum']['totals'], 'missing': ready['missing']})
        check('nutrition_scope_is_meal',
              ready['nutrition']['scope'] == 'meal'
              and ready['nutrition']['daily_comparison_performed'] is False,
              ready.get('nutrition'))
        headline = ready['nutrition']['headline']
        check('nutrition_values_from_snapshot',
              abs(headline['calorie'] - 300) < 0.01 and abs(headline['protein'] - 16) < 0.01,
              headline)
        check('agent_states_match_partial_snapshot',
              ready['status'] == 'partial'
              and ready['agent_states']['chief']['state'] == 'partial'
              and ready['agent_states']['personal.intake']['state'] == 'done'
              and ready['agent_states']['personal.nutrition']['state'] == 'partial',
              ready['agent_states'])

        # 6) 重复交接同一 meal：回放，不重复写库、不重复计营养
        again = api('POST', f'{prefix}/runs/{run_id}/meal', auth,
                    json={'meal_id': meal_id})
        check('attach_replay_no_new_meal',
              again.status_code == 200 and meal_count(uid) == initial + 1,
              again.text[:300])
        check('attach_replay_same_meal',
              unwrap(again).get('meal', {}).get('meal_id') == meal_id
              or unwrap(again).get('replayed') is True,
              unwrap(again).get('meal'))

        # 7) 跨账号读取/操作被拒，且看不到上一账号任务
        denied = api('GET', f'{prefix}/runs/{run_id}', other_auth)
        check('cross_account_read_rejected', denied.status_code in (403, 404), denied.status_code)
        stolen = api('POST', f'{prefix}/runs/{run_id}/meal', other_auth,
                     json={'meal_id': meal_id})
        check('cross_account_attach_rejected', stolen.status_code in (403, 404),
              stolen.status_code)
        other_latest = api('GET', prefix + '/runs/latest', other_auth)
        check('other_account_latest_empty',
              other_latest.status_code == 200 and other_latest.json().get('data') is None,
              other_latest.text[:300])

        # 8) 步骤上下文：上游产物与已确认信息真实可读
        context = api('GET', f'{prefix}/runs/{run_id}/steps/nutrition/context', auth)
        ctx = unwrap(context)
        check('step_context_http', context.status_code == 200, context.text[:500])
        (out / 'step-context-preview.json').write_text(
            json.dumps(ctx, ensure_ascii=False, indent=2), encoding='utf-8')
        check('step_context_handoff',
              ctx.get('run_id') == run_id and ctx.get('step_id') == 'nutrition'
              and ctx.get('upstream')
              and (ctx.get('meal_id') == meal_id
                   or (ctx.get('inputs') or {}).get('meal', {}).get('meal_id') == meal_id)
              and not ctx.get('pending'),
              ctx)

        # 9) 已完成的 run 不能再被取消（留出窗口避开隔离实例的接口限流）
        time.sleep(12)
        late_cancel = api('POST', f'{prefix}/runs/{run_id}/cancel', auth)
        check('terminal_run_cancel_rejected', late_cancel.status_code == 409,
              late_cancel.text[:300])

        # 10) 重启后：同一 DATA_DIR 重新加载 coordinator，仍能读到已持久化的 run
        server.should_exit = True
        thread.join(timeout=10)
        personal_diet._coordinator = None
        server, thread = start_python()
        for _ in range(60):
            try:
                if requests.get(base + '/api/actuator/health', timeout=1).status_code in (200, 404):
                    break
            except requests.RequestException:
                pass
            time.sleep(0.5)
        time.sleep(8)
        reloaded = api('GET', f'{prefix}/runs/{run_id}', auth)
        check('restart_recovers_persisted_run',
              reloaded.status_code == 200
              and unwrap(reloaded)['display_state'] in ('nutrition_ready', 'partial'),
              reloaded.text[:300])
        latest = api('GET', prefix + '/runs/latest', auth)
        latest_run = unwrap(latest)
        check('latest_after_restart',
              latest.status_code == 200
              and latest_run['run_id'] in (run_id, qty_run['run_id']),
              latest.text[:300])

        (out / 'run-snapshot.json').write_text(
            json.dumps(ready, ensure_ascii=False, indent=2), encoding='utf-8')
        (out / 'step-context.json').write_text(
            json.dumps(ctx, ensure_ascii=False, indent=2), encoding='utf-8')
        if args.serve_seconds:
            (out / 'browser-credentials.json').write_text(json.dumps({
                'username': username, 'password': password, 'user_id': uid,
                'run_id': run_id, 'meal_id': meal_id, 'base': base,
                'frontend': 'http://127.0.0.1:5199',
                'agent_office': f'http://127.0.0.1:5199/#/dashboard/agent-office?mode=diet&run_id={run_id}',
            }, ensure_ascii=False, indent=2), encoding='utf-8')
            print('BROWSER_READY', json.dumps({'user': username, 'run_id': run_id},
                                              ensure_ascii=False), flush=True)
            deadline = time.time() + args.serve_seconds
            while time.time() < deadline:
                time.sleep(2)
        completed = True
    finally:
        java.terminate()
        try:
            java.wait(timeout=20)
        except subprocess.TimeoutExpired:
            java.kill()
            java.wait(timeout=10)
        server.should_exit = True
        thread.join(timeout=10)
        log.close()
        log_path = out / 'java.log'
        log_path.write_text(
            log_path.read_text(encoding='utf-8', errors='replace').replace(token, '[TEST_TOKEN_REDACTED]'),
            encoding='utf-8')
        after = fingerprint(source)
        result = {
            'checks': checks,
            'all_pass': completed and bool(checks) and all(c['passed'] for c in checks),
            'formal_database_unchanged': before == after,
            'formal_before': before, 'formal_after': after,
            'java_jar_sha256': hashlib.sha256(jar.read_bytes()).hexdigest(),
            'scope': 'real Java HTTP + Python personal_diet router + real deterministic adapters; '
                     'isolated database and synthetic food values',
            'real_model_calls': 0,
            'browser': 'separate browser check, not this script',
            'owned_java_stopped': java.poll() is not None,
            'owned_python_stopped': not thread.is_alive(),
            'today': date.today().isoformat(),
        }
        (out / 'results.json').write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    if before != after:
        raise RuntimeError('Formal database content changed during verification; no rollback attempted')
    print(json.dumps({'checks': len(checks), 'all_pass': True, 'formal_unchanged': True}))


if __name__ == '__main__':
    main()
