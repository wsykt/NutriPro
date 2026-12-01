import pytest
from services.article_view_review import review_actual_views


def views(text):
    return {n:{'content':text,'summary':''} for n in ('short','medium','long')}


def test_vitamin_scope_and_reference_round_trip():
    text='一般健康19–74岁成人；妊娠及哺乳期不直接套用[1]。'
    assert review_actual_views(views(text),['[1] 官方来源'],'vitamin-d')['limited_checks_pass']
    r=review_actual_views(views(text.replace('19–74岁','')),['[1] 官方来源'],'vitamin-d')
    assert any(f['code']=='required_scope_not_detected' for f in r['findings'])


def test_reference_must_exist_for_summary_too():
    v=views('健康运动成人；未成年人及孕妇、限制蛋白者另评估[1]。')
    v['short']['summary']='建议[2]'
    r=review_actual_views(v,['[1] 来源'],'protein')
    assert any(f['code']=='unresolved_citations' for f in r['findings'])


def test_missing_view_and_unknown_profile_fail_closed():
    with pytest.raises(ValueError):review_actual_views({},[],'protein')
    with pytest.raises(ValueError):review_actual_views(views(''),[],'other')
