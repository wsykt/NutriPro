"""仅核对本设计包的文档/JSON契约，不验证业务实现或真实模型效果。
运行：python3 docs/multi-agent-system/2026-11-15/validate_package.py
依赖：已有jsonschema（不自动安装）；JSON Schema仅使用Draft7。
"""
from pathlib import Path
import copy
import json
import re
from datetime import datetime, timezone
from jsonschema import Draft7Validator

BASE=Path(__file__).resolve().parent
MASTER=BASE.parents[1]/'264-知衡多Agent系统总设计与全套提示词-2026-11-15.md'
checks=[]
def check(name,condition):
    checks.append({'name':name,'passed':bool(condition)})
    if not condition:
        raise AssertionError(name)
def read(name):
    return json.loads((BASE/'examples'/name).read_text(encoding='utf-8'))

def validate_dag(steps):
    by_id={s['step_id']:s for s in steps}
    if len(by_id)!=len(steps):
        raise ValueError('duplicate step_id')
    active=set();done=set()
    def walk(sid):
        if sid not in by_id: raise ValueError('unknown dependency')
        if sid in active: raise ValueError('cycle')
        if sid in done:return
        active.add(sid)
        for dep in by_id[sid]['depends_on']:walk(dep)
        active.remove(sid);done.add(sid)
    for sid in by_id:walk(sid)

def must_reject(fn):
    try:fn()
    except (ValueError,AssertionError):return True
    return False

def main():
    objs={p.name:json.loads(p.read_text(encoding='utf-8')) for p in (BASE/'examples').glob('*.json')}
    check('all_seven_json_examples_parse',len(objs)==7)
    catalog=read('agent-catalog.json');roles={r['role_id'] for r in catalog['roles']}
    check('sixteen_unique_roles',len(roles)==len(catalog['roles'])==16)
    check('twelve_features_have_registered_roles',set(catalog['feature_roles'])=={f'F{i:02}' for i in range(1,13)} and all(set(v)<=roles and v for v in catalog['feature_roles'].values()))
    check('only_chief_can_propose_delegation',all(r['can_delegate']==(r['role_id']=='chief') for r in catalog['roles']))
    check('no_role_self_approves_or_directly_commits',all(not r['approval_authority'] and not r['direct_commit_authority'] and not r['enabled'] for r in catalog['roles']))
    runtime=list((BASE/'runtime').glob('*.md'));dev=list((BASE/'implementation').glob('*.md'))
    check('sixteen_runtime_and_ten_development_prompts',len(runtime)==16 and len(dev)==10 and {p.stem for p in runtime}==roles)
    check('standalone_prompts_include_common_boundaries',all('共同边界' in p.read_text() and '提示词本身不构成权限' in p.read_text() for p in runtime) and all('公共执行约束' in p.read_text() and '真实付费模型' in p.read_text() for p in dev))
    workflows=read('workflows.json')['workflows']
    for w in workflows:validate_dag(w['steps'])
    check('five_workflow_dags_and_role_references',len(workflows)==5 and all(len(w['steps'])<=8 and all(s['role_id'] in roles if s['kind']=='agent' else s['role_id'] is None for s in w['steps']) for w in workflows))
    check('dag_rejects_cycle_and_missing_dependency',must_reject(lambda:validate_dag([{'step_id':'a','depends_on':['b']},{'step_id':'b','depends_on':['a']}])) and must_reject(lambda:validate_dag([{'step_id':'a','depends_on':['missing']}])) )
    ps=read('task-plan.schema.json');rs=read('agent-result.schema.json');plan=read('task-plan.example.json');result=read('agent-result.example.json')
    for schema,sample in [(ps,plan),(rs,result)]:
        Draft7Validator.check_schema(schema);Draft7Validator(schema).validate(sample)
    validate_dag(plan['steps'])
    check('schemas_and_examples_validate',True)
    invalid=copy.deepcopy(plan);invalid['steps'][0]['role_id']='self_authorized_admin'
    forged=copy.deepcopy(plan);forged['actor']='admin'
    check('plan_schema_rejects_unknown_role_and_actor',not Draft7Validator(ps).is_valid(invalid) and not Draft7Validator(ps).is_valid(forged))
    report_path=BASE/'validation-report.json'
    if not report_path.exists():report_path.write_text('{}\n')
    markdown=[MASTER]+list(BASE.rglob('*.md'))
    bad=[]
    for file in markdown:
        text=file.read_text()
        if sum(1 for line in text.splitlines() if line.startswith('```'))%2:bad.append(str(file)+':code-fence')
        for target in re.findall(r'(?<!!)\[[^\]]+\]\(([^\s)]+)\)',text):
            if '://' in target or target.startswith('#'):continue
            path=target.split('#')[0]
            if path and not (file.parent/path).exists():bad.append(str(file)+':'+target)
    check('all_markdown_local_links_and_fences_valid',not bad)
    check('master_contains_all_prompts',all(f'（{r}）' in MASTER.read_text() for r in roles) and all(f'### D{i:02} ' in MASTER.read_text() for i in range(10)))
    profile=read('model-profiles.example.json')
    check('profiles_disabled_and_credentials_only_environment_refs',not profile['enabled'] and all(not p['enabled'] for p in profile['profiles'].values()) and not re.search(r'(?i)sk-[a-z0-9]{12,}',json.dumps(profile)))
    report={'scope':'documentation_package_only_not_business_or_model_acceptance','checked_at':datetime.now(timezone.utc).isoformat(),'checks_passed':len(checks),'checks_total':len(checks),'runtime_prompt_count':len(runtime),'implementation_prompt_count':len(dev),'json_example_count':len(objs),'checks':checks,'business_code_changed':False,'paid_generation_calls':0}
    report_path.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps({k:report[k] for k in ['scope','checks_passed','checks_total','runtime_prompt_count','implementation_prompt_count','json_example_count','paid_generation_calls']},ensure_ascii=False))
if __name__=='__main__':main()
