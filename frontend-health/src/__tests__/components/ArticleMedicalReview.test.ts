import { mount } from '@vue/test-utils'
import { expect, it } from 'vitest'
import ArticleMedicalReview from '@/components/admin/ArticleMedicalReview.vue'
function wrap(review: unknown) {
  return mount(ArticleMedicalReview, { props: { reportJson: JSON.stringify({ aiValidation: { medical_interpretation_review: review } }) } })
}
const base = { configured: true, findings: [], source_issues: [], reference_issues: [] }
it('缺记录、坏JSON与未覆盖主题不显示零风险', () => {
  for (const reportJson of ['{}', '{bad']) {
    const w = mount(ArticleMedicalReview, { props: { reportJson } })
    expect(w.text()).toContain('尚无可用'); expect(w.text()).not.toContain('定向提示 0'); w.unmount()
  }
  const w = wrap({ configured: false }); expect(w.text()).toContain('尚未配置'); w.unmount()
})
it('格式不完整不伪装成零提示', () => {
  for (const findings of [null, {}, [null], [{ code: 'risk' }]]) {
    const w = wrap({ ...base, findings }); expect(w.text()).toContain('格式不完整'); expect(w.text()).not.toContain('定向提示 0'); w.unmount()
  }
})
it('零提示明确保留专业复核和母稿范围', () => {
  const w = wrap(base)
  expect(w.text()).toContain('定向提示 0'); expect(w.text()).toContain('不代表全文医学审核通过')
  expect(w.text()).toContain('可能不在当前篇幅中'); expect(w.find('button').exists()).toBe(false); w.unmount()
})
it('展示原句、原因、定位和安全来源链接，HTML保持文本', () => {
  const w = wrap({ ...base, findings: [{ code: 'meal_split_arithmetic_mismatch', text: '<img src=x onerror=alert(1)>', reason: '算术需要复核', article_start: 12, article_end: 42, source_pmid: '28642676' }] })
  expect(w.text()).toContain('餐次分摊算术不一致'); expect(w.text()).toContain('算术需要复核')
  expect(w.text()).toContain('12–42'); expect(w.find('img').exists()).toBe(false)
  expect(w.get('a').attributes('href')).toBe('https://pubmed.ncbi.nlm.nih.gov/28642676/'); w.unmount()
})
it('冲突记录被保留且不生成恶意链接', () => {
  const w = wrap({ ...base, source_issues: [{ code: 'conflicting_source_contents', pmid: '42867412' }], reference_issues: [{ code: 'ambiguous_reference_identity', reference: '2' }], findings: [{ code: 'unknown_rule', text: '原句', reason: '待核对', source_pmid: 'javascript:alert(1)' }] })
  expect(w.text()).toContain('来源冲突 1'); expect(w.text()).toContain('引文身份问题 1')
  expect(w.text()).toContain('未合并使用'); expect(w.text()).toContain('引文 [2]'); expect(w.find('a').exists()).toBe(false); w.unmount()
})
