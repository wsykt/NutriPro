import { marked } from 'marked'

/**
 * 把 AI 返回的 Markdown 渲染成 HTML。
 *
 * 两点必须做：
 * 1. **折叠连续空行**：模型输出里常有 3 个以上换行，直接交给 marked 会渲染成一堆空段落；
 * 2. **转义原始 HTML**：结果要走 v-html，先转义 &lt; &gt; &amp;，避免注入。
 */
export function renderMd(text: string): string {
  if (!text) return ''
  const normalized = text.replace(/\r\n/g, '\n').replace(/\n{3,}/g, '\n\n')
  const escaped = normalized
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
  return marked.parse(escaped, { async: false }) as string
}
