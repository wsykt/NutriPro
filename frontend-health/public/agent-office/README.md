# 桌宠素材与当前选择

## 当前实际使用

用户于2026-11-16再次明确指定复用MeteorNOX仓库的形象，本地设计预览现使用`upstream/DSniang1.png`，统一由`src/features/agent-office/catalog.ts:MASCOT_SRC`引用。来源与SHA256/Git blob见`active-pack.json`。

来源仓库：https://github.com/MeteorNOX/DeepSeek-Balance-Whale-Widget
原图：https://github.com/MeteorNOX/DeepSeek-Balance-Whale-Widget/blob/main/assets/DSniang1.png
素材说明：`upstream/PROVENANCE.md`；代码许可原文：`upstream/LICENSE`。

上游明确将图片/动图/音效排除在MIT之外，仅随原插件提供。本次实际复制了第三方像素，用于用户指定的本地设计预览；没有取得或声称取得新的转用/再分发许可，没有上线发布，不将该图标为本项目原创或MIT授权。代码MIT不外推为图片许可。

## 四房间布局与动作

四个功能房间独立展示：内容、检索、个人、治理。知衡位于房间外的协调区。总览桌宠146px，进入单房间202px，知衡210px。点击桌宠/工位仍使用原role ID，不能由素材决定权限。

动作继续由PNG＋CSS实现呼吸、摇摆、走路弹跳、工作/等待与鼠标倾斜，不是Cubism骨骼绑定。动画位置以工位为本地坐标，业务状态仍由调用方的演示或真实视图提供。场景布局不启用生产角色。

## 上一版生成素材（保留备用）

`whale-coordinator.png`为本项目上一轮内置imagegen生成的完整立绘，原记录`asset-manifest.json`只描述该文件，不代表当前选中素材。生成指令：透明背景、Q版蓝色鲸娘、蓝色长发与鲸尾、蓝白办公室女仆风衣裙、手持夹板、整身居中、无文字或官方标识。原始图在Codex generated_images，工作区副本仍保留；本轮没有重生成或编辑该图。


## 2026-11-16 最终总览需求

四角房间围绕中央知衡；总览只渲染知衡196px，房间不显示成员图片，进入后才渲染202px成员。四组双向箭头表示当前协作状态，非消息数。273的“总览146px所有成员”是上一版布局，当前行为以274及active-pack.json为准。
