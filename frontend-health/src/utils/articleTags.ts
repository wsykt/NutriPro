/**
 * 文章标签字段的规范化（2026-10-20）。
 *
 * 背景：`article.category` 在库里是**多值字段**，用 `/` 拼接。72 篇里有 42 篇是
 * 复合值，最长的直接是全部 6 个分类：
 *   "慢病管理/运动营养/消化健康/母婴营养/老年营养/青少年营养"
 *
 * 直接当字符串用会有两个后果：
 *  - 筛选条出现一长串复合值的"分类"，点不动也读不懂；
 *  - 按分类聚合时每个复合值都成了独立分类（星轨节点数量爆炸、标签重复）。
 *
 * 约定：展示取第一个（主分类），筛选按"包含"匹配，其余作为附加标签。
 */
export function splitTags(raw?: string | null): string[] {
  return String(raw || '')
    .split('/')
    .map(s => s.trim())
    .filter(Boolean)
}

/** 主分类：复合值取第一段 */
export function primaryTag(raw?: string | null): string {
  return splitTags(raw)[0] || ''
}
