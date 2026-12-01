import { describe, it, expect } from 'vitest'
import {
  decorateBodyWithEvidence,
  evidenceLinkOf,
  parsePublicEvidence,
  sourceNameOf,
  tierAccessLabel,
  tierAccessOf,
  type PublicEvidenceSource
} from '@/utils/articleEvidence'

const SOURCE: PublicEvidenceSource = {
  reference: '1',
  pmid: '28642676',
  doi: '',
  tier: 'B_peer_reviewed',
  tierLabel: '同行评议/权威综述',
  fragment: '1.4-2.0 g protein/kg body weight/day',
  fragmentSha256: '9f2c4c1b0a7d4e5f60718293a4b5c6d7e8f90123'
}

function q(html: string): Document {
  return new DOMParser().parseFromString(`<div id="root">${html}</div>`, 'text/html')
}

describe('articleEvidence · 解析', () => {
  it('解析 JSON 字符串并保留后端字段', () => {
    const rows = parsePublicEvidence(JSON.stringify([{
      paragraph_id: 'p-a-1', section: 'SUMMARY_DEEP', text: '总蛋白范围1.4–2.0 g/kg[1]。',
      views: ['medium', 'long'], source: SOURCE,
      verdict: 'machine_bound_pending_human_review', clinical_review_complete: false
    }]))
    expect(rows).toHaveLength(1)
    expect(rows[0].paragraphId).toBe('p-a-1')
    expect(rows[0].views).toEqual(['medium', 'long'])
    expect(rows[0].source.tier).toBe('B_peer_reviewed')
    expect(rows[0].clinicalReviewComplete).toBe(false)
  })

  it('空值、坏 JSON、非数组都返回空数组，不编造', () => {
    expect(parsePublicEvidence('')).toEqual([])
    expect(parsePublicEvidence('{oops')).toEqual([])
    expect(parsePublicEvidence(null)).toEqual([])
    expect(parsePublicEvidence({})).toEqual([])
  })

  it('缺来源编号或句子正文的行跳过，其余字段缺失保留', () => {
    const rows = parsePublicEvidence([
      { text: '有句子没编号', source: { tier: 'B_peer_reviewed' } },
      { paragraph_id: 'p', text: '有编号没片段', source: { reference: '2', tier: 'C_secondary' } }
    ])
    expect(rows).toHaveLength(1)
    expect(rows[0].source.fragment).toBe('')
    expect(rows[0].source.tierLabel).toBe('C_secondary')
  })
})

describe('articleEvidence · 等级与链接', () => {
  it('A/B 视为可对外引用，C/D/U 与未知等级 fail-closed 到仅内部参考', () => {
    expect(tierAccessOf('A_official')).toBe('public')
    expect(tierAccessOf('B_peer_reviewed')).toBe('public')
    expect(tierAccessOf('C_secondary')).toBe('internal')
    expect(tierAccessOf('D_internal')).toBe('internal')
    expect(tierAccessOf('U_unclassified')).toBe('internal')
    expect(tierAccessOf('')).toBe('internal')
    expect(tierAccessLabel('B_peer_reviewed')).toBe('可用于对外引用')
    expect(tierAccessLabel('D_internal')).toBe('仅内部参考')
  })

  it('PMID 优先，其次 DOI，最后回落到文末参考文献锚点', () => {
    expect(evidenceLinkOf(SOURCE)).toEqual({
      href: 'https://pubmed.ncbi.nlm.nih.gov/28642676/', label: 'PubMed', external: true
    })
    expect(evidenceLinkOf({ ...SOURCE, pmid: '', doi: '10.1000/abc' })).toEqual({
      href: 'https://doi.org/10.1000/abc', label: 'DOI', external: true
    })
    expect(evidenceLinkOf({ ...SOURCE, pmid: '', doi: '' })).toEqual({
      href: '#ref-1', label: '文末 [1]', external: false
    })
  })

  it('来源名称取文末参考文献条目，其次 PMID/DOI', () => {
    expect(sourceNameOf(SOURCE, ['[1] 中国居民膳食指南（2022）'])).toBe('中国居民膳食指南（2022）')
    expect(sourceNameOf(SOURCE, [])).toBe('PubMed 28642676')
    expect(sourceNameOf({ ...SOURCE, pmid: '', doi: '' }, [])).toBe('')
  })
})

describe('articleEvidence · 正文注入', () => {
  const ARTICLE_HTML = [
    '<p>总蛋白范围1.4–2.0 g/kg[1]。</p>',
    '<p>研究表明，训练有素者效果更大。</p>',
    '<p>必须由医生结合个体情况评估。</p>'
  ].join('')

  const EVIDENCE = parsePublicEvidence([{
    paragraph_id: 'p-a-1', section: 'SUMMARY_DEEP', text: '总蛋白范围1.4–2.0 g/kg[1]。',
    views: ['medium'], source: SOURCE, verdict: 'machine_bound_pending_human_review',
    clinical_review_complete: false
  }])

  it('有证据的段落挂来源块，其余正文段落显式标注未绑定', () => {
    const result = decorateBodyWithEvidence(ARTICLE_HTML, EVIDENCE, ['[1] 中国居民膳食指南（2022）'], 'medium')
    expect(result.bound).toBe(1)
    expect(result.unboundParagraphs).toBe(2)

    const doc = q(result.html)
    const evi = doc.querySelector('.evi')
    expect(evi).not.toBeNull()
    expect(evi!.textContent).toContain('中国居民膳食指南（2022）')
    expect(evi!.textContent).toContain('同行评议/权威综述 · 可用于对外引用')
    expect(evi!.textContent).toContain('原文片段')
    expect(evi!.textContent).toContain('1.4-2.0 g protein/kg body weight/day')
    expect(evi!.textContent).toContain('机器已绑定 · 待人工复核')
    expect(evi!.textContent).toContain('临床复核：未完成')
    expect(evi!.textContent).toContain('适用篇幅：中篇')
    expect(evi!.textContent).toContain('片段指纹')
    expect((evi!.querySelector('.evi-open') as HTMLAnchorElement).href)
      .toBe('https://pubmed.ncbi.nlm.nih.gov/28642676/')

    const unbound = doc.querySelectorAll('.evi-unbound')
    expect(unbound).toHaveLength(2)
    expect(unbound[0].textContent).toContain('该段未绑定来源')
    // 安全边界句同样没有来源绑定，也要如实标注，不做"看起来不需要来源"的豁免
    expect(unbound[1].textContent).toContain('该段未绑定来源')
  })

  it('低等级来源显示仅内部参考，不冒充对外引用', () => {
    const rows = parsePublicEvidence([{
      text: '总蛋白范围1.4–2.0 g/kg[1]。', views: ['medium'],
      source: { ...SOURCE, tier: 'D_internal', tierLabel: '仅内部参考', pmid: '', doi: '' }
    }])
    const doc = q(decorateBodyWithEvidence(ARTICLE_HTML, rows, ['[1] 内部材料'], 'medium').html)
    expect(doc.querySelector('.evi-tier--internal')).not.toBeNull()
    expect(doc.querySelector('.evi-tier--public')).toBeNull()
    expect(doc.querySelector('.evi')!.textContent).toContain('仅内部参考')
  })

  it('篇幅不匹配的证据不渲染', () => {
    const result = decorateBodyWithEvidence(ARTICLE_HTML, EVIDENCE, [], 'short')
    expect(result.bound).toBe(0)
    expect(result.html).not.toContain('class="evi"')
  })

  it('找不到段落的证据进入文末附录，不丢弃', () => {
    const rows = parsePublicEvidence([{
      text: '正文里没有这句话[1]。', views: ['medium'], source: SOURCE
    }])
    const result = decorateBodyWithEvidence(ARTICLE_HTML, rows, ['[1] 指南'], 'medium')
    expect(result.unmatched).toHaveLength(1)
    const doc = q(result.html)
    expect(doc.querySelector('.evi-appendix')).not.toBeNull()
    expect(doc.querySelector('.evi-appendix')!.textContent).toContain('未能在正文段落中定位')
    expect(doc.querySelector('.evi-appendix')!.textContent).toContain('绑定结论')
    expect(doc.querySelector('.evi-appendix')!.textContent).toContain('正文里没有这句话[1]。')
    expect(doc.querySelector('.evi-appendix')!.textContent).toContain('指南')
  })

  it('后端没给片段时明确写缺失，不伪装成有依据', () => {
    const rows = parsePublicEvidence([{
      text: '总蛋白范围1.4–2.0 g/kg[1]。', views: ['medium'],
      source: { ...SOURCE, fragment: '' }
    }])
    const doc = q(decorateBodyWithEvidence(ARTICLE_HTML, rows, ['[1] 指南'], 'medium').html)
    expect(doc.querySelector('.evi-missing')!.textContent).toContain('后端未提供原文片段')
  })
})
