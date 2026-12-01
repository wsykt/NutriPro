# -*- coding: utf-8 -*-
"""B1：关键路径静默异常补日志（受控插入，逐点校验后编译）。"""
import re
import pathlib
import py_compile
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent  # ai_service/

# (文件, 行号[1基], 模式, 消息)
#   ase   = 把 `except Exception:` 改 `except Exception as e:` 并记 e
#   static= 保留裸 except，记静态说明
SITES = [
    # 注意：data_tools.py:50 与 dispatcher.py:201/206 已在首轮手动应用，不重入
    ("agent/food_audit.py", 184, "ase", "食材审核 LLM 调用失败，按未通过处理: %s"),
    ("agent/food_recommend.py", 91, "ase", "推荐 tips LLM 失败，用默认推荐: %s"),
    ("agent/nlu_parser.py", 521, "ase", "NLU LLM 抽取失败，走规则兜底: %s"),
    ("agent/planner.py", 157, "ase", "任务卡 replace 失败（旧版或已撤），改记新版本: %s"),
    ("agent/retrieve_judge.py", 89, "static", "检索裁决：关键词 JSON 解析失败，按空处理"),
    ("agent/retrieve_judge.py", 114, "static", "检索裁决：单路检索失败，跳过该路"),
    ("agent/retrieve_judge.py", 148, "static", "检索裁决：need_retrieve 解析失败，按 is_health 兜底"),
    ("agent/retrieve_judge.py", 179, "static", "检索裁决：单通道检索失败，跳过"),
    ("agent/validators/safety_interceptor.py", 359, "static", "语义审核模块不可用，跳过语义层"),
    ("agent/validators/safety_interceptor.py", 436, "static", "语义审核 trace 留痕失败"),
    ("agent/orchestrator.py", 526, "static", "能力分发：任务卡活跃性检查异常，按无活跃任务处理"),
    ("agent/orchestrator.py", 540, "static", "能力分发：任务卡编辑判定异常，按无活跃任务处理"),
    ("agent/orchestrator.py", 746, "static", "NLU 上下文构造失败，按无上下文继续"),
    ("agent/orchestrator.py", 937, "ase", "Router 执行失败，走旧逻辑兜底: %s"),
    ("agent/orchestrator.py", 1024, "static", "知识上下文构造失败，按无知识继续"),
    ("memory/__init__.py", 100, "static", "记忆注入 trace 留痕失败（不影响注入）"),
    ("tasks/store.py", 221, "static", "任务卡 items JSON 损坏，按空处理"),
    ("routers/chat.py", 417, "static", "周报上下文构造失败，按无上下文继续"),
    ("routers/chat.py", 434, "static", "会话 id 获取失败，用临时 id"),
    ("routers/voice.py", 57, "static", "能力清单注册表读取失败，用静态兜底清单"),
    ("routers/voice.py", 142, "static", "语音意图结构化失败，按 none 处理"),
    ("routers/agent.py", 94, "static", "关键词扩展 LLM 失败，用默认关键词"),
    ("routers/agent.py", 268, "static", "网页正文抓取失败"),
    ("context/user_context.py", 199, "static", "上下文 trace 留痕失败（不影响主流程）"),
    ("proactive/engine.py", 318, "static", "主动提醒：generation 活性检查失败，跳过该条"),
    ("generations/store.py", 271, "static", "generation meta JSON 损坏，原样保留字符串"),
    ("generations/prompt_rollback.py", 111, "static", "prompt 文件不可读"),
    ("flywheel/fewshot.py", 229, "static", "fewshot topk 设置读取失败，用默认值"),
    ("flywheel/fewshot.py", 277, "static", "fewshot trace 留痕失败（不影响注入）"),
    ("flywheel/store.py", 106, "static", "飞轮样本脱敏失败，宁可不存（返回空）"),
    ("services/mode_router.py", 536, "static", "知识注入失败，按无知识继续"),
    ("services/mode_router.py", 617, "static", "JSON 修复失败，保持原样由下游判定"),
    ("services/mode_router.py", 825, "static", "本地引擎健康问答失败，返回不可用占位"),
    ("services/retrieval_service.py", 128, "static", "检索上下文构造失败，按无上下文"),
    ("guardrails/semantic_review.py", 809, "static", "审核开关读取失败，按关闭处理"),
    ("guardrails/semantic_review.py", 817, "static", "审核设置读取失败，用默认值"),
    ("utils/response_utils.py", 34, "static", "token 统计失败，不影响主响应"),
    ("utils/json_utils.py", 248, "static", "嵌套取值失败，用默认值"),
]

# chat.py 用 get_logger("name") 约定
CHAT_LOGGER = {"周报": "report", "会话": "report"}

# 需要补 logger 定义的文件（import logging + getLogger）
NEED_LOGGER = {
    "agent/food_audit.py", "agent/food_recommend.py", "agent/retrieve_judge.py",
    "tasks/store.py", "routers/agent.py", "context/user_context.py",
    "generations/store.py", "generations/prompt_rollback.py",
    "services/retrieval_service.py", "utils/response_utils.py", "utils/json_utils.py",
}


def ensure_logger(lines, rel):
    if rel not in NEED_LOGGER:
        return lines
    text = "\n".join(lines)
    if re.search(r"^logger\s*=\s*logging\.getLogger", text, re.M):
        return lines
    if "import logging" not in text:
        # 在最后一个顶层 import 后插入 import logging
        last_imp = 0
        for i, ln in enumerate(lines[:80]):
            if re.match(r"^(import |from )\w", ln):
                last_imp = i
        lines.insert(last_imp + 1, "import logging")
    # 找插入点：最后一个顶层 import 行之后
    last_imp = 0
    for i, ln in enumerate(lines[:90]):
        if re.match(r"^(import |from )\w", ln):
            last_imp = i
    lines.insert(last_imp + 1, "")
    lines.insert(last_imp + 2, "logger = logging.getLogger(__name__)")
    return lines


def main():
    by_file = {}
    for rel, lineno, kind, msg in SITES:
        by_file.setdefault(rel, []).append((lineno, kind, msg))

    for rel, sites in by_file.items():
        path = ROOT / rel
        lines = path.read_text(encoding="utf-8").splitlines()
        # 先在原文上定位并校验全部站点（已处理的跳过，保证可重入）
        targets = []
        for lineno, kind, msg in sites:
            idx = lineno - 1
            orig = lines[idx]
            if not re.match(r"\s*except Exception", orig):
                print(f"!! 行号不匹配，中止: {rel}:{lineno} -> {orig!r}")
                sys.exit(2)
            nxt = lines[idx + 1] if idx + 1 < len(lines) else ""
            if "logger.debug" in nxt or 'get_logger(' in nxt:
                continue  # 上一轮已插入
            if kind == "ase" and " as e:" in orig:
                continue
            targets.append([idx, kind, msg, orig])
        # 再补 logger 定义（会改变行数，记录漂移量）
        before = len(lines)
        lines = ensure_logger(lines, rel)
        shift = len(lines) - before
        for t in targets:
            t[0] += shift
        # 自底向上插入
        for idx, kind, msg, orig in sorted(targets, key=lambda x: -x[0]):
            indent = re.match(r"\s*", orig).group(0)
            if kind == "ase":
                if " as e:" in orig:
                    continue  # 已转换过
                lines[idx] = re.sub(r"except Exception\s*:", "except Exception as e:", orig, count=1)
                log_line = f'{indent}    logger.debug("{msg}", e)'
            else:
                log_line = f'{indent}    logger.debug("{msg}")'
            # chat.py 用 get_logger("name") 约定，无模块级 logger
            if rel == "routers/chat.py":
                log_line = log_line.replace('logger.debug(', 'get_logger("report").debug(')
            lines.insert(idx + 1, log_line)
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"OK {rel}: {len(sites)} 处")

    # 编译检查
    for rel in by_file:
        py_compile.compile(str(ROOT / rel), doraise=True)
    print("全部编译通过")


if __name__ == "__main__":
    main()
