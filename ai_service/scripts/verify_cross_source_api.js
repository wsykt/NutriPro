#!/usr/bin/env node
/**
 * 跨来源并列展示验收（docs/179）
 *
 * 验证：同一个候选挂两张不同来源的图，各自固定自己的证据版本；
 * 页面与导出都必须带「不可定量比較」声明；撤回其中一个不影响另一个。
 *
 * 用法：
 *   node ai_service/scripts/verify_cross_source_api.js \
 *     --setup test_results/s9-cross-source/cross-source-setup.json \
 *     --out test_results/s9-page
 */

const fs = require('fs')
const path = require('path')
const crypto = require('crypto')

const PW = process.env.PLAYWRIGHT_CORE
  || 'C:/Users/13425/AppData/Local/Temp/pw/node_modules/playwright-core'
const EDGE = process.env.EDGE_PATH
  || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe'
const { chromium } = require(PW)

function argOf(name, fallback) {
  const i = process.argv.indexOf('--' + name)
  return i > -1 && process.argv[i + 1] ? process.argv[i + 1] : fallback
}
const SETUP_PATH = argOf('setup', 'test_results/s9-cross-source/cross-source-setup.json')
const BACK = argOf('back', 'http://127.0.0.1:18082')
const FRONT = argOf('front', 'http://127.0.0.1:5174')
const OUT = argOf('out', 'test_results/s9-page')
const S = JSON.parse(fs.readFileSync(SETUP_PATH, 'utf8'))

const sha256 = b => crypto.createHash('sha256').update(b).digest('hex')
const readB64 = p => fs.readFileSync(p).toString('base64')
const results = []
const check = (name, ok, detail = '') => {
  results.push({ check: name, pass: !!ok, detail })
  console.log(`  ${ok ? '✓' : '✗'} ${name}${detail ? ' — ' + detail : ''}`)
}

const MOTHER = (
  '【#ALL_INTRO#】\n膳食纤维摄入不足是常见的营养问题。本文梳理其作用、需求量与食物来源。\n' +
  '【#COMMON#】\n膳食纤维可增加粪便体积、促进肠道蠕动。成人每日推荐摄入25-30g。' +
  '全谷物、蔬菜、水果与坚果是主要来源。\n' +
  '【#DEEP_PLUS#】\n不同蔬菜的膳食纤维含量差异明显，同一营养素在不同食物上的数值跨度可达数倍。\n' +
  '【#DEBATE_ZONE#】\n关于「高纤维食物是否更值得吃」，现有证据只支持「含量更高」，' +
  '并不直接等于「更健康」，还需考虑摄入量、烹饪方式与个体耐受。\n' +
  '【#CONCLUDE_FAST#】\n每日25-30g，优先全谷物与蔬菜。\n' +
  '【#CONCLUDE_DEEP#】\n含量差异不等于健康差异，应结合摄入量与整体膳食结构判断。\n' +
  '【#CONCLUDE_ALL#】\n把膳食纤维当作「需要吃够的量」，而不是「越高越好的指标」。\n' +
  '【#META#】\n标题：膳食纤维与肠道健康\n受众：普通人群\n' +
  '【#REF_LIST#】\n[1] World Health Organization. Healthy diet. 2020.\n' +
  '[2] 中国营养学会. 中国居民膳食指南2022. 2022.\n'
)

async function api(method, urlPath, token, body) {
  const headers = { Authorization: 'Bearer ' + token }
  if (body !== undefined) headers['Content-Type'] = 'application/json'
  const r = await fetch(BACK + urlPath, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body)
  })
  const text = await r.text()
  let data
  try { data = JSON.parse(text) } catch (e) { data = text }
  return { status: r.status, data }
}

async function loginOnce(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
  const page = await ctx.newPage()
  await page.goto(FRONT + '/#/login', { waitUntil: 'load' })
  await page.fill('input[placeholder="请输入用户名"]', 'admin')
  await page.click('input[placeholder="请输入密码"]')
  await page.fill('input[placeholder="请输入密码"]', S.adminPassword)
  await page.click('button[type="submit"]')
  await page.waitForTimeout(3000)
  const storage = await page.evaluate(() => {
    const o = {}
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      o[k] = localStorage.getItem(k)
    }
    return o
  })
  const token = storage.user_token || storage.token
  await ctx.close()
  if (!token) throw new Error('登录后没拿到 token')
  return { token, storage }
}

async function candidatePage(browser, session) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 2 })
  await ctx.addInitScript(store => {
    Object.entries(store).forEach(([k, v]) => localStorage.setItem(k, v))
  }, session.storage)
  const page = await ctx.newPage()
  await page.goto(FRONT + '/#/admin?tab=articles', { waitUntil: 'load' })
  await page.waitForTimeout(2800)
  const row = page.locator('tr', {
    has: page.locator('td.small.dim', { hasText: new RegExp('^' + S.articleId + '$') })
  }).first()
  await row.locator('button', { hasText: '候选稿' }).click()
  await page.waitForTimeout(3200)
  return { ctx, page }
}

async function measure(page, file = "candidate-cross-source.png") {
  const el = page.locator('.cand-chart').first()
  if (await el.count()) {
    await el.scrollIntoViewIfNeeded()
    await page.waitForTimeout(450)
    await el.screenshot({ path: path.join(OUT, file) })
  }
  return page.evaluate(() => {
    const root = document.querySelector('.cand-chart')
    if (!root) return null
    const note = root.querySelector('.cand-chart-cross')
    const items = Array.from(root.querySelectorAll('.cand-chart-item'))
    return {
      items: items.length,
      note: note ? note.innerText : '',
      blocks: items.map(it => ({
        chartId: (it.querySelector('h4') || {}).innerText || '',
        hasImg: !!it.querySelector('.cand-chart-frame img'),
        imgLoaded: (() => { const i = it.querySelector('.cand-chart-frame img'); return i ? i.naturalWidth > 0 : false })(),
        captionLines: it.querySelectorAll('.cand-chart-caption li').length,
        rows: it.querySelectorAll('.cand-chart-table tbody tr').length,
        blocked: !!it.querySelector('.cand-chart-blocked'),
        text: it.innerText
      })),
      docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      text: root.innerText
    }
  })
}

async function assetDigest(token, candidateId, chartId) {
  const r = await fetch(
    `${BACK}/api/articles/${S.articleId}/candidates/${candidateId}/chart/asset?chartId=${encodeURIComponent(chartId)}`,
    { headers: { Authorization: 'Bearer ' + token } })
  if (!r.ok) return { ok: false, status: r.status }
  return { ok: true, sha256: sha256(Buffer.from(await r.arrayBuffer())) }
}

;(async () => {
  fs.mkdirSync(OUT, { recursive: true })
  const sources = S.sources.map(s => ({
    ...s,
    ev: JSON.parse(fs.readFileSync(s.evidencePath, 'utf8')),
    pngSha: sha256(fs.readFileSync(s.pngPath))
  }))

  const assessment = JSON.parse(fs.readFileSync(S.assessmentPath, 'utf8'))
  const browser = await chromium.launch({ executablePath: EDGE, headless: true })
  const session = await loginOnce(browser)
  const token = session.token

  // ---------------- 1. 注册两份独立证据
  console.log('\n[1] 注册两份独立来源证据')
  for (const s of sources) {
    const r = await api('POST', '/api/charts/evidence', token,
      { payload: s.ev, assetBase64: readB64(s.pngPath) })
    check(`注册 ${s.side} 证据`, r.status === 200, r.data.status || '')
    check(`${s.side} 摘要与文件一致`, s.ev.chart.png.sha256 === s.pngSha,
      s.pngSha.slice(0, 12))
  }

  // ---------------- 2. 同一候选挂两张图
  console.log('\n[2] 同一候选 attach 两张不同 chartId')
  let r = await api('POST', `/api/articles/${S.articleId}/candidates`, token, { response: MOTHER })
  const candidateId = (r.data && (r.data.id || r.data.candidateId)) || null
  check('建候选成功', !!candidateId, `id=${candidateId}`)
  if (!candidateId) { await browser.close(); process.exit(1) }

  const chartPath = `/api/articles/${S.articleId}/candidates/${candidateId}/chart`
  for (const s of sources) {
    r = await api('POST', chartPath, token,
      { chartId: s.chartId, evidenceDigest: s.ev.evidenceDigest,
        evidenceVersion: s.ev.evidenceVersion })
    check(`附加 ${s.side} 引用`, r.status === 200, r.data.status || '')
  }

  const view = (await api('GET', chartPath, token)).data
  check('view 返回 2 张图', view.chartCount === 2, String(view.chartCount))
  for (const s of sources) {
    const block = view.charts.find(c => c.chartId === s.chartId)
    check(`${s.side} 固定摘要正确`, !!block && block.evidenceDigest === s.ev.evidenceDigest)
    check(`${s.side} 图注 ${s.expectedCaptionLines} 行`,
      !!block && Object.keys(block.caption || {}).length === s.expectedCaptionLines,
      block ? String(Object.keys(block.caption || {}).length) : '')
    check(`${s.side} 记录 ${s.expectedRecords} 条`,
      !!block && (block.records || []).length === s.expectedRecords,
      block ? String((block.records || []).length) : '')
    const a = await assetDigest(token, candidateId, s.chartId)
    check(`${s.side} 图资源是自己的 PNG`, a.ok && a.sha256 === s.pngSha,
      a.ok ? a.sha256.slice(0, 12) : 'HTTP ' + a.status)
  }

  // ---------------- 3. 页面：两块 + 不可比较声明
  console.log('\n[3] 页面：两块独立展示 + 不可比较声明')
  let { ctx, page } = await candidatePage(browser, session)
  let m = await measure(page)
  check('页面有 2 个图表块', m && m.items === 2, String(m && m.items))
  check('显示跨来源提示', m && /不可定量比較/.test(m.note), m && m.note.slice(0, 34))
  check('提示含四项否定式', m && ['不取平均', '不取最高', '不取差值', '不合併補值']
    .every(w => m.note.includes(w)))
  check('两块都显示自己的图', m && m.blocks.every(b => b.imgLoaded),
    m ? m.blocks.map(b => b.imgLoaded).join('/') : '')
  check('图注行数分别为 5 / 6', m &&
    m.blocks.map(b => b.captionLines).sort().join(',') === '5,6',
    m ? m.blocks.map(b => b.captionLines).join(',') : '')
  check('记录数分别为 6 / 5', m &&
    m.blocks.map(b => b.rows).sort().join(',') === '5,6',
    m ? m.blocks.map(b => b.rows).join(',') : '')
  check('页面无横向溢出', m && m.docOverflow <= 0, String(m && m.docOverflow))
  const positive = [
    /(?:TFDA|USDA)[^。\n]{0,20}(?:高於|低於|多於|少於|優於)/,
    /(?:平均|均值|合計)\s*[=＝:：]\s*\d/,
  ]
  check('无肯定式比较结论', m && !positive.some(re => re.test(m.text)))
  await ctx.close()

  // ---------------- 4. 导出：两张图 + 全量图注 + 声明
  console.log('\n[4] 导出：两张图、第 6 行图注、不可比较声明')
  const expR = await fetch(
    `${BACK}/api/articles/${S.articleId}/candidates/${candidateId}/export?title=${encodeURIComponent('膳食纤维与肠道健康')}`,
    { headers: { Authorization: 'Bearer ' + token } })
  const html = await expR.text()
  fs.writeFileSync(path.join(OUT, 'export-cross-source.html'), html)
  const imgs = [...html.matchAll(/src="data:image\/png;base64,([^"]+)"/g)].map(x => x[1])
  check('导出成功', expR.ok, 'HTTP ' + expR.status)
  check('导出含 2 张内联图', imgs.length === 2, String(imgs.length))
  check('导出的图分别是两份 PNG',
    imgs.length === 2 && sources.every(s =>
      imgs.some(b => sha256(Buffer.from(b, 'base64')) === s.pngSha)))
  check('导出含多图不可比较声明', /跨來源並列展示 · 不可定量比較/.test(html))
  // 修复点：以前写死 line1..line5，会丢掉 USDA 的 line6
  check('导出保留第 6 行图注', /與 TFDA 圖表不可比較/.test(html))
  check('导出含统计对象/派生值说明', /derivation=AS|分項求和/.test(html) ||
    /測定方法未核/.test(html))

  // ---------------- 5. 逐层对照表
  console.log('\n[5] 逐层对照表')
  const usage = assessment.layers.find(l => l.layer === '用途').usage
  check('7 层逐项判定', assessment.layers.length === 7, String(assessment.layers.length))
  check('身份未建立对应', assessment.layers[0].verdict.includes('未建立'))
  check('基准未对齐', assessment.layers.find(l => l.layer === '计量基准').verdict.includes('未對齊'))
  check('并列证据允许', usage.sideBySideEvidence === true)
  check('定量比较不允许', usage.quantitativeComparison === false)
  check('合并补值不允许', usage.imputation === false)
  check('排名不允许', usage.nutritionRanking === false)

  // ---------------- 6. 撤回其中一个，不影响另一个
  console.log('\n[6] 撤回 USDA 版：只阻断那一个')
  const usda = sources.find(s => s.side === 'usda')
  r = await api('POST', `/api/charts/${usda.chartId}/${usda.ev.evidenceDigest}/revoke`, token, {})
  check('撤回成功', r.status === 200, 'HTTP ' + r.status)
  ;({ ctx, page } = await candidatePage(browser, session))
  m = await measure(page, 'candidate-after-revoke.png')
  const tfdaBlock = m && m.blocks.find(b => /tfda/.test(b.chartId))
  const usdaBlock = m && m.blocks.find(b => b.blocked)
  check('TFDA 块仍显示图', !!tfdaBlock && tfdaBlock.imgLoaded)
  check('USDA 块显示证据不可用', !!usdaBlock)
  check('提示仍在（两块都列出）', m && /不可定量比較/.test(m.note))
  await ctx.close()

  await browser.close()
  const failed = results.filter(x => !x.pass)
  fs.writeFileSync(path.join(OUT, 'cross-source-verify.json'), JSON.stringify({
    chartIds: sources.map(s => s.chartId),
    digests: Object.fromEntries(sources.map(s => [s.side, s.ev.evidenceDigest])),
    candidateId, checks: results,
    passed: results.length - failed.length, total: results.length, allPass: !failed.length
  }, null, 2), 'utf8')
  console.log(`\n${results.length - failed.length}/${results.length} 通过`)
  process.exit(failed.length ? 1 : 0)
})().catch(err => { console.error(err); process.exit(1) })
