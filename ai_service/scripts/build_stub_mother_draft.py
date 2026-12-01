# -*- coding: utf-8 -*-
"""把工作包 09 的维生素D三档正文，组装成带 `【#TAG#】` 标记的母稿（测试替身用）。

为什么需要这一步
--------------
`ArticleSplitUtil.splitMotherDraft()` 只认 `【#TAG#】` 标记块；工作包 09 的三档
正文是**已经拆好的成品**，没有标记。要让 Java 的拆分逻辑真的跑起来，就得把
成品还原成母稿形态。

**这是测试替身，不是生产资产。** 内容全部取自工作包 09 的待审文本，不新造内容。
组装后必须过 `ArticleSplitUtil.validate` 的字数区间与参考文献条数检查，
否则 Java 侧会直接判不合格，验不到后面的链路。

用法
----
    python scripts/build_stub_mother_draft.py \
        --short <short.md> --medium <medium.md> --long <long.md> \
        --out <mother-draft.txt>
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import List


def paragraphs(path: str) -> List[str]:
    """按空行切段，丢掉引用行（`>`）、标题行（`#`）和纯分隔线。"""
    text = Path(path).read_text(encoding='utf-8')
    out = []
    for block in re.split(r'\n\s*\n', text):
        b = block.strip()
        if not b or b.startswith('>') or b.startswith('#') or set(b) <= set('-—'):
            continue
        out.append(b)
    return out


def cn_len(s: str) -> int:
    return sum(1 for c in s if '\u4e00' <= c <= '\u9fa5')


def take(paras: List[str], lo: int, hi: int) -> List[str]:
    """取若干段直到中文字数落在 [lo, hi] 之间。"""
    out, n = [], 0
    for p in paras:
        if n >= lo:
            break
        out.append(p)
        n += cn_len(p)
        if n >= hi:
            break
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description='组装带标记的 stub 母稿')
    ap.add_argument('--short', required=True)
    ap.add_argument('--medium', required=True)
    ap.add_argument('--long', required=True)
    ap.add_argument('--out', required=True)
    args = ap.parse_args()

    sp = paragraphs(args.short)
    mp = paragraphs(args.medium)
    lp = paragraphs(args.long)

    # intro 取速读第一段；common 取剩余（控制在 300 字内，给三档都留空间）
    intro = sp[0] if sp else ''
    common = take(sp[1:], 120, 320)
    conclude_fast = sp[-1] if len(sp) > 1 else ''

    # 深度增量：medium 里不在 short 的段
    deep_plus = [p for p in mp if p not in sp]
    deep_plus = take(deep_plus, 150, 700)
    conclude_deep = mp[-1] if mp else ''

    # 综述增量：long 里不在 medium 的段
    debate = [p for p in lp if p not in mp]
    debate = take(debate, 100, 500)
    conclude_all = lp[-1] if lp else ''

    meta = '\n'.join([
        '标题：维生素D：普通成年人需要补吗',
        '人群标签：一般健康的非妊娠成年人',
        '分类：营养科普',
        '阅读时长_速读：按正文篇幅估算，因人而异',
        '阅读时长_深度：按正文篇幅估算，因人而异',
        '阅读时长_综述：按正文篇幅估算，因人而异',
        '权威来源：Endocrine Society 2024 指南；NIH ODS 维生素D资料；USPSTF 2021 筛查建议',
    ])

    refs = '\n'.join([
        '[1] Endocrine Society. Vitamin D for the Prevention of Disease: An Endocrine Society Clinical Practice Guideline. 2024.',
        '[2] NIH Office of Dietary Supplements. Vitamin D Fact Sheet for Health Professionals.',
        '[3] US Preventive Services Task Force. Screening for Vitamin D Deficiency in Adults. JAMA. 2021.',
        '[4] LeBoff MS, et al. Supplemental Vitamin D and Incident Fractures: VITAL Trial. NEJM. 2022.',
    ])

    doc = '\n\n'.join([
        '【#META#】', meta,
        '【#ALL_INTRO#】', intro,
        '【#SUMMARY_FAST#】', conclude_fast,
        '【#SUMMARY_DEEP#】', ' '.join(deep_plus[:1]) or intro,
        '【#SUMMARY_ALL#】', ' '.join(debate[:1]) or intro,
        '【#COMMON_BEGIN#】', '\n\n'.join(common), '【#COMMON_END#】',
        '【#DEEP_PLUS_BEGIN#】', '\n\n'.join(deep_plus), '【#DEEP_PLUS_END#】',
        '【#DEBATE_ZONE_BEGIN#】', '\n\n'.join(debate), '【#DEBATE_ZONE_END#】',
        '【#CONCLUDE_FAST#】', conclude_fast,
        '【#CONCLUDE_DEEP#】', conclude_deep,
        '【#CONCLUDE_ALL#】', conclude_all,
        '【#REF_LIST#】', refs,
    ])

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(doc, encoding='utf-8')

    short_len = cn_len(intro) + sum(cn_len(p) for p in common) + cn_len(conclude_fast)
    medium_len = short_len + sum(cn_len(p) for p in deep_plus) + cn_len(conclude_deep)
    long_len = medium_len + sum(cn_len(p) for p in debate) + cn_len(conclude_all)
    print(f'stub 母稿已写入：{args.out}')
    print(f'  速读 {short_len} 字（要求 50–900）{"✓" if 50 <= short_len <= 900 else "✗"}')
    print(f'  深度 {medium_len} 字（要求 300–2500）{"✓" if 300 <= medium_len <= 2500 else "✗"}')
    print(f'  综述 {long_len} 字（要求 500–4000）{"✓" if 500 <= long_len <= 4000 else "✗"}')
    print(f'  参考文献 4 条（要求 ≥3）✓')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
