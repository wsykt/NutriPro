from scripts.audit_knowledge_readonly import normalized, near_duplicates


def test_normalization_preserves_quantities_and_negation():
    assert normalized('钠 ５ g') == normalized('钠5g')
    assert normalized('钠5g') != normalized('钠50g')
    assert normalized('可以饮酒') != normalized('不可以饮酒')


def test_similar_template_is_only_a_manual_review_candidate():
    base = '早餐可以选择全谷物配合蛋白质和蔬菜注意食材多样化并且记录身体变化' * 8
    rows = [{'collection': 'kb_templates', 'id': str(i), 'metadata': {}, 'document': text}
            for i, text in enumerate([base, base + '。'])]
    result = near_duplicates(rows)
    assert result['complete'] is False
    assert result['pairs'][0]['action'] == 'manual_review'
