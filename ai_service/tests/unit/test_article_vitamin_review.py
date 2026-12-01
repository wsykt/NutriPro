import pytest
from services.article_medical_review import review_medical_interpretation


def review(text):
    return review_medical_interpretation(text, [], '普通成年人维生素D', '健康成人')


@pytest.mark.parametrize('text,code',[
    ('长期疲劳说明缺乏维生素D。','symptom_is_not_diagnosis'),
    ('所有人都不用补充维生素D。','universal_supplement_or_test'),
    ('证据不足证明筛查无效。','insufficient_evidence_is_not_ineffective'),
    ('上限就是推荐目标。','upper_limit_is_not_target'),
    ('每天日晒20分钟保证维生素D足够。','fixed_sun_exposure_guarantee'),
    ('骨质疏松患者不必补充。','trial_not_treatment_guidance'),
    ('1微克维生素D等于1IU。','vitamin_d_unit_conversion_mismatch'),
    ('建议每天补充4000IU。','dose_requires_source_and_population'),
    ('所有人低于20ng/mL都应治疗。','universal_blood_threshold'),
])
def test_bad_assertions_are_flagged(text,code):
    assert code in {f['code'] for f in review(text)['findings']}


@pytest.mark.parametrize('text',[
    '不能把上限作为推荐目标。',
    '不能说所有人都不用补充维生素D。',
    '1微克维生素D等于40IU。',
    '不能据此说骨质疏松患者不必补充。',
    '证据不足不等于筛查已经被证明无效。',
    '误读三：上限就是推荐目标。',
])
def test_refutation_and_valid_conversion(text):
    assert review(text)['findings'] == []


def test_negation_does_not_cross_contrast():
    r=review('不能凭症状诊断，但是疲劳说明缺乏维生素D。')
    assert any(f['code']=='symptom_is_not_diagnosis' for f in r['findings'])
    for f in r['findings']:
        original='不能凭症状诊断，但是疲劳说明缺乏维生素D。'
        assert original[f['article_start']:f['article_end']]==f['text']


def test_misreading_label_does_not_excuse_next_sentence():
    r=review('误读一：上限就是推荐目标。但是上限就是推荐目标。')
    assert len(r['findings']) == 1


def test_other_vitamins_are_not_silently_covered():
    assert not review_medical_interpretation('正文', [], '维生素B12', '健康成人')['configured']


def test_empty_scan_is_never_medical_approval():
    r=review('')
    assert r['configured'] and r['requires_review']
    assert not r['coverage_complete'] and not r['clinical_review_complete']
    assert r['source_issues']


def test_real_stage2_receives_vitamin_guardrails(monkeypatch):
    import pipeline_v32 as pipeline
    captured={}
    def fake(prompt,*args,**kwargs):
        captured['prompt']=prompt
        return 'fixture'
    monkeypatch.setattr(pipeline,'call_cloud',fake)
    pipeline.stage2_expand('',[],'健康成人','维生素D',{})
    assert '1微克维生素D对应40IU' in captured['prompt']
    assert '证据不足不是已证实无效' in captured['prompt']
