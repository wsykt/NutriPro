# -*- coding: utf-8 -*-
"""把候选文章按「综述文（long）」组装成前端 `/api/articles` 的形状，并起一个本地预览服务。

为什么用 mock 而不是写数据库
----------------------------
这两篇是 `test_results/article-comparison-20261031` 里的**候选**，
manifest 明确写着 `published: false, database_written: false`。
为了"用前端实际呈现"而把它们写进库，等于把未审核内容变成正式数据 ——
所以这里只在内存里组装，起一个只读的本地服务给前端 dev server 代理。

组装规则（按文章自身的段落标记）
--------------------------------
综述文 = ALL_INTRO + COMMON + DEBATE_ZONE + DEEP_PLUS + CONCLUDE_ALL
参考文献（REF_LIST）单独转成 `sourcesJson`，由前端渲染成文末列表。
摘要用 SUMMARY_ALL。

用法
----
    python scripts/article_preview_server.py --port 8082
    # 另开：cd frontend-health && npm run dev
    # 打开 http://localhost:5173/#/demo/article/1
"""

from __future__ import annotations

import argparse
import json
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'ai_service/test_results/article-comparison-20261031'

MARK = re.compile(r'【#([A-Z_]+)#】')


def split_sections(text: str) -> Dict[str, str]:
    """按 `【#XXX#】` 切成 {标记: 正文}。"""
    parts = MARK.split(text)
    out: Dict[str, str] = {}
    # parts = [前言, 标记1, 正文1, 标记2, 正文2, ...]
    for i in range(1, len(parts) - 1, 2):
        out[parts[i]] = parts[i + 1].strip()
    return out


def parse_meta(block: str) -> Dict[str, str]:
    meta: Dict[str, str] = {}
    for line in block.splitlines():
        if '：' in line:
            k, v = line.split('：', 1)
            meta[k.strip()] = v.strip()
    return meta


def parse_refs(block: str) -> List[str]:
    out = []
    for line in block.splitlines():
        line = line.strip()
        m = re.match(r'^\[(\d+)\]\s*(.+)$', line)
        if m:
            out.append(m.group(2).strip())
    return out


def build_article(md_path: Path, article_id: int) -> Dict[str, Any]:
    text = md_path.read_text(encoding='utf-8')
    sec = split_sections(text)
    meta = parse_meta(sec.get('META', ''))

    def take(name: str) -> str:
        return sec.get(name, '').strip()

    body_parts = [
        take('ALL_INTRO'),
        take('COMMON_BEGIN'),
        take('DEBATE_ZONE_BEGIN'),
        take('DEEP_PLUS_BEGIN'),
        take('CONCLUDE_ALL'),
    ]
    content = '\n\n'.join(p for p in body_parts if p)
    sources = parse_refs(sec.get('REF_LIST', ''))
    summary = take('SUMMARY_ALL') or take('SUMMARY_DEEP') or take('SUMMARY_FAST')

    plain = re.sub(r'[#>*`\[\]()!-]', '', content)
    title = meta.get('标题', md_path.parent.name)
    return {
        'id': article_id,
        'title': title,
        'category': meta.get('分类', ''),
        # `topic` 不是 slug：前端 `BODY_FIGURES` 的键是**文章标题**，
        # 传 'protein' 会查不到配图（实测正文 0 图）。
        'topic': title,
        'topicGroupId': article_id,
        # 综述文 = long。前端按 lengthType 取 contentLong / summaryLong
        'lengthType': 'long',
        'summary': summary,
        'summaryLong': summary,
        'content': content,
        'contentLong': content,
        'audience': meta.get('人群标签', ''),
        'createdAt': '2026-10-31',
        'viewsCount': 0,
        'wordCount': len(re.sub(r'\s', '', plain)),
        'sourcesJson': json.dumps(sources, ensure_ascii=False),
    }


def load_all() -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    idx = 1
    for topic in sorted(p for p in SRC.iterdir() if p.is_dir()):
        f = topic / 'candidate-editorial.md'
        if not f.is_file():
            f = topic / 'candidate.md'
        if f.is_file():
            out.append(build_article(f, idx))
            idx += 1
    return out


class Handler(BaseHTTPRequestHandler):
    articles: List[Dict[str, Any]] = []

    def _json(self, obj: Any, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split('?')[0]
        if path == '/api/articles':
            self._json({'success': True, 'code': 200, 'data': self.articles})
            return
        m = re.match(r'^/api/articles/(\d+)$', path)
        if m:
            aid = int(m.group(1))
            hit = next((a for a in self.articles if a['id'] == aid), None)
            if hit is None:
                self._json({'success': False, 'code': 404, 'message': '不存在'}, 404)
            else:
                self._json({'success': True, 'code': 200, 'data': hit})
            return
        self._json({'success': False, 'code': 404, 'message': 'not found'}, 404)

    def log_message(self, *args) -> None:  # 静默
        return


def main() -> int:
    ap = argparse.ArgumentParser(description='候选文章本地预览服务（只读 mock）')
    ap.add_argument('--port', type=int, default=8082)
    args = ap.parse_args()

    articles = load_all()
    if not articles:
        print(f'没找到候选文章：{SRC}')
        return 2
    Handler.articles = articles

    print(f'共 {len(articles)} 篇（综述文/long）：')
    for a in articles:
        print(f"  id={a['id']}  {a['title'][:34]}  {a['wordCount']} 字  "
              f"{len(json.loads(a['sourcesJson']))} 条参考文献")
    print(f'\n监听 http://127.0.0.1:{args.port}/api/articles')
    print('前端：cd frontend-health && npm run dev → '
          'http://localhost:5173/#/demo/article/1')
    ThreadingHTTPServer(('127.0.0.1', args.port), Handler).serve_forever()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
