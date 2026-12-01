"""Offline anti-corruption checks. Does not import main or access any database."""
import importlib.util
from pathlib import Path
import pytest
spec=importlib.util.spec_from_file_location('official_food_evidence',Path(__file__).resolve().parents[2]/'scripts/collect_official_food_evidence.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)

def test_allowlist_and_redirect_boundaries():
    for url in ('http://nlc.chinanutri.cn/fq/','https://evil.example/fq/','https://nlc.chinanutri.cn.evil.example/','https://u:p@nlc.chinanutri.cn/','https://nlc.chinanutri.cn:444/'):
        with pytest.raises(ValueError):m.validate_url(url)
    assert m.validate_url('https://nlc.chinanutri.cn/fq/')

def test_robots_error_is_not_permission():
    assert not m.robots_policy(503,b'busy','https://nlc.chinanutri.cn/fq/')[0]
    assert not m.robots_policy(200,b'<html>captcha</html>','https://nlc.chinanutri.cn/fq/')[0]
    assert m.robots_policy(404,b'','https://nlc.chinanutri.cn/fq/')[0]

def test_robots_checks_path_and_delay():
    b=b'User-agent: *\nDisallow: /private\nCrawl-delay: 7'
    assert not m.robots_policy(200,b,'https://nlc.chinanutri.cn/private')[0]
    assert m.robots_policy(200,b,'https://nlc.chinanutri.cn/fq/')[1]==7

def test_raw_cells_preserve_zero_missing_units_and_spans():
    html='<title>样本</title><table><tr><th colspan="2">不溶性纤维(mg)</th></tr><tr><td>0</td><td>—</td></tr></table>'
    p=m.parse_html(html.encode())
    assert p['tables'][0][0][0]['colspan']=='2'
    assert p['tables'][0][1][0]['text']=='0'
    assert p['tables'][0][1][1]['text']=='—'
    assert p['fiber_type'] is None and p['mass_basis'] is None
    assert p['review_status']=='pending' and not p['activation_allowed']

def test_unclosed_or_nested_tables_rejected():
    for b in (b'<table><tr><td>x',b'<table><table></table></table>'):
        with pytest.raises(ValueError):m.parse_html(b)

def test_raw_content_hash_and_no_silent_overwrite(tmp_path):
    a=m.save_raw(tmp_path,'https://nlc.chinanutri.cn/fq/',200,{},b'zero','https://nlc.chinanutri.cn/fq/','page')
    b=m.save_raw(tmp_path,a['url'],200,{},b'changed',a['url'],'page')
    assert a['sha256']!=b['sha256']
    assert (tmp_path/a['raw_file']).read_bytes()==b'zero'

def test_dry_run_has_no_network_or_output(monkeypatch,tmp_path):
    monkeypatch.setattr(m.Fetcher,'get',lambda *a: (_ for _ in ()).throw(AssertionError('network')))
    out=tmp_path/'not-created'
    assert m.main(['--url','https://nlc.chinanutri.cn/fq/','--out',str(out)])==0
    assert not out.exists()
