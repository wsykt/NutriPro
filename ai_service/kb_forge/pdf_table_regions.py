"""显式区域表格候选（与默认 find_tables 结果并存，不覆盖它）。

为什么需要第二条路径
--------------------
`pdf_tables.extract_tables` 用 `find_tables()` 的默认检测。它在 TCNSS 012-2021
第 8 页把**两张表 + 脚注**框成了一个（bbox 跨 y=136~696，13 行 3 列），
结果是"漏了第二张表"和"错列"。

默认检测不能改 —— 它已经保留了原始格和风险标记，是复核依据。
这里新增一条**独立的、由显式区域配置驱动**的候选路径。

两条路径并存，谁也没覆盖谁。

本轮修正（来自复核，2026-10-28）
--------------------------------
1. **区域必须落在页面内** —— 之前 `bbox=[-100,-100,700,900]` 仍能提取成功，
   会把别的表/页外内容重新纳入。现在在提取入口统一校验。
2. **按行线段覆盖建网格** —— 之前用整个区域的竖线笛卡尔划分所有行，
   表2 的共享值和跨列表头被硬切开。现在每一行只认**纵向覆盖该行**的竖线，
   没被竖线分开的相邻格就是一个合并格。
3. **配置校验加强** —— 拒绝 NaN/Inf/布尔值、校验 SHA 是十六进制、
   策略必须枚举、页尺寸不符直接拒绝。直接传 dict 也走同一套校验。
4. **未知 region id 立即失败** —— 之前 `['table3','does-not-exist']` 静默返回 table3。
   现在先校验全部 id 存在，再开始提取（不部分提取）。
5. **遍历整个网格** —— 之前只输出"有字符的格"，完全空的行不会出现。
   现在按 row×col 全遍历，空格是 `empty`，`numeric_value` 仍是 None。
6. **水印与脚注不混入数据格** —— 落在网格外的单独列在 `text_outside_grid`。

安全边界
--------
- 原件 hash / 页尺寸不符 → 立即拒绝
- 区域越出页面 → 拒绝
- 输出 `review_status: pending`、`eligible_for_numeric_use: False`
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

REGION_SCHEMA = 'pdf-table-regions-v1'

# 允许的策略。**枚举而不是任意字符串** —— 未实现的策略不能"看起来被接受了"。
ALLOWED_STRATEGIES = {
    'explicit_grid_candidate',
}

RULE_TOL = 1.5
MIN_RULE_SPAN = 8.0
BOUNDARY_EPS = 1.5
SUPERSCRIPT_RATIO = 0.75
# 字号超过格内中位数的这个倍数 → 水印候选。
# 实测 p8 水印 `T` 是 120pt，正文 8.25pt（14.5 倍）。
WATERMARK_SIZE_RATIO = 3.0
# 竖线要"纵向覆盖"整行才算该行的列边界
ROW_COVER_TOL = 1.5
# 页面 bbox 容差
PAGE_BOUND_TOL = 2.0


class ConfigInvalid(ValueError):
    """配置文件本身不合法。"""


class SourceMismatch(ValueError):
    """原件 SHA256 / 页尺寸与配置不符 —— 拒绝套用区域坐标。"""


class PageOutOfRange(ValueError):
    """配置的页码超出原件页数。"""


class RegionOutOfPage(ValueError):
    """区域 bbox 超出页面边界。"""


class UnsupportedRotation(ValueError):
    """页面有旋转 —— 坐标系语义未验证，拒绝而不是猜。"""


class UnknownRegion(ValueError):
    """请求了配置里不存在的 region id。"""


# ---------------------------------------------------------------- 配置校验

def _is_number(v: Any) -> bool:
    """严格数值：排除 bool（True 是 int 的子类）和 NaN/Inf。"""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    return math.isfinite(float(v))


def validate_region_config(raw: Dict[str, Any]) -> Dict[str, Any]:
    """校验配置字典。**load 和直接传 dict 都走这里**，不放过旁路。"""
    if not isinstance(raw, dict):
        raise ConfigInvalid('配置必须是 JSON 对象')

    if raw.get('schema_version') != REGION_SCHEMA:
        raise ConfigInvalid(f"schema_version 应为 {REGION_SCHEMA}，实际 {raw.get('schema_version')!r}")

    sha = raw.get('source_sha256')
    if not isinstance(sha, str):
        raise ConfigInvalid('source_sha256 必须是字符串')
    if len(sha) != 64:
        raise ConfigInvalid(f'source_sha256 必须 64 位，实际 {len(sha)} 位')
    try:
        int(sha, 16)
    except ValueError:
        raise ConfigInvalid('source_sha256 必须是十六进制字符串') from None

    page = raw.get('pdf_page')
    # bool 是 int 子类，`pdf_page=True` 会被当成 1 —— 必须显式拒绝
    if isinstance(page, bool) or not isinstance(page, int):
        raise ConfigInvalid('pdf_page 必须是整数（不能是布尔值）')
    if page < 1:
        raise ConfigInvalid('pdf_page 必须 >= 1')

    regions = raw.get('regions')
    if not isinstance(regions, list) or not regions:
        raise ConfigInvalid('regions 不能为空')

    seen: Set[str] = set()
    for r in regions:
        if not isinstance(r, dict):
            raise ConfigInvalid('region 必须是对象')
        rid = r.get('id')
        if not isinstance(rid, str) or not rid:
            raise ConfigInvalid('每个 region 必须有非空字符串 id')
        if rid in seen:
            raise ConfigInvalid(f'region id 重复: {rid}')
        seen.add(rid)

        bbox = r.get('bbox')
        if not isinstance(bbox, list) or len(bbox) != 4:
            raise ConfigInvalid(f'region {rid} 的 bbox 必须是 4 个数字')
        if not all(_is_number(v) for v in bbox):
            raise ConfigInvalid(f'region {rid} 的 bbox 含非有限数值或布尔值: {bbox}')
        if bbox[2] <= bbox[0] or bbox[3] <= bbox[1]:
            raise ConfigInvalid(f'region {rid} 的 bbox 宽高必须为正')

        strategy = r.get('strategy')
        if strategy not in ALLOWED_STRATEGIES:
            raise ConfigInvalid(
                f'region {rid} 的 strategy 不在允许范围: {strategy!r}；'
                f'允许 {sorted(ALLOWED_STRATEGIES)}')

        # expected_columns 的含义：**最大结构列数**（合并行算 1 列，取最大那行）。
        # 不是"每行都必须这么多列" —— 有合并行时各行列数本来就不一样。
        expected = r.get('expected_columns')
        if expected is not None:
            if isinstance(expected, bool) or not isinstance(expected, int):
                raise ConfigInvalid(f'region {rid} 的 expected_columns 必须是整数或省略')
            if expected < 1:
                raise ConfigInvalid(f'region {rid} 的 expected_columns 必须 >= 1，实际 {expected}')

    size = raw.get('page_size')
    if size is not None:
        if not (isinstance(size, list) and len(size) == 2 and all(_is_number(v) for v in size)):
            raise ConfigInvalid('page_size 必须是 2 个有限数值')

    return raw


def load_region_config(path: str | Path) -> Dict[str, Any]:
    """读取并校验区域配置。"""
    raw = json.loads(Path(path).read_text(encoding='utf-8'))
    return validate_region_config(raw)


# ---------------------------------------------------------------- 源校验

def verify_source(config: Dict[str, Any], pdf_path: str | Path, *,
                  pdf_bytes: Optional[bytes] = None) -> Dict[str, Any]:
    """校验原件与配置是否匹配。不匹配就抛异常，**绝不"尽力而为"**。

    @param pdf_bytes 已读入的字节。给了就用它，不再读文件 ——
           这样"校验"和"提取"用的是同一份不可变快照，
           不会出现"校验时是 A 版、提取时已经是 B 版"的窗口。
    """
    config = validate_region_config(config)

    path = Path(pdf_path)
    if pdf_bytes is None:
        if not path.exists():
            raise FileNotFoundError(f'原件不存在: {path}')
        pdf_bytes = path.read_bytes()
    # 给了 pdf_bytes 就**完全不碰路径** —— 调用方已经拿到快照，
    # 再检查路径存在只会让"路径已删但 bytes 还在"的正常场景报错。

    actual = hashlib.sha256(pdf_bytes).hexdigest()
    if actual != config['source_sha256']:
        raise SourceMismatch(
            f'原件 SHA256 与区域配置不符，拒绝套用坐标。\n'
            f'  配置期望: {config["source_sha256"]}\n'
            f'  实际文件: {actual}'
        )

    import pymupdf
    with pymupdf.open(stream=pdf_bytes, filetype='pdf') as doc:
        page_count = doc.page_count
        # 先检查页码再取页 —— 否则越界抛 IndexError，调用方拿到的是实现细节
        if config['pdf_page'] > page_count:
            raise PageOutOfRange(f"配置页码 {config['pdf_page']} 超出原件页数 {page_count}")
        page = doc[config['pdf_page'] - 1]
        rotation = page.rotation

        # **坐标系必须用未旋转的页边界。**
        #
        # `page.rect` 是**旋转后**的矩形（600×800 的页设 rotation=90 后变成 800×600），
        # 而 `get_text('rawdict')` 和 `get_drawings()` 返回的是**未旋转页坐标**。
        # 用 page.rect 做边界检查，等于拿两套坐标比 —— 旋转页会错误接受越界区域，
        # 也可能错误拒绝有效区域。
        #
        # `mediabox` 是未旋转的物理页尺寸，和文字/线条坐标同一套。
        size = [round(page.mediabox.width, 2), round(page.mediabox.height, 2)]

        # 非零旋转直接拒绝：坐标系语义没验证过，猜比报错危险。
        # 要支持得先把 bbox 按 derotation_matrix 变换再提取，那需要单独验证。
        if rotation:
            raise UnsupportedRotation(
                f'页面旋转 {rotation}°，坐标系语义未验证，拒绝提取。\n'
                f'  page.rect（旋转后）= {page.rect}\n'
                f'  mediabox（未旋转）= {page.mediabox}\n'
                f'  文字/线条坐标用的是未旋转坐标系，直接用 page.rect 做边界检查会错。'
            )

    expected_size = config.get('page_size')
    size_ok = None
    if expected_size:
        size_ok = all(abs(a - b) < 1.0 for a, b in zip(size, expected_size))
        # 页尺寸不符说明坐标系可能不同 —— 不能只是"记一笔 False"继续跑
        if not size_ok:
            raise SourceMismatch(
                f'页面尺寸与配置不符，拒绝套用坐标。配置 {expected_size}，实际 {size}')

    # **区域必须落在页面内**。不校验的话，`[-100,-100,700,900]` 会把页外/别的表
    # 重新纳入，而且仍然返回"网格建立成功" —— 看起来正常，实际越界。
    for r in config['regions']:
        x0, y0, x1, y1 = r['bbox']
        if (x0 < -PAGE_BOUND_TOL or y0 < -PAGE_BOUND_TOL
                or x1 > size[0] + PAGE_BOUND_TOL or y1 > size[1] + PAGE_BOUND_TOL):
            raise RegionOutOfPage(
                f"region {r['id']} 的 bbox {r['bbox']} 超出页面范围 {size}")

    return {
        'source_sha256': actual,
        'sha256_matches': True,
        'page_count': page_count,
        'pdf_page': config['pdf_page'],
        'page_size': size,
        'coordinate_basis': 'unrotated_mediabox_points',
        'page_size_matches': size_ok,
        'page_rotation': rotation,
        'rotation_supported': rotation == 0,
        'regions_within_page': True,
    }


# ---------------------------------------------------------------- 几何

def _is_grid_hline(rule: Dict[str, Any], v_rules: List[Dict[str, Any]],
                   tol: float = 2.0) -> bool:
    """横线是不是**网格边界**：两个端点都要落在某条竖线上。

    为什么必须查端点，不能只看长度：
    实测《家庭减盐行为指南》p8 的表格，每个数据格右侧有一条**填空下划线**
    （x 294.3~356.7，长 62pt）。它不是表格边框，是"在这里填数字"的横线。
    但它长度够（> MIN_RULE_SPAN 8pt），旧逻辑把它当成行边界，
    于是 4 行的表被切成 7 行 —— 多出来的 3 行是空的，
    还把格子里的水印字 `S` 单独判成了 `footnote_marker`。

    端点判据能干净地分开两者：
    - 真正的行边界：`271.34` 端点 63.1 / 524.2，正好是两条竖线的 x
    - 填空下划线：`253.29` 端点 294.3 / 356.7，附近没有任何竖线
    """
    x0, x1 = rule['x_span']
    y = rule['y']
    hits = 0
    for side in (x0, x1):
        for v in v_rules:
            if abs(v['x'] - side) <= tol and v['y_span'][0] - tol <= y <= v['y_span'][1] + tol:
                hits += 1
                break
    return hits == 2


def _rules_in_bbox(page, bbox: Tuple[float, float, float, float]
                   ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """取 bbox 内的横线/竖线，**保留每条的跨度**。

    竖线的 `y_span` 用来判断它纵向覆盖了哪些行 —— 这是按行建网格的前提。
    """
    x0, y0, x1, y1 = bbox
    h_rules: List[Dict[str, Any]] = []
    v_rules: List[Dict[str, Any]] = []

    for d in page.get_drawings():
        for it in d['items']:
            if it[0] != 'l':
                continue
            a, b = it[1], it[2]
            if not (x0 - 2 <= min(a.x, b.x) and max(a.x, b.x) <= x1 + 2
                    and y0 - 2 <= min(a.y, b.y) and max(a.y, b.y) <= y1 + 2):
                continue
            if abs(a.y - b.y) < RULE_TOL and abs(a.x - b.x) >= MIN_RULE_SPAN:
                h_rules.append({
                    'y': round((a.y + b.y) / 2, 2),
                    'x_span': [round(min(a.x, b.x), 2), round(max(a.x, b.x), 2)],
                })
            elif abs(a.x - b.x) < RULE_TOL and abs(a.y - b.y) >= MIN_RULE_SPAN:
                v_rules.append({
                    'x': round((a.x + b.x) / 2, 2),
                    'y_span': [round(min(a.y, b.y), 2), round(max(a.y, b.y), 2)],
                })

    h_rules.sort(key=lambda r: r['y'])
    v_rules.sort(key=lambda r: r['x'])
    return h_rules, v_rules


def _row_column_bounds(row_top: float, row_bottom: float,
                       v_rules: List[Dict[str, Any]],
                       left: float, right: float) -> List[float]:
    """某一行实际存在的列边界。

    **这是本轮最关键的一处修正。**

    之前用整个区域的竖线坐标笛卡尔划分所有行 —— 表2 的"配餐目标"跨列表头、
    男女共享的 `20~30` 会被列边界硬切成两格，看起来像"错列"。

    正确做法：一条竖线只有**纵向覆盖这一行**时才作为该行的列边界。
    合并单元格内部没有竖线，那一行自然只有一条边界 —— 整行一个格。

    @return 升序的列边界 x 列表（至少包含区域左右边界）
    """
    raw = [round(left, 2), round(right, 2)]
    for v in v_rules:
        y0, y1 = v['y_span']
        if y0 <= row_top + ROW_COVER_TOL and y1 >= row_bottom - ROW_COVER_TOL:
            raw.append(v['x'])

    # **坐标去重**：bbox 边界和表格边框线常常只差 0.03-0.5pt
    # （实测 region bbox 是 63.07，实际竖线是 63.1）。
    # 不去重的话，一条边框会被当成两条边界，凭空多出一列。
    raw.sort()
    merged: List[float] = []
    for x in raw:
        if merged and x - merged[-1] < 2.0:
            continue
        merged.append(x)
    return merged


def _chars_in_bbox(page, bbox: Tuple[float, float, float, float]) -> List[Dict[str, Any]]:
    """取 bbox 内的**字符级**数据，保留原坐标与来源。"""
    x0, y0, x1, y1 = bbox
    out: List[Dict[str, Any]] = []
    raw = page.get_text('rawdict', sort=False)

    for block in raw.get('blocks', []):
        if block.get('type') != 0:
            continue
        for line in block.get('lines', []):
            direction = line.get('dir')
            for span in line.get('spans', []):
                for ch in span.get('chars', []):
                    cx0, cy0, cx1, cy1 = ch['bbox']
                    cx, cy = (cx0 + cx1) / 2, (cy0 + cy1) / 2
                    if not (x0 - 1 <= cx <= x1 + 1 and y0 - 1 <= cy <= y1 + 1):
                        continue
                    out.append({
                        'char': ch['c'],
                        'bbox': [round(cx0, 2), round(cy0, 2), round(cx1, 2), round(cy1, 2)],
                        'origin': [round(v, 2) for v in ch.get('origin', (cx0, cy0))],
                        'size': round(span.get('size', 0), 2),
                        'font': span.get('font'),
                        'line_dir': list(direction) if direction else None,
                        'block_no': block.get('number'),
                    })
    return out


# ---------------------------------------------------------------- 落格

def _v_overlap_ratio(a: List[float], b: List[float]) -> float:
    """两个 bbox 的纵向重叠占较矮者的比例。"""
    top = max(a[1], b[1])
    bot = min(a[3], b[3])
    overlap = bot - top
    if overlap <= 0:
        return 0.0
    shorter = min(a[3] - a[1], b[3] - b[1])
    if shorter <= 0:
        return 0.0
    return overlap / shorter


def _reading_order(chars: List[Dict[str, Any]], y_tol: float = 2.0,
                   overlap_ratio: float = 0.5) -> List[Dict[str, Any]]:
    """按阅读顺序排字符：先聚"视觉行"，行内按 x。

    两个判据取"或"，因为单靠任一个都会出错：

    1. **基线接近**（`origin[1]` 差 ≤ y_tol）
       用基线而不是 bbox 顶部：`/g` 的 bbox 比中文高一截，
       按 bbox 顶部排会把 `谷薯类/g` 拆成 `/g谷薯类`。

    2. **bbox 纵向重叠 ≥ 50%**
       实测 p8 `维生素A/μgRE`：`μ` 的基线比正文低 2.5pt（> y_tol 2.0），
       单靠基线判据会被当成第二行、甩到整串末尾，输出 `维生素A/gREμ`。
       但它和正文行的纵向重叠是 85%，明显是同一行。

    两个都不满足才算新行。
    """
    if not chars:
        return []

    def baseline(c: Dict[str, Any]) -> float:
        o = c.get('origin')
        return o[1] if o and len(o) > 1 else c['bbox'][3]

    # 水印字（120pt）的 bbox 高 120pt，纵向覆盖整格，
    # 用"重叠"判据一定会把它并进正文行（`食物T种类`）。
    # 它们本来就不属于正文，单独排在最后，和 presented_text 的既有行为一致。
    sizes = sorted(c['size'] for c in chars if c.get('size'))
    body = sizes[len(sizes) // 2] if sizes else None
    main: List[Dict[str, Any]] = []
    outliers: List[Dict[str, Any]] = []
    for c in chars:
        if body and c.get('size') and c['size'] > body * WATERMARK_SIZE_RATIO:
            outliers.append(c)
        else:
            main.append(c)

    ordered = sorted(main, key=lambda c: (baseline(c), c['bbox'][0]))
    rows: List[List[Dict[str, Any]]] = []
    for ch in ordered:
        if rows:
            head = rows[-1][0]
            same_baseline = abs(baseline(ch) - baseline(head)) <= y_tol
            same_band = _v_overlap_ratio(ch['bbox'], head['bbox']) >= overlap_ratio
            if same_baseline or same_band:
                rows[-1].append(ch)
                continue
        rows.append([ch])
    out: List[Dict[str, Any]] = []
    for ri, row in enumerate(rows):
        if ri:
            # **行间插一个合成换行 token。**
            #
            # 不插的话多行单元格会黏在一起：实测三线表 表5.2 右格
            # `85≤男性腰围＜90` + `80≤女性腰围＜85` 拼成 `…＜9080≤…`，
            # `90` 和 `80` 连成一个不存在的数 `9080`。这不是排版问题，是数据损坏。
            #
            # 为什么做成 token 而不是事后 join('\n')：
            # `_split_footnote_entries` 靠"遍历 token 累加 len(char)"算字符偏移，
            # 事后插换行会让偏移错位。做成 len==1 的 token，偏移天然对得上。
            # size=0 让它被字号判据（水印 / 上标）自动跳过。
            prev = rows[ri - 1]
            x = max((c['bbox'][2] for c in prev), default=0.0)
            y = prev[0]['origin'][1]
            out.extend(sorted(prev, key=lambda c: c['bbox'][0]))
            out.append({
                'char': '\n', 'size': 0.0,
                'bbox': [x, y, x, y], 'origin': [x, y],
                'line_dir': [1.0, 0.0], 'synthetic': True,
            })
    if rows:
        out.extend(sorted(rows[-1], key=lambda c: c['bbox'][0]))
    # 水印字排在最后（不属于正文，不参与换行分隔）
    out.extend(sorted(outliers, key=lambda c: c['bbox'][0]))
    return out


def _cell_candidate(row: int, col: int, chars: List[Dict[str, Any]],
                    cell_bbox: List[float], v_bounds: List[float]) -> Dict[str, Any]:
    """整理一格的候选。**不补空格、不填数字。**"""
    chars_sorted = _reading_order(chars)
    text = ''.join(c['char'] for c in chars_sorted)

    flags: List[str] = []

    sizes = [c['size'] for c in chars_sorted if c['size']]
    watermark_chars: List[Dict[str, Any]] = []
    if sizes:
        sizes_sorted = sorted(sizes)
        median = sizes_sorted[len(sizes_sorted) // 2]
        if median and any(s < median * SUPERSCRIPT_RATIO for s in sizes):
            flags.append('superscript_candidate')
        # **水印检测**：实测 p8 的水印字是 120pt，正文 8.25pt。
        # 它被当成单元格内容（`食物种类T`），图上却是淡色水印，肉眼几乎看不见。
        # 不剔除（可能是真内容），但单独列出来并标记。
        if median:
            for c in chars_sorted:
                if c['size'] and c['size'] > median * WATERMARK_SIZE_RATIO:
                    watermark_chars.append({
                        'char': c['char'], 'size': c['size'], 'bbox': c['bbox'],
                    })
            if watermark_chars:
                flags.append('watermark_candidate')

    if any(c['line_dir'] and (abs(c['line_dir'][0] - 1) > 0.01 or abs(c['line_dir'][1]) > 0.01)
           for c in chars_sorted):
        flags.append('rotated_text_candidate')

    for c in chars_sorted:
        for vx in v_bounds:
            if c['bbox'][0] < vx - BOUNDARY_EPS and c['bbox'][2] > vx + BOUNDARY_EPS:
                flags.append('cross_cell_character')
                break

    if not text:
        flags.append('empty_cell_not_zero')

    return {
        'row': row,
        'column': col,
        'bbox': [round(v, 2) for v in cell_bbox],
        'tokens': [{
            'char': c['char'], 'bbox': c['bbox'], 'origin': c['origin'],
            'size': c['size'], 'line_dir': c['line_dir'],
        } for c in chars_sorted],
        'presented_text': text,
        # 排除水印后的文本。**只在有 watermark_candidate 时才和 presented_text 不同**；
        # 保留两个字段是为了让复核者能对比，而不是直接替人决定哪个对。
        'text_excluding_watermark': ''.join(
            c['char'] for c in chars_sorted
            if not (c['size'] and sizes and c['size'] > sorted(sizes)[len(sizes) // 2] * WATERMARK_SIZE_RATIO)
        ) if watermark_chars else text,
        'watermark_chars': watermark_chars,
        'numeric_value': None,
        'state': 'extracted' if text else 'empty',
        'quality_flags': sorted(set(flags)),
        'eligible_for_numeric_use': False,
    }


def _hline_covers(h_rules: List[Dict[str, Any]], y: float,
                  x0: float, x1: float) -> bool:
    """这条横线是否完整覆盖 [x0, x1]。

    用来判断两行之间有没有"墙"。横线如果只画了半截，
    那半截下方的格子就是跨行合并的。
    """
    for h in h_rules:
        if abs(h['y'] - y) > 0.6:
            continue
        if h['x_span'][0] <= x0 + 2 and h['x_span'][1] >= x1 - 2:
            return True
    return False


def _vertical_merge_candidates(cells: List[Dict[str, Any]],
                               h_ys: List[float],
                               h_rules: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """找跨行合并候选：空格 + 相邻行同列有文字 + 中间没有完整横线。

    实测表2 的"能量及营养素"跨 r0+r1 两行：r0c0 是空的，r1c0 有文字，
    而 r0/r1 之间的横线只从 x=216 开始画 —— 左边那半截没有线，
    说明左上角是一个跨两行的合并格。

    **只给证据，不做合并** —— rowspan 的确切范围要人看原图确认。
    """
    out: List[Dict[str, Any]] = []
    by_key = {(c['row'], c['column']): c for c in cells}

    def _same_span(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
        """两格的左右边界是否一致。

        **只按列序号匹配会误配。** 合并格会导致不同行的列边界不同，
        同一个列序号在两行里可能覆盖完全不同的横向范围 ——
        那样"上下相邻"就是假的，据此建议合并会造出不存在的 rowspan。
        """
        return (abs(a['bbox'][0] - b['bbox'][0]) < 2.0
                and abs(a['bbox'][2] - b['bbox'][2]) < 2.0)

    for cell in cells:
        if cell['state'] != 'empty':
            continue
        r, c = cell['row'], cell['column']
        x0, _, x1, _ = cell['bbox']

        # 往下看
        below = by_key.get((r + 1, c))
        if below and below['state'] == 'extracted' and r + 1 < len(h_ys) \
                and _same_span(cell, below):
            if not _hline_covers(h_rules, h_ys[r + 1], x0, x1):
                out.append({
                    'empty_cell': [r, c],
                    'text_cell': [r + 1, c],
                    'direction': 'down',
                    'evidence': 'no_full_hline_between',
                    'suggested_rowspan': 2,
                })
                continue

        # 往上看
        above = by_key.get((r - 1, c))
        if above and above['state'] == 'extracted' and r < len(h_ys) \
                and _same_span(cell, above):
            if not _hline_covers(h_rules, h_ys[r], x0, x1):
                out.append({
                    'empty_cell': [r, c],
                    'text_cell': [r - 1, c],
                    'direction': 'up',
                    'evidence': 'no_full_hline_between',
                    'suggested_rowspan': 2,
                })
    return out


RE_DIGIT = re.compile(r'\d')

# 「这一格里有数值」的判据。用于区分表头行和数据行。
#
# 为什么不能只看"有没有数字"：
#   `1人1日配餐目标` 有数字，但它是表头标签
#   `9450(2250)`    没有单位，但它是数值
#   `250~400`       是范围
#   `鸡蛋饼（面粉60g…）` 有单位数值
#
# 所以分三档：
#   1. 数字 + 已知单位 → 是数值
#   2. 数字范围 `250~400` → 是数值
#   3. 裸数字，且**后面不紧跟汉字**（`1人` 里的 1 不算，`9450(` 里的算）
RE_UNIT_VALUE = re.compile(
    r'\d+(?:\.\d+)?\s*(?:g|mg|kg|kcal|kJ|mL|ml|%|克|毫克|毫升|千卡|千焦)')
RE_RANGE_VALUE = re.compile(
    r'\d+(?:\.\d+)?\s*[~～\-—]\s*\d+(?:\.\d+)?')
RE_BARE_NUMBER = re.compile(r'\d+(?:\.\d+)?(?![0-9\u4e00-\u9fff])')

# 表头最多几行。防呆：纯文字表（全表没有数值）不能把整张表都判成表头。
MAX_HEADER_ROWS = 3


# 单位表达式里的分母，不是数值。
#
# `嘌呤含量及分级/(mg/100g)` 里的 `100` 是单位的一部分，不是"这一格有数值"。
# 不剥离的话，带单位的表头会被判成数据行 —— 实测《预包装食品嘌呤含量分级和标示》
# p6 因此整张表没识别出表头，表头行变成了数据片段。
RE_UNIT_EXPR = re.compile(
    r'[A-Za-z%]+\s*/\s*\d+\s*[A-Za-z%]*'      # mg/100g、kcal/100mL
    r'|\d+\s*[A-Za-z%]+\s*/\s*[A-Za-z%]+')     # 100g/份


# 单个字母本身就是单位的，不能当脚注标记。
#
# 实测《食物蛋白质质量评价技术规范》p10~p13 的**单位行**：
#     `名称 | g | g/100g | mg/g蛋白质 | % | g | g | mg`
# 其中三个 `g` 是单位，但 `re.fullmatch('[a-zA-Z]')` 把它们全判成
# `footnote_marker`。后果有两层：
#   ① 单位行不再"整行都是 header"，审计把它当数据行；
#   ② 它又不产生片段（role 不是 data）→ 记成"来源缺失"，假警报。
# 只认真正会当脚注标记的字母（a/b/c/d…）不够可靠，改成**排除单位符号**。
# `a`/`b` 不在集合里，p8 表2 的字母脚注不受影响。
_UNIT_SYMBOLS = frozenset({'g', 'L', 'l', 'm', 's', 'h', 't', 'M', 'K'})


def _is_unit_symbol(text: str) -> bool:
    return text in _UNIT_SYMBOLS


def _strip_unit_expressions(text: str) -> str:
    return RE_UNIT_EXPR.sub('', text)


def _has_numeric_value(text: str) -> bool:
    if not text:
        return False
    t = _strip_unit_expressions(text)
    return bool(RE_UNIT_VALUE.search(t)
                or RE_RANGE_VALUE.search(t)
                or RE_BARE_NUMBER.search(t))


def _detect_header_rows(rows: Dict[int, List[Dict[str, Any]]]) -> set:
    """从第 0 行起，连续的"没有数值"的行算表头。

    为什么不能固定"第 0 行是表头"：
    实测《儿童青少年肥胖食养指南》p26 的食谱表**根本没有表头**，
    r0 是 `早餐 | 鸡蛋饼（面粉60g…）`。旧规则把它判成 header，
    下游按 header/data 拆分时整行早餐就丢了 —— 这是数据丢失，不是分类瑕疵。

    为什么不能只看"有没有数字"：
    `1人1日配餐目标` 有数字但是表头标签。所以用 `_has_numeric_value`
    的三档判据，`1人` 里的 1 不算数值。

    为什么"全表都没有数值"时不设表头：
    实测《家庭减盐行为指南》p8 是**空白填报表** ——
    `使用量 | 克`、`人次数 | 人次`，数值是给人手填的，PDF 里当然没有。
    这时没有证据能区分表头和数据。选"不设表头"：
      把表头当数据 → 多一行噪声，复核时一眼能看出
      把数据当表头 → 整行不进片段，静默丢数据

    **防呆上限只在"确实找到数据行"之后才生效**：
    先扫完全表定位第一个有数值的行，再截取它前面的行。
    否则 MAX_HEADER_ROWS 会在找到数据行之前就 break，
    把"全表无数值"误判成"前 3 行是表头"（实测 A.2 就这样被判错）。
    """
    if not rows:
        return set()
    ordered = sorted(rows)

    first_valued: Optional[int] = None
    for r in ordered:
        if any(_has_numeric_value(c.get('presented_text') or '') for c in rows[r]):
            first_valued = r
            break
    if first_valued is None:
        return set()

    header = {r for r in ordered if r < first_valued}
    if len(header) > MAX_HEADER_ROWS:
        header = set(sorted(header)[:MAX_HEADER_ROWS])
    return header


# 脚注的几种真实形态（实测 p8）：
#   '  注1:为轻度身体活动水平...'      ← 前导空格 + 注1
#   'a   能量供给量应达到...'          ← 字母 + 多个空格 + 正文
#   '注:参考《中国居民膳食指南》。'      ← 无编号
#   'a'                                ← 单字母标记
#
# 注意和数据行区分：`a能量/kJ(kcal)` 的 a 后面**紧跟中文**（无空格），是数据；
# `a   能量供给量...` 的 a 后面有 2+ 空格，是脚注标记 + 正文。
RE_FOOTNOTE_TEXT = re.compile(r'^\s*注\s*\d*\s*[:：]')
RE_FOOTNOTE_MARKER_TEXT = re.compile(r'^\s*[a-zA-Z]\s{2,}\S')
# 独立的单字母标记（前后都不是字母）。
# 不能用 `[a-z]\s{2,}`：实测 `a 能量... b 蛋白质...` 里 b 后面只有 1 个空格，
# 那个模式只能找到 1 个，等于没检出"一行多脚注"。
RE_MULTI_FOOTNOTE = re.compile(r'(?<![A-Za-z])[a-zA-Z](?![A-Za-z])')
RE_NOTE_NUMBER = re.compile(r'注\s*\d')


def _count_footnote_markers(raw: str) -> int:
    """数一行里有几个脚注标记。

    两类都算：`注1` / `注2` 这种编号，和独立的单字母 `a` / `b`。
    实测 p8 两种都存在 —— 表2 的 r14 是 `注1...注2...`，
    r15 是 `a 能量... b 蛋白质...`。
    """
    return len(RE_NOTE_NUMBER.findall(raw)) + len(RE_MULTI_FOOTNOTE.findall(raw))


def _assign_semantic_roles(cells: List[Dict[str, Any]]) -> None:
    """按**行**标语义角色，不按格子单独判。

    为什么必须按行：表头行数是变的，也可能是 0。
    - 表3 只有 1 行表头（食物种类 | 1人1日配餐目标），r1 就是数据
    - 表2 有 2 行表头（配餐目标 / 能量及营养素 | 男性 | 女性）
    - 食谱表可能**没有表头**（早餐 | 鸡蛋饼…）

    固定"前两行是表头"会把表3 的 `谷薯类/g | 250~400` 标成表头 ——
    下游按 header/data 拆分时就会丢掉两条数据。
    固定"第 0 行是表头"会把食谱表的早餐行判成表头 —— 同样丢数据。

    **判据**：从第 0 行起，连续的"没有数值"的行算表头，遇到第一个有数值的行就停。
    这是启发式，输出带 `role_source`，复核者知道是规则推的。

    **顺序很重要**：先定脚注格，再判表头。
    脚注格里的 `×3`、`（60～80g）` 也算数值，如果让它们参与表头判定，
    会把"整表无数值"这条兜底逻辑挡掉 —— 实测《家庭减盐行为指南》p8
    的空白填报表就因此全部行被判成表头。
    """
    if not cells:
        return

    # 1) 先定脚注格，且它们不参与表头判定
    pending: List[Dict[str, Any]] = []
    for c in cells:
        raw = c.get('presented_text') or ''
        text = raw.strip()
        if RE_FOOTNOTE_TEXT.match(raw):
            c['role'] = 'footnote'
            c['role_source'] = 'heuristic_注N_prefix'
            # 一行里塞了多个脚注（实测 `a 能量... b 蛋白质...`）——
            # 只标出来，不拆。拆分要人先确认边界。
            if _count_footnote_markers(raw) > 1:
                c['quality_flags'] = sorted(set(c.get('quality_flags') or []) |
                                            {'multiple_footnotes_in_one_cell'})
        elif re.fullmatch(r'[a-zA-Z]', text) and not _is_unit_symbol(text):
            c['role'] = 'footnote_marker'
            c['role_source'] = 'heuristic_single_letter'
        elif _is_footnote_prose(c):
            c['role'] = 'footnote'
            c['role_source'] = 'heuristic_leading_superscript_marker'
            if _count_footnote_markers(raw) > 1:
                c['quality_flags'] = sorted(set(c.get('quality_flags') or []) |
                                            {'multiple_footnotes_in_one_cell'})
        elif RE_FOOTNOTE_MARKER_TEXT.match(raw):
            c['role'] = 'footnote'
            c['role_source'] = 'heuristic_letter_spaces_text'
            if _count_footnote_markers(raw) > 1:
                c['quality_flags'] = sorted(set(c.get('quality_flags') or []) |
                                            {'multiple_footnotes_in_one_cell'})
        else:
            pending.append(c)

    # 2) 只用剩下的格判表头
    rows: Dict[int, List[Dict[str, Any]]] = {}
    for c in pending:
        rows.setdefault(c['row'], []).append(c)
    header_rows = _detect_header_rows(rows)

    for c in pending:
        if c['row'] in header_rows:
            c['role'] = 'header'
            c['role_source'] = 'heuristic_row_no_numeric_value'
        else:
            c['role'] = 'data'
            c['role_source'] = 'heuristic_default'


# ---------------------------------------------------------------- 脚注绑定

RE_NUMBERED_NOTE = re.compile(r'注\s*(\d*)\s*[:：]')
RE_ASCII_ALNUM = re.compile(r'[A-Za-z0-9]')
RE_ASCII_LETTER = re.compile(r'[A-Za-z]')

# 判定"整格是一段脚注正文"的最短长度。
# 数据格标签都很短（`能量/kJ(kcal)` 12 字），脚注正文是一条完整句子。
FOOTNOTE_PROSE_MIN_CHARS = 20


# 排版脚注常用符号。它们**不是**小字号，靠字符类识别。
#
# 实测《儿童青少年肥胖食养指南》p26：`大枣*5g`、`黑芝麻*5g` 里的 `*` 是
# **12pt 正文字号**，和正文一样大 —— 靠字号永远筛不出来。
# 代价：公式里的乘号 `*` 会被误判成标记。所以输出带 `evidence`，
# 复核者能看到是"符号"还是"小字号"判出来的。
SYMBOL_MARKERS = '*†‡§¶'

# `注：1.…2.…` 这种「注 + 阿拉伯数字子项」格式。
#
# 实测 p8 是 `注1:…注2:…`（注和数字之间没冒号），
# 儿童青少年肥胖指南 p26 是 `注：1.…2.…`（冒号 + 数字加点）。两种都要认。
#
# 为什么要求前面是 `：` `。` `；` 或行首：
# 不加这个约束，`见3.2节` 里的 `3.` 会被当成子项。宁可漏检也不错切。
RE_NOTE_SUBITEM = re.compile(r'(?:^|[：:。；;\n])\s*[（(]?(\d{1,2})[.、](?!\d)', re.M)


def _body_size(cell: Dict[str, Any]) -> Optional[float]:
    """格内正文字号（token 字号中位数）。没有 token 返回 None。"""
    sizes = sorted(t['size'] for t in (cell.get('tokens') or []) if t.get('size'))
    if not sizes:
        return None
    return sizes[len(sizes) // 2]


def _is_superscript_token(tok: Dict[str, Any], body: Optional[float]) -> bool:
    if not body or not tok.get('size'):
        return False
    return tok['size'] < body * SUPERSCRIPT_RATIO


def _is_symbol_marker(ch: str) -> bool:
    return len(ch) == 1 and ch in SYMBOL_MARKERS


def _is_footnote_prose(cell: Dict[str, Any]) -> bool:
    """整格是脚注正文：**格首**是独立上标字母，且内容像句子。

    为什么不看"字母后面有几个空格"：
    空格数取决于阅读顺序怎么排（`a   能量...` vs `  a 能量...`），
    换个排序规则就判错了。上标位置是字号和坐标决定的，稳定。

    为什么要加"像句子"这道闸：
    `能量ᵃ/kJ(kcal)` 也有上标字母，但它是数据标签。
    判据用句末标点或长度 —— 脚注正文一定是一条完整句子。

    **这里刻意不认 `*` 符号**：`*` 在数据格里出现频率不低（乘号、强调），
    拿它当"格首标记"会把数据格误判成脚注。符号只在绑定阶段用。

    已知局限：标记写在**名称之前**的数据格（`ᵃ能量`）会被误判成脚注。
    实测没有这种写法，遇到再补。
    """
    raw = cell.get('presented_text') or ''
    first = len(raw) - len(raw.lstrip())
    has_leading_marker = any(offset == first for offset, _t, _c in _superscript_tokens(cell))
    if not has_leading_marker:
        return False
    body = raw.strip()
    return '。' in body or len(body) >= FOOTNOTE_PROSE_MIN_CHARS


def _marker_is_standalone(text: str, offset: int, ch: str) -> bool:
    """判断某个上标字符是不是"独立标记"，而不是词的一部分。

    实测 p8 的两种反例：
      `维生素B1/mg` —— `1` 是 4.66pt 上标，但它是 B1 的一部分，**不是脚注标记**。
                      判据：前一个字符是 ASCII 字母 → 属于单词。
      `a能量/kJ(kcal)` —— `a` 是 4.66pt 上标，前面没有字符 → 是标记。

    数字标记更保守：前后都不能是 ASCII 字母/数字。
    因为数字脚注标记和正文数字天生同形，宁可漏检也不错绑。
    """
    prev = text[offset - 1] if offset > 0 else ''
    nxt = text[offset + 1] if offset + 1 < len(text) else ''
    if ch.isdigit():
        return not (RE_ASCII_ALNUM.match(prev or ' ') or RE_ASCII_ALNUM.match(nxt or ' '))
    return not RE_ASCII_LETTER.match(prev or ' ')


def _vertical_position(cell: Dict[str, Any], tok: Dict[str, Any]) -> str:
    """小字号 token 相对正文的垂直位置：superscript / subscript / inline / unknown。

    为什么要测而不是假定：`维生素B₁/mg` 里的 `1` 是小字号，但它是**下标**；
    `能量ᵃ/kJ(kcal)` 里的 `a` 是**上标**。两者靠字号都筛得出来，
    但只有上标才是脚注标记的常见形态，复核者需要知道到底是哪种。
    所以 `is_superscript` 用实测结果，不用"小字号就是上标"的假定。
    """
    body = _body_size(cell)
    if not body:
        return 'unknown'
    centers = sorted((t['bbox'][1] + t['bbox'][3]) / 2
                     for t in (cell.get('tokens') or [])
                     if t.get('size') and t['size'] >= body)
    if not centers:
        return 'unknown'
    med = centers[len(centers) // 2]
    c = (tok['bbox'][1] + tok['bbox'][3]) / 2
    if c < med - 0.5:
        return 'superscript'
    if c > med + 0.5:
        return 'subscript'
    return 'inline'


def _marker_tokens(cell: Dict[str, Any], *, include_symbols: bool = True
                   ) -> List[Tuple[int, Dict[str, Any], str, str]]:
    """列出格内所有"独立标记"：[(字符偏移, token, 标记字符, 依据)]。

    两条判据，依据分开记，复核者能看出是哪种：

    1. `small_font` —— 字号 < 正文 0.75 倍且独立
       `能量ᵃ/kJ(kcal)` 的 a（4.66pt）、`维生素B1/mg` 的 1（下标，会被排除）
    2. `symbol` —— 字符是 `*` `†` `‡` `§` `¶`
       实测 `大枣*5g` 里的 `*` 是 12pt 正文字号，字号判据抓不到
    """
    text = cell.get('presented_text') or ''
    body = _body_size(cell)
    out: List[Tuple[int, Dict[str, Any], str, str]] = []
    offset = 0
    for tok in cell.get('tokens') or []:
        ch = tok.get('char') or ''
        if len(ch) == 1:
            if (ch.isascii() and ch.isalnum()
                    and _is_superscript_token(tok, body)
                    and _marker_is_standalone(text, offset, ch)):
                out.append((offset, tok, ch, 'small_font'))
            elif include_symbols and _is_symbol_marker(ch):
                prev = text[offset - 1] if offset > 0 else ''
                nxt = text[offset + 1] if offset + 1 < len(text) else ''
                # `**` 之类的连续符号不算独立标记
                if not (_is_symbol_marker(prev) or _is_symbol_marker(nxt)):
                    out.append((offset, tok, ch, 'symbol'))
        offset += len(ch)
    return out


def _superscript_tokens(cell: Dict[str, Any]) -> List[Tuple[int, Dict[str, Any], str]]:
    """只要小字号标记（不含 `*` 等符号）。供"格首标记"判定用。"""
    return [(o, t, c) for o, t, c, _k in _marker_tokens(cell, include_symbols=False)]


def cell_text_without_markers(cell: Dict[str, Any]) -> Tuple[str, List[str]]:
    """按 token 重建文本，跳过水印字和脚注标记字。

    **只给派生用途**（影子片段、渲染标注）。cell['presented_text'] 永远是原文，
    这个函数不修改它 —— 复核者要能随时回到原文核对。

    按 token 走而不是对 presented_text 做切片：水印字被剔除后字符偏移会错位，
    用偏移切片会把标记删到别的字上。
    """
    body = _body_size(cell)
    marker_offsets = {offset for offset, _t, _c, _k in _marker_tokens(cell)}
    kept: List[str] = []
    removed: List[str] = []
    offset = 0
    for tok in cell.get('tokens') or []:
        ch = tok.get('char') or ''
        is_wm = bool(body and tok.get('size') and tok['size'] > body * WATERMARK_SIZE_RATIO)
        if is_wm or offset in marker_offsets:
            removed.append(ch)
        else:
            kept.append(ch)
        offset += len(ch)
    return ''.join(kept).strip(), removed


def _char_watermark_mask(cell: Dict[str, Any]) -> List[bool]:
    """逐字符标出是不是水印（字号 > 正文中位数 * WATERMARK_SIZE_RATIO）。

    实测 p8 的脚注格尾部会混进水印字：`注2:参考...(DRIs)》。N`、`...120%。C`。
    这些 120pt 的字在图上几乎看不见，但会进 presented_text。
    """
    body = _body_size(cell)
    mask: List[bool] = []
    for tok in cell.get('tokens') or []:
        ch = tok.get('char') or ''
        is_wm = bool(body and tok.get('size') and tok['size'] > body * WATERMARK_SIZE_RATIO)
        mask.extend([is_wm] * len(ch))
    return mask


def _split_footnote_entries(cell: Dict[str, Any]) -> List[Dict[str, Any]]:
    """把脚注格切成单条脚注。**不改 presented_text。**

    实测两种完全不同的国标写法，都要认：

    1. p8《健康食堂建设管理规范》—— 注和数字之间没有冒号，标记是字母上标：
         `注1:为轻度身体活动...调整。注2:参考《中国居民膳食营养素参考摄入量(DRIs)》。`
         `a   能量供给量应达到目标值的90%~110%。b 蛋白质应达到目标值的80%~120%。`

    2. 《儿童青少年肥胖食养指南》p26 —— 冒号 + 阿拉伯数字子项，标记是 `*`：
         `注：1.本食谱可提供能量1600～1800kcal，…。2.*为食谱中用到的食药物质，…`

    第 2 种的两个坑：
    - `1.` `2.` 是**子项编号**，不是脚注标记本身；真正的标记在子项正文里（`*`）
    - 子项正文以 `*` 开头，说明"这个子项解释的是 `*` 标记"

    只做切分，不做归一化、不改原文 —— 原文留在 presented_text 里，
    切出来的 span 指向原文偏移，复核者能逐条对照。
    水印字单独剔出并记录，不静默丢弃。
    """
    text = cell.get('presented_text') or ''
    if not text.strip():
        return []

    marks: List[Tuple[int, int, str, str]] = []  # (start, end, marker, kind)

    for m in RE_NUMBERED_NOTE.finditer(text):
        num = m.group(1)
        marks.append((m.start(), m.end(), f'注{num}' if num else '注', 'numbered_note'))

    # `注：1.…2.…` 的子项。只有存在 `注` 标记时才扫 ——
    # 子项编号只在"注"下面才有意义，避免在普通正文里误切。
    if any(k == 'numbered_note' for _s, _e, _m, k in marks):
        for m in RE_NOTE_SUBITEM.finditer(text):
            start = m.start(1)
            marks.append((start, m.end(), m.group(1), 'numbered_subitem'))

    for offset, _tok, ch, evidence in _marker_tokens(cell):
        marks.append((offset, offset + 1, ch,
                      'letter_marker' if evidence == 'small_font' else 'symbol_marker'))

    if not marks:
        return []

    # 去重（同一 char 区间只留一条），再按位置排序
    deduped: List[Tuple[int, int, str, str]] = []
    seen: Set[Tuple[int, int]] = set()
    for m in marks:
        if (m[0], m[1]) in seen:
            continue
        seen.add((m[0], m[1]))
        deduped.append(m)
    marks = sorted(deduped)

    wm_mask = _char_watermark_mask(cell)

    out: List[Dict[str, Any]] = []
    for i, (start, end, marker, kind) in enumerate(marks):
        stop = marks[i + 1][0] if i + 1 < len(marks) else len(text)
        kept: List[str] = []
        dropped: List[str] = []
        for pos in range(end, stop):
            if pos < len(wm_mask) and wm_mask[pos]:
                dropped.append(text[pos])
            else:
                kept.append(text[pos])
        entry = {
            'marker': marker,
            'marker_kind': kind,
            'text': ''.join(kept).strip(),
            'char_span': [start, stop],
        }
        # `注：1.…2.*为食谱…` —— 子项 `2.` 的正文以 `*` 开头，
        # 说明这个子项真正解释的标记是 `*`，不是 `2`。
        # 只改 entry 的 marker，不动 char_span / 原文。
        if kind == 'numbered_subitem':
            m = re.match(r'^([*†‡§¶])\s*', entry['text'])
            if m:
                entry['subitem_number'] = marker
                entry['marker'] = m.group(1)
                entry['marker_kind'] = 'symbol_marker'
                entry['text'] = entry['text'][m.end():].strip()
        if dropped:
            # 明确记下来，而不是让 `N` / `C` 混在正文末尾
            entry['stripped_watermark_chars'] = dropped
        # `注：1.…` 里的 `注：` 只是引出子项的引导词，自己不带正文 —— 丢掉。
        # 不丢的话会多出一条 text 为空的假脚注。
        if entry['text']:
            out.append(entry)
    return out


def _bind_footnotes(cells: List[Dict[str, Any]]) -> Dict[str, Any]:
    """把脚注绑定到单元格或整表。**只给绑定关系，不改任何文本。**

    绑定分三级（都带 evidence，都是启发式）：

    | 级别 | 依据 | 置信度 |
    |------|------|--------|
    | `cell`  | 脚注标记字母 == 某数据格里的上标字母 | high |
    | `table` | 有脚注但表内找不到对应标记 → 按整表脚注 | low |
    | `unbound` | 连标记都切不出来 | low |

    实测 p8 的四种情况：
      table2 `a`/`b`  → 绑到 `r2c0`（能量）、`r3c0`（蛋白质）  ← cell
      table2 `注1`/`注2` → 表内无 1/2 上标 → 整表           ← table
      table3 `注:`     → 表内无标记 → 整表                   ← table
    """
    body_cells = [c for c in cells if c.get('role') in ('header', 'data')]
    inline: List[Dict[str, Any]] = []
    for c in body_cells:
        ref = f"r{c['row']}c{c['column']}"
        for offset, tok, ch, evidence in _marker_tokens(c):
            pos = _vertical_position(c, tok)
            inline.append({
                'marker': ch,
                'cell_ref': ref,
                'char_index': offset,
                'size': tok.get('size'),
                'position': pos,
                'is_superscript': pos == 'superscript',
                'evidence': evidence,
            })

    footnote_cells = [c for c in cells if c.get('role') in ('footnote', 'footnote_marker')]
    entries: List[Dict[str, Any]] = []
    for fc in footnote_cells:
        ref = f"r{fc['row']}c{fc['column']}"
        for e in _split_footnote_entries(fc):
            e['footnote_cell'] = ref
            entries.append(e)

    used: Set[int] = set()
    bindings: List[Dict[str, Any]] = []

    for e in entries:
        # `注1` → 找标记 `1`；`a` → 找标记 `a`。大小写不敏感。
        key = e['marker'].replace('注', '').strip().lower()
        matched: List[int] = []
        if key:
            for i, m in enumerate(inline):
                if i in used:
                    continue
                if m['marker'].lower() == key:
                    matched.append(i)

        if matched:
            for i in matched:
                used.add(i)
            level = 'cell'
            # 同一格里可能有多个同名标记（`大枣*5g，黑芝麻*5g`）——
            # targets 按格去重，否则会出现 ['r0c1', 'r0c1']
            targets = list(dict.fromkeys(inline[i]['cell_ref'] for i in matched))
            source = ('heuristic_numbered_marker_match'
                      if e['marker_kind'] == 'numbered_note'
                      else 'heuristic_superscript_letter_match')
            confidence = 'high'
            applies_to = 'listed_cells'
        else:
            level = 'table'
            targets = []
            source = 'heuristic_no_inline_marker_table_scope'
            confidence = 'low'
            applies_to = 'all_cells_in_region'

        binding = {
            'marker': e['marker'],
            'marker_kind': e['marker_kind'],
            'footnote_cell': e['footnote_cell'],
            'char_span': e['char_span'],
            'text': e['text'],
            'binding_level': level,
            'applies_to': applies_to,
            'targets': targets,
            'binding_source': source,
            'confidence': confidence,
            'review_status': 'pending',
        }
        if e.get('stripped_watermark_chars'):
            binding['stripped_watermark_chars'] = e['stripped_watermark_chars']
        bindings.append(binding)

    orphans = [
        {**inline[i], 'flag': 'inline_marker_without_footnote'}
        for i in range(len(inline)) if i not in used
    ]

    # 把标记挂回单元格，方便渲染对照和逐格复核
    by_cell: Dict[str, List[Dict[str, Any]]] = {}
    for b in bindings:
        for ref in b['targets']:
            by_cell.setdefault(ref, []).append({
                'marker': b['marker'],
                'footnote_cell': b['footnote_cell'],
                'binding_level': b['binding_level'],
                'confidence': b['confidence'],
            })
    for c in body_cells:
        ref = f"r{c['row']}c{c['column']}"
        if ref in by_cell:
            c['footnote_bindings'] = by_cell[ref]

    return {
        'entries': bindings,
        'inline_markers': inline,
        'orphan_inline_markers': orphans,
        'summary': {
            'footnote_entries': len(bindings),
            'bound_to_cell': sum(1 for b in bindings if b['binding_level'] == 'cell'),
            'bound_to_table': sum(1 for b in bindings if b['binding_level'] == 'table'),
            'inline_markers': len(inline),
            'orphan_inline_markers': len(orphans),
        },
    }


def _row_gap_flags(h_ys: List[float]) -> List[Dict[str, Any]]:
    if len(h_ys) < 3:
        return []
    gaps = [round(h_ys[i + 1] - h_ys[i], 2) for i in range(len(h_ys) - 1)]
    s = sorted(gaps)
    median = s[len(s) // 2]
    out = []
    for i, g in enumerate(gaps):
        if median and g > median * 1.8:
            out.append({'after_y': h_ys[i], 'gap': g, 'median_gap': median,
                        'flag': 'row_gap_irregular_possible_missing_rule'})
    return out


# ---------------------------------------------------------------- 主流程

def extract_region_candidates(pdf_path: str | Path, config: Dict[str, Any], *,
                              region_ids: Optional[List[str]] = None) -> Dict[str, Any]:
    """按区域配置提取候选。

    @param region_ids 只处理指定区域（None = 全部）。**任一 id 不存在就整体失败**，
                      不做部分提取 —— 部分成功会被误读成"全部成功"。
    """
    config = validate_region_config(config)

    # **只读一次文件**。校验和提取用同一份 bytes，
    # 否则两次读之间文件被替换，就会"校验的是 A 版、提取的是 B 版"。
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f'原件不存在: {path}')
    pdf_bytes = path.read_bytes()

    evidence = verify_source(config, pdf_path, pdf_bytes=pdf_bytes)

    known = {r['id'] for r in config['regions']}
    # region_ids 的三种语义必须分开：
    #   None  → 全部
    #   []    → **报错**（空列表多半是调用方算错了，静默返回全部最危险）
    #   非 list → 报错
    if region_ids is None:
        regions = list(config['regions'])
    else:
        if not isinstance(region_ids, (list, tuple)):
            raise ConfigInvalid(
                f'region_ids 必须是列表或 None，实际 {type(region_ids).__name__}')
        if len(region_ids) == 0:
            raise ConfigInvalid(
                'region_ids 是空列表。要处理全部区域请传 None —— '
                '空列表不当作"全部"，避免调用方误以为筛选生效了')
        unknown = [rid for rid in region_ids if rid not in known]
        if unknown:
            raise UnknownRegion(
                f'配置中不存在这些 region: {unknown}；可用: {sorted(known)}')
        wanted = set(region_ids)
        regions = [r for r in config['regions'] if r['id'] in wanted]

    import pymupdf
    out_regions: List[Dict[str, Any]] = []

    with pymupdf.open(stream=pdf_bytes, filetype='pdf') as doc:
        page = doc[config['pdf_page'] - 1]
        for region in regions:
            bbox = tuple(region['bbox'])
            h_rules, v_rules = _rules_in_bbox(page, bbox)

            # 只保留"端点在竖线上"的横线作为行边界。
            # 剩下的（填空下划线、装饰线）单独记录，不参与建格但也不丢。
            grid_h = [r for r in h_rules if _is_grid_hline(r, v_rules)]
            partial_h = [r for r in h_rules if not _is_grid_hline(r, v_rules)]
            open_table = False
            if len(grid_h) < 2:
                # 端点判据把所有横线都排除了 —— 可能是无外框的开放表。
                # 退回不过滤，但明确打标记，不静默当成正常网格。
                grid_h = h_rules
                partial_h = []
                open_table = True

            h_ys = sorted({r['y'] for r in grid_h})
            chars = _chars_in_bbox(page, bbox)

            grid_ok = len(h_ys) >= 2 and len(v_rules) >= 2

            cells: List[Dict[str, Any]] = []
            outside: List[Dict[str, Any]] = []
            row_bounds_detail: List[Dict[str, Any]] = []

            if grid_ok:
                # 表格左右边界用**横线端点**，不用 region bbox。
                # bbox 是人工圈的区域，可能比表格宽 0.03-1pt；
                # 用它当边界会和边框线重复，多出一列。
                left = min(r['x_span'][0] for r in h_rules)
                right = max(r['x_span'][1] for r in h_rules)
                # 每行独立的列边界 —— 合并格所在行边界更少
                row_bounds = [_row_column_bounds(h_ys[i], h_ys[i + 1], v_rules, left, right)
                              for i in range(len(h_ys) - 1)]
                for i, bounds in enumerate(row_bounds):
                    row_bounds_detail.append({
                        'row': i, 'y_range': [h_ys[i], h_ys[i + 1]],
                        'column_bounds': bounds, 'column_count': max(len(bounds) - 1, 0),
                    })

                placed: Dict[Tuple[int, int], List[Dict[str, Any]]] = {}
                for ch in chars:
                    cx = (ch['bbox'][0] + ch['bbox'][2]) / 2
                    cy = (ch['bbox'][1] + ch['bbox'][3]) / 2
                    r = None
                    for i in range(len(h_ys) - 1):
                        if h_ys[i] <= cy < h_ys[i + 1]:
                            r = i
                            break
                    if r is None:
                        outside.append({**ch, 'reason': 'row_not_found'})
                        continue
                    bounds = row_bounds[r]
                    c = None
                    for j in range(len(bounds) - 1):
                        if bounds[j] <= cx < bounds[j + 1]:
                            c = j
                            break
                    if c is None:
                        outside.append({**ch, 'reason': 'column_not_found'})
                        continue
                    placed.setdefault((r, c), []).append(ch)

                # **遍历整个网格**，不是只输出有字符的格。
                # 只输出有字符的格时，"整行空格"根本不会出现，
                # 于是 `empty_cell_not_zero` 只能证明"有格但没字"，
                # 不能证明整个网格的空格都被保留了。
                for i, bounds in enumerate(row_bounds):
                    for j in range(len(bounds) - 1):
                        cell_bbox = [bounds[j], h_ys[i], bounds[j + 1], h_ys[i + 1]]
                        cells.append(_cell_candidate(i, j, placed.get((i, j), []),
                                                     cell_bbox, bounds))
            else:
                outside = [{**c, 'reason': 'no_grid'} for c in chars]

            # 语义角色（按行判，启发式）
            _assign_semantic_roles(cells)

            # 脚注绑定（只给关系，不改文本）
            footnote = _bind_footnotes(cells)

            # 跨行合并候选（只给证据，不合并）
            v_merges = _vertical_merge_candidates(cells, h_ys, grid_h) if grid_ok else []

            region_flags: List[str] = []
            if v_merges:
                region_flags.append('vertical_merge_candidates_present')
            if partial_h:
                # 有横线被判定为"非网格边界"（填空下划线等）—— 复核时值得看一眼
                region_flags.append('partial_horizontal_rules_ignored')
            if open_table:
                region_flags.append('open_table_fallback_used')
            if any(c.get('role') == 'footnote' for c in cells):
                region_flags.append('footnote_rows_present')
            if footnote['entries']:
                region_flags.append('footnote_bindings_present')
            if footnote['orphan_inline_markers']:
                region_flags.append('inline_marker_without_footnote')
            if any(b['binding_level'] == 'table' for b in footnote['entries']):
                region_flags.append('table_scope_footnote_binding')
            if not grid_ok:
                region_flags.append('grid_not_established_manual_review_required')
            if outside:
                region_flags.append('text_outside_grid')
            if any(c['quality_flags'] for c in cells):
                region_flags.append('cell_level_flags_present')
            if any('cross_cell_character' in c['quality_flags'] for c in cells):
                region_flags.append('cross_cell_characters_present')
            if any(c['state'] == 'empty' for c in cells):
                region_flags.append('empty_cells_present')
            # 各行列数不一致 = 存在合并格（不是错列）
            col_counts = {d['column_count'] for d in row_bounds_detail}
            if len(col_counts) > 1:
                region_flags.append('merged_cells_present_row_column_counts_differ')

            # **expected_columns 真正参与检查**：比对"最大结构列数"。
            # 之前只校验了它是整数，从没和结果比过 —— 填 99 也能过，等于没有校验。
            expected_cols = region.get('expected_columns')
            max_cols = max(col_counts) if col_counts else 0
            column_check = None
            if expected_cols is not None:
                matched = (max_cols == expected_cols)
                column_check = {
                    'expected_columns': expected_cols,
                    'observed_max_columns': max_cols,
                    'matched': matched,
                    'semantics': 'max_structural_columns',
                }
                if not matched:
                    region_flags.append('column_count_mismatch')

            out_regions.append({
                'id': region['id'],
                'label': region.get('label'),
                'strategy': region['strategy'],
                'bbox': list(bbox),
                'expected_columns': region.get('expected_columns'),
                'column_check': column_check,
                'grid': {
                    'horizontal_rules': h_ys,
                    'vertical_rules': [v['x'] for v in v_rules],
                    'vertical_rule_spans': v_rules,
                    'row_count': max(len(h_ys) - 1, 0),
                    'established': grid_ok,
                    'row_column_bounds': row_bounds_detail,
                    # 端点在竖线上的横线才算行边界；其余（填空下划线、装饰线）
                    # 放这里备查 —— 不参与建格，但也不静默丢弃。
                    'partial_horizontal_rules': partial_h,
                    'open_table_fallback': open_table,
                },
                'char_count': len(chars),
                'cells': cells,
                'text_outside_grid': [{
                    'char': c['char'], 'bbox': c['bbox'], 'size': c['size'],
                    'reason': c.get('reason'),
                } for c in outside],
                'vertical_merge_candidates': v_merges,
                'footnote_bindings': footnote['entries'],
                'footnote_binding_summary': footnote['summary'],
                'inline_footnote_markers': footnote['inline_markers'],
                'orphan_inline_markers': footnote['orphan_inline_markers'],
                'row_gap_flags': _row_gap_flags(h_ys),
                'quality_flags': sorted(set(region_flags)),
                'review_status': 'pending',
                'eligible_for_numeric_use': False,
            })

    return {
        'schema_version': REGION_SCHEMA,
        'config_id': config.get('config_id'),
        'detector': 'explicit_region_grid_candidate',
        'note': '与 pdf_tables.extract_tables 的默认检测结果并存，不覆盖它。',
        'source_verification': evidence,
        'pdf_page': config['pdf_page'],
        'regions': out_regions,
        'review_status': 'pending',
        'eligible_for_numeric_use': False,
        'automatic_activation_allowed': False,
    }


def write_candidates(pdf_path: str | Path, config: Dict[str, Any], output: str | Path, *,
                     region_ids: Optional[List[str]] = None) -> Dict[str, Any]:
    """写出候选。**不覆盖已有文件** —— 旧报告是复核依据。"""
    output = Path(output)
    if output.exists():
        raise FileExistsError(f'输出已存在，拒绝覆盖: {output}')
    result = extract_region_candidates(pdf_path, config, region_ids=region_ids)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open('x', encoding='utf-8') as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    return result
