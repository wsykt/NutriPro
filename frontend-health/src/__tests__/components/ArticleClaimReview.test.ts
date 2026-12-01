import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import ArticleClaimReview from '@/components/admin/ArticleClaimReview.vue'

function wrap(claimReview: unknown) {
  return mount(ArticleClaimReview, {
    props: { reportJson: JSON.stringify({ aiValidation: { claim_review: claimReview } }) },
  })
}

const base = {
  configured: true,
  findings: [],
  paragraphs: [],
  status_counts: {},
  coverage_complete: false,
  clinical_review_complete: false,
  offset_unit: 'python_unicode_code_points',
  article_sha256: 'abc123',
}

it('缺记录与坏 JSON 不显示成"零问题"', () => {
  for (const reportJson of ['{}', '{bad', '']) {
    const w = mount(ArticleClaimReview, { props: { reportJson } })
    expect(w.text()).toContain('不能据此判断')
    expect(w.text()).not.toContain('检出问题 0')
    w.unmount()
  }
})

it('未配置检查规则时不假装通过', () => {
  const w = wrap({ configured: false })
  expect(w.text()).toContain('尚未配置')
  expect(w.text()).not.toContain('检出问题 0')
  w.unmount()
})

it('零检出必须同时说明"不代表已被证据支持"', () => {
  const w = wrap(base)
  expect(w.text()).toContain('检出问题 0')
  expect(w.text()).toContain('不代表论断已被证据支持')
  expect(w.text()).toContain('未覆盖全文')
  expect(w.text()).toContain('未完成')
  w.unmount()
})

it('展示风险码、原文、原因与母稿码点位置，HTML 当文本', () => {
  const w = wrap({
    ...base,
    findings: [{
      code: 'unsupported_quantitative_claim',
      claim_id: 'P1',
      text: '<img src=x onerror=alert(1)>',
      reason: '该数字在证据里找不到',
      article_start: 100,
      article_end: 130,
    }],
  })
  expect(w.text()).toContain('量化结论缺少证据支撑')
  expect(w.text()).toContain('该数字在证据里找不到')
  expect(w.text()).toContain('100–130')
  expect(w.find('img').exists()).toBe(false)
  w.unmount()
})

it('未知风险码原样显示，不吞掉', () => {
  const w = wrap({ ...base, findings: [{ code: 'brand_new_rule', text: '原句', reason: '待核' }] })
  expect(w.text()).toContain('brand_new_rule')
  w.unmount()
})

it('明示偏移单位，避免前端拿 Python 码点去切片', () => {
  const w = wrap(base)
  expect(w.text()).toContain('python_unicode_code_points')
  expect(w.text()).toContain('不要用来在本页切片')
  w.unmount()
})

it('逐段状态可展开且保留未覆盖段落', () => {
  const w = wrap({
    ...base,
    status_counts: { needs_review: 2, outside_current_claim_coverage: 3 },
    paragraphs: [
      { paragraph_id: 1, status: 'needs_review', claims: [{ claim_id: 'P1' }] },
      { paragraph_id: 2, status: 'outside_current_claim_coverage', claims: [] },
    ],
  })
  expect(w.text()).toContain('需要复核 2')
  expect(w.text()).toContain('不在本轮论断覆盖范围 3')
  expect(w.text()).toContain('P1')
  w.unmount()
})
