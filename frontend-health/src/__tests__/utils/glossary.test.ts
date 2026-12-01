import { describe, it, expect } from 'vitest'
import { GLOSSARY, GLOSSARY_KEYS, TERM_MATCH_MAP, linkTermsAndRefs } from '@/utils/articleRendering'
import { GLOSSARY_GROUPS, buildGlossaryItems, ungroupedTerms } from '@/utils/glossary'

/**
 * 学术术语词典 + 正文自动标记
 * ==========================
 *
 * 两个回归点：
 *
 * 1. **裸缩写必须能标**。原实现只按中文名建正则，`GI` 只是 `血糖生成指数` 的
 *    alias —— 于是正文里写「GI 值」时一个标记都没有，词典里有词条却点不到。
 * 2. **缩写要带边界**。`GL` 不能命中 `GLP-1`，`GI` 不能命中 `GIP`，
 *    否则读者点开看到的是另一个概念。
 */

const markedTerms = (html: string): string[] => {
  const out: string[] = []
  const re = /data-term="([^"]+)"/g
  let m: RegExpExecArray | null
  while ((m = re.exec(html)) !== null) out.push(m[1])
  return out
}

describe('GLOSSARY 词条', () => {
  it('每条都有非空释义', () => {
    for (const [term, entry] of Object.entries(GLOSSARY)) {
      expect(entry.def.trim().length, `${term} 缺释义`).toBeGreaterThan(8)
    }
  })

  it('覆盖高频缩写词', () => {
    // 这几条是科普正文里最常被问到的，必须有
    expect(GLOSSARY['血糖生成指数']?.alias).toBe('GI')
    expect(GLOSSARY['升糖负荷']?.alias).toBe('GL')
    expect(GLOSSARY['持续葡萄糖监测']?.alias).toBe('CGM')
    expect(GLOSSARY['蛋白质互补']).toBeTruthy()
  })

  it('按长度降序排列，长词优先匹配', () => {
    const lens = GLOSSARY_KEYS.map(k => k.length)
    expect([...lens].sort((a, b) => b - a)).toEqual(lens)
  })
})

describe('linkTermsAndRefs 术语标记', () => {
  it('裸缩写 GI 能被标记', () => {
    const html = linkTermsAndRefs('<p>空腹血糖和 GI 值都要一起看。</p>')
    expect(markedTerms(html)).toContain('血糖生成指数')
    expect(html).toContain('>GI</span>')
  })

  it('裸缩写 CGM 能被标记', () => {
    const html = linkTermsAndRefs('<p>佩戴 CGM 可以看到夜间血糖。</p>')
    expect(markedTerms(html)).toContain('持续葡萄糖监测')
  })

  it('中文全称仍能被标记', () => {
    const html = linkTermsAndRefs('<p>血糖生成指数是选择主食的依据。</p>')
    expect(markedTerms(html)).toContain('血糖生成指数')
  })

  it('中文（缩写）整段一起标记', () => {
    const html = linkTermsAndRefs('<p>血糖生成指数（GI）是选择主食的依据。</p>')
    expect(html).toContain('>血糖生成指数（GI）</span>')
  })

  it('缩写带边界：GLP-1 不会命中 GL', () => {
    const html = linkTermsAndRefs('<p>GLP-1 受体激动剂属于降糖药。</p>')
    expect(markedTerms(html)).not.toContain('升糖负荷')
  })

  it('缩写带边界：GIP 不会命中 GI', () => {
    const html = linkTermsAndRefs('<p>GIP 是另一种肠促胰素。</p>')
    expect(markedTerms(html)).not.toContain('血糖生成指数')
  })

  it('同一术语只标首次出现', () => {
    const html = linkTermsAndRefs('<p>GI 很重要。第二次提到 GI 也不再标。</p>')
    const count = (html.match(/data-term="血糖生成指数"/g) || []).length
    expect(count).toBe(1)
  })

  it('否定前缀保护：不饱和脂肪酸不命中饱和脂肪酸', () => {
    // 「不饱和脂肪酸」不是词条，且其内部的「饱和脂肪酸」不该被标
    const html = linkTermsAndRefs('<p>不饱和脂肪酸更健康。</p>')
    expect(markedTerms(html)).not.toContain('饱和脂肪酸')
  })

  it('正常出现的饱和脂肪酸仍能标记', () => {
    const html = linkTermsAndRefs('<p>饱和脂肪酸要少吃。</p>')
    expect(markedTerms(html)).toContain('饱和脂肪酸')
  })

  it('长词优先：反式脂肪酸不会被拆成脂肪酸', () => {
    const html = linkTermsAndRefs('<p>反式脂肪酸要尽量避免。</p>')
    expect(markedTerms(html)).toContain('反式脂肪酸')
  })
})

describe('术语的可访问性', () => {
  it('术语带 tabindex / role / aria-label，键盘可达', () => {
    const html = linkTermsAndRefs('<p>空腹血糖和 GI 值都要看。</p>')
    expect(html).toContain('tabindex="0"')
    expect(html).toContain('role="button"')
    // aria-label 用显示文字（GI），不是中文全称
    expect(html).toContain('aria-label="术语：GI，按回车查看释义"')
  })

  it('中文术语的 aria-label 用中文本身', () => {
    const html = linkTermsAndRefs('<p>膳食纤维要够。</p>')
    expect(html).toContain('aria-label="术语：膳食纤维，按回车查看释义"')
  })
})

describe('linkTermsAndRefs 的可选行为', () => {
  it('refs: false 时不转换引用角标（展厅用自己的 <sup class="cite">）', () => {
    const html = linkTermsAndRefs('<p>建议量 1.6 g/kg[3]。</p>', { refs: false })
    expect(html).not.toContain('cite-badge')
    expect(html).toContain('[3]')
  })

  it('默认仍转换引用角标（站内详情页依赖它）', () => {
    const html = linkTermsAndRefs('<p>建议量 1.6 g/kg[3]。</p>')
    expect(html).toContain('cite-badge')
  })

  it('术语标记带 data-term 与键盘可达属性', () => {
    const html = linkTermsAndRefs('<p>增肌期要配合抗阻训练。</p>', { refs: false })
    expect(html).toContain('class="term-mark"')
    expect(html).toContain('data-term="抗阻训练"')
    expect(html).toContain('tabindex="0"')
  })

  it('代码块里的词不标记', () => {
    const html = linkTermsAndRefs('<pre><code>抗阻训练</code></pre>', { refs: false })
    expect(html).not.toContain('term-mark')
  })
})

describe('术语数据完整性', () => {
  it('detail 里的相关术语都能在词表里找到（避免死链）', () => {
    const missing: string[] = []
    for (const [key, entry] of Object.entries(GLOSSARY)) {
      for (const rel of entry.related || []) {
        if (!GLOSSARY[rel]) missing.push(`${key} → ${rel}`)
      }
    }
    expect(missing).toEqual([])
  })
})

describe('术语别名（aka）', () => {
  it('正文写「坏胆固醇」也能命中，data-term 归一到规范名', () => {
    const html = linkTermsAndRefs('<p>低密度脂蛋白胆固醇俗称坏胆固醇。</p>', { refs: false })
    // 「低密度脂蛋白胆固醇」先被规范名命中，坏胆固醇不再重复标
    expect(markedTerms(html)).toEqual(['低密度脂蛋白胆固醇'])
    expect(html).toContain('>低密度脂蛋白胆固醇</span>')
  })

  it('只出现俗名时也能标到规范词条', () => {
    const html = linkTermsAndRefs('<p>体检报告上坏胆固醇偏高。</p>', { refs: false })
    expect(markedTerms(html)).toEqual(['低密度脂蛋白胆固醇'])
    expect(html).toContain('>坏胆固醇</span>')
  })

  it('力量训练 → 抗阻训练', () => {
    const html = linkTermsAndRefs('<p>每周两次力量训练。</p>', { refs: false })
    expect(markedTerms(html)).toEqual(['抗阻训练'])
  })

  it('糖化 → 糖化血红蛋白（不误标成别的词）', () => {
    const html = linkTermsAndRefs('<p>顺便查一下糖化。</p>', { refs: false })
    expect(markedTerms(html)).toEqual(['糖化血红蛋白'])
  })

  it('别名不与其他词条的规范名冲突（否则点击会跳到错的人）', () => {
    const clash: string[] = []
    for (const [term, entry] of Object.entries(GLOSSARY)) {
      for (const v of entry.aka || []) {
        if (GLOSSARY[v] && v !== term) clash.push(`${term} 的别名「${v}」与词条重名`)
      }
    }
    expect(clash).toEqual([])
  })

  it('同一写法不会被两个词条同时登记', () => {
    const seen = new Map<string, string>()
    const dup: string[] = []
    for (const [term, entry] of Object.entries(GLOSSARY)) {
      for (const v of [term, ...(entry.aka || [])]) {
        const prev = seen.get(v)
        if (prev && prev !== term) dup.push(`${v}: ${prev} / ${term}`)
        seen.set(v, term)
      }
    }
    expect(dup).toEqual([])
    expect(Object.keys(TERM_MATCH_MAP).length).toBe(seen.size)
  })
})

describe('术语库分组', () => {
  it('每个词条都登记了分组（不落进「其他」）', () => {
    expect(ungroupedTerms()).toEqual([])
  })

  it('每个分组都有词，不会出现空分类', () => {
    const items = buildGlossaryItems()
    for (const g of GLOSSARY_GROUPS) {
      const n = items.filter(i => i.group === g.key).length
      expect(n, `${g.label} 是空分类`).toBeGreaterThan(0)
    }
  })

  it('词条数量与展开说明达到可用规模', () => {
    const all = Object.values(GLOSSARY)
    expect(all.length).toBeGreaterThanOrEqual(90)
    // 只有一句话释义的术语库和词典没差别，detail 至少要覆盖三成以上
    const withDetail = all.filter(e => (e.detail || '').length > 40).length
    expect(withDetail / all.length).toBeGreaterThan(0.3)
  })
})
