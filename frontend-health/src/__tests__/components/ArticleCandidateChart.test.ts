import { mount, flushPromises } from '@vue/test-utils'
import { beforeEach, afterEach, it, expect, vi } from 'vitest'
import ArticleCandidateChart from '@/components/admin/ArticleCandidateChart.vue'
import { api } from '@/api'

vi.mock('@/api', () => ({ api: { article: {
  candidateChart: vi.fn(),
  candidateChartAsset: vi.fn(async () => new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' }))
} } }))

/** 一条"正常态"的证据块，字段与后端 GET .../chart 对齐 */
function okChart(overrides: Record<string, any> = {}) {
  return {
    chartId: 'chart-tfda-fiber-veg-6',
    evidenceDigest: '4f0e4a88e70fc0cf0667ca6a1082f030917fda8e206e367ffcf2501ccbf7a42f',
    evidenceVersion: '1.0.0',
    attachedAt: '2026-11-03T12:54:39.886',
    status: 'ok',
    blocked: false,
    caption: {
      line1: '誤差棒表示來源提供的標準差，不是信賴區間；樣本數按來源紀錄展示。',
      line2: '原始樣品狀態：生（來源「內容物描述」明示）；前處理各不相同（去皮／去根部／去粗莖等）。',
      line3: '基準：每100克含量。測定方法未核，本圖展示來源所報數值，不推斷六條同方法。',
      line4: '「每100克」是否按可食部計，來源未明示。n ≥ 3 為選樣條件，不代表資料品質已通過。',
      line5: '排序按整合編號固定，不是營養高低排名。'
    },
    unknowns: {
      method: { status: 'unverified', statement: '測定方法未核，本圖展示來源所報數值' },
      edibleBasis: { status: 'unclear', statement: '「每100克含量」是否按可食部計，來源未明示' },
      samplingYear: { status: 'unclear', statement: '本批 6 條名稱中無取樣年份' },
      standardDeviation: { status: 'partially_understood', statement: '計算方式未文件化' }
    },
    records: [
      { foodId: 'E0100101', name: '牛蒡', lineNumber: 116528,
        locator: '20_2.csv 第 116528 行（整合編號=E0100101，分析項=膳食纖維）',
        valuePer100g: 5.1, unit: 'g', sampleCount: 3, standardDeviation: 1.4,
        sampleState: '生', preparation: '去皮,混合均勻打碎' }
    ],
    source: {
      datasetId: 'tw-tfda',
      datasetLabel: '食品營養成分資料集（衛生福利部食品藥物管理署）',
      file: '20_2.csv',
      sha256: '8f6ce23302a929326786824e988c1a874811e01cc71a3f169dee97d6173d414b',
      bytes: 66523804,
      versionNote: '來源入口未標明發布版次；以檔案內容摘要定版'
    },
    assetUrl: '/api/articles/93/candidates/1/chart/asset?chartId=chart-tfda-fiber-veg-6',
    assetSha256: '5c11bf1aeea54f25a8463a6636cf659414ec80bdd09b2b583f8f19ad481544f9',
    otherVersionsExist: 0,
    ...overrides
  }
}

function blockedChart(status: string, reason: string, overrides: Record<string, any> = {}) {
  // 阻断态**没有** caption / records / assetUrl —— 后端就是这样返回的
  return {
    chartId: 'chart-tfda-fiber-veg-6',
    evidenceDigest: '4f0e4a88e70fc0cf0667ca6a1082f030917fda8e206e367ffcf2501ccbf7a42f',
    evidenceVersion: '1.0.0',
    status,
    blocked: true,
    reason,
    otherVersionsExist: 0,
    ...overrides
  }
}

function mountChart() {
  return mount(ArticleCandidateChart, { props: { articleId: 93, candidateId: 1 } })
}

beforeEach(() => {
  // clearAllMocks **不会**清掉上一个用例设的 mockRejectedValue，
  // 所以每个用例都要显式给默认实现，否则会串味
  vi.clearAllMocks()
  ;(api.article.candidateChartAsset as any).mockResolvedValue(
    new Blob([new Uint8Array([137, 80, 78, 71])], { type: 'image/png' }))
  // happy-dom 不实现 object URL；这里只验证"有没有去取资源"
  ;(globalThis.URL as any).createObjectURL = vi.fn(() => 'blob:mock-chart')
  ;(globalThis.URL as any).revokeObjectURL = vi.fn()
})

afterEach(() => { vi.restoreAllMocks() })

it('正常态展示图、图注、未核项与来源定位', async () => {
  ;(api.article.candidateChart as any).mockResolvedValue({ charts: [okChart()], chartCount: 1 })
  const wrapper = mountChart()
  await flushPromises()

  expect(api.article.candidateChart).toHaveBeenCalledWith(93, 1)
  expect(api.article.candidateChartAsset).toHaveBeenCalledTimes(1)

  // 图
  const img = wrapper.find('.cand-chart-frame img')
  expect(img.exists()).toBe(true)
  expect(img.attributes('src')).toBe('blob:mock-chart')

  // 图注五行一条都不能少
  const caption = wrapper.findAll('.cand-chart-caption li')
  expect(caption).toHaveLength(5)
  expect(caption[0].text()).toContain('不是信賴區間')
  expect(wrapper.text()).toContain('不推斷六條同方法')
  expect(wrapper.text()).toContain('不是營養高低排名')

  // 未核项：逐项列出并标状态
  expect(wrapper.text()).toContain('測定方法')
  expect(wrapper.text()).toContain('未核')
  expect(wrapper.text()).toContain('可食部口径')
  expect(wrapper.text()).toContain('未明确')

  // 来源定位
  expect(wrapper.text()).toContain('20_2.csv 第 116528 行')
  expect(wrapper.text()).toContain('查看來源')
  expect(wrapper.text()).toContain('tw-tfda')
  wrapper.unmount()
})

it('撤回态显示明确原因，且不渲染任何图', async () => {
  ;(api.article.candidateChart as any).mockResolvedValue({
    charts: [blockedChart('evidence_revoked', '该证据已被撤回，不再展示')], chartCount: 1
  })
  const wrapper = mountChart()
  await flushPromises()

  expect(wrapper.find('.cand-chart-frame img').exists()).toBe(false)
  expect(wrapper.text()).toContain('证据不可用')
  expect(wrapper.text()).toContain('该证据已被撤回')
  // 不因为没有图就去取资源
  expect(api.article.candidateChartAsset).not.toHaveBeenCalled()
  // 引用的版本仍要记下来，便于追溯
  expect(wrapper.text()).toContain('4f0e4a88e70f')
  wrapper.unmount()
})

it.each([
  ['evidence_missing', '固定证据版本不存在'],
  ['payload_tampered', '证据内容与登记摘要不符'],
  ['asset_mismatch', '图表资源与登记摘要不符']
])('%s 也走阻断，不显示裸图', async (status, label) => {
  ;(api.article.candidateChart as any).mockResolvedValue({
    charts: [blockedChart(status, '校验失败')], chartCount: 1
  })
  const wrapper = mountChart()
  await flushPromises()
  expect(wrapper.find('img').exists()).toBe(false)
  expect(wrapper.text()).toContain(label)
  wrapper.unmount()
})

it('存在新版本只提示，不自动换图', async () => {
  ;(api.article.candidateChart as any).mockResolvedValue({
    charts: [okChart({ otherVersionsExist: 2 })], chartCount: 1
  })
  const wrapper = mountChart()
  await flushPromises()

  expect(wrapper.text()).toContain('2 个更新的证据版本')
  expect(wrapper.text()).toContain('未自动替换')
  // 仍是附加时固定的那一版
  expect(wrapper.text()).toContain('1.0.0')
  expect(wrapper.find('.cand-chart-frame img').exists()).toBe(true)
  wrapper.unmount()
})

it('资源取不到时降级为阻断，而不是留一张空白图', async () => {
  ;(api.article.candidateChart as any).mockResolvedValue({ charts: [okChart()], chartCount: 1 })
  ;(api.article.candidateChartAsset as any).mockRejectedValue(new Error('404'))
  const wrapper = mountChart()
  await flushPromises()

  expect(wrapper.find('.cand-chart-frame img').exists()).toBe(false)
  expect(wrapper.text()).toContain('证据不可用')
  expect(wrapper.text()).toContain('图表资源无法读取')
  wrapper.unmount()
})

it('未附加图表时说清楚，不留空白', async () => {
  ;(api.article.candidateChart as any).mockResolvedValue({ charts: [], chartCount: 0 })
  const wrapper = mountChart()
  await flushPromises()
  expect(wrapper.text()).toContain('尚未附加图表')
  expect(api.article.candidateChartAsset).not.toHaveBeenCalled()
  wrapper.unmount()
})

it('接口失败显示错误，不假装没有图表', async () => {
  ;(api.article.candidateChart as any).mockRejectedValue({ response: { data: { message: '证据服务不可用' } } })
  const wrapper = mountChart()
  await flushPromises()
  expect(wrapper.text()).toContain('读取失败')
  expect(wrapper.text()).toContain('证据服务不可用')
  expect(wrapper.text()).not.toContain('尚未附加图表')
  wrapper.unmount()
})

it('禁用措辞不得出现在页面上', async () => {
  ;(api.article.candidateChart as any).mockResolvedValue({ charts: [okChart()], chartCount: 1 })
  const wrapper = mountChart()
  await flushPromises()
  const text = wrapper.text()
  for (const banned of ['牛蒡纤维最高', '最健康', '膳食纤维含量排名第一']) {
    expect(text).not.toContain(banned)
  }
  wrapper.unmount()
})

it('卸载时释放 object URL，不泄漏 blob', async () => {
  ;(api.article.candidateChart as any).mockResolvedValue({ charts: [okChart()], chartCount: 1 })
  const wrapper = mountChart()
  await flushPromises()
  wrapper.unmount()
  expect((globalThis.URL as any).revokeObjectURL).toHaveBeenCalledWith('blob:mock-chart')
})


// ---------------------------------------------------------------- 跨来源并列（docs/179）

function secondSourceChart() {
  const chart = okChart()
  return {
    ...chart,
    chartId: 'chart-usda-fiber-foundation-5',
    evidenceDigest: '6'.repeat(64),
    records: [{ ...chart.records[0], foodId: '321358', name: 'Hummus, commercial',
                lineNumber: 0, locator: 'FoodData_Central...json FoundationFoods[0]',
                sampleState: '未声明', preparation: '未声明' }],
    caption: { line1: '本圖無誤差棒：來源未提供標準差。' },
  }
}

it('多来源并列时显示"不可定量比较"提示', async () => {
  ;(api.article.candidateChart as any).mockResolvedValue({
    charts: [okChart(), secondSourceChart()], chartCount: 2
  })
  const wrapper = mountChart()
  await flushPromises()

  const note = wrapper.find('[data-test="cross-source-note"]')
  expect(note.exists()).toBe(true)
  expect(note.text()).toContain('不可定量比較')
  expect(note.text()).toContain('不取平均')
  expect(note.text()).toContain('不合併補值')
  expect(wrapper.findAll('.cand-chart-item')).toHaveLength(2)
  wrapper.unmount()
})

it('单张图不显示跨来源提示', async () => {
  ;(api.article.candidateChart as any).mockResolvedValue({
    charts: [okChart()], chartCount: 1
  })
  const wrapper = mountChart()
  await flushPromises()
  expect(wrapper.find('[data-test="cross-source-note"]').exists()).toBe(false)
  wrapper.unmount()
})
