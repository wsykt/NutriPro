/**
 * 术语库的分组与条目
 *
 * GLOSSARY 本身只存"词 → 释义"，不关心怎么展示。分组信息放在这里，
 * 一是避免给每个词条各加一个字段（改动面太大），二是分组属于"呈现决策"，
 * 以后想换分类方式只动这个文件。
 *
 * ⚠️ 新增词条必须在这里登记分组，否则会落进「其他」——有单测钉住
 *    "不允许出现无分组的词条"，漏登记会直接失败。
 */
import { GLOSSARY, type GlossaryEntry } from './articleRendering'

export const GLOSSARY_GROUPS = [
  { key: 'nutrient', label: '营养素' },
  { key: 'metric', label: '指标与机制' },
  { key: 'food', label: '食物与脂肪' },
  { key: 'behavior', label: '饮食与运动' },
  { key: 'evidence', label: '证据与指南' }
] as const

export type GroupKey = (typeof GLOSSARY_GROUPS)[number]['key'] | 'other'

const GROUP_OF: Record<string, GroupKey> = {
  // ---- 营养素 ----
  蛋白质: 'nutrient', 脂肪: 'nutrient', 碳水化合物: 'nutrient',
  钙: 'nutrient', 铁: 'nutrient', 锌: 'nutrient', 钠: 'nutrient',
  钾: 'nutrient', 镁: 'nutrient', 硒: 'nutrient', 碘: 'nutrient',
  维生素A: 'nutrient', 维生素D: 'nutrient', 维生素E: 'nutrient', 维生素K: 'nutrient',
  维生素C: 'nutrient', 维生素B1: 'nutrient', 维生素B2: 'nutrient',
  烟酸: 'nutrient', 维生素B6: 'nutrient', 维生素B12: 'nutrient', 叶酸: 'nutrient',
  膳食纤维: 'nutrient', 添加糖: 'nutrient', 全谷物: 'nutrient',
  抗氧化剂: 'nutrient', 益生元: 'nutrient', 多酚: 'nutrient', 隐性饥饿: 'nutrient',

  // ---- 指标与机制 ----
  体质量指数: 'metric', 体脂率: 'metric', 腰围: 'metric',
  基础代谢率: 'metric', 食物热效应: 'metric', 能量缺口: 'metric',
  低密度脂蛋白胆固醇: 'metric', 高密度脂蛋白胆固醇: 'metric', 甘油三酯: 'metric',
  胆固醇: 'metric', 血脂: 'metric', 动脉粥样硬化: 'metric',
  血压: 'metric', 空腹血糖: 'metric', 糖化血红蛋白: 'metric', 血糖波动: 'metric',
  血糖生成指数: 'metric', 升糖负荷: 'metric', 持续葡萄糖监测: 'metric',
  胰岛素: 'metric', 胰岛素抵抗: 'metric', 代谢综合征: 'metric',
  尿酸: 'metric', 嘌呤: 'metric', 炎症: 'metric', 氧化应激: 'metric',
  非酒精性脂肪肝: 'metric', 骨质疏松: 'metric', 骨密度: 'metric',
  肌少症: 'metric', 缺铁性贫血: 'metric', 肠道菌群: 'metric',

  // ---- 食物与脂肪 ----
  脂肪酸: 'food', 饱和脂肪酸: 'food', 单不饱和脂肪酸: 'food', 多不饱和脂肪酸: 'food',
  'Omega-3': 'food', EPA: 'food', DHA: 'food', 反式脂肪酸: 'food',
  植物蛋白: 'food', 动物蛋白: 'food', 蛋白粉: 'food',
  乳糖不耐受: 'food', 精制碳水: 'food', 酒精: 'food',
  益生菌: 'food', 发酵食品: 'food', 膳食补充剂: 'food', 地中海饮食: 'food',

  // ---- 饮食与运动 ----
  抗阻训练: 'behavior', 有氧运动: 'behavior',
  优质蛋白: 'behavior', 蛋白质互补: 'behavior',
  间歇性禁食: 'behavior', 食物交换份: 'behavior', 饱腹感: 'behavior',

  // ---- 证据与指南 ----
  随机对照试验: 'evidence', 队列研究: 'evidence', 系统综述: 'evidence',
  Meta分析: 'evidence', 双盲: 'evidence', 安慰剂: 'evidence', 循证: 'evidence',
  膳食指南: 'evidence', 平衡膳食宝塔: 'evidence',
  推荐摄入量: 'evidence', 可耐受最高摄入量: 'evidence', 营养素参考值: 'evidence'
}

export interface TermItem extends GlossaryEntry {
  key: string
  group: GroupKey
  groupLabel: string
}

export function groupLabelOf(key: GroupKey): string {
  return GLOSSARY_GROUPS.find(g => g.key === key)?.label || '其他'
}

/** 全部词条，按中文排序，带上分组 */
export function buildGlossaryItems(): TermItem[] {
  return Object.keys(GLOSSARY)
    .sort((a, b) => a.localeCompare(b, 'zh-Hans-CN'))
    .map(key => {
      const group = GROUP_OF[key] || 'other'
      return { key, group, groupLabel: groupLabelOf(group), ...GLOSSARY[key] }
    })
}

/** 没有登记分组的词条（供单测与排查用） */
export function ungroupedTerms(): string[] {
  return Object.keys(GLOSSARY).filter(k => !GROUP_OF[k])
}
