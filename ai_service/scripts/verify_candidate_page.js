#!/usr/bin/env node
/**
 * 候选页图表验收（通用版，docs/176）
 *
 * 从 docs/175 的一次性脚本提炼出来：期望值（图注行数、记录数、未核项数）
 * 与证据/图片路径都从 page-setup.json 读，**不把"5 行图注"写死在脚本里**，
 * 这样第二张图不用改代码就能复用。
 *
 * 用法：
 *   node ai_service/scripts/verify_candidate_page.js \
 *     --setup test_results/s6-page/page-setup.json \
 *     --front http://127.0.0.1:5174 --back http://127.0.0.1:18082 \
 *     --out test_results/s6-page
 */

const fs = require('fs')
const path = require('path')

const PW = process.env.PLAYWRIGHT_CORE
  || 'C:/Users/13425/AppData/Local/Temp/pw/node_modules/playwright-core'
const EDGE = process.env.EDGE_PATH
  || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe'
const { chromium } = require(PW)

function argOf(name, fallback) {
  const i = process.argv.indexOf('--' + name)
  return i > -1 && process.argv[i + 1] ? process.argv[i + 1] : fallback
}

const SETUP_PATH = argOf('setup', 'test_results/s5-frontend-page/page-setup.json')
const FRONT = argOf('front', 'http://127.0.0.1:5174')
const BACK = argOf('back', 'http://127.0.0.1:18082')
const OUT = argOf('out', path.dirname(SETUP_PATH))

const SETUP = JSON.parse(fs.readFileSync(SETUP_PATH, 'utf8'))
const results = []
const check = (name, ok, detail = '') => {
  results.push({ check: name, pass: !!ok, detail })
  console.log(`  ${ok ? '✓' : '✗'} ${name}${detail ? ' — ' + detail : ''}`)
}

async function loginOnce(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1440, height: 1000 } })
  const page = await ctx.newPage()
  await page.goto(FRONT + '/#/login', { waitUntil: 'load' })
  await page.fill('input[placeholder="请输入用户名"]', 'admin')
  // 密码框初始 readonly，聚焦后才可输入
  await page.click('input[placeholder="请输入密码"]')
  await page.fill('input[placeholder="请输入密码"]', SETUP.adminPassword)
  await page.click('button[type="submit"]')
  await page.waitForTimeout(3000)
  const storage = await page.evaluate(() => {
    const out = {}
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      out[k] = localStorage.getItem(k)
    }
    return out
  })
  const token = storage.user_token || storage.token
  await ctx.close()
  if (!token) throw new Error('登录后没拿到 token')
  return { token, storage }
}

async function openCandidatePage(browser, session, viewport) {
  const ctx = await browser.newContext({ viewport, deviceScaleFactor: 2 })
  await ctx.addInitScript(store => {
    Object.entries(store).forEach(([k, v]) => localStorage.setItem(k, v))
  }, session.storage)
  const page = await ctx.newPage()
  const errors = []
  page.on('pageerror', e => errors.push('pageerror: ' + e.message))
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
  await page.goto(FRONT + '/#/admin?tab=articles', { waitUntil: 'load' })
  await page.waitForTimeout(2800)
  const row = page.locator('tr', {
    has: page.locator('td.small.dim', { hasText: new RegExp('^' + SETUP.articleId + '$') })
  }).first()
  await row.locator('button', { hasText: '候选稿' }).click()
  await page.waitForTimeout(3000)
  return { ctx, page, errors }
}

async function measure(page) {
  return page.evaluate(() => {
    const el = document.querySelector('.cand-chart')
    if (!el) return null
    const img = el.querySelector('.cand-chart-frame img')
    const wrap = el.querySelector('.cand-chart-table-wrap')
    return {
      hasImg: !!img,
      imgLoaded: img ? img.naturalWidth > 0 : false,
      blocked: !!el.querySelector('.cand-chart-blocked'),
      blockedText: (el.querySelector('.cand-chart-blocked') || {}).innerText || '',
      captionLines: el.querySelectorAll('.cand-chart-caption li').length,
      captionText: Array.from(el.querySelectorAll('.cand-chart-caption li')).map(n => n.innerText),
      unknownCount: el.querySelectorAll('.cand-chart-unknowns dt').length,
      rows: el.querySelectorAll('.cand-chart-table tbody tr').length,
      firstLocator: (el.querySelector('.cand-chart-locator') || {}).innerText || '',
      versionNote: (el.querySelector('.cand-chart-version-note') || {}).innerText || '',
      tableNote: (el.querySelector('.cand-chart-table-note') || {}).innerText || '',
      docOverflow: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      frameScroll: (() => { const f = el.querySelector('.cand-chart-frame'); return f ? [f.scrollWidth, f.clientWidth] : null })(),
      tableScroll: wrap ? [wrap.scrollWidth, wrap.clientWidth] : null,
      scrollHint: (() => { const h = el.querySelector('.cand-chart-scroll-hint'); return h ? getComputedStyle(h).display : null })(),
      fullText: el.innerText
    }
  })
}

;(async () => {
  fs.mkdirSync(OUT, { recursive: true })
  const browser = await chromium.launch({ executablePath: EDGE, headless: true })
  const session = await loginOnce(browser)
  const token = session.token
  console.log(`已登录（${SETUP.chartId} / ${SETUP.analyte} / 期望 ${SETUP.expectedCaptionLines} 行图注、${SETUP.expectedRecords} 条记录）`)

  // ============ 1. 桌面 ============
  console.log('\n[1] 桌面 1440：图、图注、未核项、来源定位')
  let { ctx, page, errors } = await openCandidatePage(browser, session, { width: 1440, height: 1000 })
  let m = await measure(page)
  check('图表块存在', !!m)
  check('图已加载', m && m.imgLoaded)
  check(`图注 ${SETUP.expectedCaptionLines} 行`, m && m.captionLines === SETUP.expectedCaptionLines, String(m && m.captionLines))
  check(`未核项 ${SETUP.expectedUnknowns} 项`, m && m.unknownCount === SETUP.expectedUnknowns, String(m && m.unknownCount))
  check(`来源记录 ${SETUP.expectedRecords} 行`, m && m.rows === SETUP.expectedRecords, String(m && m.rows))
  check('保留原始行号定位', m && /第 \d+ 行/.test(m.firstLocator), m && m.firstLocator.slice(0, 44))
  check('页面无横向溢出', m && m.docOverflow <= 0, String(m && m.docOverflow))
  check('表格说明与图中同源', m && /同源/.test(m.tableNote), m && m.tableNote.slice(0, 24))
  await page.locator('.cand-chart').first().scrollIntoViewIfNeeded()
  await page.waitForTimeout(500)
  await page.locator('.cand-chart').first().screenshot({ path: path.join(OUT, 'chart-block-desktop.png') })
  await page.screenshot({ path: path.join(OUT, 'page-desktop.png') })

  // ============ 2. 刷新 ============
  console.log('\n[2] 刷新后仍一致')
  await page.reload({ waitUntil: 'load' })
  await page.waitForTimeout(2500)
  const row2 = page.locator('tr', {
    has: page.locator('td.small.dim', { hasText: new RegExp('^' + SETUP.articleId + '$') })
  }).first()
  await row2.locator('button', { hasText: '候选稿' }).click()
  await page.waitForTimeout(3000)
  const m2 = await measure(page)
  check('刷新后仍有图', m2 && m2.imgLoaded)
  check('刷新后图注行数一致', m2 && m2.captionLines === SETUP.expectedCaptionLines, String(m2 && m2.captionLines))
  check('刷新后未核项一致', m2 && m2.unknownCount === SETUP.expectedUnknowns, String(m2 && m2.unknownCount))
  await ctx.close()

  // ============ 3. 手机 ============
  console.log('\n[3] 手机 390：不溢出、可滑动')
  ;({ ctx, page, errors } = await openCandidatePage(browser, session, { width: 390, height: 844 }))
  m = await measure(page)
  check('手机端图已加载', m && m.imgLoaded)
  check('页面无横向溢出', m && m.docOverflow <= 0, `溢出 ${m && m.docOverflow}px`)
  check('图表容器内可滑动', m && m.frameScroll && m.frameScroll[0] > m.frameScroll[1],
    m ? `图 ${m.frameScroll[0]} / 容器 ${m.frameScroll[1]}` : '')
  check('显示滑动提示', m && m.scrollHint === 'block')
  check('表格在容器内滑动', m && m.tableScroll && m.tableScroll[0] >= m.tableScroll[1],
    m ? `表 ${m.tableScroll[0]} / 容器 ${m.tableScroll[1]}` : '')
  await page.locator('.cand-chart').first().scrollIntoViewIfNeeded()
  await page.waitForTimeout(500)
  await page.locator('.cand-chart').first().screenshot({ path: path.join(OUT, 'chart-block-mobile.png') })
  await page.screenshot({ path: path.join(OUT, 'page-mobile.png') })
  await ctx.close()

  // ============ 4. 导出 ============
  console.log('\n[4] 导出：图与说明一起带走')
  const expUrl = `${BACK}/api/articles/${SETUP.articleId}/candidates/${SETUP.candidateId}/export?title=${encodeURIComponent('膳食纤维与肠道健康')}`
  const expRes = await fetch(expUrl, { headers: { Authorization: 'Bearer ' + token } })
  const html = await expRes.text()
  fs.writeFileSync(path.join(OUT, 'export.html'), html)
  check('导出成功', expRes.ok, 'HTTP ' + expRes.status)
  check('导出含内联图', /src="data:image\/png;base64,/.test(html))
  check('导出含误差棒说明', html.includes('不是信賴區間') || html.includes('不是置信区间'))
  check('导出含未核项', /測定方法未核|测定方法未核/.test(html))
  check('导出含原始行号', /第 \d+ 行/.test(html))
  const ectx = await browser.newContext({ viewport: { width: 1440, height: 1000 }, deviceScaleFactor: 2 })
  const epage = await ectx.newPage()
  await epage.goto('file:///' + path.resolve(OUT, 'export.html').replace(/\\/g, '/'), { waitUntil: 'load' })
  await epage.waitForTimeout(600)
  await epage.screenshot({ path: path.join(OUT, 'export-page.png') })
  await ectx.close()

  // ============ 5. 新版本只提示 ============
  console.log('\n[5] 注册新版本后：旧引用仍有效，只提示')
  const evidence = JSON.parse(fs.readFileSync(SETUP.evidencePath, 'utf8'))
  const asset = fs.readFileSync(SETUP.chartPngPath).toString('base64')

  // 摘要**只由 Python 算**：JS 的 JSON.stringify(46.0) 得到 "46"，
  // 与 Python 的 "46.0" 不同 —— 跨语言重算在整数型浮点上必然漂移。
  // 变体由 ai_service/scripts/evidence_variant.py 预先生成。
  if (!SETUP.variantPath || !fs.existsSync(SETUP.variantPath)) {
    check('新版本证据包已准备', false, '缺少 variantPath（用 evidence_variant.py 生成）')
  }
  const v2 = JSON.parse(fs.readFileSync(SETUP.variantPath, 'utf8'))
  check('新版本摘要与原版本不同', v2.evidenceDigest !== evidence.evidenceDigest,
    v2.evidenceVersion + ' ' + v2.evidenceDigest.slice(0, 12) + '…')
  const reg2 = await fetch(BACK + '/api/charts/evidence', {
    method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
    body: JSON.stringify({ payload: v2, assetBase64: asset })
  })
  const reg2body = await reg2.json()
  check('登记新版本 1.0.1', reg2.ok, reg2body.status || reg2body.message || '')

  ;({ ctx, page, errors } = await openCandidatePage(browser, session, { width: 1440, height: 1000 }))
  const m6 = await measure(page)
  check('旧引用仍展示图', m6 && m6.imgLoaded)
  check(`仍引用原版本 ${SETUP.evidenceVersion}`, m6 && m6.fullText.includes(SETUP.evidenceVersion))
  check('提示存在新版本', m6 && /更新的证据版本/.test(m6.versionNote), m6 && m6.versionNote.slice(0, 46))
  check('未自动替换（图注仍是原版）', m6 && !m6.captionText.join('').includes('1.0.1 修订'))
  await page.locator('.cand-chart-head').first().scrollIntoViewIfNeeded()
  await page.waitForTimeout(500)
  await page.screenshot({ path: path.join(OUT, 'version-note-viewport.png') })
  const consoleErrs = errors.filter(e => !/404|favicon/i.test(e))
  check('无脚本错误', consoleErrs.length === 0, consoleErrs.slice(0, 2).join(' | '))
  await ctx.close()

  // ============ 6. 撤回 → 阻断 ============
  console.log('\n[6] 撤回证据后：明确提示，不出裸图')
  const rev = await fetch(`${BACK}/api/charts/${SETUP.chartId}/${SETUP.evidenceDigest}/revoke`,
    { method: 'POST', headers: { Authorization: 'Bearer ' + token } })
  check('撤回成功', rev.ok, 'HTTP ' + rev.status)
  ;({ ctx, page, errors } = await openCandidatePage(browser, session, { width: 1440, height: 1000 }))
  const m5 = await measure(page)
  check('显示阻断而非图', m5 && m5.blocked && !m5.hasImg)
  check('阻断原因明确', m5 && /撤回/.test(m5.blockedText), m5 && m5.blockedText.split('\n')[0])
  check('阻断时不显示图注', m5 && m5.captionLines === 0, String(m5 && m5.captionLines))
  check('说明撤回为终态', m5 && /撤回是终态/.test(m5.fullText))
  await page.locator('.cand-chart').first().scrollIntoViewIfNeeded()
  await page.waitForTimeout(500)
  await page.locator('.cand-chart').first().screenshot({ path: path.join(OUT, 'chart-block-blocked.png') })
  await ctx.close()

  await browser.close()
  const failed = results.filter(r => !r.pass)
  fs.writeFileSync(path.join(OUT, 'page-verify.json'), JSON.stringify({
    chartId: SETUP.chartId, analyte: SETUP.analyte,
    pageUrl: FRONT + '/#/admin?tab=articles', setup: SETUP,
    checks: results, passed: results.length - failed.length, total: results.length,
    allPass: failed.length === 0
  }, null, 2), 'utf8')
  console.log(`\n${results.length - failed.length}/${results.length} 通过`)
  process.exit(failed.length ? 1 : 0)
})().catch(err => { console.error(err); process.exit(1) })
