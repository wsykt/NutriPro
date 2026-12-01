// User-selected upstream artwork: retain its separate provenance; not covered by repository MIT.
export const MASCOT_SRC = '/agent-office/upstream/DSniang1.png'
export type Team = 'chief' | 'content' | 'retrieval' | 'personal' | 'governance'
export type PetMotion = 'idle' | 'walking' | 'working' | 'waiting'
export interface OfficeAgent {
  id: string; name: string; job: string; team: Team; x: number; y: number
  summary: string; tools: string[]; boundary: string
}
export const TEAM_LABELS: Record<Team, string> = {
  chief: '总协调', content: '内容工坊', retrieval: '知识档案馆', personal: '个人服务站', governance: '质量保障室',
}
export const TEAM_COLORS: Record<Team, string> = {
  chief: '#277c91', content: '#db9365', retrieval: '#699aaa', personal: '#7fa18c', governance: '#a18cb6',
}
const make = (id: string, name: string, job: string, team: Team, x: number, y: number, summary: string, tools: string[], boundary: string): OfficeAgent => ({ id, name, job, team, x, y, summary, tools, boundary })
export const OFFICE_AGENTS: OfficeAgent[] = [
  make('chief', '知衡', '总协调', 'chief', 520, 310, '拆解目标、分派已有工作流，并汇总可核对的结果。', ['计划校验', '任务状态', '工作流目录'], '不修改权限、不代替专业批准；当前协调器是确定性模板。'),
  make('content.research', '寻证', '证据研究', 'content', 135, 150, '整理来源、原文定位、适用条件和证据缺口。', ['来源检索', '证据卡', '固定证据包'], '找不到的页码不编造；检索成功不代表论断成立。'),
  make('content.writing', '织文', '科普写作', 'content', 260, 150, '在同一版本证据包内编写母稿与三档内容。', ['固定证据', '引用槽', '母稿校验'], '不新增证据外数字；候选不等于已发布。'),
  make('content.verification', '明察', '论断核查', 'content', 385, 150, '核对论断、引用和阻断项，形成待审报告。', ['论断绑定', '图表校验'], '当前确定性绑定不等于完整语义或医学审核。'),
  make('retrieval.consult', '问知', '知识解释', 'retrieval', 655, 150, '整理用途允许的知识解释与引用材料。', ['用途过滤', '知识检索'], '不读无关个人数据，不作诊断。'),
  make('retrieval.research', '拾贝', '资料研究', 'retrieval', 780, 150, '按限定问题查找资料，保留来源和未知项。', ['资料检索', '来源分级'], '来源同族不等于独立证据。'),
  make('retrieval.knowledge', '典藏', '知识资产', 'retrieval', 905, 150, '整理提取候选、版本差异和待审批材料。', ['原件目录', '影子评测'], '不自动批准知识或覆盖正式索引。'),
  make('personal.consult', '暖言', '健康顾问', 'personal', 135, 450, '基于授权事实解释记录与知识。', ['个人快照', '允许用途知识'], '信息不足不假装个性化安全。'),
  make('personal.context', '知序', '上下文', 'personal', 260, 450, '按来源、时效与主体整理相关事实。', ['事实快照', '相关历史'], '用户陈述、工具观测和模型推断分开。'),
  make('personal.intake', '食记', '记录解析', 'personal', 385, 450, '把自然语言变成等待确认的记录提议。', ['食物目录', '份量解析'], '多变体不默认选中，无确认不写入。'),
  make('personal.nutrition', '量衡', '营养分析', 'personal', 135, 575, '解释计算服务的实算结果与覆盖率。', ['营养计算', '覆盖率'], '不用模型算数，缺失不补零。'),
  make('personal.report', '周笺', '周期报告', 'personal', 260, 575, '整理固定时段内已记录的数据。', ['周期快照', '报告版本'], '无记录不等于没有吃或没有运动。'),
  make('personal.memory', '忆安', '事实记忆', 'personal', 385, 575, '提出记忆更正、删除与影响范围。', ['记忆读取', '变更预览'], '删除事实不能因旧摘要回放而复活。'),
  make('personal.diet_plan', '膳和', '饮食方案', 'personal', 135, 700, '在明确限制内形成可选的饮食候选。', ['食物候选', '约束检查'], '不是治疗处方，不自动加入饮食记录。'),
  make('personal.exercise', '轻跃', '运动生活', 'personal', 260, 700, '提供范围内的运动与生活方式候选。', ['活动记录', '适用参考'], '不代替疾病康复处方。'),
  make('personal.reminder', '铃汐', '提醒管家', 'personal', 385, 700, '查看订阅状态并整理提醒意图。', ['订阅读取', '到期状态'], '当前部分建成；不代用户开启订阅或发送。'),
  make('governance.budget_ledger', '守算', '预算账本', 'governance', 655, 450, '检查预算状态与费用未知项。', ['预算快照', '调用账本'], '确定性程序角色，不是额外模型调用。'),
  make('governance.audit_trace', '留痕', '审计追踪', 'governance', 780, 450, '查看脱敏任务事件和调用关联。', ['脱敏轨迹', '执行事件'], '不暴露密钥、原始请求头或无关健康内容。'),
  make('governance.release_gate', '守关', '发布条件', 'governance', 905, 450, '检查候选是否具备人工处理条件。', ['批准记录', '版本检查'], '只检查，不批准、不发布。'),
  make('governance.improvement', '迭新', '质量改进', 'governance', 690, 625, '复现问题，整理修复候选与评测差异。', ['冻结评测', '反馈归因'], '不改gold抬分，不自行启用提示词。'),
  make('governance.ops', '巡航', '运行保障', 'governance', 850, 625, '解释就绪状态、异常与恢复条件。', ['就绪检查', '恢复报告'], '没有生产shell或部署权限。'),
]
export const DEMO_STAGES = [
  { title: '目标整理', role: 'chief', note: '把早餐科普需求收敛成文章候选工作流。' },
  { title: '证据整理', role: 'content.research', note: '收集来源定位、适用范围与未核项。' },
  { title: '母稿写作', role: 'content.writing', note: '只使用同一份固定证据包，生成待审草稿。' },
  { title: '论断核查', role: 'content.verification', note: '检查引用绑定；有阻断项时停止晋级。' },
  { title: '等待人工审阅', role: 'chief', note: '候选已整理；来源批准不代替文章专业审核。' },
]
export const DEMO_CONTEXT = {
  goal: '准备一篇面向一般成人的早餐膳食纤维科普候选',
  audience: '一般成人；不作疾病治疗或个体处方',
  source: '固定交互夹具 · demo-office-v1',
  facts: ['这是办公室交互演示，没有读取任何人的健康档案。', '引用卡和任务编号均为示例，不代表已检索到真实证据。', '不比较总纤维与不可溶纤维，不编造摄入缺口。'],
  missing: ['真实工作流 run 尚未连接', '专业审阅未完成', '真实调用费用未知'],
}
