from scripts.reconcile_food_db_kb import reconcile


def card(id_, name, value):
    return {'id': id_, 'metadata': {'category': '测试'},
            'document': name + '（测试）：每100克可食部含 能量' + value + '千卡、蛋白质3克。'}


def test_matching_names_with_conflicting_values_never_auto_merge():
    foods = [{'food_id': 1, 'food_name': '测试食物', 'calorie': 200, 'protein': None}]
    result = reconcile(foods, [card('kb_food_cfcd_1', '测试食物', '20')])
    assert result['records'][0]['status'] == 'numeric_difference'
    assert result['records'][0]['action'] == 'manual_review'
    assert len(result['records'][0]['differences']) == 1


def test_multiple_name_matches_remain_ambiguous():
    result = reconcile([{'food_id': 1, 'food_name': '测试食物'}],
                       [card('kb_food_cfcd_1', '测试食物', '20'), card('kb_food_cfcd_2', '测试食物', '25')])
    assert result['records'][0]['status'] == 'ambiguous'
