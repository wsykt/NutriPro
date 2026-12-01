from services.article_medical_review import review_medical_interpretation


def codes(text):
    return {f['code'] for f in review_medical_interpretation(text,[], '增肌蛋白质','健身人群')['findings']}


def test_refuted_equivalence_is_not_assertion():
    assert 'unmeasured_food_portion_equivalence' not in codes('不把一份蛋白粉与一杯酸奶视为固定等量。')


def test_positive_assertion_after_contrast_still_fails():
    assert 'unmeasured_food_portion_equivalence' in codes('不把一份蛋白粉与一杯酸奶视为固定等量，但是一份蛋白粉就等于一杯酸奶。')


def test_cannot_infer_everyone_is_not_universal_prescription():
    from services.article_claims import _universal_threshold_risk
    assert not _universal_threshold_risk('不能据此认定所有人都不再获益。')
    assert _universal_threshold_risk('不能据此认定所有人都不再获益，但是所有人必须达到1.62。')
