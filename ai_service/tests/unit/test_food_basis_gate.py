"""食物图表用途门禁（docs/340）：未批 / 缺失 / 撤回 / 单行图 四种情形。

判据口径见 services.food_evidence 顶部常量：
- 只有 `NUMERIC_USABLE_STATUSES`（暂定 `confirmed`）视为可用于数值；
- 其余一律 fail-closed，且三种不通过情况各有独立错误码；
- 单行图（docs/349）：食物核对改用 `parse_block(min_rows=1)`，1 行图也查
  ID / 数值 / 用途；`chart_lint` 仍把「≥2 行」当渲染判据，未放宽发布侧。
"""
import pytest

from services.food_evidence import (
    CODE_BASIS_FIELD_ABSENT,
    CODE_BASIS_MISSING,
    CODE_BASIS_PENDING,
    CODE_BASIS_RETRACTED,
    CODE_BASIS_UNKNOWN,
    FoodBasisStatusError,
    build_dataset,
    check_article_food_charts,
    fetch_catalog_dataset,
)


def food(food_id, status, name='食物', protein=2.6):
    return {'foodId': food_id, 'foodName': name, 'protein': protein, 'basisReviewStatus': status}


def dataset(*foods):
    return build_dataset([{'basis': '每100克可食部', 'food': item} for item in foods])


def chart(ds, rows, food_ids):
    body = '\n'.join('%s | %s' % (label, value) for label, value in rows)
    return ('```chart\ntype: bar\ntitle: 蛋白质对比\nunit: g\nbasis: 每100克可食部\n'
            'source: 食物数据库\ndataset_id: %s\nnutrient: protein\nfood_ids: %s\n%s\n```'
            % (ds['dataset_id'], food_ids, body))


def two_rows(ds, target_status_food):
    """目标食物 + 已批对照食物：两行图，保证 parse_block 不跳过。"""
    return chart(ds, [(target_status_food['foodName'], 2.6), ('米饭', 2.6)], '%d,287' % target_status_food['foodId'])


def test_pending_record_is_blocked_with_its_own_code():
    target = food(358, 'pending', '菠菜')
    ds = dataset(target, food(287, 'confirmed', '米饭'))
    errors = check_article_food_charts(two_rows(ds, target), ds)
    assert errors, '待审记录必须被拦住'
    assert any(CODE_BASIS_PENDING in error for error in errors), errors
    assert any('food:358' in error for error in errors), errors
    # 未批记录的问题不是"数值不对"，不应混成数值错误
    assert not any('图表数值与数据库记录不一致' in error for error in errors), errors


def test_null_status_is_blocked_as_missing_not_as_pending():
    target = food(21, None, '鸡蛋')
    ds = dataset(target, food(287, 'confirmed', '米饭'))
    errors = check_article_food_charts(two_rows(ds, target), ds)
    assert any(CODE_BASIS_MISSING in error for error in errors), errors
    assert not any(CODE_BASIS_PENDING in error for error in errors), errors


def test_absent_status_key_fails_closed_at_fetch():
    """目录响应没有 basisReviewStatus 字段 = 契约缺口，直接报错，不当作已批准。"""
    with pytest.raises(FoodBasisStatusError) as excinfo:
        build_dataset([{'basis': '每100克可食部',
                        'food': {'foodId': 1, 'foodName': '食物A', 'protein': 3.3}}])
    assert excinfo.value.code == CODE_BASIS_FIELD_ABSENT


def test_retracted_and_rejected_share_retracted_code():
    for status in ('retracted', 'rejected'):
        target = food(1, status, '牛奶')
        ds = dataset(target, food(287, 'confirmed', '米饭'))
        errors = check_article_food_charts(two_rows(ds, target), ds)
        assert any(CODE_BASIS_RETRACTED in error for error in errors), (status, errors)


def test_unknown_status_value_is_fail_closed():
    """取值认不出就不放行。`approved` 当前落在这一类（docs/340 待裁定）。"""
    target = food(1, 'approved', '牛奶')
    ds = dataset(target, food(287, 'confirmed', '米饭'))
    errors = check_article_food_charts(two_rows(ds, target), ds)
    assert any(CODE_BASIS_UNKNOWN in error for error in errors), errors


def test_confirmed_record_still_passes():
    """正向对照：门禁不是"全部拒绝"，已批记录两行图照常通过。"""
    target = food(358, 'confirmed', '菠菜')
    ds = dataset(target, food(287, 'confirmed', '米饭'))
    assert check_article_food_charts(two_rows(ds, target), ds) == []


@pytest.mark.parametrize('status,code', [
    ('pending', CODE_BASIS_PENDING),
    ('retracted', CODE_BASIS_RETRACTED),
    (None, CODE_BASIS_MISSING),
])
def test_single_row_chart_goes_through_status_check(status, code):
    """单行图不再整块跳过（docs/349）：状态门禁对 1 行图同样生效。

    修法是把「≥2 行」这条**渲染判据**留在 `chart_lint`，只让食物核对
    用 `min_rows=1` 解析；发布侧的不可渲染判定不受影响。
    """
    target = food(358, status, '菠菜')
    ds = dataset(target)
    single = chart(ds, [('菠菜', 2.6)], '358')
    errors = check_article_food_charts(single, ds)
    assert errors, '单行图带着不可用状态的记录仍然没有被拦住'
    assert any(code in error for error in errors), errors


def test_single_row_numeric_deviation_is_caught():
    """单行图的数值偏差必须能被抓到：2.6 改成 26 不能仍然 chart_errors=[]。"""
    target = food(358, 'confirmed', '菠菜')
    ds = dataset(target)
    errors = check_article_food_charts(chart(ds, [('菠菜', 26)], '358'), ds)
    assert any('图表数值与数据库记录不一致' in error for error in errors), errors
    assert any('food:358' in error for error in errors), errors


def test_single_row_correct_value_still_passes():
    """正向对照：合规的单行图不能被新判据误伤。"""
    target = food(358, 'confirmed', '菠菜')
    ds = dataset(target)
    assert check_article_food_charts(chart(ds, [('菠菜', 2.6)], '358'), ds) == []


def test_two_row_numeric_deviation_unchanged():
    """两行及以上行为不变：原来能抓到的数值偏差仍然要抓到。"""
    target = food(358, 'confirmed', '菠菜')
    ds = dataset(target, food(287, 'confirmed', '米饭'))
    errors = check_article_food_charts(two_rows(ds, target).replace('菠菜 | 2.6', '菠菜 | 26'), ds)
    assert any('图表数值与数据库记录不一致' in error for error in errors), errors


def test_single_row_validation_would_block_if_parsed():
    """证明判据本身没错：直接喂给 validate_chart_rows 的单行图能被拦下。"""
    from services.food_evidence import validate_chart_rows
    ds = dataset(food(358, 'pending', '菠菜'))
    spec = {'type': 'bar', 'dataset_id': ds['dataset_id'], 'basis': ds['basis'], 'unit': 'g',
            'rows': [{'food_id': 358, 'label': '菠菜', 'value': 2.6}]}
    errors = validate_chart_rows(spec, ds, 'protein')
    assert any(CODE_BASIS_PENDING in error for error in errors), errors


def test_catalog_null_status_reaches_row_level_missing(monkeypatch):
    """字段存在但为 null：接口层不报错，行级报 FOOD_BASIS_MISSING。"""
    import requests

    class Response:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {'code': 200, 'data': {'food': {'foodId': 21, 'foodName': '鸡蛋', 'protein': 13.3,
                                                   'basisReviewStatus': None},
                                          'basis': '每100克可食部'}}

    class Session:
        def __enter__(self): return self

        def __exit__(self, *args): pass

        def get(self, url, **kwargs): return Response()

    monkeypatch.setattr(requests, 'Session', Session)
    ds = fetch_catalog_dataset([21], 'http://localhost:8082')
    assert ds['rows'][0]['basis_review_status'] is None
    spec = {'type': 'bar', 'dataset_id': ds['dataset_id'], 'basis': ds['basis'], 'unit': 'g',
            'rows': [{'food_id': 21, 'label': '鸡蛋', 'value': 13.3}]}
    from services.food_evidence import validate_chart_rows
    errors = validate_chart_rows(spec, ds, 'protein')
    assert any(CODE_BASIS_MISSING in error for error in errors), errors


def test_catalog_missing_status_field_raises(monkeypatch):
    import requests

    class Response:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {'code': 200, 'data': {'food': {'foodId': 1, 'foodName': '牛奶', 'protein': 3.0},
                                          'basis': '每100克可食部'}}

    class Session:
        def __enter__(self): return self

        def __exit__(self, *args): pass

        def get(self, url, **kwargs): return Response()

    monkeypatch.setattr(requests, 'Session', Session)
    with pytest.raises(FoodBasisStatusError) as excinfo:
        fetch_catalog_dataset([1], 'http://localhost:8082')
    assert excinfo.value.code == CODE_BASIS_FIELD_ABSENT
