"""Bind chart datasets to explicit database records, without guessing food-name aliases."""
import hashlib
import json
import math
import re

FIELDS = ('calorie', 'protein', 'fat', 'carb', 'dietFiber', 'calcium')

# ===== 口径审核状态（用途门禁，docs/340）=====
# 现状（docs/340 第 1 节的实测）：库里 `food.basis_review_status` 只有 `pending`
# （1149 条）；实体注释声明的是 `pending / confirmed / rejected`；Python 另一处
# （chart_food_suggest._comparison）把 `approved / verified / reviewed` 当已核。
# **没有统一定义**，所以这里把判据收在一个常量里，并明确标注为待裁定口径：
# 只有下列取值视为"可用于数值"，其余一律 fail-closed（不放行、不猜）。
# 裁定若与此不同，只改这一个常量，不在别处再加第二套判据。
NUMERIC_USABLE_STATUSES = frozenset({'confirmed'})
WITHDRAWN_STATUSES = frozenset({'retracted', 'rejected', 'revoked', 'withdrawn'})
STATUS_FIELD = 'basisReviewStatus'

# 错误码：三态三种码，另加"未知取值"与"接口没给字段"两种契约缺口。
CODE_BASIS_PENDING = 'FOOD_BASIS_PENDING'
CODE_BASIS_MISSING = 'FOOD_BASIS_MISSING'
CODE_BASIS_RETRACTED = 'FOOD_BASIS_RETRACTED'
CODE_BASIS_UNKNOWN = 'FOOD_BASIS_UNKNOWN'
CODE_BASIS_FIELD_ABSENT = 'FOOD_BASIS_FIELD_ABSENT'


class FoodBasisStatusError(ValueError):
    """口径审核状态不可用：接口没给字段，或给了无法判定的取值。"""

    def __init__(self, code, message):
        super().__init__(code + '：' + message)
        self.code = code


def _read_status(food, food_id):
    """读一条食物的口径审核状态；字段不在响应里与字段为空是两件事。

    - 键不存在 → 契约缺口（Java 没透传），直接报错，不能当成"已批准"
    - 键存在但为 null/空白 → 返回 None，由行级校验报 FOOD_BASIS_MISSING
    """
    if STATUS_FIELD not in food:
        raise FoodBasisStatusError(CODE_BASIS_FIELD_ABSENT,
                                   '食物目录响应缺少口径审核字段 %s（food:%s）' % (STATUS_FIELD, food_id))
    raw = food.get(STATUS_FIELD)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise FoodBasisStatusError(CODE_BASIS_UNKNOWN,
                                   '口径审核状态不是字符串（food:%s）' % food_id)
    return raw.strip().lower() or None


def _status_error(source):
    """行级状态判据：返回 (错误码, 文案) 或 None。"""
    status = source.get('basis_review_status')
    if status is None:
        return CODE_BASIS_MISSING, ('食物记录 %s 缺少口径审核状态（字段为空），未批数据不能进数值图表'
                                    % source['source_record_id'])
    if status in NUMERIC_USABLE_STATUSES:
        return None
    if status in WITHDRAWN_STATUSES:
        return CODE_BASIS_RETRACTED, ('食物记录 %s 的口径审核状态为 %s（已撤回/驳回），不能进数值图表'
                                      % (source['source_record_id'], status))
    if status == 'pending':
        return CODE_BASIS_PENDING, ('食物记录 %s 的口径尚未审核（pending），未批数据不能进数值图表'
                                    % source['source_record_id'])
    return CODE_BASIS_UNKNOWN, ('食物记录 %s 的口径审核状态 %s 无法判定，按未批准处理'
                                % (source['source_record_id'], status))


def build_dataset(details):
    rows, seen = [], set()
    for detail in details:
        food = detail.get('food') or {}
        food_id = food.get('foodId')
        if not isinstance(food_id, int) or isinstance(food_id, bool) or food_id <= 0:
            raise ValueError('foodId must identify a database record')
        if food_id in seen:
            continue
        if detail.get('basis') != '每100克可食部':
            raise ValueError('dataset basis is not per 100g edible portion')
        status = _read_status(food, food_id)
        values = {}
        for field in FIELDS:
            raw = food.get(field)
            if raw is None:
                values[field] = None
                continue
            if isinstance(raw, bool): raise ValueError('invalid nutrient value')
            number = float(raw)
            if not math.isfinite(number) or number < 0: raise ValueError('invalid nutrient value')
            values[field] = number
        rows.append({'food_id': food_id, 'source_record_id': 'food:' + str(food_id),
                     'name': food.get('foodName'), 'basis': detail['basis'], 'values': values,
                     'basis_review_status': status,
                     'source_verification': 'not_established', 'source_label': detail.get('sourceLabel')})
        seen.add(food_id)
    # dataset_id 仍只由名称/口径/数值决定：状态变化不让既有图表整体失效（docs/335 §6.3
    # 第 3 项未裁定，本轮不擅自改身份算法）。状态由行级校验拦截，不靠版本哈希。
    identity = [{k: v for k, v in row.items() if k != 'basis_review_status'}
                for row in sorted(rows, key=lambda row: row['food_id'])]
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True)
    return {'dataset_id': 'food-dataset:' + hashlib.sha256(canonical.encode()).hexdigest(),
            'basis': '每100克可食部', 'rows': rows, 'clinical_truth_verified': False}


def validate_chart_rows(spec, dataset, nutrient):
    """Only explicit row IDs are accepted; label similarity is never enough."""
    if nutrient not in FIELDS: return ['未知营养字段']
    if spec.get('type') != 'bar': return ['食物记录比较仅支持柱状图，不能从单值记录推导区间或构成']
    if spec.get('dataset_id') != dataset.get('dataset_id'): return ['图表未绑定该数据集版本']
    if spec.get('basis') != dataset.get('basis'): return ['图表口径与数据库不一致']
    expected_unit = 'kcal' if nutrient == 'calorie' else ('mg' if nutrient == 'calcium' else 'g')
    if spec.get('unit') != expected_unit: return ['图表单位与营养字段不一致']
    lookup = {row['food_id']: row for row in dataset['rows']}
    errors = []
    for row in spec.get('rows', []):
        source = lookup.get(row.get('food_id'))
        if source is None or not isinstance(row.get('food_id'), int) or isinstance(row.get('food_id'), bool):
            errors.append('图表行缺少有效食物记录ID')
            continue
        # 用途门禁排在数值核对之前：未批记录的问题不是"数值对不对"，
        # 而是"这条记录根本不许被拿来算数"，先报状态才能指向正确原因。
        status_issue = _status_error(source)
        if status_issue:
            errors.append(status_issue[0] + '：' + status_issue[1])
            continue
        if row.get('label') is not None and row['label'] != source['name']:
            errors.append('图表食物名称与记录ID不一致：' + source['source_record_id'])
        value = source['values'].get(nutrient)
        try:
            actual = float(row['value'])
            valid = value is not None and math.isfinite(actual) and abs(actual - value) <= .05
        except (KeyError, TypeError, ValueError): valid = False
        if not valid: errors.append('图表数值与数据库记录不一致：' + source['source_record_id'])
    if not spec.get('rows'): errors.append('图表没有数据行')
    return errors


def from_internal_rows(foods, food_ids):
    if not isinstance(food_ids, list) or not 1 <= len(food_ids) <= 12 or any(type(i) is not int or i <= 0 for i in food_ids):
        raise ValueError('food_ids must contain 1–12 positive integers')
    lookup = {food.get('food_id'): food for food in foods or []}
    details = []
    for food_id in dict.fromkeys(food_ids):
        food = lookup.get(food_id)
        if food is None: raise ValueError('food record unavailable: ' + str(food_id))
        details.append({'basis': food.get('nutrition_basis'),
                        'food': {'foodId': food_id, 'foodName': food.get('food_name'),
                                 # 内部行同样带状态：没有就是 None（行级报缺失），不默认成已批
                                 'basisReviewStatus': food.get('basis_review_status'),
                                 **{field: food.get({'dietFiber': 'diet_fiber'}.get(field, field)) for field in FIELDS}}})
    return build_dataset(details)


def check_article_food_charts(article, dataset=None):
    from services.chart_lint import CHART_FENCE, parse_block
    errors = []
    for index, match in enumerate(CHART_FENCE.finditer(article), 1):
        # 单行图也必须核对（docs/349）：`parse_block` 默认要求 ≥2 行，那是
        # 「能不能画成图」的渲染判据；一条食物只有 1 行时，ID / 数值 / 用途照样
        # 可判，整块跳过等于让数值改写（2.6 → 26）无人发现。发布侧仍由
        # `lint_text` 按 MIN_ROWS=2 判「单行图不可渲染」，两层判据互不替代。
        spec = parse_block(match.group(1), min_rows=1)
        if not spec: continue
        context = str(spec.get('title') or '') + str(spec.get('source') or '')
        food_chart = spec.get('basis') == '每100克可食部' or any(cue in context for cue in ('每100', '可食部', '食物成分表'))
        if not food_chart: continue
        if not dataset:
            errors.append(f'食物图表{index}未绑定数据库数据集')
            continue
        ids = re.sub(r'\s+', '', spec.get('food_ids', ''))
        if not re.fullmatch(r'\d+(?:,\d+)*', ids) or len(ids.split(',')) != len(spec['rows']):
            errors.append(f'食物图表{index}记录ID与数据行不对应')
            continue
        for row, food_id in zip(spec['rows'], ids.split(',')): row['food_id'] = int(food_id)
        errors.extend(f'食物图表{index}：{error}' for error in validate_chart_rows(spec, dataset, spec.get('nutrient')))
    return errors


def fetch_catalog_dataset(food_ids, base_url=None):
    """Read the Java public catalog by explicit IDs; unavailable records fail closed.

    口径审核状态是必需字段：目录响应里没有 `basisReviewStatus` 直接报
    `FOOD_BASIS_FIELD_ABSENT`，**不降级成"当作已批准"**（docs/340）。
    字段存在但为空是另一种情况：数据集行带 `basis_review_status=None`，
    由 `validate_chart_rows` 报 `FOOD_BASIS_MISSING`。
    """
    if not isinstance(food_ids, list) or not 1 <= len(food_ids) <= 12 or any(type(i) is not int or i <= 0 for i in food_ids):
        raise ValueError('food_ids must contain 1–12 positive integers')
    from config.settings import settings
    import requests
    from urllib.parse import urlparse
    base = (base_url or settings.BACKEND_BASE_URL).rstrip('/')
    if urlparse(base).scheme not in ('http', 'https'): raise ValueError('invalid backend URL')
    details = []
    with requests.Session() as session:
        session.trust_env = urlparse(base).hostname not in ('localhost', '127.0.0.1', '::1')
        for food_id in dict.fromkeys(food_ids):
            response = session.get(base + '/api/food/catalog/' + str(food_id), timeout=(3, 10))
            if response.status_code in (401, 403, 404):
                # Older Java deployments already expose approved foods here. No authentication bypass or guessed IDs.
                legacy = session.get(base + '/api/food/list', timeout=(3, 10))
                legacy.raise_for_status()
                body = legacy.json()
                rows = body.get('data')
                if body.get('code') != 200 or not isinstance(rows, list): raise ValueError('invalid public food list')
                lookup = {row.get('foodId'): row for row in rows}
                for requested in dict.fromkeys(food_ids):
                    if requested not in lookup: raise ValueError('food record unavailable: ' + str(requested))
                return build_dataset([{'food': lookup[requested], 'basis': '每100克可食部',
                    'sourceLabel': '公开食物表兼容读取；原始来源记录待补齐'} for requested in dict.fromkeys(food_ids)])
            response.raise_for_status()
            body = response.json()
            detail = body.get('data') or {}
            if body.get('code') != 200 or detail.get('food', {}).get('foodId') != food_id:
                raise ValueError('food catalog response does not match requested record')
            details.append(detail)
    return build_dataset(details)
