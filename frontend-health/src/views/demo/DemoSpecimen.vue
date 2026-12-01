<template>
  <DemoShell :hide-enter="false" foot-note="本页是排版样张：内容为示例文本，用与文章详情完全相同的渲染器输出，不是文章库里的数据。">
    <div class="wrap">
      <a class="back" href="#/demo">← 返回展厅</a>

      <header class="head">
        <p class="kicker">排版样张</p>
        <h1>表格、插图与段落层级</h1>
        <p class="stand">
          文章库里的 72 篇正文目前没有表格也没有配图，所以这些规则平时看不到。
          这一页把最容易出问题的几种情况摆出来：宽表、数值列、空单元格、正文插图。
        </p>
      </header>

      <div class="layout">
        <article ref="bodyRef" class="body" v-html="html"></article>

        <aside class="rail">
          <p class="rail-h">这一页在验什么</p>
          <ol class="checks">
            <li><b>表题在表上方</b><span>中文排版惯例：表格编号 + 标题，图题才在图下</span></li>
            <li><b>数值列右对齐</b><span>730 / 118 / 991 位数对得齐，扫一眼能比大小</span></li>
            <li><b>竖线只给 ≥3 列</b><span>两列的键值表加竖线会变成表单，所以按列数开关</span></li>
            <li><b>空单元格不错列</b><span>原实现会把空值丢掉，整行左移一格；现在显式显示破折号</span></li>
            <li><b>列宽按内容分配</b><span>文字列拿得宽，数值列不被撑开</span></li>
            <li><b>宽表首列吸顶</b><span>5 列以上横向滚动时，"这一行是什么"始终在</span></li>
            <li><b>长表表头吸顶</b><span>12 行以上容器内滚动，翻到第 20 行还知道列名</span></li>
            <li><b>窄屏切成卡片</b><span>把窗口拉窄到 560px 以下，一行变成一张小卡</span></li>
            <li><b>区间图不丢上限</b><span>「1.0–1.2」两个数都要出现；type 写在数据后面也认</span></li>
            <li><b>柱状图只强调最大值</b><span>按行号上色没有信息含义</span></li>
            <li><b>长标签截断</b><span>SVG 没有 text-overflow，超宽要主动截</span></li>
          </ol>
          <p class="rail-note">
            表格样式只有一份实现（<code>styles/prose.css</code>），站内详情页与展厅共用；
            页面只通过 <code>--tbl-*</code> 变量给配色。
          </p>
        </aside>
      </div>
    </div>
  </DemoShell>
</template>

<script setup lang="ts">
/**
 * 展厅 · 排版样张（公开路由）
 *
 * 存在的理由：表格与配图的样式无法在真实文章里被验证——库里 72 篇正文既没有表格
 * 也没有图片，改坏了也没人看得见。这一页用同一份 `renderMarkdown` 渲染确定的样例，
 * 把边界情况固定下来（宽表、数值列、空单元格、插图来源）。
 */
import { computed, ref } from 'vue'
import DemoShell from './DemoShell.vue'
import { renderMarkdown } from '@/utils/articleRendering'
import { useTableColumnHighlight } from '@/composables/useTableColumnHighlight'

const SAMPLE = `## 一、常规三列：数值右对齐
| 食物（每100g可食部） | 钙含量（mg） | 备注 |
|---|---|---|
| 奶酪（切达） | 730 | 吸收率高，注意脂肪 |
| 豆腐干（北） | 308 | 性价比最高 |
| 牛乳 | 104 | 液体钙，睡前喝更佳 |
| 虾皮 | 991 | 钠高，煮汤用 |
| 芝麻酱 |  | 数据缺失时留空，整行不应左移 |

## 二、宽表 + 长表：首列与表头吸顶
表 1 · 常见营养素推荐摄入量与食物来源
| 营养素 | 推荐摄入量 | 可耐受最高量 | 主要食物来源 | 缺乏时的表现 | 备注 |
|---|---|---|---|---|---|
| 钙 | 800 mg | 2000 mg | 乳制品、豆制品、带骨小鱼 | 骨量下降、抽筋 | 分次补充吸收更好 |
| 铁 | 12 mg | 42 mg | 红肉、动物肝脏、血制品 | 乏力、面色苍白 | 配维生素C促吸收 |
| 锌 | 12.5 mg | 40 mg | 牡蛎、牛肉、坚果 | 味觉减退、伤口愈合慢 | 长期高剂量影响铜吸收 |
| 维生素D | 10 μg | 50 μg | 日晒、深海鱼、蛋黄 | 骨痛、肌力下降 | 北方冬季建议检测后补 |
| 维生素C | 100 mg | 2000 mg | 新鲜蔬果、彩椒、猕猴桃 | 牙龈出血、伤口难愈 | 久煮易破坏 |
| 维生素A | 800 μgRAE | 3000 μgRAE | 动物肝脏、胡萝卜、南瓜 | 夜盲、干眼 | 孕期过量有风险 |
| 钾 | 2000 mg |  | 香蕉、土豆、豆类 | 乏力、心律异常 | 肾功能不全需限制 |
| 镁 | 330 mg |  | 坚果、全谷物、深绿叶菜 | 抽筋、睡眠差 | 与钙同补更稳 |
| 硒 | 60 μg | 400 μg | 海产品、巴西坚果 | 免疫下降 | 过量可致脱发 |
| 碘 | 120 μg | 600 μg | 碘盐、海带、紫菜 | 甲状腺肿 | 甲亢患者遵医嘱 |
| 维生素B12 | 2.4 μg |  | 动物性食品、发酵豆制品 | 贫血、手脚麻木 | 素食者需强化补充 |
| 膳食纤维 | 25 g |  | 全谷物、蔬果、菌菇 | 便秘、餐后血糖波动 | 加量要循序渐进 |

### （一）对齐标记也可以显式指定
| 指标 | 目标值 | 判断 |
|:---|:---:|---:|
| 蛋白质供能比 | 15% | 落在 10–20% 区间 |
| 膳食纤维 | 25 g | 多数人只吃到一半 |

## 三、插图：图注来自 alt
![深绿叶菜、北豆腐、小鱼干与牛奶——钙的来源不止乳制品](/demo/articles/elderly.jpg)

正文里的写法是 Markdown 的图片语法：感叹号 + 方括号图注 + 圆括号地址。
图片不写死在正文里，按主题/分类登记在 utils/articleMedia.ts，同一个分类的文章共用一张封面。
图上那句说明取自方括号里的文字，不是另写一份文案——写两遍必然有一遍会忘改。

> 引用块用来说明"为什么这么改"，不与正文抢注意力。

## 四、段落层级：章 / 节 / 正文
### （一）二级标题不缩进
正文段落跟在这里。三级标题（h3）在文章详情里会带 18px 左缩进和一条细竖线，
用来表示"这一节属于上面那一章"；这一页没有做分节包裹，所以看到的是平铺版式。

- 列表项之间的间距略小于段落
- 强调 **关键结论** 时用字重，不用颜色

## 五、一篇文章该配几张图
表 2 · 各篇幅的配图预算
| 篇幅 | 目标字数 | 封面 | 正文图 | 位置 |
|---|---|---|---|---|
| 速读卡 | 750 字 | 1 | 0 | 只留封面，正文不插图 |
| 深度文 | 1700 字 | 1 | 2（至少 1 张数据图） | 每 600–800 字一处 |
| 综述文 | 2300 字 | 1 | 3–4（数据图为主，照片至多 1 张） | 每 600–800 字一处，不相邻 |

判断标准只有一条：**这张图有没有回答正文里的一个问题**。回答不了就不放——
"一盘食物"这种纯装饰图，读者看完不会多知道任何东西，只会把正文推远一屏。

同一件事能用数字说清，就用图表而不是照片：「该吃多少」用区间条、「差多少」用柱状图、
「占几成」用环形图。照片只负责氛围，不承担说服力。

## 六、图表：正文里直接给数据
不用先出图再上传——在正文里写一个 chart 块，渲染时画成 SVG。改数字就重画，
图号跟插图共用一套，打印不糊。

「每天该吃多少」本来就是区间，用区间图，别用柱状图硬画一个点：

\`\`\`chart
type: range
title: 按体重折算的每日蛋白质推荐量
unit: g/kg
source: 中国居民膳食指南（2022）
普通成人 | 1.0 | 1.2
增肌训练 | 1.6 | 2.2
\`\`\`

要比较"谁高谁低"用柱状图，只有最高的那根用重色：

\`\`\`chart
type: bar
title: 每 100 克食物的蛋白质含量
unit: g
source: 中国食物成分表（第 6 版）
黄豆（干） | 35
鸡胸肉 | 19.4
鸡蛋 | 13.3
全脂牛奶 | 3
\`\`\`

数据少的时候用环形图看结构：

\`\`\`chart
type: donut
title: 一日蛋白质来源示例（70 kg · 140 g）
center: 140 g
note: 每日总量
肉禽鱼 | 63
蛋奶 | 35
豆制品 | 28
蛋白粉 | 14
\`\`\`

![同一篇里第二张图，与图 1 之间隔了两个小节](/demo/articles/gut.jpg)
`

const html = computed(() => renderMarkdown(SAMPLE))

// 表格列高亮：正文是 v-html，事件挂在容器上做委托
const bodyRef = ref<HTMLElement | null>(null)
useTableColumnHighlight(bodyRef)
</script>

<style scoped>
.wrap { max-width: 1180px; margin: 0 auto; padding: 34px 32px 80px; }
.back { font-size: 12px; color: var(--muted); text-decoration: none; }
.back:hover { color: var(--amber); }

.head { margin: 26px 0 34px; max-width: 720px; }
.kicker { font-size: 11px; letter-spacing: .16em; color: var(--amber); margin: 0 0 12px; }
.head h1 {
  font-family: Georgia, "Songti SC", serif;
  font-size: 34px; font-weight: 500; line-height: 1.35; margin: 0 0 16px;
}
.stand {
  font-size: 14px; line-height: 2; color: var(--muted); margin: 0;
  padding-left: 14px; border-left: 2px solid var(--amber-soft);
}

.layout { display: grid; grid-template-columns: 1fr 268px; gap: 56px; align-items: start; }

.body {
  font-size: 15px; line-height: 2; color: #2f2a21; min-width: 0;
  --tbl-line: rgba(33, 28, 21, .12);
  --tbl-col: rgba(33, 28, 21, .14);
  --tbl-col-strong: rgba(33, 28, 21, .3);
  --tbl-hl: rgba(168, 101, 28, .07);
  --tbl-strong: rgba(33, 28, 21, .55);
  --tbl-head-bg: rgba(33, 28, 21, .035);
  --tbl-card: #fbf7ef;
  --tbl-hover: rgba(168, 101, 28, .045);
  --tbl-muted: #7a7164;
}
.body :deep(h2) {
  font-family: Georgia, "Songti SC", serif;
  font-size: 21px; font-weight: 500; margin: 40px 0 14px; padding-top: 16px;
  border-top: 1px solid var(--line);
}
.body :deep(h2:first-child) { margin-top: 0; padding-top: 0; border-top: 0; }
.body :deep(h3) { font-size: 15px; font-weight: 600; margin: 24px 0 8px; }
.body :deep(p) { margin: 0 0 16px; }
.body :deep(ul), .body :deep(ol) { margin: 0 0 16px; padding-left: 22px; }
.body :deep(li) { margin-bottom: 6px; }
.body :deep(blockquote) {
  margin: 20px 0; padding: 4px 0 4px 16px;
  border-left: 2px solid var(--amber); color: var(--muted);
}
.body :deep(code) {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12.5px; background: rgba(33, 28, 21, .05); padding: 1px 5px;
}

.rail { position: sticky; top: 86px; align-self: start; }
.rail-h { font-size: 10.5px; letter-spacing: .16em; color: var(--muted); margin: 0 0 14px; }
.checks { list-style: none; margin: 0 0 20px; padding: 0; counter-reset: c; }
.checks li {
  counter-increment: c; position: relative; padding-left: 22px; margin-bottom: 14px;
  font-size: 12px; color: var(--ink);
}
.checks li::before {
  content: counter(c); position: absolute; left: 0; top: 1px;
  font-family: Georgia, serif; font-size: 10px; color: var(--amber);
  border: 1px solid var(--line); border-radius: 999px; width: 15px; height: 15px;
  display: grid; place-items: center;
}
.checks b { display: block; font-weight: 600; margin-bottom: 3px; }
.checks span { color: var(--muted); line-height: 1.75; }
.rail-note {
  font-size: 11px; line-height: 1.85; color: var(--muted);
  border-top: 1px solid var(--line); padding-top: 14px; margin: 0;
}
.rail-note code { font-size: 10.5px; }

@media (max-width: 900px) {
  .wrap { padding: 24px 20px 60px; }
  .layout { grid-template-columns: 1fr; gap: 32px; }
  .head h1 { font-size: 26px; }
}
</style>
