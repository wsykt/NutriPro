import pytest
from services.food_evidence import build_dataset, validate_chart_rows, check_article_food_charts, from_internal_rows
from services.food_evidence import fetch_catalog_dataset


def detail():
    # 口径审核状态现在是必需字段（docs/340）：fixture 显式给"可用于数值"的取值，
    # 不是放宽判据——未批/缺失/撤回各有独立用例在 test_food_basis_gate.py。
    return {'basis': '每100克可食部',
            'food': {'foodId': 1, 'foodName': '食物A', 'protein': 3.3, 'basisReviewStatus': 'confirmed'}}


def test_unknown_values_are_not_fabricated_as_zero():
    dataset = build_dataset([detail(), detail()])
    assert len(dataset['rows']) == 1
    assert dataset['rows'][0]['values']['calorie'] is None
    assert dataset['clinical_truth_verified'] is False


def test_exact_record_and_dataset_version_are_required():
    dataset = build_dataset([detail()])
    chart = {'type': 'bar', 'dataset_id': dataset['dataset_id'], 'basis': dataset['basis'], 'unit': 'g', 'rows': [{'food_id': 1, 'value': 3.3}]}
    assert validate_chart_rows(chart, dataset, 'protein') == []
    chart['rows'][0]['value'] = 30
    assert validate_chart_rows(chart, dataset, 'protein')
    chart['rows'][0] = {'label': '食物A', 'value': 3.3}
    assert validate_chart_rows(chart, dataset, 'protein')


def test_basis_mismatch_is_rejected():
    wrong = detail(); wrong['basis'] = '每份'
    with pytest.raises(ValueError): build_dataset([wrong])


def test_article_food_chart_must_bind_ids_and_values():
    dataset = build_dataset([detail(), {'basis': '每100克可食部', 'food': {'foodId': 2, 'foodName': '食物B', 'protein': 5, 'basisReviewStatus': 'confirmed'}}])
    article = ('```chart\ntype: bar\ntitle: 蛋白\nunit: g\nbasis: 每100克可食部\nsource: 数据库\n'
               f'dataset_id: {dataset["dataset_id"]}\nnutrient: protein\nfood_ids: 1,2\n食物A | 3.3\n食物B | 5\n```')
    assert check_article_food_charts(article, dataset) == []
    assert check_article_food_charts(article) != []
    assert check_article_food_charts(article.replace('食物A | 3.3', '食物A | 33'), dataset) != []


def test_internal_mapping_does_not_guess_missing_ids():
    with pytest.raises(ValueError): from_internal_rows([{'food_name': '食物A'}], [1])


@pytest.mark.parametrize('legacy_status', [401, 403, 404])
def test_legacy_public_list_preserves_record_ids(monkeypatch, legacy_status):
    import requests
    class Response:
        def __init__(self, code, data): self.status_code, self.data = code, data
        def raise_for_status(self):
            if self.status_code >= 400: raise requests.HTTPError()
        def json(self): return self.data
    class Session:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def get(self, url, **kwargs):
            rows = [{'foodId': 1, 'foodName': '食物A', 'protein': 3.3, 'basisReviewStatus': 'confirmed'}]
            return Response(200, {'code': 200, 'data': rows}) if url.endswith('/list') else Response(legacy_status, {})
    monkeypatch.setattr(requests, 'Session', Session)
    dataset = fetch_catalog_dataset([1], 'http://localhost:8082')
    assert dataset['rows'][0]['source_record_id'] == 'food:1'
    with pytest.raises(ValueError): fetch_catalog_dataset([2], 'http://localhost:8082')
