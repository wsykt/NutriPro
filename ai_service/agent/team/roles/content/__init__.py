# -*- coding: utf-8 -*-
"""内容生产组（研究 / 写作 / 核查）的三个 Agent。

每个 Agent = ``configs/<role_id>.json`` 一份配置 + ``adapters/<role_id>.py``
一个薄适配器。适配器只做三件事：转参数、调用现有模块、转输出结构。

本包不复制 ``pipeline_v32`` 或 ``services.article_claim_binding`` 的任何
过滤/去重/排序/绑定算法；这些逻辑一律通过 import 使用真实实现。
"""
