"""Personal meal service boundaries: record facts, don't judge a day from one meal."""
import pytest

CTX = {"subject_id": 7, "actor_id": 7}


@pytest.fixture
def catalog(monkeypatch):
    from agent import write_intent
    rows = [{"food_id": 1, "food_name": "花生", "calorie": 567},
            {"food_id": 2, "food_name": "鸡蛋(生)", "calorie": 140},
            {"food_id": 3, "food_name": "鸡蛋(煮)", "calorie": 145}]
    monkeypatch.setattr(write_intent, "_load_food_catalog", lambda force=False: rows)
    return rows


def test_recording_eaten_allergen_does_not_call_recommendation_guard(catalog, monkeypatch):
    from agent.team.roles.personal.adapters import intake
    import guardrails.hard_constraints as guard
    def forbidden(*args, **kwargs):
        raise AssertionError('recommendation guard must not block a factual meal record')
    monkeypatch.setattr(guard, 'enforce_hard_constraints', forbidden)
    body = intake.run({'message': '帮我记录今天午餐吃了20克花生'}, CTX)['output']
    assert body['requires_confirmation'] is True
    assert body['write_performed'] is False
    assert body['constraints']['reason'] == 'recording_not_recommendation'


def test_raw_and_cooked_remain_choices_not_permanent_block(catalog):
    from agent.team.roles.personal.adapters import intake
    body = intake.run({'message': '帮我记录今天午餐吃了100克鸡蛋'}, CTX)['output']
    assert body['status'] == 'partial'
    assert body['requires_selection'] is True
    assert body['requires_confirmation'] is False
    assert not body['blocked']
    item = body['proposed_actions'][0]['items'][0]
    assert not item.get('food_id')
    assert {c['food_id'] for c in item['candidates']} == {2, 3}


def test_meal_never_compares_to_daily_limits(monkeypatch):
    from agent.team.roles.personal.adapters import nutrition
    import agent.data_tools as data
    monkeypatch.setattr(data, 'user_profile', lambda uid: pytest.fail('meal needs no profile lookup'))
    body = nutrition.run({'scope': 'meal', 'items': [{'calorie': 200, 'protein': 10}],
                          'keys': ['calorie', 'protein'], 'gender': 'male', 'age': 30}, CTX)['output']
    assert body['nutrient_sum']['totals'] == {'calorie': 200, 'protein': 10}
    assert body['reference_check'] is None
    assert body['reference_scope']['reason'] == 'single_meal_not_daily_intake'


def test_partial_day_is_not_daily_insufficiency():
    from agent.team.roles.personal.adapters import nutrition
    body = nutrition.run({'scope': 'day', 'items': [{'calorie': 200}],
                          'keys': ['calorie'], 'gender': 'male', 'age': 30}, CTX)['output']
    assert body['reference_check'] is None
    assert body['reference_scope']['reason'] == 'day_not_complete'


def test_complete_day_with_missing_nutrients_does_not_judge():
    from agent.team.roles.personal.adapters import nutrition
    body = nutrition.run({'scope': 'day', 'complete_day': True,
                          'items': [{'calorie': 200}, {'protein': 5}],
                          'keys': ['calorie', 'protein'], 'gender': 'male', 'age': 30}, CTX)['output']
    assert body['reference_check'] is None
    assert body['reference_scope']['reason'] == 'nutrient_data_incomplete'
    assert body['nutrient_sum']['totals']['calorie'] == 200
    assert body['nutrient_sum']['coverage']['calorie']['missing'] == 1


def test_gi_is_never_added():
    from agent.team.roles.personal.adapters import nutrition
    body = nutrition.run({'scope': 'meal', 'items': [{'calorie': 100, 'gi_value': 60},
                          {'calorie': 200, 'gi_value': 70}], 'keys': ['calorie', 'gi_value']}, CTX)['output']
    assert body['nutrient_sum']['totals'] == {'calorie': 300}
    assert 'gi_value' in body['non_additive_omitted']


def test_only_explicit_complete_day_enables_daily_comparison():
    from agent.team.roles.personal.adapters import nutrition
    body = nutrition.run({'scope': 'day', 'complete_day': True, 'keys': ['calorie'],
                          'items': [{'calorie': 2000}], 'gender': 'male', 'age': 30}, CTX)['output']
    assert body['reference_check'] is not None
    assert body['reference_scope']['daily_comparison_performed'] is True


@pytest.mark.parametrize('scope', ['week', '', 'normal'])
def test_invalid_scopes_rejected(scope):
    from agent.team.roles.personal.adapters import nutrition
    if not scope:  # empty is deliberately the safe subset default
        assert nutrition.run({'scope': scope, 'items': [{'calorie': 1}]}, CTX)['output']['reference_check'] is None
    else:
        with pytest.raises(ValueError):
            nutrition.run({'scope': scope, 'items': [{'calorie': 1}]}, CTX)
