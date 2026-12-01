# -*- coding: utf-8 -*-
"""pipeline_v32 冒烟测试

核心验收：模块导入不再有进程级 os.chdir 副作用。
历史上 pipeline_v32.py 顶层有 os.chdir(AI_SERVICE_DIR)，会改变所有 import 方
的当前工作目录，只能靠调用方 try/finally 恢复。本测试钉死该副作用已消除。
"""
import os
import sys


def test_import_pipeline_v32_does_not_change_cwd():
    """导入 pipeline_v32 前后，进程 cwd 保持不变。"""
    cwd_before = os.getcwd()
    # 确保是全新导入（若已被其他测试导入，强制 reload）
    if "pipeline_v32" in sys.modules:
        import importlib
        import pipeline_v32
        importlib.reload(pipeline_v32)
    else:
        import pipeline_v32  # noqa: F401
    cwd_after = os.getcwd()
    assert cwd_before == cwd_after, (
        "pipeline_v32 导入后 cwd 被改变：%s → %s（模块顶层不应有 os.chdir）"
        % (cwd_before, cwd_after))


def test_pipeline_v32_has_no_top_level_chdir():
    """源码层面确认顶层不再有 os.chdir 调用。"""
    # 本文件位于 ai_service/tests/unit/，需上溯三级到 ai_service 根目录
    here = os.path.dirname(
        os.path.dirname(
            os.path.dirname(os.path.abspath(__file__))))
    src_path = os.path.join(here, "pipeline_v32.py")
    with open(src_path, encoding="utf-8") as f:
        lines = f.readlines()
    # 找模块顶层（列 0 开始）的 chdir 调用
    top_level_chdir = [
        (i + 1, line.rstrip())
        for i, line in enumerate(lines)
        if line.startswith("os.chdir")
    ]
    assert top_level_chdir == [], (
        "pipeline_v32.py 仍存在顶层 os.chdir：%s" % top_level_chdir)


def test_gate5_keeps_reference_cited_with_fullwidth_bracket():
    """【1】与 [1] 语义相同，不能因括号形态把被引文献当无关文献删掉。"""
    from pipeline_v32 import gate5_reference_audit

    article = (
        "【#SUMMARY_ALL#】\n总蛋白范围1.4–2.0 g/kg/天【1】。\n"
        "【#REF_LIST#】\n[1] Foo. PMID: 28642676\n"
    )
    repaired, report = gate5_reference_audit(article)
    assert report["ref_total"] == 1
    assert report["uncited_removed"] == []
    assert report["missing_citations"] == []
    assert "g/kg/天[1]。" in repaired

