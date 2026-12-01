# 知衡多Agent系统完整包

本包是设计与可复制提示词，**尚未安装为运行配置**。统一总册见[264](../../264-知衡多Agent系统总设计与全套提示词-2026-11-15.md)。角色16个，开发切片10个；不需要创建16个API key或让每个请求跑16次模型。

使用顺序：先读总册，开发执行从D00开始，再D01→D02→D03→D04。优先D05文章候选验证团队价值，之后D06/D07扩业务，D08补完整页面，D09决定试点。D08的基础可观测性应随前序切片实现，不等到最后才有日志。每步实现与验证同轮完成。

运行提示词用于应用内角色，开发提示词交给代码助手。不要把开发提示词当应用system prompt，也不要把本包直接作为“已有多Agent能力”向用户展示。所有独立提示词都包含各自共同约束。

## 运行角色

- [知衡·总协调](runtime/chief.md)：`chief` / 协调
- [健康服务顾问](runtime/consult.md)：`consult` / 用户服务
- [上下文专员](runtime/context.md)：`context` / 用户服务
- [记录专员](runtime/intake.md)：`intake` / 用户服务
- [营养分析师](runtime/nutrition.md)：`nutrition` / 用户服务
- [饮食方案助理](runtime/diet_plan.md)：`diet_plan` / 用户服务
- [运动生活助理](runtime/exercise.md)：`exercise` / 用户服务
- [证据研究员](runtime/research.md)：`research` / 内容与知识
- [知识资产专员](runtime/knowledge.md)：`knowledge` / 内容与知识
- [科普编辑](runtime/writer.md)：`writer` / 内容与知识
- [证据核查员](runtime/reviewer.md)：`reviewer` / 内容与知识
- [周报分析员](runtime/report.md)：`report` / 用户服务
- [提醒管家](runtime/reminder.md)：`reminder` / 用户服务
- [事实与记忆管家](runtime/memory.md)：`memory` / 用户服务
- [质量改进专员](runtime/improvement.md)：`improvement` / 质量与运行
- [运行保障助理](runtime/ops.md)：`ops` / 质量与运行

## 开发实施

- [D00 现状盘点与契约冻结](implementation/D00.md)
- [D01 模型配置与任务调用账本](implementation/D01.md)
- [D02 角色目录与最小工具权限](implementation/D02.md)
- [D03 知衡入口与计划校验器](implementation/D03.md)
- [D04 执行状态机与恢复](implementation/D04.md)
- [D05 文章三角色第一条闭环](implementation/D05.md)
- [D06 用户服务与上下文写入闭环](implementation/D06.md)
- [D07 周报提醒与运营协作](implementation/D07.md)
- [D08 统一页面与可观测性](implementation/D08.md)
- [D09 固定评测与受控上线准备](implementation/D09.md)

## 结构化示例

- [角色目录与12功能映射](examples/agent-catalog.json)
- [5条工作流设计骨架](examples/workflows.json)
- [模型profile示例](examples/model-profiles.example.json)
- [TaskPlan契约](examples/task-plan.schema.json) / [计划实例](examples/task-plan.example.json)
- [AgentResult公共信封](examples/agent-result.schema.json)
- [不伪造证据的部分结果示例](examples/agent-result.example.json)

JSON均为目标契约示例，不是现有API可直接接收的请求；工作流骨架刻意没有可执行任意代码。验证结果见[validation-report.json](validation-report.json)。

复核命令（使用已安装的jsonschema，不发网络请求）：

```bash
python3 docs/multi-agent-system/2026-11-15/validate_package.py
```

Schema使用Draft7；只验证文档示例与结构，不代替未来服务端的权限/预算/DAG/引用可见性与角色结果语义检查。
