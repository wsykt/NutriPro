#!/usr/bin/env node
/**
 * chart.html → chart.png（docs/176）
 *
 * 为什么要有这一步
 * ----------------
 * docs/172 的 PNG 是手工截图出来的，第二张图要复用就不能再手工。
 * 参数写死成与第一张图一致（1040 宽视口 / dsf 2 / fullPage），
 * 这样同一份 HTML 渲染出的 PNG 摘要可复现。
 *
 * 用法：
 *   node ai_service/scripts/render_chart_png.js <chart.html> <chart.png> [宽度]
 */

const path = require('path')
const PW = process.env.PLAYWRIGHT_CORE
  || 'C:/Users/13425/AppData/Local/Temp/pw/node_modules/playwright-core'
const EDGE = process.env.EDGE_PATH
  || 'C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe'

const { chromium } = require(PW)

async function main() {
  const [htmlPath, pngPath, widthArg] = process.argv.slice(2)
  if (!htmlPath || !pngPath) {
    console.error('用法: node render_chart_png.js <chart.html> <chart.png> [宽度]')
    process.exit(2)
  }
  const width = Number(widthArg || 1040)

  const browser = await chromium.launch({ executablePath: EDGE, headless: true })
  try {
    const page = await browser.newPage({
      viewport: { width, height: 900 },
      deviceScaleFactor: 2
    })
    await page.goto('file:///' + path.resolve(htmlPath).replace(/\\/g, '/'),
      { waitUntil: 'load' })
    await page.waitForTimeout(400)
    await page.screenshot({ path: pngPath, fullPage: true })
    console.log(`已渲染 ${pngPath}（视口 ${width} / dsf 2 / fullPage）`)
  } finally {
    await browser.close()
  }
}

main().catch(err => { console.error(err); process.exit(1) })
