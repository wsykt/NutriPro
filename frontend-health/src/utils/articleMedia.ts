/**
 * 文章配图登记表
 *
 * 为什么单独一个文件：
 * 1. 配图**不进数据库**。库里的 `article` 表只有文本字段，加一列 cover_url 会让 72 篇存量
 *    文章全部为空，还得靠 Java 透传；而图片属于"呈现层资源"，按主题/分类聚合就够了。
 * 2. 图片是 AI 生成的**示意图**，必须带 `credit` 一起返回，页面不允许"无来源的图"。
 * 3. 一处登记，展厅列表、文章详情、以后的站内详情页共用，避免三处各写一份映射。
 *
 * ⚠️ 生产环境要换成真图时：把 `src` 指向 CDN，并在入库时记录 `image_source`（实拍/生成/授权图库）。
 *    生成图不可冒充实拍——封面说明里已经写明"AI 生成，非实拍"。
 */

export interface ArticleFigure {
  /** 图片地址（public 下的静态资源，构建后原样输出） */
  src: string
  /** 无障碍替代文本：描述画面里有什么，而不是重复标题 */
  alt: string
  /** 图注：给读者的一句信息，不是装饰文案 */
  caption: string
  /** 来源说明，必须展示 */
  credit: string
}

const BASE = import.meta.env.BASE_URL || '/'
const CREDIT = '示意图 · AI 生成，非实拍'

/** 分类 → 配图。key 与库里 `article.category` 的首段一致（该字段是 `/` 拼接的多值） */
const BY_CATEGORY: Record<string, Omit<ArticleFigure, 'credit'>> = {
  慢病管理: {
    src: `${BASE}demo/articles/chronic.jpg`,
    alt: '桌面上的家用血压计袖带，旁边是一份清蒸鱼配绿叶菜的少盐餐',
    caption: '限盐最有效的两个动作：把盐罐撤下餐桌，用蒸煮替代腌渍。'
  },
  运动营养: {
    src: `${BASE}demo/articles/sport.jpg`,
    alt: '鸡胸肉、糙米饭、西兰花、水煮蛋与摇摇杯摆在同一张桌上',
    caption: '一餐先定蛋白质（手掌大小的肉/鱼/蛋），再补主食与蔬菜。'
  },
  消化健康: {
    src: `${BASE}demo/articles/gut.jpg`,
    alt: '无糖酸奶、燕麦、香蕉、发酵蔬菜与亚麻籽摆放在浅色台面上',
    caption: '膳食纤维与发酵食物，是肠道菌群的两个基本盘。'
  },
  母婴营养: {
    src: `${BASE}demo/articles/maternal.jpg`,
    alt: '深绿叶菜、鸡蛋、橙子、牛奶与核桃的俯拍摆盘',
    caption: '叶酸、铁、钙、DHA，是孕期最需要盯住的四项。'
  },
  老年营养: {
    src: `${BASE}demo/articles/elderly.jpg`,
    alt: '一杯牛奶、一碟北豆腐、一碗小鱼干与深绿叶菜',
    caption: '钙的来源不止牛奶：豆制品与带骨小鱼同样有效。'
  },
  青少年营养: {
    src: `${BASE}demo/articles/teen.jpg`,
    alt: '牛奶、鸡蛋、瘦牛肉、全谷物与酸奶',
    caption: '生长突增期，蛋白质、钙与总能量要同时到位。'
  }
}

/**
 * 按分类取配图。
 * @param category 库里可能是 `A/B/C` 的多值串，这里只认第一段
 * @returns 没有登记的分类返回 null，页面渲染成无图版式（不留占位灰块）
 */
export function articleFigure(category?: string): ArticleFigure | null {
  const key = String(category || '').split('/')[0].trim()
  const hit = BY_CATEGORY[key]
  return hit ? { ...hit, credit: CREDIT } : null
}

/** 供列表页去重/预加载使用 */
export const ARTICLE_FIGURE_CATEGORIES = Object.keys(BY_CATEGORY)

// ============================================================
// 正文插图
// ============================================================

interface FigureBase {
  /** 插在第几章之后（从 1 开始数，`##` 算一章） */
  afterH2: number
  /**
   * 最短出现在哪个篇幅。默认 medium（深度文就有），'long' 表示只有综述文才放。
   * 图表优先：深度文至少 1 张数据图，照片排在综述文。
   */
  minLength?: 'medium' | 'long'
}

/** 照片：真实/生成图片，必须有来源 */
export interface PhotoFigure extends FigureBase {
  kind?: 'photo'
  src: string
  alt: string
  /** 图注行尾的来源。缺省用页面的 figureCredit（如"示意图 · AI 生成"） */
  credit?: string
}

/**
 * 数据图表：写 chart 块的正文，由 renderMarkdown 画成内联 SVG。
 *
 * 与照片的区别不只是形式——**图表是内容**：改一个数就重画，
 * 不必为一张图再跑一次生图、再存一个资产。所以同一个"每日推荐量"
 * 以前是一张手绘 SVG（scripts/make_figure_svg.py），现在直接是 chart 块。
 */
export interface ChartFigure extends FigureBase {
  kind: 'chart'
  /** chart 块的正文（type/title/unit/source + 数据行），不含反引号围栏 */
  chart: string
}

export type InlineFigure = PhotoFigure | ChartFigure

/**
 * 正文配图登记表（按主题）
 *
 * 这里只登记"图是什么、放在第几章之后"，**不登记这篇要不要**——
 * 张数由篇幅决定，见 `inlineFiguresFor`：
 *   速读卡 0 张 / 深度文 1 张 / 综述文 2 张
 * 为什么按篇幅而不是按篇固定：速读卡只有七百字，插图像是把正文截断；
 * 综述文两千多字，一张图撑不住四个章节。
 */
const BODY_FIGURES: Record<string, InlineFigure[]> = {
  健身增肌期的蛋白质摄入指南: [
    {
      // 1) 该吃多少：区间。用 range 而不是柱状图——推荐量本来就是区间，
      //    柱状图只能画一个点，等于把"1.0–2.2"的信息丢掉。
      afterH2: 2,
      kind: 'chart',
      chart: [
        'type: range',
        'title: 按体重折算的每日蛋白质推荐量',
        'unit: g/kg',
        'basis: 每日',
        'source: 中国居民膳食指南（2022）',
        '普通成人 | 1.0 | 1.2',
        '增肌训练 | 1.6 | 2.2'
      ].join('\n')
    },
    {
      // 2) 从哪来：同重量食物的蛋白质含量对比
      afterH2: 3,
      kind: 'chart',
      chart: [
        'type: bar',
        'title: 每 100 克常见食物的蛋白质含量',
        'unit: g',
        'basis: 每100克可食部',
        'source: 中国食物成分表（第 6 版）',
        '黄豆（干） | 35',
        '瘦牛肉 | 20.2',
        '鸡胸肉 | 19.4',
        '全脂牛奶 | 3'
      ].join('\n')
    },
    {
      // 3) 怎么分：一日来源结构（综述文才放）
      afterH2: 5,
      kind: 'chart',
      chart: [
        'type: donut',
        'title: 一日 140 克蛋白质的来源分配示例',
        'unit: g',
        'basis: 每日',
        'center: 140 g',
        'note: 每日总量',
        'source: 示例分配',
        '肉禽鱼 | 63',
        '蛋奶 | 35',
        '豆制品 | 28',
        '蛋白粉 | 14'
      ].join('\n'),
      minLength: 'long'
    },
    {
      // 4) 照片只在综述文里补一张，放在开头做氛围
      afterH2: 1,
      src: `${BASE}demo/articles/protein-sources.jpg`,
      alt: '鸡肉、鸡蛋、希腊酸奶、北豆腐、红扁豆与金枪鱼：五类常见优质蛋白来源',
      minLength: 'long'
    }
  ]
}

/**
 * 按篇幅决定正文插几张。
 * @param topic 文章主题（`article.topic`），与登记表的 key 一致
 * @param lengthType short / medium / long
 */
export function inlineFiguresFor(
  topic: string | undefined,
  lengthType: string | undefined
): InlineFigure[] {
  const all = BODY_FIGURES[String(topic || '').trim()] || []
  if (!all.length || lengthType === 'short') return []
  // 按 minLength 过滤，而不是 slice 前 N 条：图表要保证在深度文就出现，
  // 照片可以只留给综述文——用顺序切片做不到这种取舍。
  if (lengthType === 'medium') return all.filter(f => f.minLength !== 'long')
  return all
}

/**
 * 把配图插进 Markdown 正文（按 `##` 章节位置）。
 *
 * **从后往前插**：先处理靠后的章，前面章节的行号才不会被打乱。
 * 插在该章最后一个非空行之后——放在章标题正下方会把标题和正文拆开。
 */
export function injectFigures(md: string, figures: InlineFigure[]): string {
  if (!md || !figures.length) return md
  const lines = md.split('\n')
  const chapters: number[] = []
  // 章可以是 `## 标题`，也可以是裸的「二、标题」——模型写正文时两种混用，
  // 只认 `##` 会把「二、每日营养素需求量」当成上一章的正文，插图就挂错了章节。
  lines.forEach((line, i) => {
    if (/^##\s/.test(line) || /^[一二三四五六七八九十百]+、/.test(line)) chapters.push(i)
  })

  for (const f of [...figures].sort((a, b) => b.afterH2 - a.afterH2)) {
    const start = chapters[f.afterH2 - 1]
    if (start === undefined) continue
    const next = chapters[f.afterH2] ?? lines.length
    let at = next
    while (at > start + 1 && lines[at - 1].trim() === '') at -= 1
    if (f.kind === 'chart') {
      // chart 块交给渲染器画 SVG：与页面其他图表同一套实现，
      // 不再为一张图单独做静态资产
      lines.splice(at, 0, '', '```chart', f.chart.trim(), '```', '')
      continue
    }
    // `![图注](地址 "来源")`：来源走 Markdown 的 title 位，渲染器优先用它
    const credit = f.credit ? ` "${f.credit}"` : ''
    lines.splice(at, 0, '', `![${f.alt}](${f.src}${credit})`, '')
  }
  return lines.join('\n')
}
