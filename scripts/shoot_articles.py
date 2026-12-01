# -*- coding: utf-8 -*-
"""把候选文章用真实前端渲染，并整页长截屏。

为什么用浏览器截图而不是生成 HTML
----------------------------------
`DemoArticle.vue` 做了很多只有真实浏览器才有的处理：Markdown→HTML、
h2/h3 分节嵌套、目录、术语悬浮卡、参考文献角标、响应式版心。
自己拼一份 HTML 只能近似版式，所以直接开浏览器访问 `#/demo/article/:id`。

用法
----
    python scripts/shoot_articles.py --base http://localhost:5173 \
        --ids 1,2 --out-dir _shots/articles-20261031
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from playwright.sync_api import sync_playwright

VIEWPORT = {'width': 1440, 'height': 1000}


def shoot(base: str, ids: List[int], out_dir: Path,
          device_scale: float = 2.0) -> List[Dict[str, Any]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    results: List[Dict[str, Any]] = []

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(
            viewport=VIEWPORT, device_scale_factor=device_scale,
            locale='zh-CN')
        page = ctx.new_page()
        for aid in ids:
            url = f'{base}/#/demo/article/{aid}'
            page.goto(url, wait_until='networkidle', timeout=60000)
            # 等正文渲染出来（组件是异步 fetch 后 v-html）
            try:
                page.wait_for_selector('.body h2', timeout=20000)
            except Exception:
                pass
            page.wait_for_timeout(1200)

            title = ''
            try:
                title = page.inner_text('h1')
            except Exception:
                pass
            metrics = page.evaluate(
                '''() => {
                    const b = document.querySelector('.body');
                    const el = document.scrollingElement || document.documentElement;
                    return {
                      scrollHeight: el.scrollHeight,
                      bodyHeight: b ? b.getBoundingClientRect().height : 0,
                      h2: document.querySelectorAll('.body h2').length,
                      h3: document.querySelectorAll('.body h3').length,
                      refs: document.querySelectorAll('.refs li').length,
                      words: (b ? b.innerText.length : 0),
                    };
                }'''
            )
            shot = out_dir / f'article-{aid}.png'
            page.screenshot(path=str(shot), full_page=True)
            results.append({'id': aid, 'url': url, 'title': title,
                            'image': str(shot), **metrics})
            print(f'  id={aid}  {title[:34]}  '
                  f'{metrics["scrollHeight"]}px  '
                  f'h2={metrics["h2"]} h3={metrics["h3"]} '
                  f'refs={metrics["refs"]}  → {shot.name}')
        browser.close()
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description='前端渲染 + 整页长截屏')
    ap.add_argument('--base', default='http://localhost:5173')
    ap.add_argument('--ids', default='1,2')
    ap.add_argument('--out-dir', default='_shots/articles-20261031')
    ap.add_argument('--scale', type=float, default=2.0)
    ap.add_argument('--out')
    args = ap.parse_args()

    ids = [int(x) for x in args.ids.split(',') if x.strip()]
    res = shoot(args.base, ids, Path(args.out_dir), args.scale)
    if args.out:
        Path(args.out).write_text(
            json.dumps({'base': args.base, 'items': res},
                       ensure_ascii=False, indent=2), encoding='utf-8')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
