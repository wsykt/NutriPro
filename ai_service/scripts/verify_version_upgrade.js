#!/usr/bin/env node
/**
 * 显式换版验收（docs/177）
 *
 * 要证明的不是"能出新版本"，而是四件事：
 *   1. 新版本出现后，旧候选**仍然显示旧图**，只多一个提示
 *   2. 换图必须 **显式 attach**，不存在自动跳到最新版的路径
 *   3. 换版后图、摘要、导出全部跟着变，且旧版本记录仍在库里
 *   4. 撤回新版本后，可以显式回退到旧版本 —— 版本并存，不是覆盖
 *
 * 同时守住不可变性：用旧 digest 装新内容必须被拒。
 *
 * 用法：
 *   node ai_service/scripts/verify_version_upgrade.js \
 *     --setup test_results/s7-page/upgrade-setup.json \
 *     --out test_results/s7-page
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

const SETUP_PATH = argOf('setup', 'test_results/s7-page/upgrade-setup.json')
const BACK = argOf('back', 'http://127.0.0.1:18082')
const FRONT = argOf('front', 'http://127.0.0.1:5174')
const OUT = argOf('out', path.dirname(SETUP_PATH))
const S = JSON.parse(fs.readFileSync(SETUP_PATH, 'utf8'))

const sha256 = buf => crypto.createHash('sha256').update(buf).digest('hex')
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
  await page.click('input[placeholder="请输入密码"]')   // 初始 readonly，聚焦后可输入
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
  await page.waitForTimeout(3000)
  return { ctx, page }
}

async function snapshot(page, file) {
  const el = page.locator('.cand-chart').first()
  if (await el.count()) {
    await el.scrollIntoViewIfNeeded()
    await page.waitForTimeout(450)
    await el.screenshot({ path: path.join(OUT, file) })
  }
  return page.evaluate(() => {
    const el = document.querySelector('.cand-chart')
    if (!el) return null
    const img = el.querySelector('.cand-chart-frame img')
    const note = el.querySelector('.cand-chart-version-note')
    return {
      hasImg: !!img,
      blocked: !!el.querySelector('.cand-chart-blocked'),
      blockedText: (el.querySelector('.cand-chart-blocked') || {}).innerText || '',
      captionLines: el.querySelectorAll('.cand-chart-caption li').length,
      versionNote: note ? note.innerText : '',
      text: el.innerText
    }
  })
}

/** 取候选当前实际提供的图资源并算摘要 —— 用来确认"图真的换了/没换" */
async function assetDigest(token, candidateId, chartId) {
  const r = await fetch(
    `${BACK}/api/articles/${S.articleId}/candidates/${candidateId}/chart/asset?chartId=${encodeURIComponent(chartId)}`,
    { headers: { Authorization: 'Bearer ' + token } })
  if (!r.ok) return { ok: false, status: r.status }
  const buf = Buffer.from(await r.arrayBuffer())
  return { ok: true, status: r.status, sha256: sha256(buf) }
}

;(async () => {
  fs.mkdirSync(OUT, { recursive: true })
  const oldEv = JSON.parse(fs.readFileSync(S.oldEvidencePath, 'utf8'))
  const newEv = JSON.parse(fs.readFileSync(S.newEvidencePath, 'utf8'))
  const oldSha = sha256(fs.readFileSync(S.oldPngPath))
  const newSha = sha256(fs.readFileSync(S.newPngPath))

  console.log(`旧 ${S.oldVersion} digest=${oldEv.evidenceDigest.slice(0, 12)}… png=${oldSha.slice(0, 12)}…`)
  console.log(`新 ${S.newVersion} digest=${newEv.evidenceDigest.slice(0, 12)}… png=${newSha.slice(0, 12)}…`)

  const browser = await chromium.launch({ executablePath: EDGE, headless: true })
  const session = await loginOnce(browser)
  const token = session.token

  // ---------------- 1. 注册旧版 + 建候选 + 固定引用
  console.log('\n[1] 注册 1.0.0 并固定引用')
  let r = await api('POST', '/api/charts/evidence', token,
    { payload: oldEv, assetBase64: readB64(S.oldPngPath) })
  check('注册旧版成功', r.status === 200, r.data.status || '')

  r = await api('POST', `/api/articles/${S.articleId}/candidates`, token, { response: MOTHER })
  const candidateId = (r.data && (r.data.id || r.data.candidateId)) || null
  check('建候选成功', !!candidateId, `id=${candidateId}`)
  if (!candidateId) { await browser.close(); process.exit(1) }

  const chartPath = `/api/articles/${S.articleId}/candidates/${candidateId}/chart`
  r = await api('POST', chartPath, token,
    { chartId: S.chartId, evidenceDigest: oldEv.evidenceDigest, evidenceVersion: S.oldVersion })
  check('附加旧版引用（含版本核对）', r.status === 200, r.data.status || '')

  let view = (await api('GET', chartPath, token)).data
  let c = view.charts[0]
  check('当前版本为 1.0.0', c.evidenceVersion === S.oldVersion, c.evidenceVersion)
  check('当前摘要为旧版', c.evidenceDigest === oldEv.evidenceDigest, c.evidenceDigest.slice(0, 12))
  check('无其他版本', (c.otherVersionsExist || 0) === 0, String(c.otherVersionsExist))

  let a = await assetDigest(token, candidateId, S.chartId)
  check('图资源 = 旧版 PNG', a.ok && a.sha256 === oldSha, a.ok ? a.sha256.slice(0, 12) : 'HTTP ' + a.status)

  let { ctx, page } = await candidatePage(browser, session)
  let snap = await snapshot(page, '01-before-upgrade.png')
  check('页面显示旧版图', snap && snap.hasImg && !snap.blocked)
  check('页面无"新版本"提示', snap && snap.versionNote === '', snap && snap.versionNote.slice(0, 30))
  await ctx.close()

  // ---------------- 2. 注册新版：旧引用不得自动变
  console.log('\n[2] 注册 1.1.0 后：旧引用仍是旧图')
  r = await api('POST', '/api/charts/evidence', token,
    { payload: newEv, assetBase64: readB64(S.newPngPath) })
  check('注册新版成功（同一 chartId）', r.status === 200, r.data.status || '')

  view = (await api('GET', chartPath, token)).data
  c = view.charts[0]
  check('仍引用 1.0.0', c.evidenceVersion === S.oldVersion, c.evidenceVersion)
  check('摘要仍是旧版', c.evidenceDigest === oldEv.evidenceDigest, c.evidenceDigest.slice(0, 12))
  check('提示存在其他版本', c.otherVersionsExist === 1, String(c.otherVersionsExist))
  check('未被阻断', c.blocked === false)

  a = await assetDigest(token, candidateId, S.chartId)
  check('图资源仍是旧版 PNG（没被自动换）', a.ok && a.sha256 === oldSha,
    a.ok ? a.sha256.slice(0, 12) : 'HTTP ' + a.status)

  ;({ ctx, page } = await candidatePage(browser, session))
  snap = await snapshot(page, '02-new-version-hint.png')
  check('页面提示"未自动替换"', snap && /未自动替换/.test(snap.versionNote),
    snap && snap.versionNote.slice(0, 48))
  check('页面仍显示图', snap && snap.hasImg)
  await ctx.close()

  // ---------------- 3. 不可变性：旧 digest 不能装新内容
  console.log('\n[3] 不可变性：同一摘要内容不同必须拒绝')
  const forge = JSON.parse(JSON.stringify(newEv))
  forge.evidenceDigest = oldEv.evidenceDigest       // 冒充旧版身份
  r = await api('POST', '/api/charts/evidence', token,
    { payload: forge, assetBase64: readB64(S.newPngPath) })
  check('旧 digest 装新内容被拒', r.status !== 200, r.data.message || 'HTTP ' + r.status)

  r = await api('POST', chartPath, token,
    { chartId: S.chartId, evidenceDigest: oldEv.evidenceDigest, evidenceVersion: S.newVersion })
  check('版本声明不符被拒', r.status !== 200, r.data.message || 'HTTP ' + r.status)

  // ---------------- 4. 显式换版
  console.log('\n[4] 显式 attach 到 1.1.0')
  r = await api('POST', chartPath, token,
    { chartId: S.chartId, evidenceDigest: newEv.evidenceDigest, evidenceVersion: S.newVersion })
  check('显式换版成功', r.status === 200, r.data.status || '')

  view = (await api('GET', chartPath, token)).data
  c = view.charts[0]
  check('版本变为 1.1.0', c.evidenceVersion === S.newVersion, c.evidenceVersion)
  check('摘要变为新版', c.evidenceDigest === newEv.evidenceDigest, c.evidenceDigest.slice(0, 12))
  check('图注仍在（5 行）', (c.caption ? Object.keys(c.caption).length : 0) === 5,
    String(c.caption ? Object.keys(c.caption).length : 0))
  check('未核项仍在', !!c.unknowns && Object.keys(c.unknowns).length === 4)
  check('记录定位仍在', !!c.records && c.records.length === 6)

  a = await assetDigest(token, candidateId, S.chartId)
  check('图资源 = 新版 PNG', a.ok && a.sha256 === newSha, a.ok ? a.sha256.slice(0, 12) : 'HTTP ' + a.status)

  ;({ ctx, page } = await candidatePage(browser, session))
  snap = await snapshot(page, '03-after-upgrade.png')
  check('页面显示新版图', snap && snap.hasImg && !snap.blocked)
  check('页面显示 1.1.0', snap && /1\.1\.0/.test(snap.text))
  check('页面图注仍 5 行', snap && snap.captionLines === 5, String(snap && snap.captionLines))
  await ctx.close()

  // ---------------- 5. 导出跟着换
  console.log('\n[5] 导出跟当前固定引用走')
  const expR = await fetch(
    `${BACK}/api/articles/${S.articleId}/candidates/${candidateId}/export?title=${encodeURIComponent('膳食纤维与肠道健康')}`,
    { headers: { Authorization: 'Bearer ' + token } })
  const html = await expR.text()
  fs.writeFileSync(path.join(OUT, 'export-after-upgrade.html'), html)
  const m = html.match(/src="data:image\/png;base64,([^"]+)"/)
  check('导出含内联图', !!m)
  check('导出的图 = 新版 PNG', !!m && sha256(Buffer.from(m[1], 'base64')) === newSha,
    m ? sha256(Buffer.from(m[1], 'base64')).slice(0, 12) : '')
  check('导出仍含误差棒说明', html.includes('不是信賴區間'))
  check('导出仍含原始行号', html.includes('116528'))

  // ---------------- 6. 撤回新版 → 阻断；旧版仍在
  console.log('\n[6] 撤回新版后：阻断，且可显式回退到旧版')
  r = await api('POST', `/api/charts/${S.chartId}/${newEv.evidenceDigest}/revoke`, token, {})
  check('撤回新版成功', r.status === 200, 'HTTP ' + r.status)

  view = (await api('GET', chartPath, token)).data
  c = view.charts[0]
  check('引用被阻断', c.blocked === true, c.status)
  check('阻断时不给图注', !c.caption || Object.keys(c.caption).length === 0)
  a = await assetDigest(token, candidateId, S.chartId)
  check('阻断时取不到图', !a.ok, 'HTTP ' + a.status)

  ;({ ctx, page } = await candidatePage(browser, session))
  snap = await snapshot(page, '04-revoked-blocked.png')
  check('页面显示"证据不可用"而非裸图', snap && snap.blocked && !snap.hasImg)
  await ctx.close()

  // 显式回退：旧版本从未被覆盖，应当仍可 attach
  r = await api('POST', chartPath, token,
    { chartId: S.chartId, evidenceDigest: oldEv.evidenceDigest, evidenceVersion: S.oldVersion })
  check('显式回退到 1.0.0 成功（旧版未失效）', r.status === 200, r.data.status || '')
  view = (await api('GET', chartPath, token)).data
  c = view.charts[0]
  check('回退后版本为 1.0.0', c.evidenceVersion === S.oldVersion, c.evidenceVersion)
  check('回退后未被阻断', c.blocked === false, c.status)
  a = await assetDigest(token, candidateId, S.chartId)
  check('回退后图 = 旧版 PNG', a.ok && a.sha256 === oldSha,
    a.ok ? a.sha256.slice(0, 12) : 'HTTP ' + a.status)

  ;({ ctx, page } = await candidatePage(browser, session))
  snap = await snapshot(page, '05-rollback-to-old.png')
  check('回退后页面恢复旧图', snap && snap.hasImg && !snap.blocked)
  await ctx.close()

  await browser.close()
  const failed = results.filter(x => !x.pass)
  fs.writeFileSync(path.join(OUT, 'upgrade-verify.json'), JSON.stringify({
    chartId: S.chartId, oldVersion: S.oldVersion, newVersion: S.newVersion,
    oldDigest: oldEv.evidenceDigest, newDigest: newEv.evidenceDigest,
    oldPngSha256: oldSha, newPngSha256: newSha,
    candidateId, checks: results,
    passed: results.length - failed.length, total: results.length, allPass: !failed.length
  }, null, 2), 'utf8')
  console.log(`\n${results.length - failed.length}/${results.length} 通过`)
  process.exit(failed.length ? 1 : 0)
})().catch(err => { console.error(err); process.exit(1) })
