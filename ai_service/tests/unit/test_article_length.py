import pytest
from services.article_length import length_policy
from services.article_plan import build_plan_seed


def test_extended_has_budget_and_explicit_no_fabrication():
    assert length_policy('extended')['max_tokens'] > length_policy()['max_tokens']
    assert '禁止' in length_policy('extended')['instruction']
    assert '速读共享区' in length_policy('extended')['common']
    with pytest.raises(ValueError):
        length_policy('unbounded')


def test_vitamin_plan_does_not_inherit_protein_questions():
    seed, _ = build_plan_seed([], [], {'configured':False,'claims':[]}, '维生素D', '健康成人')
    assert '全天总量与额外补充' not in str(seed)
